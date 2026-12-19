"""Confirmation-stage Director event creation and maintenance（领域层）。

LangGraph 节点只调用 :class:`DirectorConfirmationExecutor`。事件维护由程序按事件阶段直接调度，
结果直接提交；持久化细节由 :mod:`app.runtime.director_mutation` 负责。
"""

from __future__ import annotations

from typing import Any

from app.core.cancellation import raise_if_cancelled
from app.core.text import normalize_compact_key
from app.domain.context_facts.schemas import ContextNPC, ContextSearchPlan
from app.domain.context_facts.setting_retriever import SettingRetriever
from app.domain.core_memory.schemas import CoreMemory
from app.domain.current_state.schemas import CurrentState
from app.domain.director import (
    DirectorDecisionBatch,
    DirectorResourceRef,
    DirectorSkillExecution,
    DirectorSkillExecutionBatch,
)
from app.domain.director.skills import (
    DIRECTOR_MODEL_FAILURES,
    DirectorRequestRejected,
    DirectorWarning,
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
from app.domain.npc_profile.schemas import NPCProfile
from app.domain.npc_profile.selection import resolve_actor_profiles
from app.domain.scene_summary.schemas import SceneSummary
from app.domain.world_setting.schemas import WorldSetting
from app.runtime.director_mutation import (
    DirectorPendingActorBinding,
    DirectorPendingMutationPlan,
    DirectorPlanRejected,
    apply_director_mutations,
)


def _npc_references(profiles):
    return [
        {"npc_id": profile.npc_id, "source": "npc_profile", "name": profile.name,
         "role": profile.role, "aliases": list(profile.aliases), "faction": profile.faction,
         "last_scene_summary": profile.last_scene_summary}
        for profile in profiles
    ]


class DirectorConfirmationExecutor:
    """Executes one confirmation turn's event creation and maintenance."""

    def __init__(
        self,
        *,
        gateway,
        stores,
        core_memory: CoreMemory,
        current_state: CurrentState,
        user_input: str,
        selection_summaries: list[SceneSummary],
        turn_index: int,
        trace_id: str,
        scene_text: str,
    ):
        if not scene_text.strip():
            raise ValueError("Director confirmation requires confirmed scene text")
        self._gateway = gateway
        self._stores = stores
        self._core_memory = core_memory
        self._current_state = current_state
        self._user_input = user_input
        self._selection_summaries = selection_summaries
        self._turn_index = turn_index
        self._trace_id = trace_id
        self._scene_text = scene_text

        self.last_warnings: list[DirectorWarning] = []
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

            maintenance_executions, maintenance_updates, maintenance_bindings = (
                self._run_event_maintenance(active_events)
            )
            if maintenance_updates or maintenance_bindings:
                apply_director_mutations(
                    DirectorPendingMutationPlan(
                        event_updates=maintenance_updates,
                        actor_bindings=maintenance_bindings,
                    ),
                    self._stores,
                )
            decision = DirectorDecisionBatch(
                reasoning="事件维护已完成。",
                requests=[],
            )
            executions = DirectorSkillExecutionBatch(
                executions=maintenance_executions,
            )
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

    def _run_event_maintenance(
        self,
        active_events: list[DirectorEvent],
    ) -> tuple[
        list[DirectorSkillExecution],
        list[DirectorEvent],
        list[DirectorPendingActorBinding],
    ]:
        executions: list[DirectorSkillExecution] = []
        event_updates: list[DirectorEvent] = []
        actor_bindings: list[DirectorPendingActorBinding] = []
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
                continue

            if not update.has_changes():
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

        return executions, event_updates, actor_bindings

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
