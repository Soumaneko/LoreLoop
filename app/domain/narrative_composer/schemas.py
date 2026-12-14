from __future__ import annotations

import hashlib

from pydantic import BaseModel, ConfigDict, Field

from app.domain.context_facts.schemas import ContextFactSet, RetrievedContext
from app.domain.core_memory.schemas import CoreMemory
from app.domain.current_state.schemas import CurrentState
from app.domain.director.schemas import DirectorStageResult
from app.domain.director_event.schemas import DirectorEvent
from app.domain.npc_profile.schemas import NPCProfileDirectorView
from app.domain.scene_writer.schemas import NPCUsage, SceneWriterResult
from app.domain.action_judgment.schemas import ActionJudgment


class NarrativeComposerContext(BaseModel):
    user_input: str
    current_state: CurrentState
    action_judgments: list[ActionJudgment] = Field(default_factory=list)
    core_memory: CoreMemory
    retrieved_context: RetrievedContext | None = None
    context_facts: ContextFactSet = Field(
        default_factory=lambda: ContextFactSet(
            turn_focus="No Context Facts",
            facts=[],
        )
    )
    npc_profiles: list[NPCProfileDirectorView] = Field(default_factory=list)
    director_stage: DirectorStageResult | None = None
    active_events: list[DirectorEvent] = Field(default_factory=list)


class NarrativeComposerResult(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    scene_text: str = Field(min_length=1)
    npc_usages: list[NPCUsage]
    director_usages: list[str]

    def to_scene_result(self) -> SceneWriterResult:
        result = SceneWriterResult.model_validate(self.model_dump())
        result.npc_usages_text_hash = hashlib.sha256(self.scene_text.encode("utf-8")).hexdigest()
        return result
