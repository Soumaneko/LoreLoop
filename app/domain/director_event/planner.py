"""Choose one available hidden fact and the mandatory cast for a new Event."""

import json

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.llm import LLMGateway
from app.core.llm.errors import LLMOutputValidationError
from app.core.llm.schema import schema_json
from app.domain.views import project_current_state, project_scene_summaries

from .schemas import EventMode


class PlannedActor(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    npc_id: str | None
    brief: str = Field(min_length=1, max_length=500)


class DirectorEventPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    event_mode: EventMode
    setting_id: str = Field(min_length=1)
    selected_hidden_fact_id: str = Field(min_length=1)
    actors: list[PlannedActor] = Field(min_length=1, max_length=6)
    direction: str = Field(min_length=1, max_length=1200)

    @model_validator(mode="after")
    def validate_cast(self):
        existing = [actor.npc_id for actor in self.actors if actor.npc_id is not None]
        if len(self.actors) - len(existing) > 3:
            raise ValueError("Planner supports at most 3 new actors")
        if len(set(existing)) != len(existing):
            raise ValueError("duplicate npc_id")
        return self


class DirectorEventPlanner:
    def __init__(self, llm: LLMGateway):
        self.llm = llm

    def plan(self, *, core_memory, current_state, scene_facts, recent_summaries,
             npcs, settings, recent_events, trace_id) -> DirectorEventPlan:
        npc_ids = {row["npc_id"] for row in npcs}
        facts = {
            row["setting_id"]: {fact["fact_id"] for fact in row["unused_hidden_facts"]}
            for row in settings
        }

        def validate(plan: DirectorEventPlan) -> None:
            if plan.setting_id not in facts:
                raise LLMOutputValidationError("setting_id outside the available window")
            if plan.selected_hidden_fact_id not in facts[plan.setting_id]:
                raise LLMOutputValidationError("selected_hidden_fact_id unavailable for this Setting")
            for actor in plan.actors:
                if actor.npc_id is not None and actor.npc_id not in npc_ids:
                    raise LLMOutputValidationError("unknown active NPC in actors")

        return self.llm.run(
            task="director_event_plan",
            input_data={
                "output_schema_json": schema_json(DirectorEventPlan),
                "core_memory_json": core_memory.model_dump_json(indent=2),
                "current_state_json": project_current_state(current_state),
                "scene_facts_json": json.dumps(scene_facts, ensure_ascii=False),
                "recent_summaries_json": project_scene_summaries(recent_summaries),
                "npcs_json": json.dumps(npcs, ensure_ascii=False),
                "settings_json": json.dumps(settings, ensure_ascii=False),
                "recent_resolved_events_json": json.dumps(recent_events, ensure_ascii=False),
            },
            output_schema=DirectorEventPlan, output_validator=validate,
            temperature=0.3, trace_id=trace_id,
        )
