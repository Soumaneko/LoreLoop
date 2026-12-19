"""Prepare a single independent candidate after the last open Event closes."""

import json

from pydantic import BaseModel, ConfigDict, Field

from app.core.cancellation import raise_if_cancelled
from app.core.llm import LLMGateway
from app.core.llm.errors import LLMOutputValidationError
from app.core.llm.schema import schema_json
from app.domain.creative_brief import draw_creative_brief
from app.domain.director_event.selector import recent_resolved_events
from app.domain.views import project_current_state, project_scene_summaries

from .creator import DirectorNPCCreator
from .schemas import NPCCreationContext


class NPCPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    setting_id: str | None
    npc_brief: str = Field(min_length=1, max_length=300)


class NPCPlanner:
    def __init__(self, llm: LLMGateway):
        self.llm = llm

    def plan(self, *, input_data, setting_ids, trace_id, on_attempt_start=None) -> NPCPlan:
        def validate(plan: NPCPlan) -> None:
            if setting_ids and plan.setting_id not in setting_ids:
                raise LLMOutputValidationError("Select a setting_id from the supplied catalog")
            if not setting_ids and plan.setting_id is not None:
                raise LLMOutputValidationError("An empty catalog requires setting_id=null")

        return self.llm.run(
            task="director_npc_plan",
            input_data={**input_data, "output_schema_json": schema_json(NPCPlan)},
            output_schema=NPCPlan, output_validator=validate,
            temperature=0.7, trace_id=trace_id, on_attempt_start=on_attempt_start,
        )

    def prepare(self, *, core_memory, current_state, summaries, events, settings,
                profiles, drafts, turn_index, trace_id):
        catalog = {s.setting_id: s for s in settings}
        roster = [
            {
                "source": source, "name": npc.name, "role": npc.role,
                "faction": npc.faction, "core_motivation": npc.core_motivation,
                "source_setting_names": [
                    catalog[key].name for key in npc.source_setting_ids if key in catalog
                ],
            }
            for source, people in (("npc_profile", profiles), ("director_npc", drafts))
            for npc in people
        ]
        resolved = [
            {"title": e.title, "summary": e.subject, "resolved_reason": e.resolved_reason}
            for e in events if e.resolved_turn == turn_index
        ]
        previous = recent_resolved_events([e for e in events if e.resolved_turn != turn_index])
        plan = self.plan(
            input_data={
                "core_memory_json": core_memory.model_dump_json(indent=2),
                "current_state_json": project_current_state(current_state),
                "recent_summaries_json": project_scene_summaries(summaries),
                "resolved_event_json": json.dumps(resolved, ensure_ascii=False),
                "recent_events_json": json.dumps(previous, ensure_ascii=False),
                "settings_json": json.dumps([s.reference_view() for s in settings], ensure_ascii=False),
                "existing_npcs_json": json.dumps(roster, ensure_ascii=False),
            },
            setting_ids=catalog.keys(), trace_id=trace_id,
        )
        # Event actors use the same creator with separate, privileged Setting inputs.
        selected = []
        if plan.setting_id is not None:
            selected = [catalog[plan.setting_id].model_copy(update={"hidden_facts": []})]
        raise_if_cancelled()
        creator = DirectorNPCCreator(self.llm)
        draft = creator.create(
            core_memory=core_memory, existing_npcs=profiles,
            reserved_npcs=[
                {"name": name, "role": npc.role}
                for npc in drafts for name in (npc.name, *npc.aliases)
            ],
            creation_context=NPCCreationContext(setting_ids=[s.setting_id for s in selected]),
            settings=selected, creative_brief=draw_creative_brief(),
            protagonist_name=current_state.player.name, turn_index=turn_index,
            trace_id=trace_id, guidance=plan.npc_brief,
        )
        draft.director_notes = plan.npc_brief
        return draft, creator.last_warnings
