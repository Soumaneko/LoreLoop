import json
import re
from collections.abc import Callable
from typing import Any, cast

from app.core.llm import LLMGateway
from app.core.llm.schema import schema_json
from app.domain.context_facts.views import project_context_facts
from app.domain.director_event.views import project_director_events
from app.domain.short_term_memory.schemas import ShortTermScene
from app.domain.views import (
    project_current_state,
    project_npc_profiles,
)

from .schemas import NarrativeComposerContext, NarrativeComposerResult


def _project_recent_scenes(scenes: tuple[ShortTermScene, ...]) -> str:
    return json.dumps(
        [
            {
                "scene_id": scene.scene_id,
                "turn_index": scene.turn_index,
                "scene_text": scene.scene_text,
            }
            for scene in scenes
        ],
        ensure_ascii=False,
        indent=2,
    )


class _JSONStringFieldStream:
    def __init__(self, field: str):
        self._marker = re.compile(rf'"{re.escape(field)}"\s*:\s*"')
        self.reset()

    def reset(self) -> None:
        self._prefix = ""
        self._started = False
        self._finished = False
        self._escape = ""

    def feed(self, chunk: str) -> str:
        if self._finished or not chunk:
            return ""
        if not self._started:
            self._prefix += chunk
            match = self._marker.search(self._prefix)
            if match is None:
                return ""
            chunk = self._prefix[match.end():]
            self._prefix = ""
            self._started = True

        output: list[str] = []
        for char in chunk:
            if self._escape:
                self._escape += char
                if self._escape == "\\u" or (
                    self._escape.startswith("\\u") and len(self._escape) < 6
                ):
                    continue
                output.append(self._decode_escape(self._escape))
                self._escape = ""
                continue
            if char == "\\":
                self._escape = "\\"
            elif char == '"':
                self._finished = True
                break
            else:
                output.append(char)
        return "".join(output)

    @staticmethod
    def _decode_escape(value: str) -> str:
        try:
            return json.loads(f'"{value}"')
        except (json.JSONDecodeError, UnicodeDecodeError):
            return value


def composer_context_input(
    context: NarrativeComposerContext,
    recent_scenes: tuple[ShortTermScene, ...],
    turn_index: int,
) -> dict[str, Any]:
    judgments_data = [
        item.model_dump(mode="json") if hasattr(item, "model_dump") else item
        for item in context.action_judgments
    ]
    if context.retrieved_context is not None:
        retrieved_data = context.retrieved_context.model_dump(mode="json", exclude_none=True)
        context_facts_json = json.dumps(retrieved_data, ensure_ascii=False, indent=2)
        world_settings_json = json.dumps(
            retrieved_data.get("world_settings", []), ensure_ascii=False, indent=2,
        )
        confirmed_history_excerpts_json = json.dumps(
            retrieved_data.get("confirmed_history_excerpts", []), ensure_ascii=False, indent=2,
        )
        active_continuity_json = json.dumps(
            retrieved_data.get("active_continuity", []), ensure_ascii=False, indent=2,
        )
    else:
        context_facts_json = project_context_facts(context.context_facts)
        world_settings_json = "[]"
        confirmed_history_excerpts_json = context_facts_json
        active_continuity_json = "[]"
    return {
        "turn_index": turn_index,
        "core_memory_json": context.core_memory.model_dump_json(indent=2),
        "current_state_json": project_current_state(context.current_state),
        "user_input": context.user_input,
        "action_judgments_json": json.dumps(judgments_data, ensure_ascii=False, indent=2),
        "context_facts_json": context_facts_json,
        "world_settings_json": world_settings_json,
        "confirmed_history_excerpts_json": confirmed_history_excerpts_json,
        "active_continuity_json": active_continuity_json,
        "npc_profiles_json": project_npc_profiles(context.npc_profiles),
        "director_stage_json": json.dumps(
            [
                material.model_dump(mode="json", include={"kind", "resource_id", "payload"})
                for material in context.director_stage.materials
            ] if context.director_stage else [],
            ensure_ascii=False,
            indent=2,
        ),
        "active_events_json": project_director_events(context.active_events),
        "recent_scenes_json": _project_recent_scenes(recent_scenes),
    }


def run_narrative_composition(
    llm: LLMGateway,
    *,
    task: str = "narrative_compose",
    context: NarrativeComposerContext,
    recent_scenes: tuple[ShortTermScene, ...] = (),
    recent_scene: ShortTermScene | None = None,
    turn_index: int = 1,
    extra_input: dict[str, Any] | None = None,
    trace_id: str | None = None,
    on_scene_text_delta: Callable[[str], None] | None = None,
    on_stream_start: Callable[[int], None] | None = None,
) -> NarrativeComposerResult:

    scene_stream = _JSONStringFieldStream("scene_text")

    def start_attempt(attempt: int) -> None:
        scene_stream.reset()
        if on_stream_start is not None:
            on_stream_start(attempt)

    def consume_chunk(chunk: str) -> None:
        delta = scene_stream.feed(chunk)
        if delta and on_scene_text_delta is not None:
            on_scene_text_delta(delta)

    if recent_scene is not None and not recent_scenes:
        recent_scenes = (recent_scene,)
    input_data = composer_context_input(context, recent_scenes, turn_index)
    input_data.update(extra_input or {})
    input_data["output_schema_json"] = schema_json(NarrativeComposerResult)

    return cast(
        NarrativeComposerResult,
        llm.run(
            task=task,
            input_data=input_data,
            output_schema=NarrativeComposerResult,
            temperature=0.8,
            trace_id=trace_id,
            on_chunk=consume_chunk if on_scene_text_delta is not None else None,
            on_attempt_start=start_attempt,
        ),
    )


class NarrativeComposerAgent:
    def __init__(self, llm: LLMGateway):
        self.llm = llm

    def compose(
        self,
        context: NarrativeComposerContext,
        *,
        recent_scenes: tuple[ShortTermScene, ...] = (),
        turn_index: int = 1,
        extra_input: dict[str, Any] | None = None,
        trace_id: str | None = None,
        on_scene_text_delta: Callable[[str], None] | None = None,
        on_stream_start: Callable[[int], None] | None = None,
    ) -> NarrativeComposerResult:
        return run_narrative_composition(
            self.llm,
            context=context,
            recent_scenes=recent_scenes,
            turn_index=turn_index,
            extra_input=extra_input,
            trace_id=trace_id,
            on_scene_text_delta=on_scene_text_delta,
            on_stream_start=on_stream_start,
        )
