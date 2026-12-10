"""Prepared Event templates that stay dormant until the Director activates one.

A prepared Event stores a complete ``DirectorEventComposition`` plus the actors
and Setting references resolved when the template is authored. It has no
runtime stage, no absolute deadline, and does not occupy Setting facts until it
is activated into a real ``DirectorEvent``.
"""

from functools import partial
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.ids import new_hex_id
from app.core.time import utc_now
from app.domain.current_state.schemas import WorldClock

from .composition import DirectorEventComposition
from .schemas import MAX_ACTIVE_EVENT_FACTS, DirectorActorRef, DirectorEvent


_new_id = partial(new_hex_id, prefix="prepared_event", length=12)


class PreparedEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    template_id: str = Field(default_factory=_new_id)
    event: DirectorEventComposition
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
        event: DirectorEventComposition,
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

    def candidate_view(self) -> dict:
        """Private Director-facing candidate with the stable template id."""
        composition = self.event
        return {
            "template_id": self.template_id,
            "title": composition.title,
            "conception": composition.conception,
            "intent": composition.intent,
            "actors": [actor.name for actor in self.actors],
            "trigger_anchors": list(dict.fromkeys(
                anchor for hook in composition.hook_pool for anchor in hook.trigger_anchors
            )),
            "source_setting_ids": list(self.source_setting_ids),
            "activation_hint": self.activation_hint,
        }
