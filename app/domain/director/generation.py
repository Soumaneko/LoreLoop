"""Generation-stage Director skill execution（领域层）。

LangGraph 节点只调用 :class:`DirectorGenerationExecutor`。技能 handler
与其参数 validator 均在本模块，而不是编排层。生成阶段技能为只读：只产出
:class:`DirectorStageMaterial`，不触碰任何持久状态。
"""

from __future__ import annotations

import uuid

from app.core.text import normalize_compact_key
from app.domain.context_facts.schemas import RetrievedContext
from app.domain.core_memory.schemas import CoreMemory
from app.domain.current_state.schemas import CurrentState
from app.domain.director import (
    DirectorAgent,
    DirectorDecisionBatch,
    DirectorObservation,
    DirectorSkillService,
    DirectorStageMaterial,
    DirectorStageResult,
)
from app.domain.director.skills import DirectorRequestRejected, DirectorWarning
from app.domain.director.skill_specs import (
    IntroduceNPCArguments,
    NPC_VIEW_ALWAYS_KEPT,
    RevealNPCSecretArguments,
    TriggerEventArguments,
    register_skill,
)
from app.domain.director_event.views import (
    composer_event_view,
    generation_event_view,
)
from app.domain.npc_profile.identity_resolver import resolve_scene_participant_ids
from app.domain.npc_profile.schemas import (
    DISCLOSED_FIELD_SETS,
    NPCProfile,
)
from app.domain.scene_summary.schemas import SceneSummary


class DirectorGenerationExecutor:
    """Executes the generation Director turn: observation, decision, execution.

    Handlers never write to stores; the result is a read-only
    :class:`DirectorStageResult` admitted to composition.
    """

    def __init__(
        self,
        *,
        gateway,
        stores,
        core_memory: CoreMemory,
        current_state: CurrentState,
        user_input: str,
        context_facts: RetrievedContext | list[str],
        recent_summaries: list[SceneSummary],
        turn_index: int,
        trace_id: str,
        npc_profiles: list[NPCProfile],
    ):
        self._gateway = gateway
        self._stores = stores
        self._core_memory = core_memory
        self._current_state = current_state
        self._user_input = user_input
        self._context_facts = context_facts
        self._recent_summaries = recent_summaries
        self._turn_index = turn_index
        self._trace_id = trace_id
        self._npc_profiles = npc_profiles
        self.last_warnings: list[DirectorWarning] = []

    def run(self) -> tuple[DirectorStageResult, DirectorDecisionBatch]:
        self.last_warnings = []
        service = DirectorSkillService()
        # The stores object is owned by the caller (an operation UoW or test
        # fixture); do not enter/exit it here because context exit now closes
        # the UoW permanently.
        uow = self._stores
        event_store = uow.director_event
        director_npc_store = uow.director_npc
        npc_profile_store = uow.npc_profile
        events = event_store.list_active()
        # Only not-yet-introduced Director NPC drafts are observable during
        # generation. Introduced Director NPCs are already regular NPC
        # Profiles and stay visible through the profile channel.
        director_npcs = [
            npc
            for npc in director_npc_store.list_all()
            if npc.status == "prepared"
        ]
        selected_npc_profiles = self._npc_profiles
        present_npc_ids = resolve_scene_participant_ids(
            self._current_state, npc_profile_store.list_all(),
        ) if selected_npc_profiles else set()
        log_store = uow.director_log
        recent_director_log = log_store.recent()

        if any(event.stage == "staged" for event in events):
            register_skill(
                service,
                "trigger_event",
                handler=lambda args, _: _trigger_event(event_store, args),
                arguments_validator=lambda args: _trigger_event_actors(
                    _get_staged_event(event_store, args.event_id), args.actors,
                ),
            )
        player_name = (
            self._current_state.player.name
            if self._current_state and self._current_state.player
            else None
        )
        register_skill(
            service,
            "introduce_npc",
            handler=lambda args, _: _introduce_npc(director_npc_store, args),
            arguments_validator=lambda args: _validate_introduce_npc(
                args,
                director_npc_store,
                npc_profile_store,
                player_name=player_name,
            ),
            batch_validator=_validate_unique_introduce_npc_targets,
        )
        secret_candidate_ids = {
            profile.npc_id for profile in selected_npc_profiles
            if _has_unrevealed_secret(profile)
        }
        if secret_candidate_ids:
            register_skill(
                service,
                "reveal_npc_secret",
                handler=lambda args, _: _reveal_npc_secret(
                    npc_profile_store,
                    args,
                    candidate_ids=secret_candidate_ids,
                ),
                arguments_validator=lambda args: _get_secret_candidate(
                    npc_profile_store,
                    args.npc_id,
                    candidate_ids=secret_candidate_ids,
                ),
            )
        setting_names_by_id = (
            {
                setting.setting_id: setting.name
                for setting in uow.world_setting.list_all()
            }
            if any(npc.source_setting_ids for npc in director_npcs)
            else {}
        )
        observation = DirectorObservation(
            phase="generation",
            turn_index=self._turn_index,
            player_input=self._user_input,
            core_memory=self._core_memory.model_dump(mode="json"),
            current_state=self._current_state.model_dump(mode="json"),
            context_facts=self._context_facts,
            recent_director_log=recent_director_log,
            recent_summaries=[
                summary.model_dump(mode="json")
                for summary in self._recent_summaries
            ],
            resources={
                "events": [
                    generation_event_view(event)
                    for event in events
                ],
                "drafts": [
                    _draft_selection_card(npc, setting_names_by_id)
                    for npc in director_npcs
                ],
                "npcs": [
                    _npc_observation_card(profile, present_npc_ids)
                    for profile in selected_npc_profiles
                ],
            },
        )
        agent = DirectorAgent(self._gateway, service)
        decision = agent.decide_generation(
            observation,
            trace_id=self._trace_id,
        )
        self.last_warnings.extend(agent.last_warnings)
        try:
            executions = service.execute_batch(
                decision,
                phase="generation",
                output_model=DirectorStageMaterial,
            )
        except DirectorRequestRejected as exc:
            self.last_warnings.append(DirectorWarning(
                code="director_execution_fallback",
                message=f"Director batch rejected: {exc}",
            ))
            return DirectorStageResult(reasoning=decision.reasoning), DirectorDecisionBatch(
                reasoning=decision.reasoning, requests=[],
            )
        self.last_warnings.extend(service.last_warnings)
        succeeded = {execution.request_id for execution in executions.executions}
        decision = decision.model_copy(update={
            "requests": [request for request in decision.requests if request.request_id in succeeded],
        })
        materials = [
            DirectorStageMaterial.model_validate(execution.output)
            for execution in executions.executions
        ]
        return (
            DirectorStageResult(
                reasoning=decision.reasoning,
                materials=materials,
            ),
            decision,
        )


def _draft_selection_card(npc, setting_names_by_id: dict[str, str]) -> dict:
    return {
        "npc_id": npc.draft_id,
        **({"director_notes": npc.director_notes} if npc.director_notes else {}),
        "source": "director_npc",
        "name": npc.name,
        "role": npc.role,
        "faction": npc.faction,
        "source_setting_names": [
            setting_names_by_id[setting_id]
            for setting_id in npc.source_setting_ids if setting_id in setting_names_by_id
        ],
        "core_motivation": npc.core_motivation,
    }


def _npc_observation_card(profile: NPCProfile, present_npc_ids: set[str]) -> dict:
    card = {
        "npc_id": profile.npc_id,
        "source": "npc_profile",
        "name": profile.name,
        "role": profile.role,
        "last_known_location": profile.last_known_location,
        "disclosure_level": profile.scene_disclosure_level(present_npc_ids),
    }
    if _has_unrevealed_secret(profile):
        card["hidden_secret"] = profile.hidden_secret
    return card


def _trigger_event(
    store,
    args: TriggerEventArguments,
) -> DirectorStageMaterial:
    event = _get_staged_event(store, args.event_id)
    payload = composer_event_view(event)
    payload["actors"] = [
        actor.model_dump(mode="json")
        for actor in _trigger_event_actors(event, args.actors)
    ]
    return DirectorStageMaterial(
        kind="event",
        resource_id=event.event_id,
        payload=payload,
    )


def _introduce_npc(
    director_npc_store,
    args: IntroduceNPCArguments,
) -> DirectorStageMaterial:
    clean_id = args.npc_id.strip() if args.npc_id and args.npc_id.strip() else None
    if clean_id:
        draft = _get_director_draft(director_npc_store, clean_id)
        payload = {
            "source": "director_npc",
            **draft.private_view().model_dump(
                mode="json",
                exclude_none=True,
            ),
        }
        resource_id = clean_id
    elif args.spontaneous:
        spontaneous = args.spontaneous
        resource_id = f"spontaneous_npc_{uuid.uuid4().hex[:12]}"
        payload = {
            "npc_id": resource_id,
            "source": "spontaneous",
            "name": spontaneous.name.strip(),
            "role": spontaneous.role.strip(),
            "appearance": spontaneous.appearance.strip(),
            "personality_trait": spontaneous.personality_trait.strip(),
            "known_abilities": [
                ability.model_dump(mode="json")
                for ability in spontaneous.known_abilities
            ],
            "faction": "",
            "disclosure_level": args.view_mode,
        }
    else:
        raise DirectorRequestRejected("introduce_npc requires either npc_id or spontaneous")

    allowed = DISCLOSED_FIELD_SETS[args.view_mode]
    payload = {
        key: value
        for key, value in payload.items()
        if key in allowed or key in NPC_VIEW_ALWAYS_KEPT
    }
    payload["view_mode"] = args.view_mode
    return DirectorStageMaterial(
        kind="npc",
        resource_id=resource_id,
        payload=payload,
    )


def _reveal_npc_secret(
    npc_profile_store,
    args: RevealNPCSecretArguments,
    *,
    candidate_ids: set[str],
) -> DirectorStageMaterial:
    profile = _get_secret_candidate(
        npc_profile_store, args.npc_id, candidate_ids=candidate_ids,
    )
    payload = {
        "source": "reveal_npc_secret",
        "name": profile.name,
        "hidden_secret": profile.hidden_secret,
    }
    return DirectorStageMaterial(
        kind="npc",
        resource_id=profile.npc_id,
        payload=payload,
    )


def _trigger_event_actors(event, requested_names: list[str]):
    cast = list(event.actors)
    names = [name.strip() for name in requested_names]
    if any(not name for name in names):
        raise DirectorRequestRejected("trigger_event actors must contain non-blank names")
    wanted = {normalize_compact_key(name) for name in names}
    available = {normalize_compact_key(actor.name) for actor in cast}
    unknown = [name for name in names if normalize_compact_key(name) not in available]
    if unknown:
        raise DirectorRequestRejected(
            f"trigger_event actors not in event cast: {unknown!r}; "
            f"use event actor names: {[actor.name for actor in cast]!r}"
        )
    return [actor for actor in cast if normalize_compact_key(actor.name) in wanted]


def _get_staged_event(store, event_id: str):
    event = store.get_by_id(event_id)
    if event is None or event.stage != "staged":
        raise DirectorRequestRejected(
            "trigger_event requires a staged event"
        )
    return event


def _validate_unique_introduce_npc_targets(arguments: list[IntroduceNPCArguments]) -> None:
    seen_ids: set[str] = set()
    seen_spontaneous_names: set[str] = set()
    for args in arguments:
        if args.npc_id and args.npc_id.strip():
            clean_id = args.npc_id.strip()
            if clean_id in seen_ids:
                raise DirectorRequestRejected(
                    f"introduce_npc draft target '{clean_id}' is duplicated in the same batch"
                )
            seen_ids.add(clean_id)
        if args.spontaneous:
            name = args.spontaneous.name.strip()
            compact = normalize_compact_key(name)
            if compact in seen_spontaneous_names:
                raise DirectorRequestRejected(
                    f"spontaneous NPC name '{name}' is duplicated within the same decision batch"
                )
            seen_spontaneous_names.add(compact)


def _validate_introduce_npc(
    args: IntroduceNPCArguments,
    director_npc_store,
    npc_profile_store,
    *,
    player_name: str | None = None,
):
    clean_id = args.npc_id.strip() if args.npc_id and args.npc_id.strip() else None
    if clean_id:
        return _get_director_draft(director_npc_store, clean_id)
    if args.spontaneous:
        name = args.spontaneous.name.strip()
        if not name:
            raise DirectorRequestRejected("spontaneous NPC requires a non-empty name")
        compact_name = normalize_compact_key(name)
        if player_name:
            compact_player = normalize_compact_key(player_name)
            if compact_name == compact_player:
                raise DirectorRequestRejected(
                    f"spontaneous NPC name '{name}' conflicts with the protagonist name"
                )
        for p in npc_profile_store.list_all():
            if normalize_compact_key(p.name) == compact_name:
                raise DirectorRequestRejected(
                    f"spontaneous NPC name '{name}' conflicts with an existing NPC profile"
                )
            alias_keys = {
                normalize_compact_key(a)
                for a in [*p.aliases, *p.recall_aliases]
            }
            if compact_name in alias_keys:
                raise DirectorRequestRejected(
                    f"spontaneous NPC name '{name}' conflicts with an existing NPC alias of '{p.name}'"
                )
        if any(
            any(normalize_compact_key(name) == compact_name for name in (d.name, *d.aliases))
            for d in director_npc_store.list_all()
            if d.status == "prepared"
        ):
            raise DirectorRequestRejected(
                f"spontaneous NPC name '{name}' conflicts with an existing prepared draft"
            )
        return args.spontaneous
    raise DirectorRequestRejected("introduce_npc requires either npc_id or spontaneous")


def _get_director_draft(director_npc_store, npc_id: str):
    draft = director_npc_store.get_by_id(npc_id)
    if draft is None or draft.status != "prepared":
        raise DirectorRequestRejected("introduce_npc requires a prepared director NPC draft")
    return draft


def _has_unrevealed_secret(profile: NPCProfile) -> bool:
    return profile.disclosure_level != "intimate" and bool((profile.hidden_secret or "").strip())


def _get_secret_candidate(
    npc_profile_store,
    npc_id: str,
    *,
    candidate_ids: set[str],
) -> NPCProfile:
    profile = npc_profile_store.get_by_id(npc_id)
    if npc_id not in candidate_ids or profile is None or not _has_unrevealed_secret(profile):
        raise DirectorRequestRejected(
            "reveal_npc_secret requires a selected NPC with an unrevealed hidden_secret"
        )
    return profile
