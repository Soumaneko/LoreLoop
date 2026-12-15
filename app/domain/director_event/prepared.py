"""Authored preset templates activated in preset order after cooldown."""

from functools import partial
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.ids import new_hex_id
from app.core.time import utc_now
from app.domain.current_state.schemas import WorldClock

from .schemas import (
    MAX_ACTIVE_EVENT_FACTS, DirectorActorRef, DirectorEvent, DirectorEventFact,
    StakesAndResolution, WorldImpact, limit_active_event_facts,
)


class _LegacyHook(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hook_id: str = Field(min_length=1, max_length=80, pattern=r"^[\w.-]+$")
    kind: Literal["auditory", "visual", "rumor", "item", "environment"]
    content: str = Field(min_length=1, max_length=1200)
    trigger_anchors: list[Annotated[str, Field(min_length=1, max_length=1200)]] = Field(min_length=1, max_length=20)


def authored_situation(data: dict) -> dict:
    """Adapt historical opening and benchmark rows without explicit rewards."""
    return dict(
        conflict_core=data["macro_intent"],
        location="、".join(data["hook_pool"][0]["trigger_anchors"]),
        active_obstacles=[data["intent"], data["plan"]],
        stakes_and_resolution={
            "resolution_criteria": "局部冲突结束或事件主体已无法继续推进计划。",
            "player_rewards": "依照已发生的实际结果，不额外预设奖励。",
            "failure_or_ignore_impact": data["world_impact"]["description"],
        },
    )


def bundled_event(data: dict, settings) -> DirectorEvent:
    if data.get("stage") != "hidden":
        return DirectorEvent.model_validate(data)
    from .selector import hidden_fact_id

    setting, = settings
    ids = {
        f"fact_{index}": hidden_fact_id(text)
        for index, text in enumerate(setting.hidden_facts, start=len(setting.public_facts) + 1)
    }
    return DirectorEvent.model_validate({
        **{k: v for k, v in data.items() if k in DirectorEvent.model_fields},
        **authored_situation(data), "stage": "staged",
        "source_setting_fact_ids": [ids[key] for key in data["source_setting_fact_ids"]],
    })


class _LegacyEventFields(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    conception: str = Field(min_length=1, max_length=800)
    intent: str = Field(min_length=1)
    plan: str = Field(min_length=1)
    macro_intent: str = Field(min_length=1)
    hook_pool: list[_LegacyHook] = Field(min_length=1, max_length=20)
    world_impact: WorldImpact
    opening_hook_ids: list[str] = Field(default_factory=list, max_length=20)


class AuthoredEventComposition(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str = Field(min_length=1)
    subject: str = Field(min_length=1)
    conflict_core: str = Field(min_length=1)
    location: str = Field(min_length=1)
    active_obstacles: list[Annotated[str, Field(min_length=1)]] = Field(min_length=2, max_length=5)
    current_situation: list[Annotated[str, Field(min_length=1)]] = Field(min_length=1)
    stakes_and_resolution: StakesAndResolution
    duration_phases: int = Field(ge=1, le=140, strict=True)

    @model_validator(mode="before")
    @classmethod
    def read_legacy_template(cls, data):
        if not isinstance(data, dict) or "macro_intent" not in data or "conflict_core" in data:
            return data
        values = data.copy()
        old = _LegacyEventFields.model_validate({
            key: values.pop(key) for key in _LegacyEventFields.model_fields if key in values
        })
        keys = {hook.hook_id for hook in old.hook_pool}
        if len(keys) != len(old.hook_pool) or not keys.issuperset(old.opening_hook_ids):
            raise ValueError("Event 钩子键重复或开场钩子引用无效")
        if values.get("status") == "prepared" and old.opening_hook_ids:
            raise ValueError("备用 Event 不能安排开场钩子")
        situation = authored_situation(old.model_dump())
        if values.keys() & situation.keys():
            raise ValueError("请勿混用新旧事件字段")
        return {**values, **situation}

    def to_event(self, *, turn_index, current_clock, actors, source_setting_ids,
                 source_setting_fact_ids, pinned_fact_indices=()) -> DirectorEvent:
        return DirectorEvent(
            title=self.title, subject=self.subject, conflict_core=self.conflict_core,
            location=self.location, active_obstacles=self.active_obstacles,
            stakes_and_resolution=self.stakes_and_resolution,
            current_situation=limit_active_event_facts([
                DirectorEventFact(fact=text, pinned=index in pinned_fact_indices)
                for index, text in enumerate(self.current_situation)
            ]),
            actors=actors, source_setting_ids=source_setting_ids,
            source_setting_fact_ids=source_setting_fact_ids,
            deadline_clock=current_clock.advance_phase(self.duration_phases),
            created_turn=turn_index, updated_turn=turn_index,
        )


_new_id = partial(new_hex_id, prefix="prepared_event", length=12)


class PreparedEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    template_id: str = Field(default_factory=_new_id)
    event: AuthoredEventComposition
    actors: list[DirectorActorRef] = Field(default_factory=list)
    source_setting_ids: list[str] = Field(default_factory=list, max_length=4)
    source_setting_fact_ids: list[str] = Field(default_factory=list, max_length=8)
    source_fact_texts: dict[str, str] = Field(default_factory=dict, max_length=8)
    pinned_fact_indices: list[Annotated[int, Field(strict=True, ge=0)]] = Field(
        default_factory=list, max_length=MAX_ACTIVE_EVENT_FACTS,
    )
    activation_hint: str = Field(default="", max_length=1200)
    used_turn: int | None = Field(default=None, ge=0)
    used_event_id: str | None = None
    created_turn: int = Field(default=0, ge=0)
    created_at: str = Field(default_factory=utc_now)
    updated_at: str = Field(default_factory=utc_now)

    @field_validator("pinned_fact_indices")
    @classmethod
    def _unique_pinned_indices(cls, value: list[int]) -> list[int]:
        return sorted(set(value))

    @model_validator(mode="after")
    def _used_fields_are_paired(self) -> "PreparedEvent":
        if (self.used_turn is None) != (self.used_event_id is None):
            raise ValueError(
                "a prepared Event must record used_turn and used_event_id together"
            )
        if self.source_fact_texts and set(self.source_fact_texts) != set(self.source_setting_fact_ids):
            raise ValueError("source fact text must match the referenced fact IDs")
        if any(
            index >= len(self.event.current_situation)
            for index in self.pinned_fact_indices
        ):
            raise ValueError("pinned_fact_indices must reference current_situation rows")
        return self

    @classmethod
    def from_composition(
        cls,
        event: AuthoredEventComposition,
        *,
        actors: list[DirectorActorRef] | None = None,
        source_setting_ids: list[str] | None = None,
        source_setting_fact_ids: list[str] | None = None,
        activation_hint: str = "",
        template_id: str | None = None,
        created_turn: int = 0,
    ) -> "PreparedEvent":
        values = {
            "event": event,
            "actors": list(actors or []),
            "source_setting_ids": list(source_setting_ids or []),
            "source_setting_fact_ids": list(source_setting_fact_ids or []),
            "activation_hint": activation_hint,
            "created_turn": created_turn,
        }
        if template_id is not None:
            values["template_id"] = template_id
        return cls(**values)

    def is_available(self) -> bool:
        return self.used_turn is None

    def mark_used(self, *, turn_index: int, event_id: str) -> "PreparedEvent":
        return self.model_copy(
            update={
                "used_turn": turn_index,
                "used_event_id": event_id,
                "updated_at": utc_now(),
            }
        )

    def to_event(
        self,
        *,
        turn_index: int,
        current_clock: WorldClock,
    ) -> DirectorEvent:
        return self.event.to_event(
            pinned_fact_indices=self.pinned_fact_indices,
            turn_index=turn_index,
            current_clock=current_clock,
            actors=list(self.actors),
            source_setting_ids=list(self.source_setting_ids),
            source_setting_fact_ids=list(self.source_setting_fact_ids),
        )
