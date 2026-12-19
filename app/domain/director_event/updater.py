"""Program-scheduled Event Maintenance V2 from the confirmed scene text."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated, cast

from pydantic import BaseModel, ConfigDict, Field

from app.core.llm.schema import schema_json
from app.domain.core_memory.schemas import CoreMemory
from app.domain.current_state.schemas import CurrentState
from app.domain.npc_profile.schemas import NPCProfile
from app.runtime.app_paths import APP_PATHS

from .schemas import DirectorEvent, DirectorEventFact, limit_active_event_facts
from .views import maintenance_event_view

FactText = Annotated[str, Field(min_length=1, max_length=80)]

_ACTORS_SECTION_REL = Path("director") / "_shared" / "director_event_update_actors_v1.txt"


class FactUpdateItem(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    replace_fact_ids: list[str] = Field(
        description="接替的旧有效事实 fact_id 列表；新出现的独立情况填 []。",
    )
    fact: FactText = Field(
        description="更新后可独立读懂的现状（1–80字）。",
    )


class _StagedEventMaintenanceOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    reason: str = Field(
        min_length=1,
        description="说明主角还有怎样的接触机会，或发生了什么让他彻底错过了这件事。",
    )
    resolve: bool = Field(
        description="仍有机会填 false，彻底错过填 true。",
    )


class _ActiveEventMaintenanceOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    reason: str = Field(
        min_length=1,
        description="本轮判断的正文依据；resolve=true 时用一句可独立阅读的话交代结局与原因。",
    )
    resolve: bool = Field(
        description="事件继续填 false，收束填 true。",
    )
    fact_updates: list[FactUpdateItem] = Field(
        max_length=3,
        description="新增或替换的有效事实（合计最多3条，每条1–80字）；无变化填 []。",
    )
    invalidate_fact_ids: list[str] = Field(
        description="不再成立且无新记录接替的现有有效事实 fact_id；无失效填 []。",
    )


class _ActiveEventMaintenanceWithActorsOutput(_ActiveEventMaintenanceOutput):
    add_actor_npc_ids: list[str] = Field(
        description="本轮实质卷入事件核心进展的候选人物 npc_id；收束或无合适人选填 []。",
    )


class DirectorEventFactUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    reason: str = Field(min_length=1, description="本轮事件维护的正文依据或收束理由。")
    resolve: bool = False
    fact_updates: list[FactUpdateItem] = Field(default_factory=list, max_length=3)
    invalidate_fact_ids: list[str] = Field(default_factory=list)
    add_actor_npc_ids: list[str] = Field(default_factory=list)

    def has_fact_changes(self) -> bool:
        return bool(self.fact_updates or self.invalidate_fact_ids)

    def has_changes(self) -> bool:
        return bool(
            self.resolve
            or self.fact_updates
            or self.invalidate_fact_ids
            or self.add_actor_npc_ids
        )

    def apply(self, event: DirectorEvent) -> list[DirectorEventFact]:
        if event.stage == "staged":
            return list(event.current_situation)

        by_id = {fact.fact_id: fact for fact in event.current_situation}
        deactivated = set(self.invalidate_fact_ids)
        for item in self.fact_updates:
            deactivated.update(item.replace_fact_ids)

        facts = [
            fact.model_copy(update={"active": False}) if fact.fact_id in deactivated else fact
            for fact in event.current_situation
        ]
        active_texts = {fact.fact for fact in facts if fact.active}

        for item in self.fact_updates:
            inherit_pinned = any(
                by_id[fact_id].pinned
                for fact_id in item.replace_fact_ids
                if fact_id in by_id
            )
            if item.fact in active_texts:
                if inherit_pinned:
                    for index, existing in enumerate(facts):
                        if existing.active and existing.fact == item.fact:
                            facts[index] = existing.model_copy(update={"pinned": True})
                            break
                continue
            active_texts.add(item.fact)
            facts.append(DirectorEventFact(fact=item.fact, pinned=inherit_pinned))

        return limit_active_event_facts(facts)


def _render_actor_section(llm, actor_candidates: Sequence[NPCProfile]) -> str:
    if not actor_candidates:
        return ""
    loader = getattr(llm, "_prompt_loader", None)
    prompts_dir = getattr(loader, "prompts_dir", None) or APP_PATHS.prompts_dir
    template_path = Path(prompts_dir) / _ACTORS_SECTION_REL
    if not template_path.is_file():
        template_path = APP_PATHS.prompts_dir / _ACTORS_SECTION_REL
    template = template_path.read_text(encoding="utf-8")
    payload = [
        {"npc_id": profile.npc_id, "name": profile.name, "role": profile.role}
        for profile in actor_candidates
    ]
    return template.format(
        actor_candidates_json=json.dumps(payload, ensure_ascii=False, indent=2),
    )


class DirectorEventFactUpdater:
    def __init__(self, llm):
        self.llm = llm

    def update(
        self,
        *,
        event: DirectorEvent,
        scene_text: str,
        user_input: str,
        current_state: CurrentState,
        core_memory: CoreMemory,
        actor_candidates: Sequence[NPCProfile] = (),
        trace_id: str | None = None,
    ) -> DirectorEventFactUpdate:
        event_json = json.dumps(maintenance_event_view(event), ensure_ascii=False, indent=2)
        base_input = {
            "event_json": event_json,
            "scene_text": scene_text,
            "user_input": user_input,
            "current_state_json": current_state.model_dump_json(indent=2),
            "core_memory_json": core_memory.model_dump_json(indent=2),
        }

        if event.stage == "staged":
            staged_result = cast(
                _StagedEventMaintenanceOutput,
                self.llm.run(
                    task="director_event_update_staged",
                    input_data={
                        **base_input,
                        "output_schema_json": schema_json(_StagedEventMaintenanceOutput),
                    },
                    output_schema=_StagedEventMaintenanceOutput,
                    temperature=0.2,
                    trace_id=trace_id,
                ),
            )
            return DirectorEventFactUpdate(
                reason=staged_result.reason,
                resolve=staged_result.resolve,
            )

        active_ids = {fact.fact_id for fact in event.current_situation if fact.active}
        actor_ids = {profile.npc_id for profile in actor_candidates}
        has_candidates = bool(actor_candidates)
        output_cls = (
            _ActiveEventMaintenanceWithActorsOutput
            if has_candidates
            else _ActiveEventMaintenanceOutput
        )

        def validate_update(result: _ActiveEventMaintenanceOutput) -> None:
            seen_ids: set[str] = set()
            for fact_id in result.invalidate_fact_ids:
                if fact_id not in active_ids:
                    raise ValueError("invalidate_fact_ids must reference this Event's active facts")
                if fact_id in seen_ids:
                    raise ValueError(f"fact_id '{fact_id}' may only be referenced once per turn")
                seen_ids.add(fact_id)

            for item in result.fact_updates:
                for fact_id in item.replace_fact_ids:
                    if fact_id not in active_ids:
                        raise ValueError("replace_fact_ids must reference this Event's active facts")
                    if fact_id in seen_ids:
                        raise ValueError(f"fact_id '{fact_id}' may only be referenced once per turn")
                    seen_ids.add(fact_id)

            if has_candidates and not result.resolve:
                add_actors = getattr(result, "add_actor_npc_ids", [])
                if set(add_actors) - actor_ids:
                    raise ValueError(
                        "add_actor_npc_ids must reference the supplied unbound actor candidates"
                    )

        active_result = cast(
            _ActiveEventMaintenanceOutput,
            self.llm.run(
                task="director_event_update",
                input_data={
                    **base_input,
                    "actor_section": _render_actor_section(self.llm, actor_candidates),
                    "output_schema_json": schema_json(output_cls),
                },
                output_schema=output_cls,
                output_validator=validate_update,
                temperature=0.2,
                trace_id=trace_id,
            ),
        )
        raw_actors = (
            []
            if active_result.resolve or not has_candidates
            else list(dict.fromkeys(getattr(active_result, "add_actor_npc_ids", [])))
        )
        return DirectorEventFactUpdate(
            reason=active_result.reason,
            resolve=active_result.resolve,
            fact_updates=list(active_result.fact_updates),
            invalidate_fact_ids=list(active_result.invalidate_fact_ids),
            add_actor_npc_ids=raw_actors,
        )
