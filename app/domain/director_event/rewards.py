"""Domain models for player-selectable aftermath rewards on resolved Events."""

from __future__ import annotations

from functools import partial
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.ids import new_hex_id
from app.core.time import utc_now

RewardKind = Literal["item", "money"]
EventRewardOfferStatus = Literal["available", "chosen", "skipped"]

_new_offer_id = partial(new_hex_id, prefix="reward_offer", length=12)
_new_option_id = partial(new_hex_id, prefix="reward_opt", length=8)


class EventRewardOption(BaseModel):
    """One concrete aftermath reward option presented to the player."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    option_id: str = Field(default_factory=_new_option_id, min_length=1, max_length=64)
    kind: RewardKind
    title: str = Field(min_length=1, max_length=40)
    provenance: str = Field(min_length=1, max_length=160)
    epilogue_text: str = Field(min_length=1, max_length=300)
    item_name: str | None = Field(default=None, min_length=1, max_length=40)
    quantity: int | None = Field(default=None, ge=1)
    description: str | None = Field(default=None, min_length=1, max_length=240)
    amount: int | None = Field(default=None, ge=1)
    unit: str | None = Field(default=None, min_length=1, max_length=16)

    @model_validator(mode="after")
    def _validate_kind_fields(self) -> "EventRewardOption":
        if self.kind == "item":
            if self.item_name is None or self.description is None:
                raise ValueError("item reward requires item_name and description")
            if self.quantity is None:
                self.quantity = 1
            if self.amount is not None or self.unit is not None:
                raise ValueError("item reward must not set money amount or unit")
        else:
            if self.amount is None:
                raise ValueError("money reward requires amount")
            if self.item_name is not None or self.quantity is not None or self.description is not None:
                raise ValueError("money reward must not set item fields")
        return self


class EventRewardOffer(BaseModel):
    """A single two-state aftermath reward card attached to a resolved Event."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    offer_id: str = Field(default_factory=_new_offer_id, min_length=1, max_length=64)
    event_id: str = Field(min_length=1, max_length=64)
    event_title: str = Field(min_length=1, max_length=80)
    turn_index: int = Field(ge=0)
    options: list[EventRewardOption] = Field(min_length=1, max_length=3)
    status: EventRewardOfferStatus = "available"
    chosen_option_id: str | None = None
    created_at: str = Field(default_factory=utc_now)
    updated_at: str = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def _validate_offer_invariants(self) -> "EventRewardOffer":
        option_ids = [opt.option_id for opt in self.options]
        if len(option_ids) != len(set(option_ids)):
            raise ValueError("reward option_id values must be unique")
        if self.status == "chosen":
            if self.chosen_option_id not in option_ids:
                raise ValueError("chosen reward offer requires a matching chosen_option_id")
        elif self.chosen_option_id is not None:
            raise ValueError("non-chosen reward offer must have chosen_option_id=None")
        return self

    def choose(self, option_id: str) -> "EventRewardOffer":
        if self.status != "available":
            raise ValueError(f"reward offer is already {self.status}")
        if not any(opt.option_id == option_id for opt in self.options):
            raise ValueError(f"unknown reward option_id: {option_id}")
        return self.model_copy(
            update={
                "status": "chosen",
                "chosen_option_id": option_id,
                "updated_at": utc_now(),
            }
        )

    def skip(self) -> "EventRewardOffer":
        if self.status != "available":
            raise ValueError(f"reward offer is already {self.status}")
        return self.model_copy(
            update={
                "status": "skipped",
                "chosen_option_id": None,
                "updated_at": utc_now(),
            }
        )
