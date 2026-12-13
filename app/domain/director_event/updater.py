"""Record confirmed scene facts on an existing Event."""

import json
from collections.abc import Sequence
from typing import Annotated, cast

from pydantic import BaseModel, ConfigDict, Field

from app.core.llm.schema import schema_json
from app.domain.core_memory.schemas import CoreMemory
from app.domain.current_state.schemas import CurrentState
from app.domain.npc_profile.schemas import NPCProfile

from .views import updater_event_view
from .schemas import MAX_ACTIVE_EVENT_FACTS, DirectorEvent, DirectorEventFact, limit_active_event_facts


class DirectorEventFactUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    reason: str = Field(min_length=1, description="本轮重要事实增删及是否补充候选演员的依据。")
    add_facts: list[Annotated[str, Field(min_length=1, max_length=80)]] = Field(max_length=3)
    invalidate_fact_ids: list[str]
    add_actor_npc_ids: list[str] = Field(default_factory=list)

    def _remaining_facts(self, event: DirectorEvent) -> list[DirectorEventFact]:
        invalid = set(self.invalidate_fact_ids)
        return [
            fact.model_copy(update={"active": False}) if fact.fact_id in invalid else fact
            for fact in event.current_situation
        ]

    def _new_texts(self, active_texts: set[str]) -> list[str]:
        return list(dict.fromkeys(text for text in self.add_facts if text not in active_texts))

    def apply(self, event: DirectorEvent) -> list[DirectorEventFact]:
        facts = self._remaining_facts(event)
        facts.extend(DirectorEventFact(fact=text) for text in self._new_texts({
            fact.fact for fact in facts if fact.active
        }))
        return limit_active_event_facts(facts)


class DirectorEventFactUpdater:
    def __init__(self, llm):
        self.llm = llm

    def update(
        self, *, event: DirectorEvent, scene_text: str, scene_facts: dict,
        user_input: str, current_state: CurrentState, core_memory: CoreMemory,
        fact_changes: str, actor_candidates: Sequence[NPCProfile] = (),
        trace_id: str | None = None,
    ) -> DirectorEventFactUpdate:
        active_ids = {fact.fact_id for fact in event.current_situation if fact.active}
        active_count = sum(fact.active for fact in event.current_situation)
        actor_ids = {profile.npc_id for profile in actor_candidates}

        def validate_update(result: DirectorEventFactUpdate) -> None:
            if set(result.invalidate_fact_ids) - active_ids:
                raise ValueError("invalidate_fact_ids must reference this Event's active facts")
            if set(result.add_actor_npc_ids) - actor_ids:
                raise ValueError("add_actor_npc_ids must reference the supplied unbound actor candidates")
            remaining = [fact for fact in result._remaining_facts(event) if fact.active]
            count = len(remaining) + len(result._new_texts({fact.fact for fact in remaining}))
            if count > MAX_ACTIVE_EVENT_FACTS and count >= active_count:
                raise ValueError(
                    f"Active facts must stay within {MAX_ACTIVE_EVENT_FACTS}, "
                    "or decrease for an existing over-cap Event; replace superseded facts."
                )

        return cast(DirectorEventFactUpdate, self.llm.run(
            task="director_event_update",
            input_data={
                "event_json": json.dumps(updater_event_view(event), ensure_ascii=False, indent=2),
                "scene_text": scene_text,
                "scene_facts_json": json.dumps(scene_facts, ensure_ascii=False, indent=2),
                "user_input": user_input,
                "current_state_json": current_state.model_dump_json(indent=2),
                "core_memory_json": core_memory.model_dump_json(indent=2),
                "fact_changes": fact_changes,
                "actor_candidates_json": json.dumps([
                    {"npc_id": profile.npc_id, "name": profile.name, "role": profile.role}
                    for profile in actor_candidates
                ], ensure_ascii=False, indent=2),
                "output_schema_json": schema_json(DirectorEventFactUpdate),
            },
            output_schema=DirectorEventFactUpdate, output_validator=validate_update,
            temperature=0.2, trace_id=trace_id,
        ))
