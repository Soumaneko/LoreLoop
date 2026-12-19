"""Confirmation-stage Director skill execution（领域层）。

LangGraph 节点只调用 :class:`DirectorConfirmationExecutor`。本模块拥有技能 handler 及其参数
validator、两波执行（Wave A 生成 Setting / Wave B 执行常规技能）以及延迟提交。
持久化细节由 :mod:`app.runtime.director_mutation` 负责。

并发与连接：Phase 2 起整个确认共享同一份操作级 Store（单一 SQLite 连接），
handler 只读、写入全部延迟到 :func:`apply_director_mutations`，因此 Wave B 的
并发 handler 只并发执行只读查询。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from typing import Any

from pydantic import ValidationError

from app.core.cancellation import raise_if_cancelled
from app.core.text import normalize_compact_key
from app.domain.context_facts.schemas import ContextNPC, ContextSearchPlan
from app.domain.context_facts.setting_retriever import SettingRetriever
from app.domain.core_memory.schemas import CoreMemory
from app.domain.creative_brief import draw_creative_brief
from app.domain.current_state.schemas import CurrentState
from app.domain.director import (
    DirectorAgent,
    DirectorDecisionBatch,
    DirectorObservation,
    DirectorResourceRef,
    DirectorSkillExecution,
    DirectorSkillExecutionBatch,
    DirectorSkillService,
)
from app.domain.director.skills import (
    DIRECTOR_MODEL_FAILURES,
    DirectorRequestRejected,
    DirectorSkillMutation,
    DirectorWarning,
)
from app.domain.director.skill_specs import (
    CreateNPCArguments,
    register_skill,
)
from app.domain.director_event.schemas import DirectorActorRef, DirectorEvent, utc_now
from app.domain.director_event.selector import (
    EVENT_SETTING_WINDOW_SIZE,
    build_event_creation_inputs,
    recent_resolved_events,
    unused_hidden_facts,
)
from app.domain.director_event.planner import DirectorEventPlanner
from app.domain.director_event.design import DirectorEventDesigner
from app.domain.director_event.design_actors import DirectorEventActorCreator
from app.domain.director_event.composition import DirectorEventComposer
from app.domain.director_event.updater import DirectorEventFactUpdater
from app.domain.director_npc.creator import DirectorNPCCreator
from app.domain.director_npc.schemas import NPCCreationContext
from app.domain.npc_profile.schemas import NPCProfile
from app.domain.npc_profile.selection import (
    merge_profile_selections,
    resolve_actor_profiles,
    select_profiles_by_active_events,
    select_profiles_by_texts,
)
from app.domain.scene_summary.schemas import SceneSummary
from app.domain.world_setting.creator import WorldSettingCreator
from app.domain.world_setting.schemas import WorldSetting, setting_matches_text
from app.runtime.director_mutation import (
    DirectorPendingActorBinding,
    DirectorPendingMutationPlan,
    DirectorPlanRejected,
    apply_director_mutations,
)

DIRECTOR_WAVE_MAX_WORKERS = 3


def _npc_references(profiles):
    return [
        {"npc_id": profile.npc_id, "source": "npc_profile", "name": profile.name,
         "role": profile.role, "aliases": list(profile.aliases), "faction": profile.faction,
         "last_scene_summary": profile.last_scene_summary}
        for profile in profiles
    ]


def _confirmation_draft_card(npc, setting_names_by_id: dict[str, str]) -> dict:
    return {
        "npc_id": npc.draft_id,
        "source": "director_npc",
        "name": npc.name,
        "role": npc.role,
        "faction": npc.faction,
        "source_setting_names": [
            setting_names_by_id[setting_id]
            for setting_id in npc.source_setting_ids if setting_id in setting_names_by_id
        ],
        "core_motivation": npc.core_motivation,
        "hidden_secret": npc.hidden_secret,
    }


def _confirmation_npc_detail_card(profile: NPCProfile) -> dict:
    return {
        "npc_id": profile.npc_id,
        "source": "npc_profile",
        "name": profile.name,
        "core_motivation": profile.core_motivation,
        "hidden_secret": profile.hidden_secret,
    }


class DirectorConfirmationExecutor:
    """Executes one confirmation Director turn end to end.

    Handlers return request-local changes. Successful changes are committed
    together after execution.
    """

    def __init__(
        self,
        *,
        gateway,
        stores,
        core_memory: CoreMemory,
        current_state: CurrentState,
        user_input: str,
        recent_summaries: list[SceneSummary],
        selection_summaries: list[SceneSummary],
        turn_index: int,
        trace_id: str,
        scene_text: str,
        director_log_entry: dict | None = None,
    ):
        if not scene_text.strip():
            raise ValueError("Director confirmation requires confirmed scene text")
        self._gateway = gateway
        self._stores = stores
        self._core_memory = core_memory
        self._current_state = current_state
        self._user_input = user_input
        self._recent_summaries = recent_summaries
        self._selection_summaries = selection_summaries
        self._turn_index = turn_index
        self._trace_id = trace_id
        self._scene_text = scene_text
        self._director_log_entry = director_log_entry

        self._service = DirectorSkillService()
        self.last_warnings: list[DirectorWarning] = []
        # Phase 2 shares one connection per confirmation: handlers read through
        # the operation-level stores that also carry the commit. All handler
        # reads are plain SELECTs and may run concurrently.
        self._event_store: Any = stores.director_event
        self._director_npc_store: Any = stores.director_npc
        self._npc_profile_store: Any = stores.npc_profile
        self._setting_store: Any = stores.world_setting
        self._settings_by_id: dict[str, WorldSetting] = {}

    def run(self) -> tuple[DirectorDecisionBatch, DirectorSkillExecutionBatch]:
        self.last_warnings = []
        available_settings = self._setting_store.list_all()
        self._settings_by_id = {
            setting.setting_id: setting for setting in available_settings
        }
        all_events = self._event_store.list_all()
        active_events = [
            event for event in all_events if event.stage != "resolved"
        ]
        last_resolved = max(
            (event.resolved_turn for event in all_events if event.resolved_turn is not None),
            default=None,
        )
        try:
            if not active_events and (last_resolved is None or self._turn_index > last_resolved + 1):
                templates = self._stores.prepared_event.list_available()
                if templates:
                    template = templates[0]
                    event = template.to_event(
                        turn_index=self._turn_index, current_clock=self._current_state.world_clock,
                    )
                    return self._commit_event(DirectorPendingMutationPlan(
                        events=[event],
                        prepared_event_updates=[template.mark_used(
                            turn_index=self._turn_index, event_id=event.event_id,
                        )],
                    ))
                inventory = unused_hidden_facts(available_settings, all_events)
                if inventory:
                    profiles = self._npc_profile_store.list_all()
                    window = self._select_event_window(inventory, profiles)
                    if window:
                        plan = self._create_event(window, recent_resolved_events(all_events), profiles)
                        return self._commit_event(plan)

            maintenance_executions, maintenance_updates, maintenance_bindings, post_events = (
                self._run_event_maintenance(active_events)
            )
            # Hook point for future independent NPC Planner when an event resolved
            # this turn and no unresolved events remain (see Issue 11).

            log_store = self._stores.director_log
            recent_director_log = log_store.recent()
            if self._director_log_entry:
                recent_director_log = [
                    self._director_log_entry,
                    *recent_director_log,
                ][:6]

            self._register_skills()
            observation = self._build_observation(
                active_events=post_events,
                available_settings=available_settings,
                recent_director_log=recent_director_log,
            )
            agent = DirectorAgent(self._gateway, self._service)
            decision = agent.decide_confirmation(
                observation,
                trace_id=self._trace_id,
            )
            self.last_warnings.extend(agent.last_warnings)
            self._service.validate_batch(decision, phase="confirmation")

            decision, created_settings = self._run_setting_creation_wave(
                decision,
                available_settings=available_settings,
            )
            for setting in created_settings:
                self._settings_by_id[setting.setting_id] = setting

            executions = self._service.execute_batch(
                decision,
                phase="confirmation",
                max_workers=DIRECTOR_WAVE_MAX_WORKERS,
            )
            self.last_warnings.extend(self._service.last_warnings)
            succeeded = {execution.request_id for execution in executions.executions}
            decision = decision.model_copy(update={
                "requests": [request for request in decision.requests if request.request_id in succeeded],
            })
            used_setting_ids = {
                requirement["matched_setting_id"]
                for request in decision.requests
                if request.skill == "create_npc"
                for requirement in request.arguments["setting_requirements"]
            }
            changes = self._service.last_mutations
            plan = DirectorPendingMutationPlan(
                settings=[setting for setting in created_settings if setting.setting_id in used_setting_ids],
                npc_drafts=[draft for change in changes for draft in change.npc_drafts],
                event_updates=[
                    *maintenance_updates,
                    *(update for change in changes for update in change.event_updates),
                ],
                actor_bindings=[
                    *maintenance_bindings,
                    *(binding for change in changes for binding in change.actor_bindings),
                ],
            )
            # The appearance node has already run for this scene.
            folded_text = self._scene_text.casefold()
            for setting in plan.settings:
                if setting_matches_text(setting, folded_text):
                    setting.hit_count = 1
            all_executions = [*maintenance_executions, *executions.executions]
            if all_executions:
                apply_director_mutations(plan, self._stores)
            executions = DirectorSkillExecutionBatch(executions=all_executions)
        except (*DIRECTOR_MODEL_FAILURES, DirectorRequestRejected, DirectorPlanRejected) as exc:
            self.last_warnings.append(DirectorWarning(
                code="director_execution_fallback",
                message=(
                    "Director execution failed; no mutations applied: "
                    f"{exc}"
                ),
            ))
            return (
                DirectorDecisionBatch(
                    reasoning="Director execution fallback: no mutations applied.",
                    requests=[],
                ),
                DirectorSkillExecutionBatch(),
            )

        return decision, executions

    def _commit_event(self, plan: DirectorPendingMutationPlan):
        event, = plan.events
        prepared = bool(plan.prepared_event_updates)
        execution = DirectorSkillExecution(
            request_id=event.event_id,
            skill="activate_prepared_event" if prepared else "create_event",
            output={
                "event_id": event.event_id,
                "new_npc_ids": [draft.draft_id for draft in plan.npc_drafts],
                "actor_names": [actor.name for actor in event.actors],
            },
        )
        decision = DirectorDecisionBatch(
            reasoning="按预设顺序启用备用事件。" if prepared else "按当前局势规划新事件。",
            requests=[],
        )
        raise_if_cancelled()
        apply_director_mutations(plan, self._stores)
        return decision, DirectorSkillExecutionBatch(executions=[execution])

    def _select_event_window(
        self, inventory: dict[str, dict[str, str]], profiles: list[NPCProfile],
    ) -> dict[str, dict[str, str]]:
        matches = SettingRetriever.score_settings(
            [self._settings_by_id[key] for key in inventory],
            user_input="\n".join([self._user_input, *(s.content for s in self._selection_summaries)]),
            current_state=self._current_state, search_plan=ContextSearchPlan(),
            npcs=[
                ContextNPC(
                    name=p.name, aliases=p.aliases, transient_aliases=p.recall_aliases,
                    source_setting_ids=p.source_setting_ids, faction=p.faction,
                )
                for p in profiles if p.active
            ],
        )
        matches.sort(key=lambda m: (
            m.score, self._settings_by_id[m.setting_id].created_turn, m.setting_id,
        ), reverse=True)
        return {m.setting_id: inventory[m.setting_id] for m in matches[:EVENT_SETTING_WINDOW_SIZE]}

    def _register_skills(self) -> None:
        register_skill(self._service, "create_npc", handler=self._create_npc)

    def _run_event_maintenance(
        self,
        active_events: list[DirectorEvent],
    ) -> tuple[
        list[DirectorSkillExecution],
        list[DirectorEvent],
        list[DirectorPendingActorBinding],
        list[DirectorEvent],
    ]:
        executions: list[DirectorSkillExecution] = []
        event_updates: list[DirectorEvent] = []
        actor_bindings: list[DirectorPendingActorBinding] = []
        post_events: list[DirectorEvent] = []
        updater = DirectorEventFactUpdater(self._gateway)

        for event in active_events:
            raise_if_cancelled()
            candidates = (
                self._unbound_scene_actors(event)
                if event.stage == "active"
                else []
            )
            try:
                update = updater.update(
                    event=event,
                    scene_text=self._scene_text,
                    user_input=self._user_input,
                    current_state=self._current_state,
                    core_memory=self._core_memory,
                    actor_candidates=candidates,
                    trace_id=self._trace_id,
                )
            except (*DIRECTOR_MODEL_FAILURES, DirectorRequestRejected) as exc:
                self.last_warnings.append(DirectorWarning(
                    code="director_request_execution_failed",
                    message=f"event maintenance failed for {event.event_id}: {exc}",
                ))
                post_events.append(event)
                continue

            if not update.has_changes():
                post_events.append(event)
                continue

            stage_before = event.stage
            changes: dict[str, Any] = {
                "updated_turn": self._turn_index,
                "updated_at": utc_now(),
            }
            tasks: list[str] = []
            selected_actors: list[NPCProfile] = []

            if event.stage == "active":
                if update.has_fact_changes():
                    changes["current_situation"] = update.apply(event)
                    tasks.append("update_situation")
                if not update.resolve and update.add_actor_npc_ids:
                    selected_ids = set(update.add_actor_npc_ids)
                    selected_actors = [
                        profile
                        for profile in candidates
                        if profile.npc_id in selected_ids
                    ]

            if update.resolve:
                changes.update(
                    stage="resolved",
                    resolved_reason=update.reason,
                    resolved_turn=self._turn_index,
                    final_world_impact=None,
                )
                tasks.append("resolve")

            updated = event.model_copy(update=changes)
            event_updates.append(updated)
            actor_bindings.extend(
                DirectorPendingActorBinding(
                    event_id=event.event_id,
                    actor_name=profile.name,
                    actor_ref=DirectorResourceRef(kind="npc", resource_id=profile.npc_id),
                    turn_index=self._turn_index,
                )
                for profile in selected_actors
            )
            executions.append(DirectorSkillExecution(
                request_id=f"maintain_{event.event_id}",
                skill="maintain_event",
                output={
                    "event_id": event.event_id,
                    "tasks": tasks,
                    "stage_before": stage_before,
                    "stage_after": updated.stage,
                    "bound_actor_names": [profile.name for profile in selected_actors],
                },
            ))
            if updated.stage != "resolved":
                post_events.append(updated)

        return executions, event_updates, actor_bindings, post_events

    def _unbound_scene_actors(self, event: DirectorEvent) -> list[NPCProfile]:
        profiles = self._npc_profile_store.list_all()
        bound_ids = {profile.npc_id for profile in resolve_actor_profiles(
            event.actors, self._npc_profile_store, limit=len(event.actors),
        )}
        protagonist = normalize_compact_key(self._current_state.player.name)
        candidates: dict[str, NPCProfile] = {}
        for participant in self._current_state.scene.participant_names:
            key = normalize_compact_key(participant)
            if not key or key == protagonist:
                continue
            matches = [profile for profile in profiles if normalize_compact_key(profile.name) == key]
            if not matches:
                matches = [
                    profile for profile in profiles
                    if any(normalize_compact_key(alias) == key for alias in profile.aliases)
                ]
            if len(matches) == 1 and matches[0].npc_id not in bound_ids:
                profile = matches[0]
                if normalize_compact_key(profile.name) != protagonist:
                    candidates[profile.npc_id] = profile
        return list(candidates.values())

    def _dispatch_setting_requirements(self, requirements) -> list:
        """Resolve the requirement from available + Wave-A in-memory Settings."""
        resolved: list = []
        for requirement in requirements:
            if requirement.matched_setting_id is not None:
                setting = self._settings_by_id.get(
                    requirement.matched_setting_id
                )
                if setting is not None and setting.kind == requirement.kind:
                    resolved.append(setting)
                    continue
            raise DirectorRequestRejected(
                "confirmation skill reached Wave B without a valid Setting"
            )
        return resolved

    def _create_npc(self, args: CreateNPCArguments, guidance: str | None = None):
        settings = self._dispatch_setting_requirements(args.setting_requirements)
        setting_ids = [setting.setting_id for setting in settings]
        draft = DirectorNPCCreator(self._gateway).create(
            core_memory=self._core_memory,
            existing_npcs=self._npc_profile_store.list_all(),
            reserved_npcs=self._reserved_npc_names(),
            creation_context=NPCCreationContext(
                setting_ids=setting_ids,
            ),
            settings=settings,
            creative_brief=draw_creative_brief(),
            protagonist_name=self._current_state.player.name,
            turn_index=self._turn_index,
            trace_id=self._trace_id,
            guidance=guidance,
        )
        return DirectorSkillMutation(
            output={"npc_id": draft.draft_id, "name": draft.name},
            plan=DirectorPendingMutationPlan(npc_drafts=[draft]),
        )

    def _create_event(
        self, window, recent_events, profiles: list[NPCProfile],
    ) -> DirectorPendingMutationPlan:
        by_id = {profile.npc_id: profile for profile in profiles}
        args = DirectorEventPlanner(self._gateway).plan(
            core_memory=self._core_memory, current_state=self._current_state,
            scene_text=self._scene_text, recent_summaries=self._selection_summaries,
            npcs=_npc_references(profiles),
            settings=[
                {
                    **self._settings_by_id[key].reference_view(),
                    "public_facts": self._settings_by_id[key].public_facts,
                    "unused_hidden_facts": [
                        {"fact_id": fact_id, "content": text} for fact_id, text in facts.items()
                    ],
                }
                for key, facts in window.items()
            ],
            recent_events=recent_events, trace_id=self._trace_id,
        )
        fact = window[args.setting_id][args.selected_hidden_fact_id]
        setting = self._settings_by_id[args.setting_id].model_copy(update={"hidden_facts": [fact]})
        required_actors = []
        bound_actors = []
        for index, actor in enumerate(args.actors, start=1):
            row: dict[str, Any] = {"actor_key": f"actor_{index}", "source": "new", "guidance": actor.brief}
            if actor.npc_id is not None:
                profile = by_id[actor.npc_id]
                row.update(source="existing", npc_id=actor.npc_id, profile={
                    "resource_type": "npc_profile", "npc_id": actor.npc_id,
                    **profile.director_view().model_dump(mode="json"),
                })
                bound_actors.append(DirectorActorRef(
                    name=profile.name, ref=DirectorResourceRef(kind="npc", resource_id=actor.npc_id),
                ))
            required_actors.append(row)
        input_data = build_event_creation_inputs(
            recent_events=recent_events, event_mode=args.event_mode,
            current_state=self._current_state,
            core_memory=self._core_memory,
            recent_summaries=self._selection_summaries,
            setting=setting, required_actors=required_actors, guidance=args.direction,
        )
        design = DirectorEventDesigner(self._gateway).design(
            input_data=input_data, trace_id=self._trace_id,
        )
        creator = DirectorEventActorCreator(self._gateway)
        drafts_by_key = creator.create(
            design=design, required_actors=required_actors,
            core_memory=self._core_memory, settings=[setting],
            existing_npcs=profiles,
            reserved_npcs=self._reserved_npc_names(),
            protagonist_name=self._current_state.player.name,
            turn_index=self._turn_index, trace_id=self._trace_id,
        )
        self.last_warnings.extend(creator.last_warnings)
        composition = DirectorEventComposer(self._gateway).compose(
            input_data=input_data, design=design, required_actors=required_actors,
            new_npcs=drafts_by_key, trace_id=self._trace_id,
        )
        drafts = list(drafts_by_key.values())
        actors = [*bound_actors, *(
            DirectorActorRef(
                name=draft.name,
                ref=DirectorResourceRef(kind="npc", resource_id=draft.draft_id),
            )
            for draft in drafts
        )]
        event = composition.to_event(
            turn_index=self._turn_index, current_clock=self._current_state.world_clock,
            actors=actors, source_setting_ids=[args.setting_id],
            source_setting_fact_ids=[args.selected_hidden_fact_id],
        )
        return DirectorPendingMutationPlan(events=[event], npc_drafts=drafts)

    def _reserved_npc_names(self):
        """Names reserved against new-NPC creation for name deduplication."""
        return [
            {
                "name": name,
                "role": npc.role,
                "core_motivation": npc.core_motivation,
                "hidden_secret": npc.hidden_secret,
            }
            for npc in self._director_npc_store.list_all()
            if npc.status != "retired"
            for name in (npc.name, *npc.aliases)
        ]

    def _build_observation(
        self,
        *,
        active_events,
        available_settings,
        recent_director_log,
    ) -> DirectorObservation:
        npc_detail_profiles = merge_profile_selections(
            select_profiles_by_texts(
                texts=[self._scene_text],
                npc_store=self._npc_profile_store,
            ),
            select_profiles_by_active_events(
                events=active_events,
                npc_store=self._npc_profile_store,
            ),
            limit=8,
        )
        setting_names_by_id = {
            setting.setting_id: setting.name for setting in available_settings
        }
        return DirectorObservation(
            phase="confirmation",
            turn_index=self._turn_index,
            player_input=self._user_input,
            core_memory=self._core_memory.model_dump(mode="json"),
            current_state=self._current_state.model_dump(mode="json"),
            scene_text=self._scene_text,
            recent_director_log=recent_director_log,
            recent_summaries=[
                summary.model_dump(mode="json")
                for summary in self._recent_summaries
            ],
            resources={
                "events": [event.semantic_view() for event in active_events],
                "npcs": _npc_references(self._npc_profile_store.list_all()),
                "drafts": [
                    _confirmation_draft_card(npc, setting_names_by_id)
                    for npc in self._director_npc_store.list_all()
                    if npc.status == "prepared"
                ],
                "npc_details": [
                    _confirmation_npc_detail_card(profile)
                    for profile in npc_detail_profiles
                ],
                "settings": [setting.reference_view() for setting in available_settings],
            },
        )

    def _run_setting_creation_wave(
        self,
        decision,
        *,
        available_settings,
    ):
        """Create one missing Setting per unique requirement in memory.

        Requests that declare the identical missing requirement (same ``kind``
        and ``setting_description``) share a single generated Setting instead of
        producing duplicate assets. Nothing is persisted here; the caller
        commits the generated Settings only after the whole confirmation batch
        succeeds.
        """
        settings_by_id = {
            setting.setting_id: setting for setting in available_settings
        }
        parsed_arguments: dict[str, object] = {}
        missing_groups: dict[tuple[str, str], list[tuple[object, object]]] = {}

        for request in decision.requests:
            if request.skill != "create_npc":
                continue
            arguments = CreateNPCArguments.model_validate(request.arguments)
            parsed_arguments[request.request_id] = arguments
            requirement = arguments.setting_requirements[0]
            matched = settings_by_id.get(requirement.matched_setting_id)
            if matched is None or matched.kind != requirement.kind:
                key = (requirement.kind, requirement.setting_description)
                missing_groups.setdefault(key, []).append((request, requirement))

        created_by_request: dict[str, object] = {}
        created_settings: list[WorldSetting] = []
        skipped_request_ids: set[str] = set()
        names = {normalize_compact_key(setting.name) for setting in available_settings}
        if missing_groups:
            with ThreadPoolExecutor(
                max_workers=min(
                    DIRECTOR_WAVE_MAX_WORKERS, len(missing_groups)
                ),
                thread_name_prefix="director-setting",
            ) as executor:
                futures = {
                    executor.submit(
                        copy_context().run,
                        _create_missing_setting,
                        group[0][1],
                        gateway=self._gateway,
                        core_memory=self._core_memory,
                        available_settings=available_settings,
                        turn_index=self._turn_index,
                        trace_id=self._trace_id,
                    ): key
                    for key, group in missing_groups.items()
                }
                for future, key in futures.items():
                    group = missing_groups[key]
                    try:
                        setting = future.result()
                        name_key = normalize_compact_key(setting.name)
                        if name_key in names:
                            raise DirectorRequestRejected("generated Setting name is already in use")
                    except (*DIRECTOR_MODEL_FAILURES, DirectorRequestRejected) as exc:
                        for request, _ in group:
                            skipped_request_ids.add(request.request_id)
                            self.last_warnings.append(DirectorWarning(
                                code="director_setting_creation_failed",
                                message=f"{request.skill} ({request.request_id}): {exc}",
                            ))
                        continue
                    names.add(name_key)
                    created_settings.append(setting)
                    for request, _requirement in group:
                        created_by_request[request.request_id] = setting

        patched_requests = []
        for request in decision.requests:
            if request.request_id in skipped_request_ids:
                continue
            created = created_by_request.get(request.request_id)
            if created is None:
                patched_requests.append(request)
                continue
            arguments = parsed_arguments[request.request_id]
            requirement = arguments.setting_requirements[0].model_copy(
                update={"matched_setting_id": created.setting_id}
            )
            patched_arguments = arguments.model_copy(
                update={"setting_requirements": [requirement]}
            )
            patched_requests.append(
                request.model_copy(
                    update={"arguments": patched_arguments.model_dump(mode="json")}
                )
            )
        return (
            decision.model_copy(update={"requests": patched_requests}),
            created_settings,
        )


def _create_missing_setting(
    requirement,
    *,
    gateway,
    core_memory: CoreMemory,
    available_settings: list,
    turn_index: int,
    trace_id: str,
):
    raise_if_cancelled()
    try:
        return WorldSettingCreator(gateway).create(
            kind=requirement.kind,
            guidance=requirement.setting_description,
            core_memory=core_memory,
            existing_settings=available_settings,
            turn_index=turn_index,
            trace_id=trace_id,
        )
    except ValidationError as exc:
        raise DirectorRequestRejected("generated Setting failed domain validation") from exc
