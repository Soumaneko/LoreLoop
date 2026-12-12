from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

ActionType = Literal[
    "move",
    "observe",
    "inspect_object",
    "interact_object",
    "speak",
    "signal_ally",
    "instruct_ally",
    "hide_or_stealth",
    "attack",
    "defend",
    "cast_or_use_power",
    "wait",
    "other",
]

ActionRiskLevel = Literal["low", "medium", "high"]

InputStatus = Literal["valid", "off_topic", "meta_or_injection"]

def neutralize_input_boundaries(text: str) -> str:
    return text.replace("<", "＜").replace(">", "＞")


AnchorKind = Literal[
    "character",
    "location",
    "item",
    "organization",
    "concept",
    "action_keyword",
    "unknown",
]


class AtomicAction(BaseModel):
    action_id: str
    sequence: int

    actor: list[str]
    action_type: ActionType

    raw_text: str
    verb: str
    target: str | None = None
    method: str | None = None
    condition: str | None = None

    likely_needs_roll: bool
    risk_level: ActionRiskLevel | None = None


class Anchor(BaseModel):
    text: str
    normalized: str
    kind: AnchorKind
    source: Literal["explicit", "implicit_from_scene"]
    confidence: float = Field(ge=0, le=1)


class ActionRetrievalTopic(BaseModel):
    """A compact semantic hint used for history retrieval."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=2, max_length=24)


class ActionExtractionResult(BaseModel):
    analysis: str = ""
    input_status: InputStatus
    retrieval_topics: list[ActionRetrievalTopic] = Field(
        default_factory=list,
        max_length=8,
    )
    atomic_actions: list[AtomicAction] = Field(default_factory=list)
    touched_event_ids: list[str] = Field(default_factory=list)


class ActionExtractionResultLoose(BaseModel):
    """Gateway-only loose container for per-action/per-topic salvage.

    The prompt still displays :class:`ActionExtractionResult`; detailed
    validation and filtering happen in ``ActionParser.output_validator``.
    Every field is deliberately untyped so a single malformed value cannot
    fail schema validation before the parser classifies and salvages it.
    """

    model_config = ConfigDict(extra="allow")

    analysis: Any = None
    input_status: Any = None
    retrieval_topics: Any = Field(default_factory=list)
    atomic_actions: Any = Field(default_factory=list)
    touched_event_ids: Any = Field(default_factory=list)


class ActionParseResult(BaseModel):
    analysis: str = ""
    input_status: InputStatus | Literal["unclassified"] = "valid"
    retrieval_topics: list[ActionRetrievalTopic] = Field(
        default_factory=list,
        max_length=8,
    )
    atomic_actions: list[AtomicAction] = Field(default_factory=list)
    anchors: list[Anchor] = Field(default_factory=list)
    touched_event_ids: list[str] = Field(default_factory=list)
