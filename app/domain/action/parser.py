import json
from dataclasses import dataclass, field
from typing import Any, get_args

from pydantic import TypeAdapter, ValidationError

from app.core.llm import LLMGateway
from app.core.llm.errors import (
    LLMOutputParseError,
    LLMOutputValidationError,
)
from app.core.llm.schema import schema_json
from app.domain.action.schemas import (
    ActionExtractionResult,
    ActionExtractionResultLoose,
    ActionRetrievalTopic,
    AtomicAction,
    InputStatus,
    neutralize_input_boundaries,
)
from app.domain.core_memory.schemas import CoreMemory
from app.domain.current_state.schemas import CurrentState
from app.domain.director_event.schemas import DirectorEvent
from app.domain.npc_profile.schemas import NPCProfileDirectorView
from app.domain.views import project_current_state, project_npc_profiles


def _event_hook_view(event: DirectorEvent) -> dict:
    return {
        "event_id": event.event_id,
        "title": event.title,
        "subject": event.subject,
        "intent": event.intent,
        "hooks": [
            {
                "hook_id": hook.hook_id,
                "kind": hook.kind,
                "content": hook.content,
                "trigger_anchors": hook.trigger_anchors,
            }
            for hook in event.hook_pool
            if not hook.consumed
        ],
    }


@dataclass(frozen=True)
class ActionParserWarning:
    code: str
    message: str


@dataclass
class _AttemptRecord:
    analysis: str = ""
    input_status: InputStatus | None = None
    topics: list[ActionRetrievalTopic] = field(default_factory=list)
    actions: list[AtomicAction] = field(default_factory=list)
    touched_ids: list[str] = field(default_factory=list)
    warnings: list[ActionParserWarning] = field(default_factory=list)


_ACTION_ADAPTER = TypeAdapter(AtomicAction)
_TOPIC_ADAPTER = TypeAdapter(ActionRetrievalTopic)
_REJECTED_STATUSES = ("off_topic", "meta_or_injection")


def _parse_atomic_action(raw: Any) -> AtomicAction:
    if isinstance(raw, dict):
        cleaned = dict(raw)
        for key in ("action_id", "raw_text", "verb", "target", "method", "condition"):
            value = cleaned.get(key)
            if isinstance(value, str):
                cleaned[key] = value.strip()
        actor = cleaned.get("actor")
        if isinstance(actor, list):
            cleaned_actor: list[str] = []
            for value in actor:
                if not isinstance(value, str):
                    raise ValueError("actor entries must be strings")
                stripped = value.strip()
                if not stripped:
                    raise ValueError("actor must not contain blank entries")
                cleaned_actor.append(stripped)
            cleaned["actor"] = cleaned_actor
        raw = cleaned
    action = _ACTION_ADAPTER.validate_python(raw)
    if not action.action_id.strip():
        raise ValueError("action_id must be non-blank")
    if not action.raw_text.strip():
        raise ValueError("raw_text must be non-blank")
    if not action.verb.strip():
        raise ValueError("verb must be non-blank")
    if not action.actor:
        raise ValueError("actor must not be blank")
    return action


def _parse_topic(raw: Any) -> ActionRetrievalTopic:
    if isinstance(raw, dict) and isinstance(raw.get("text"), str):
        raw = {**raw, "text": raw["text"].strip()}
    return _TOPIC_ADAPTER.validate_python(raw)


def _collect_record(
    output: ActionExtractionResultLoose,
    allowed_event_ids: set[str],
) -> tuple[_AttemptRecord, list[str]]:
    warnings: list[ActionParserWarning] = []
    retry_errors: list[str] = []

    analysis = output.analysis.strip() if isinstance(output.analysis, str) else ""
    status = output.input_status
    if status not in get_args(InputStatus):
        retry_errors.append("input_status is missing or invalid")
        status = None

    if not isinstance(output.retrieval_topics, list):
        retry_errors.append("retrieval_topics must be a list")
        topics: list[ActionRetrievalTopic] = []
    else:
        if len(output.retrieval_topics) > 8:
            retry_errors.append("retrieval_topics must have at most 8 items")
            warnings.append(ActionParserWarning(
                code="action_dropped",
                message=(
                    f"retrieval_topics contained {len(output.retrieval_topics)} "
                    "items; keeping first 8"
                ),
            ))
        topics = []
        for index, raw in enumerate(output.retrieval_topics[:8]):
            try:
                topic = _parse_topic(raw)
            except (ValidationError, ValueError) as exc:
                retry_errors.append(f"retrieval_topics[{index}]: {exc}")
                warnings.append(ActionParserWarning(
                    code="action_dropped",
                    message=f"retrieval_topics[{index}] dropped: {exc}",
                ))
                continue
            topics.append(topic)

    if not isinstance(output.atomic_actions, list):
        retry_errors.append("atomic_actions must be a list")
        actions: list[AtomicAction] = []
    else:
        actions = []
        for index, raw in enumerate(output.atomic_actions):
            try:
                action = _parse_atomic_action(raw)
            except (ValidationError, ValueError) as exc:
                retry_errors.append(f"atomic_actions[{index}]: {exc}")
                warnings.append(ActionParserWarning(
                    code="action_dropped",
                    message=f"atomic_actions[{index}] dropped: {exc}",
                ))
                continue
            actions.append(action)

    if not isinstance(output.touched_event_ids, list):
        retry_errors.append("touched_event_ids must be a list")
        touched_ids: list[str] = []
    else:
        touched_ids = []
        for event_id in output.touched_event_ids:
            if not isinstance(event_id, str) or event_id not in allowed_event_ids:
                retry_errors.append(
                    f"touched_event_ids references unknown event ID: {event_id}"
                )
                warnings.append(ActionParserWarning(
                    code="action_dropped",
                    message=(
                        f"touched_event_id {event_id} dropped: not a visible "
                        "hidden event"
                    ),
                ))
                continue
            if event_id not in touched_ids:
                touched_ids.append(event_id)

    if status == "valid" and not actions:
        retry_errors.append("atomic_actions must contain at least 1 valid action")
    elif status in _REJECTED_STATUSES:
        # The decision is complete. Keep usable items for an optional override.
        retry_errors.clear()
        warnings.clear()

    return _AttemptRecord(
        analysis=analysis,
        input_status=status,
        topics=topics,
        actions=actions,
        touched_ids=touched_ids,
        warnings=warnings,
    ), retry_errors


def _build_result(record: _AttemptRecord) -> ActionExtractionResult:
    status = record.input_status
    if status is None:
        raise ValueError("cannot build a result without a valid input_status")
    return ActionExtractionResult(
        analysis=record.analysis,
        input_status=status,
        retrieval_topics=record.topics,
        atomic_actions=record.actions,
        touched_event_ids=record.touched_ids,
    )


class ActionParser:
    def __init__(self, llm: LLMGateway):
        self.llm = llm
        self.last_warnings: list[ActionParserWarning] = []

    def parse(
        self,
        user_input: str,
        current_state: CurrentState,
        *,
        core_memory: CoreMemory,
        previous_scene: str = "",
        npc_profiles: list[NPCProfileDirectorView] | None = None,
        events: list[DirectorEvent] | None = None,
        trace_id: str | None = None,
    ) -> ActionExtractionResult | None:
        self.last_warnings = []
        if not user_input.strip():
            return ActionExtractionResult(input_status="valid")

        events = events or []
        allowed_event_ids = {event.event_id for event in events}
        attempt_records: dict[int, _AttemptRecord] = {}
        current_attempt = 0

        def on_attempt_start(attempt: int) -> None:
            nonlocal current_attempt
            current_attempt = attempt

        def validate_output(output: ActionExtractionResultLoose) -> None:
            record, retry_errors = _collect_record(
                output, allowed_event_ids
            )
            attempt_records[current_attempt] = record
            if retry_errors:
                raise ValueError("; ".join(retry_errors))

        try:
            self.llm.run(
                task="action_extract",
                input_data={
                    "scene_ending": neutralize_input_boundaries(previous_scene[-200:]),
                    "user_input": neutralize_input_boundaries(user_input),
                    "current_state_json": project_current_state(current_state),
                    "npc_profiles_json": project_npc_profiles(npc_profiles or []),
                    "core_memory_json": core_memory.model_dump_json(indent=2),
                    "director_events_json": json.dumps(
                        [_event_hook_view(event) for event in events],
                        ensure_ascii=False,
                        indent=2,
                    ),
                    "output_schema_json": schema_json(ActionExtractionResult),
                },
                output_schema=ActionExtractionResultLoose,
                output_validator=validate_output,
                on_attempt_start=on_attempt_start,
                trace_id=trace_id,
            )
            record = attempt_records[current_attempt]
            self.last_warnings = list(record.warnings)
            return _build_result(record)
        except (
            LLMOutputParseError,
            LLMOutputValidationError,
        ) as exc:
            return self._salvage(attempt_records, exc)

    def _salvage(
        self,
        attempt_records: dict[int, _AttemptRecord],
        exception: Exception,
    ) -> ActionExtractionResult | None:
        # A valid refusal determination wins over a conflicting attempt. It is
        # never rewritten into a "valid" result, and its best-effort extraction
        # is kept even when empty.
        for attempt in (2, 1):
            record = attempt_records.get(attempt)
            if record is not None and record.input_status in _REJECTED_STATUSES:
                self.last_warnings = list(record.warnings)
                return _build_result(record)

        # A "valid" attempt survives only when it produced at least one legal
        # action. Attempts with a missing/invalid status are never salvaged.
        latest = attempt_records.get(2) or attempt_records.get(1)
        for attempt in (2, 1):
            record = attempt_records.get(attempt)
            if (
                record is not None
                and record.input_status == "valid"
                and record.actions
            ):
                warnings = list(record.warnings)
                if latest is not None and latest is not record:
                    for warning in latest.warnings:
                        if warning not in warnings:
                            warnings.append(warning)
                self.last_warnings = warnings
                return _build_result(record)

        warnings: list[ActionParserWarning] = []
        for record in attempt_records.values():
            for warning in record.warnings:
                if warning not in warnings:
                    warnings.append(warning)
        warnings.append(ActionParserWarning(
            code="action_extract_fallback",
            message=(
                "Action extraction failed; no valid input_status or legal "
                f"actions were produced: {exception}"
            ),
        ))
        self.last_warnings = warnings
        # Only an explicit valid decision permits automatic fallback.
        if not any(record.input_status == "valid" for record in attempt_records.values()):
            return None
        return ActionExtractionResult(
            analysis="行动解析失败",
            input_status="valid",
            retrieval_topics=[],
            atomic_actions=[],
            touched_event_ids=[],
        )
