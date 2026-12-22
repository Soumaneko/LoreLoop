import json
import re
from collections.abc import Callable
from typing import Any, cast

from app.core.llm import LLMGateway
from app.core.llm.schema import schema_json
from app.domain.context_facts.schemas import RetrievedContext
from app.domain.context_facts.views import project_context_facts
from app.domain.core_memory.schemas import CoreMemory
from app.domain.current_state.schemas import CurrentState
from app.domain.director.schemas import DirectorStageResult
from app.domain.director_event.schemas import DirectorEvent
from app.domain.director_event.views import composer_event_view
from app.domain.short_term_memory.schemas import ShortTermScene
from app.domain.views import (
    project_npc_profiles,
    strip_empty,
)

from .schemas import NarrativeComposerContext, NarrativeComposerResult


_JUDGMENT_STRIP_FIELDS = frozenset({
    "action_id",
    "sequence",
    "dice",
    "roll_value",
    "raw_value",
    "dice_sides",
})

_DIRECTOR_PAYLOAD_STRIP_FIELDS = frozenset({
    "event_id",
    "setting_id",
    "npc_id",
    "draft_id",
    "source_setting_ids",
    "source_setting_fact_ids",
    "created_turn",
    "updated_turn",
    "created_at",
    "updated_at",
    "introduced_turn",
    "status",
})


def _project_core_memory(core_memory: CoreMemory) -> str:
    grouped: dict[str, dict[str, list[str]]] = {}
    for item in core_memory.items:
        strength_bucket = grouped.setdefault(item.strength, {})
        strength_bucket.setdefault(item.kind, []).append(item.content)
    return json.dumps(grouped, ensure_ascii=False, indent=2)


def _project_composer_current_state(state: CurrentState) -> str:
    data = strip_empty(state.model_dump(mode="json"))
    scene = data.get("scene")
    if isinstance(scene, dict):
        scene.pop("scene_id", None)
    resources = data.get("resources")
    if isinstance(resources, dict):
        inventory = resources.get("inventory")
        if isinstance(inventory, list):
            for item in inventory:
                if isinstance(item, dict):
                    item.pop("source_event_id", None)
    return json.dumps(data, ensure_ascii=False, indent=2)


def _project_action_judgments(judgments: list[Any]) -> str:
    rows: list[Any] = []
    for item in judgments:
        raw = item.model_dump(mode="json") if hasattr(item, "model_dump") else dict(item)
        if isinstance(raw, dict):
            cleaned = {
                k: v
                for k, v in raw.items()
                if k not in _JUDGMENT_STRIP_FIELDS and v is not None and v != []
            }
            rows.append(cleaned)
        else:
            rows.append(raw)
    return json.dumps(rows, ensure_ascii=False, indent=2)


def _project_retrieved_context(
    retrieved: RetrievedContext,
) -> tuple[str, str, str, str]:
    raw_excerpts = [
        item.model_dump(mode="json", exclude_none=True)
        for item in retrieved.confirmed_history_excerpts
    ]
    raw_continuity = [
        item.model_dump(mode="json", exclude_none=True)
        for item in retrieved.active_continuity
    ]
    raw_settings = [
        item.model_dump(mode="json", exclude_none=True)
        for item in retrieved.world_settings
    ]

    valid_evidence_ids = {
        excerpt["evidence_id"]
        for excerpt in raw_excerpts
        if isinstance(excerpt.get("evidence_id"), str)
    }
    referenced_ids: set[str] = set()
    for item in raw_continuity:
        for ev_id in item.get("source_evidence_ids") or ():
            if ev_id in valid_evidence_ids:
                referenced_ids.add(ev_id)

    ref_by_evidence_id: dict[str, str] = {}
    excerpts_out: list[dict[str, Any]] = []
    for excerpt in raw_excerpts:
        ev_id = excerpt.get("evidence_id")
        row: dict[str, Any] = {}
        if isinstance(ev_id, str) and ev_id in referenced_ids:
            ref = f"p{len(ref_by_evidence_id) + 1}"
            ref_by_evidence_id[ev_id] = ref
            row["ref"] = ref
        row["turn_index"] = excerpt["turn_index"]
        row["text"] = excerpt["text"]
        if excerpt.get("text_truncated"):
            row["text_truncated"] = True
        if excerpt.get("original_text_chars") is not None:
            row["original_text_chars"] = excerpt["original_text_chars"]
        excerpts_out.append(row)

    continuity_out: list[dict[str, Any]] = []
    for item in raw_continuity:
        row = {
            "kind": item["kind"],
            "subject": item["subject"],
            "premise": item["premise"],
        }
        refs = [
            ref_by_evidence_id[ev_id]
            for ev_id in (item.get("source_evidence_ids") or ())
            if ev_id in ref_by_evidence_id
        ]
        if refs:
            row["source_refs"] = refs
        if item.get("location"):
            row["location"] = item["location"]
        if item.get("deadline"):
            row["deadline"] = item["deadline"]
        continuity_out.append(row)

    settings_out: list[dict[str, Any]] = []
    for setting in raw_settings:
        row = {
            "kind": setting["kind"],
            "name": setting["name"],
            "summary": setting["summary"],
        }
        if setting.get("public_facts"):
            row["public_facts"] = setting["public_facts"]
        settings_out.append(row)

    compact_retrieved = {
        "confirmed_history_excerpts": excerpts_out,
        "active_continuity": continuity_out,
        "world_settings": settings_out,
    }
    return (
        json.dumps(compact_retrieved, ensure_ascii=False, indent=2),
        json.dumps(settings_out, ensure_ascii=False, indent=2),
        json.dumps(excerpts_out, ensure_ascii=False, indent=2),
        json.dumps(continuity_out, ensure_ascii=False, indent=2),
    )


def _strip_director_payload(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {
            k: _strip_director_payload(v)
            for k, v in obj.items()
            if k not in _DIRECTOR_PAYLOAD_STRIP_FIELDS
            and v is not None
            and v != []
        }
    if isinstance(obj, list):
        return [_strip_director_payload(item) for item in obj]
    return obj


def _project_director_stage(stage: DirectorStageResult | None) -> str:
    if not stage:
        return "[]"
    materials = []
    for material in stage.materials:
        dumped = material.model_dump(
            mode="json", include={"kind", "resource_id", "payload"}
        )
        if "payload" in dumped:
            dumped["payload"] = _strip_director_payload(dumped["payload"])
        materials.append(dumped)
    return json.dumps(materials, ensure_ascii=False, indent=2)


def _project_active_events(events: list[DirectorEvent]) -> str:
    rows: list[dict[str, Any]] = []
    for event in events:
        if event.stage != "active":
            continue
        view = composer_event_view(event)
        view.pop("event_id", None)
        rows.append(strip_empty(view))
    return json.dumps(rows, ensure_ascii=False, indent=2)


def _project_recent_scenes(scenes: tuple[ShortTermScene, ...]) -> str:
    return json.dumps(
        [
            {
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
    if context.retrieved_context is not None:
        (
            context_facts_json,
            world_settings_json,
            confirmed_history_excerpts_json,
            active_continuity_json,
        ) = _project_retrieved_context(context.retrieved_context)
    else:
        context_facts_json = project_context_facts(context.context_facts)
        world_settings_json = "[]"
        confirmed_history_excerpts_json = context_facts_json
        active_continuity_json = "[]"
    return {
        "turn_index": turn_index,
        "core_memory_json": _project_core_memory(context.core_memory),
        "current_state_json": _project_composer_current_state(context.current_state),
        "user_input": context.user_input,
        "action_judgments_json": _project_action_judgments(context.action_judgments),
        "context_facts_json": context_facts_json,
        "world_settings_json": world_settings_json,
        "confirmed_history_excerpts_json": confirmed_history_excerpts_json,
        "active_continuity_json": active_continuity_json,
        "npc_profiles_json": project_npc_profiles(context.npc_profiles),
        "director_stage_json": _project_director_stage(context.director_stage),
        "active_events_json": _project_active_events(context.active_events),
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
