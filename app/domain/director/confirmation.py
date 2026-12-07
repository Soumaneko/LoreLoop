"""Confirmation-stage Director skill execution（领域层）。

LangGraph 节点只调用 :class:`DirectorConfirmationExecutor`。本模块拥有技能 handler 及其参数
validator、两波执行（Wave A 生成 Setting / Wave B 执行合并后的技能）以及延迟提交。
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
from app.domain.core_memory.schemas import CoreMemory
from app.domain.creative_brief import draw_creative_brief
from app.domain.current_state.schemas import CurrentState
from app.domain.director import (
    DirectorAgent,
    DirectorDecisionBatch,
    DirectorObservation,
    DirectorResourceRef,
    DirectorSkillExecutionBatch,
    DirectorSkillService,
)
from app.domain.director.skills import (
    DIRECTOR_MODEL_FAILURES,
    DirectorRequestRejected,
    DirectorSkillMutation,
    DirectorWarning,
    _guidance_text,
)
from app.domain.director.skill_specs import (
    ActivatePreparedEventArguments,
    BindEventActorArguments,
    CreateEventArguments,
    CreateNPCArguments,
    NewEventActorInput,
    maintain_event_arguments,
    get_director_skill_specs,
    register_skill,
)
from app.domain.director_event.schemas import (
    DirectorActorRef,
    utc_now,
)
from app.domain.director_event.prepared import PreparedEvent
from app.domain.director_event.selector import (
    build_event_creation_inputs,
    event_eligible_setting_ids,
)
from app.domain.director_event.design import DirectorEventDesigner
from app.domain.director_event.creative_brief import (
    EventCreativeDecks,
    draw_event_creative_brief,
    event_creative_brief_description,
)
from app.domain.director_event.design_actors import DirectorEventActorCreator
from app.domain.director_event.composition import DirectorEventComposer
from app.domain.director_event.updater import DirectorEventFactUpdater
from app.domain.director_npc.creator import DirectorNPCCreator
from app.domain.director_npc.schemas import NPCCreationContext
from app.domain.npc_profile.schemas import NPCProfile
from app.domain.npc_profile.selection import (
    merge_profile_selections,
    select_profiles_by_active_events,
    select_profiles_by_fact_texts,
)
from app.domain.scene_summary.schemas import SceneSummary
from app.domain.world_setting.creator import WorldSettingCreator
from app.domain.world_setting.schemas import WorldSetting, setting_appears_in_text
from app.runtime.director_mutation import (
    DirectorPendingActorBinding,
    DirectorPendingMutationPlan,
    DirectorPlanRejected,
    apply_director_mutations,
)

DIRECTOR_WAVE_MAX_WORKERS = 3


def _require_unique_maintenance_events(arguments) -> None:
    ids = [getattr(args, "root", args).event_id for args in arguments]
    if len(ids) != len(set(ids)):
        raise DirectorRequestRejected("each Event may have only one maintenance request per batch")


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
        scene_facts: dict,
        recent_summaries: list[SceneSummary],
        selection_summaries: list[SceneSummary],
        turn_index: int,
        trace_id: str,
        scene_text: str = "",
        director_log_entry: dict | None = None,
    ):
        self._gateway = gateway
        self._stores = stores
        self._core_memory = core_memory
        self._current_state = current_state
        self._user_input = user_input
        self._scene_facts = scene_facts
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
        self._prepared_event_store: Any = stores.prepared_event
        self._director_npc_store: Any = stores.director_npc
        self._npc_profile_store: Any = stores.npc_profile
        self._setting_store: Any = stores.world_setting
        self._settings_by_id: dict[str, WorldSetting] = {}
        self._prepared_events_by_id: dict[str, PreparedEvent] = {}
        self._prepared_event_candidates: list[PreparedEvent] = []
        self._event_new_actors: list[NewEventActorInput] = []
        self._event_creative_decks: EventCreativeDecks | None = None

    def run(self) -> tuple[DirectorDecisionBatch, DirectorSkillExecutionBatch]:
        self.last_warnings = []
        self._prepared_events_by_id = {}
        self._prepared_event_candidates = []
        log_store = self._stores.director_log
        recent_director_log = log_store.recent()
        if self._director_log_entry:
            recent_director_log = [
                self._director_log_entry,
                *recent_director_log,
            ][:6]

        available_settings = self._setting_store.list_all()
        self._settings_by_id = {
            setting.setting_id: setting for setting in available_settings
        }
        all_events = self._event_store.list_all()
        active_events = [
            event for event in all_events if event.stage != "resolved"
        ]
        eligible_event_setting_ids = event_eligible_setting_ids(
            available_settings,
            all_events,
        )

        try:
            if not active_events and self._turn_index >= 1:
                self._prepared_event_candidates = self._collect_prepared_events()
            self._register_skills(
                active_events=active_events,
                eligible_event_setting_ids=eligible_event_setting_ids,
            )
            observation = self._build_observation(
                active_events=active_events,
                available_settings=available_settings,
                eligible_event_setting_ids=eligible_event_setting_ids,
                recent_director_log=recent_director_log,
            )
            agent = DirectorAgent(self._gateway, self._service)
            decision = agent.decide_confirmation(
                observation,
                trace_id=self._trace_id,
            )
            self.last_warnings.extend(agent.last_warnings)
            self._service.validate_batch(decision, phase="confirmation")
            if not decision.requests:
                return decision, DirectorSkillExecutionBatch()

            decision = self._merge_npc_requests(decision)
            decision, created_settings = self._run_setting_creation_wave(
                decision,
                available_settings=available_settings,
            )
            eligible_event_setting_ids.update(
                setting.setting_id for setting in created_settings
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
                if request.skill in {"create_event", "create_npc"}
                for requirement in request.arguments["setting_requirements"]
            }
            changes = self._service.last_mutations
            plan = DirectorPendingMutationPlan(
                settings=[setting for setting in created_settings if setting.setting_id in used_setting_ids],
                npc_drafts=[draft for change in changes for draft in change.npc_drafts],
                events=[event for change in changes for event in change.events],
                prepared_event_updates=[update for change in changes for update in change.prepared_event_updates],
                event_creative_decks=next(
                    (change.event_creative_decks for change in changes if change.event_creative_decks is not None),
                    None,
                ),
                event_updates=[update for change in changes for update in change.event_updates],
                actor_bindings=[binding for change in changes for binding in change.actor_bindings],
            )
            # The appearance node has already run for this scene.
            folded_text = self._scene_text.casefold()
            for setting in plan.settings:
                if setting_appears_in_text(setting.name, folded_text):
                    setting.hit_count = 1
            if executions.executions:
                apply_director_mutations(plan, self._stores)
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

    def _merge_npc_requests(self, decision: DirectorDecisionBatch) -> DirectorDecisionBatch:
        self._event_new_actors = []
        if not any(request.skill == "create_event" for request in decision.requests):
            return decision
        # Derived actors are separate from the already-validated Director input quotas.
        self._event_new_actors = [
            NewEventActorInput(source="new", guidance=_guidance_text(request.guidance))
            for request in decision.requests if request.skill == "create_npc"
        ]
        return decision.model_copy(update={"requests": [
            request for request in decision.requests if request.skill != "create_npc"
        ]})

    def _register_skills(
        self,
        *,
        active_events,
        eligible_event_setting_ids: set[str],
    ) -> None:
        register_skill(
            self._service,
            "create_npc",
            handler=self._create_npc,
        )
        if not active_events:
            if self._prepared_event_candidates:
                description = next(
                    spec.description
                    for spec in get_director_skill_specs()
                    if spec.name == "activate_prepared_event"
                )
                register_skill(
                    self._service,
                    "activate_prepared_event",
                    handler=self._activate_prepared_event,
                    description=description,
                    arguments_validator=lambda args: _require_available_prepared_event(
                        args,
                        available_template_ids=set(self._prepared_events_by_id),
                    ),
                )
            else:
                brief, self._event_creative_decks = draw_event_creative_brief(
                    self._stores.event_creative_decks.load(),
                )
                description = next(spec.description for spec in get_director_skill_specs()
                                   if spec.name == "create_event")
                register_skill(
                    self._service,
                    "create_event",
                    handler=self._create_event,
                    description=description + event_creative_brief_description(brief),
                    arguments_validator=lambda args: self._validate_create_event(
                        args, eligible_event_setting_ids,
                    ),
                )
        if active_events:
            description = next(spec.description for spec in get_director_skill_specs()
                               if spec.name == "maintain_event")
            if any(event.stage == "hidden" for event in active_events):
                description += "主角本轮首次直接接触 hidden 事件时，选择 engage 记录介入。"
            register_skill(
                self._service, "maintain_event", handler=self._maintain_event,
                arguments_model=maintain_event_arguments(active_events),
                description=description,
                batch_validator=_require_unique_maintenance_events,
            )
        register_skill(
            self._service,
            "bind_event_actor",
            handler=self._bind_actor,
            arguments_validator=lambda args: _require_event_actor_binding(
                self._event_store,
                self._director_npc_store,
                self._npc_profile_store,
                event_id=args.event_id,
                npc_id=args.npc_id,
            ),
        )

    def _validate_create_event(self, args, eligible_setting_ids):
        _require_event_setting_available(
            args,
            known_setting_ids=set(self._settings_by_id),
            eligible_setting_ids=eligible_setting_ids,
        )
        for actor in args.actors:
            if actor.source == "existing":
                self._existing_event_actor(actor.npc_id)

    def _maintain_event(self, args, guidance: str | None = None):
        args = getattr(args, "root", args)
        event = self._event_store.get_by_id(args.event_id)
        if event is None or not event.is_active():
            raise DirectorRequestRejected("maintenance references an unknown active Event")
        stage_before = event.stage
        changes = {"updated_turn": self._turn_index, "updated_at": utc_now()}
        if "update_situation" in args.tasks:
            update = DirectorEventFactUpdater(self._gateway).update(
                event=event, scene_text=self._scene_text, scene_facts=self._scene_facts,
                user_input=self._user_input, current_state=self._current_state,
                core_memory=self._core_memory, fact_changes=args.fact_changes,
                trace_id=self._trace_id,
            )
            changes["current_situation"] = update.apply(event)
        if "engage" in args.tasks:
            changes["stage"] = "engaged"
        if "resolve" in args.tasks:
            changes.update(stage="resolved", resolved_reason=guidance,
                           resolved_turn=self._turn_index, final_world_impact=None)
        updated = event.model_copy(update=changes)
        return DirectorSkillMutation(
            output={"event_id": event.event_id, "tasks": args.tasks,
                    "stage_before": stage_before, "stage_after": updated.stage},
            plan=DirectorPendingMutationPlan(event_updates=[updated]),
        )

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
            reserved_npcs=self._reserved_npc_names([]),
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
        self,
        args: CreateEventArguments,
        guidance: str | None = None,
    ):
        settings = self._dispatch_setting_requirements(args.setting_requirements)
        setting_ids = [setting.setting_id for setting in settings]
        event_guidance = guidance or ""
        required_actors, bound_actors, _ = (
            self._resolve_event_actors([*args.actors, *self._event_new_actors])
        )
        input_data = build_event_creation_inputs(
            events=self._event_store.list_all(),
            current_state=self._current_state,
            core_memory=self._core_memory,
            recent_summaries=self._selection_summaries,
            settings=settings,
            required_actors=required_actors,
            guidance=event_guidance,
        )
        design = DirectorEventDesigner(self._gateway).design(
            input_data=input_data, trace_id=self._trace_id,
        )
        creator = DirectorEventActorCreator(self._gateway)
        drafts_by_key = creator.create(
            design=design, required_actors=required_actors,
            core_memory=self._core_memory, settings=settings,
            existing_npcs=self._npc_profile_store.list_all(),
            reserved_npcs=self._reserved_npc_names([]),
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
            actors=actors, source_setting_ids=setting_ids,
            source_setting_fact_ids=design.selected_setting_fact_ids,
        )
        new_npc_ids = [draft.draft_id for draft in drafts]
        actor_names = [actor.name for actor in actors]
        return DirectorSkillMutation(
            output={"event_id": event.event_id, "new_npc_ids": new_npc_ids, "actor_names": actor_names},
            plan=DirectorPendingMutationPlan(
                events=[event], npc_drafts=drafts, event_creative_decks=self._event_creative_decks,
            ),
        )

    def _collect_prepared_events(self) -> list[PreparedEvent]:
        """Return usable dormant templates and warn about stale references."""
        candidates: list[PreparedEvent] = []
        for template in self._prepared_event_store.list_available():
            resolved = self._resolve_prepared_event(template)
            if resolved is None:
                self.last_warnings.append(DirectorWarning(
                    code="prepared_event_unavailable",
                    message=(
                        f"备用事件模板 {template.template_id} 的引用已失效，"
                        "本轮忽略该模板。"
                    ),
                ))
                continue
            self._prepared_events_by_id[template.template_id] = resolved
            candidates.append(resolved)
        scene = normalize_compact_key(self._scene_text)

        def relevance(template):
            names = [actor.name for actor in template.actors]
            anchors = [anchor for hook in template.event.hook_pool for anchor in hook.trigger_anchors]
            terms = {normalize_compact_key(term) for term in (*names, *anchors)} - {""}
            return sum(term in scene for term in terms)

        return sorted(candidates, key=relevance, reverse=True)

    def _resolve_prepared_event(
        self,
        template: PreparedEvent,
    ) -> PreparedEvent | None:
        settings: list[WorldSetting] = []
        for setting_id in template.source_setting_ids:
            setting = self._settings_by_id.get(setting_id)
            if setting is None:
                return None
            settings.append(setting)
        fact_ids = template.source_setting_fact_ids
        fact_texts = template.source_fact_texts
        if fact_ids:
            if len(settings) != 1:
                return None
            setting = settings[0]
            facts = {
                f"fact_{index}": text for index, text in enumerate(
                    setting.public_facts + setting.hidden_facts, start=1,
                )
            }
            if fact_texts:
                ids_by_text = {text: key for key, text in facts.items()}
                if not set(fact_texts.values()).issubset(ids_by_text):
                    return None
                fact_texts = {ids_by_text[fact_texts[key]]: fact_texts[key] for key in fact_ids}
                fact_ids = list(fact_texts)
            elif not set(fact_ids).issubset(facts):
                return None
        actors: list[DirectorActorRef] = []
        for actor in template.actors:
            resolved_actor = self._resolve_prepared_actor(actor)
            if resolved_actor is None:
                return None
            actors.append(resolved_actor)
        return template.model_copy(update={
            "actors": actors, "source_setting_fact_ids": fact_ids, "source_fact_texts": fact_texts,
        })

    def _resolve_prepared_actor(
        self,
        actor: DirectorActorRef,
    ) -> DirectorActorRef | None:
        ref = actor.ref
        if ref is None or ref.kind != "npc":
            return actor
        draft = self._director_npc_store.get_by_id(ref.resource_id)
        if draft is not None and draft.status != "retired":
            promoted = self._npc_profile_store.get_by_source_director_npc_id(
                draft.draft_id
            )
            if promoted is not None and promoted.active:
                return DirectorActorRef(
                    name=promoted.name,
                    ref=DirectorResourceRef(
                        kind="npc",
                        resource_id=promoted.npc_id,
                    ),
                )
            if draft.status == "prepared":
                return DirectorActorRef(
                    name=draft.name,
                    ref=DirectorResourceRef(kind="npc", resource_id=draft.draft_id),
                )
        profile = self._npc_profile_store.get_by_id(ref.resource_id)
        if profile is not None and profile.active:
            return DirectorActorRef(
                name=profile.name,
                ref=DirectorResourceRef(kind="npc", resource_id=profile.npc_id),
            )
        return None

    def _activate_prepared_event(
        self,
        args: ActivatePreparedEventArguments,
        guidance: str | None = None,
    ):
        template = self._prepared_events_by_id.get(args.template_id)
        if template is None:
            raise DirectorRequestRejected(
                "activate_prepared_event references an unavailable prepared Event"
            )
        event = template.to_event(
            turn_index=self._turn_index,
            current_clock=self._current_state.world_clock,
        )
        used = template.mark_used(
            turn_index=self._turn_index,
            event_id=event.event_id,
        )
        return DirectorSkillMutation(
            output={"template_id": template.template_id, "event_id": event.event_id,
                    "title": event.title, "actor_names": [actor.name for actor in event.actors]},
            plan=DirectorPendingMutationPlan(events=[event], prepared_event_updates=[used]),
        )

    def _existing_event_actor(self, npc_id):
        draft = self._director_npc_store.get_by_id(npc_id)
        if draft is not None and draft.status != "retired":
            return draft
        profile = self._npc_profile_store.get_by_id(npc_id)
        if profile is not None and profile.active:
            return profile
        raise DirectorRequestRejected("create_event references an unknown active NPC")

    def _resolve_event_actors(self, actor_inputs):
        """Resolve every requested actor into Selector inputs and bound refs.

        ``source=new`` actors enter the Selector as guidance only; existing
        actors resolve against the Director NPC and profile stores and are
        bound to the event immediately.
        """
        required_actors: list[dict] = []
        bound_actors: list[DirectorActorRef] = []
        actor_inputs_by_key = {}
        for index, actor_input in enumerate(actor_inputs, start=1):
            actor_key = f"actor_{index}"
            actor_inputs_by_key[actor_key] = actor_input
            if actor_input.source == "new":
                required_actors.append({
                    "actor_key": actor_key,
                    "source": "new",
                    "guidance": actor_input.guidance,
                })
                continue

            actor = self._existing_event_actor(actor_input.npc_id)
            if isinstance(actor, NPCProfile):
                actor_profile = {
                    "resource_type": "npc_profile",
                    "npc_id": actor.npc_id,
                    **actor.director_view().model_dump(mode="json"),
                }
            else:
                actor_profile = {
                    "resource_type": "director_npc",
                    **actor.private_view().model_dump(mode="json"),
                }
            required_actors.append({
                "actor_key": actor_key,
                "source": "existing",
                "npc_id": actor_input.npc_id,
                "guidance": actor_input.guidance,
                "profile": actor_profile,
            })
            bound_actors.append(
                DirectorActorRef(
                    name=actor.name,
                    ref=DirectorResourceRef(
                        kind="npc",
                        resource_id=actor_input.npc_id,
                    ),
                )
            )
        return required_actors, bound_actors, actor_inputs_by_key

    def _reserved_npc_names(self, staged_drafts):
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
        ] + [
            {
                "name": staged.name,
                "role": staged.role,
                "core_motivation": staged.core_motivation,
                "hidden_secret": staged.hidden_secret,
            }
            for staged in staged_drafts
        ]


    def _bind_actor(
        self,
        args: BindEventActorArguments,
        guidance: str | None = None,
    ):
        draft = self._director_npc_store.get_by_id(args.npc_id)
        profile = self._npc_profile_store.get_by_id(args.npc_id)
        if draft is not None and draft.status != "retired":
            actor_name = draft.name
        elif profile is not None:
            actor_name = profile.name
        else:
            raise DirectorRequestRejected("bind_event_actor references an unknown NPC")
        return DirectorSkillMutation(
            output={"event_id": args.event_id, "npc_id": args.npc_id},
            plan=DirectorPendingMutationPlan(actor_bindings=[
                DirectorPendingActorBinding(
                    event_id=args.event_id,
                    actor_name=actor_name,
                    actor_ref=DirectorResourceRef(
                        kind="npc",
                        resource_id=args.npc_id,
                    ),
                    turn_index=self._turn_index,
                )
            ]),
        )

    def _build_observation(
        self,
        *,
        active_events,
        available_settings,
        eligible_event_setting_ids,
        recent_director_log,
    ) -> DirectorObservation:
        scene_fact_texts = (
            [str(self._scene_facts.get("scene_focus") or "")]
            + [
                str(fact.get("fact") or "")
                for fact in self._scene_facts.get("facts", [])
            ]
            if isinstance(self._scene_facts, dict)
            else []
        )
        npc_detail_profiles = merge_profile_selections(
            select_profiles_by_fact_texts(
                texts=scene_fact_texts,
                npc_store=self._npc_profile_store,
            ),
            select_profiles_by_active_events(
                events=active_events,
                npc_store=self._npc_profile_store,
            ),
            limit=8,
        )
        return DirectorObservation(
            phase="confirmation",
            turn_index=self._turn_index,
            player_input=self._user_input,
            core_memory=self._core_memory.model_dump(mode="json"),
            current_state=self._current_state.model_dump(mode="json"),
            scene_facts=self._scene_facts,
            recent_director_log=recent_director_log,
            recent_summaries=[
                summary.model_dump(mode="json")
                for summary in self._recent_summaries
            ],
            resources={
                "events": [
                    {
                        **event.semantic_view(),
                        "hook_pool": [
                            {
                                "hook_id": hook.hook_id,
                                "kind": hook.kind,
                                "content": hook.content,
                                "trigger_anchors": list(hook.trigger_anchors),
                                "consumed": hook.consumed,
                                "consumed_turn": hook.consumed_turn,
                            }
                            for hook in event.hook_pool
                        ],
                    }
                    for event in active_events
                ],
                "npcs": [
                    {
                        "npc_id": profile.npc_id,
                        "source": "npc_profile",
                        "name": profile.name,
                        "role": profile.role,
                        "aliases": list(profile.aliases),
                        "faction": profile.faction,
                        "last_scene_summary": profile.last_scene_summary,
                    }
                    for profile in self._npc_profile_store.list_all()
                ],
                "drafts": [
                    {
                        "npc_id": npc.draft_id,
                        "source": "director_npc",
                        **npc.private_view().model_dump(mode="json"),
                    }
                    for npc in self._director_npc_store.list_all()
                    if npc.status == "prepared"
                ],
                "npc_details": [
                    {
                        "npc_id": profile.npc_id,
                        "source": "npc_profile",
                        **profile.director_view().model_dump(mode="json"),
                    }
                    for profile in npc_detail_profiles
                ],
                "prepared_events": [
                    template.candidate_view()
                    for template in self._prepared_event_candidates
                ],
                "settings": [
                    {
                        **setting.reference_view(),
                        "event_creation_available": (
                            setting.setting_id in eligible_event_setting_ids
                        ),
                    }
                    for setting in available_settings
                ],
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
        argument_models = {
            "create_npc": CreateNPCArguments,
            "create_event": CreateEventArguments,
        }
        settings_by_id = {
            setting.setting_id: setting for setting in available_settings
        }
        parsed_arguments: dict[str, object] = {}
        missing_groups: dict[tuple[str, str], list[tuple[object, object]]] = {}

        for request in decision.requests:
            arguments_model = argument_models.get(request.skill)
            if arguments_model is None:
                continue
            arguments = arguments_model.model_validate(request.arguments)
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


def _require_event_setting_available(
    args: CreateEventArguments,
    *,
    known_setting_ids: set[str],
    eligible_setting_ids: set[str],
) -> None:
    setting_id = args.setting_requirements[0].matched_setting_id
    if setting_id is None:
        return
    if setting_id not in known_setting_ids:
        raise DirectorRequestRejected("create_event references an unknown Setting")
    if setting_id not in eligible_setting_ids:
        raise DirectorRequestRejected("create_event Setting has no unused facts")


def _require_available_prepared_event(
    args: ActivatePreparedEventArguments,
    *,
    available_template_ids: set[str],
) -> None:
    if args.template_id not in available_template_ids:
        raise DirectorRequestRejected(
            "activate_prepared_event requires an available prepared Event template_id"
        )


def _require_active_event(store, event_id: str) -> None:
    event = store.get_by_id(event_id)
    if event is None or event.stage == "resolved":
        raise DirectorRequestRejected("director skill requires an active event_id")


def _require_npc(director_npc_store, npc_profile_store, npc_id: str) -> None:
    draft = director_npc_store.get_by_id(npc_id)
    if draft is not None and draft.status != "retired":
        return
    if npc_profile_store.get_by_id(npc_id) is None:
        raise DirectorRequestRejected("director skill references an unknown npc_id")


def _require_event_actor_binding(
    event_store,
    director_npc_store,
    npc_profile_store,
    *,
    event_id: str,
    npc_id: str,
) -> None:
    _require_active_event(event_store, event_id)
    _require_npc(director_npc_store, npc_profile_store, npc_id)
