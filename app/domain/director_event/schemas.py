from functools import partial
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.core.ids import new_hex_id
from app.core.time import utc_now
from app.domain.current_state.schemas import WorldClock
from app.domain.director.schemas import DirectorResourceRef

DirectorEventStage = Literal["staged", "active", "resolved"]
EventMode = Literal["contextual", "emergent"]


_new_id = partial(new_hex_id, prefix="director_event", length=12)


class DirectorActorRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    ref: DirectorResourceRef | None = None


class DirectorEventActorRole(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    actor_key: str = Field(min_length=1, max_length=40)
    role_in_event: str = Field(min_length=1, max_length=200)


class StakesAndResolution(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    resolution_criteria: str = Field(min_length=1, max_length=80)
    player_rewards: str = Field(min_length=1, max_length=120)
    failure_or_ignore_impact: str = Field(min_length=1)


class WorldImpact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str = Field(min_length=1)


class DirectorEventFact(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    fact_id: str = Field(default_factory=partial(new_hex_id, prefix="event_fact", length=12))
    fact: str = Field(min_length=1)
    active: bool = True
    pinned: bool = False


MAX_ACTIVE_EVENT_FACTS = 10
MAX_PINNED_INITIAL_EVENT_FACTS = 5


def limit_active_event_facts(facts: list[DirectorEventFact]) -> list[DirectorEventFact]:
    excess = sum(fact.active for fact in facts) - MAX_ACTIVE_EVENT_FACTS
    if excess <= 0:
        return facts
    if sum(fact.active and fact.pinned for fact in facts) > MAX_ACTIVE_EVENT_FACTS:
        raise ValueError("too many pinned Event facts")
    limited = list(facts)
    for index, fact in enumerate(facts):
        if fact.active and not fact.pinned:
            limited[index] = fact.model_copy(update={"active": False})
            excess -= 1
            if excess == 0:
                break
    return limited


class DirectorEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(default_factory=_new_id)
    title: str = Field(min_length=1)
    stage: DirectorEventStage = "staged"

    subject: str = Field(min_length=1)
    conflict_core: str = Field(min_length=1)
    location: Annotated[str, StringConstraints(strip_whitespace=True)] = Field(min_length=1)
    active_obstacles: list[Annotated[str, Field(min_length=1)]] = Field(min_length=2, max_length=5)
    current_situation: list[DirectorEventFact] = Field(default_factory=list)
    stakes_and_resolution: StakesAndResolution

    actors: list[DirectorActorRef] = Field(default_factory=list)
    source_setting_ids: list[str] = Field(default_factory=list, max_length=4)
    source_setting_fact_ids: list[str] = Field(
        default_factory=list,
        max_length=8,
    )

    deadline_clock: WorldClock
    final_world_impact: WorldImpact | None = None

    resolved_reason: str | None = None
    resolved_turn: int | None = Field(default=None, ge=0)

    created_turn: int = Field(ge=0)
    updated_turn: int | None = Field(default=None, ge=0)
    created_at: str = Field(default_factory=utc_now)
    updated_at: str = Field(default_factory=utc_now)

    def is_active(self) -> bool:
        return self.stage in {"staged", "active"}

    def semantic_view(self) -> dict:
        return {
            "event_id": self.event_id,
            "title": self.title,
            "stage": self.stage,
            "subject": self.subject,
            "conflict_core": self.conflict_core,
            "location": self.location,
            "active_obstacles": list(self.active_obstacles),
            "stakes_and_resolution": self.stakes_and_resolution.model_dump(),
            "current_situation": [
                {"fact_id": fact.fact_id, "fact": fact.fact, **({"pinned": True} if fact.pinned else {})}
                for fact in self.current_situation if fact.active
            ],
            "deadline_clock": self.deadline_clock.model_dump(mode="json"),
            "actors": [
                actor.model_dump(mode="json")
                for actor in self.actors
            ],
            "source_setting_ids": list(self.source_setting_ids),
        }


class DirectorEventExpiryResult(BaseModel):
    event_id: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    player_still_involved: bool
    final_world_impact: WorldImpact | None = None

    @model_validator(mode="after")
    def _validate_final_world_impact(self):
        if self.player_still_involved and self.final_world_impact is not None:
            raise ValueError("an involved player cannot receive an automatic final_world_impact")
        if not self.player_still_involved and self.final_world_impact is None:
            raise ValueError("a disengaged player requires final_world_impact")
        return self


class DirectorEventExpiryBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reviews: list[DirectorEventExpiryResult] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_event_ids(self):
        event_ids = [review.event_id for review in self.reviews]
        if len(event_ids) != len(set(event_ids)):
            raise ValueError("expiry batch has duplicate event_id")
        return self
