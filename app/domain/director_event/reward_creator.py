"""Generates a player-selectable EventRewardOffer after active Event resolution."""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.llm import LLMGateway
from app.core.llm.schema import schema_json
from app.core.text import normalize_key
from app.domain.core_memory.schemas import CoreMemory
from app.domain.current_state.schemas import CurrentState
from app.domain.scene_summary.schemas import SceneSummary
from app.domain.views import project_current_state, project_scene_summaries

from .rewards import EventRewardOffer, EventRewardOption
from .schemas import DirectorEvent


class ItemRewardWire(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=40)
    quantity: int = Field(ge=1)
    description: str = Field(min_length=1, max_length=240)
    provenance: str = Field(min_length=1, max_length=160)
    epilogue_text: str = Field(min_length=1, max_length=300)


class MoneyRewardWire(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    amount: int = Field(ge=1)
    provenance: str = Field(min_length=1, max_length=160)
    epilogue_text: str = Field(min_length=1, max_length=300)


class EventRewardOutputSchema(BaseModel):
    """Strict contract shown to the model (exact 2 items + 1 money)."""

    model_config = ConfigDict(extra="forbid")

    items: list[ItemRewardWire] = Field(min_length=2, max_length=2)
    money: MoneyRewardWire


class EventRewardOutputWire(BaseModel):
    """Runtime parser that silently drops extra items before item validation."""

    model_config = ConfigDict(extra="forbid")

    items: list[ItemRewardWire] = Field(min_length=2, max_length=2)
    money: MoneyRewardWire

    @field_validator("items", mode="before")
    @classmethod
    def _truncate_extra_items(cls, value: Any) -> Any:
        if isinstance(value, list) and len(value) > 2:
            return value[:2]
        return value


def _resolved_event_view(event: DirectorEvent) -> dict[str, Any]:
    return {
        "event_id": event.event_id,
        "title": event.title,
        "subject": event.subject,
        "conflict_core": event.conflict_core,
        "location": event.location,
        "resolved_reason": event.resolved_reason,
        "actors": [actor.name for actor in event.actors],
        "current_situation": [
            fact.fact for fact in event.current_situation if fact.active
        ],
    }


class EventRewardCreator:
    """Produces a 2-item + 1-money aftermath reward offer for a resolved Event."""

    def __init__(self, llm: LLMGateway):
        self._llm = llm

    def create(
        self,
        *,
        core_memory: CoreMemory,
        current_state: CurrentState,
        event: DirectorEvent,
        scene_text: str,
        recent_summaries: list[SceneSummary],
        turn_index: int,
        trace_id: str | None = None,
    ) -> EventRewardOffer:
        existing_item_keys = {
            normalize_key(item.name) for item in current_state.resources.inventory
        }

        def validate_output(output: EventRewardOutputWire) -> None:
            seen_keys: set[str] = set()
            for item in output.items:
                key = normalize_key(item.name)
                if key in existing_item_keys:
                    raise ValueError(
                        f"reward item '{item.name}' duplicates an existing inventory item"
                    )
                if key in seen_keys:
                    raise ValueError(
                        f"duplicate reward item name '{item.name}' within the same offer"
                    )
                seen_keys.add(key)

        wire: EventRewardOutputWire = self._llm.run(
            task="director_event_reward",
            input_data={
                "core_memory_json": core_memory.model_dump_json(indent=2),
                "resolved_event_json": json.dumps(
                    _resolved_event_view(event),
                    ensure_ascii=False,
                    indent=2,
                ),
                "recent_summaries_json": project_scene_summaries(recent_summaries),
                "scene_text": scene_text,
                "current_state_json": project_current_state(current_state),
                "output_schema_json": schema_json(EventRewardOutputSchema),
            },
            output_schema=EventRewardOutputWire,
            output_validator=validate_output,
            temperature=0.7,
            trace_id=trace_id,
        )

        unit = current_state.resources.money_unit
        money_title = f"{wire.money.amount} {unit}" if unit else f"{wire.money.amount}"
        options: list[EventRewardOption] = [
            EventRewardOption(
                kind="item",
                title=item.name,
                provenance=item.provenance,
                epilogue_text=item.epilogue_text,
                item_name=item.name,
                quantity=item.quantity,
                description=item.description,
            )
            for item in wire.items
        ]
        options.append(
            EventRewardOption(
                kind="money",
                title=money_title,
                provenance=wire.money.provenance,
                epilogue_text=wire.money.epilogue_text,
                amount=wire.money.amount,
                unit=unit,
            )
        )
        return EventRewardOffer(
            event_id=event.event_id,
            event_title=event.title,
            turn_index=turn_index,
            options=options,
        )
