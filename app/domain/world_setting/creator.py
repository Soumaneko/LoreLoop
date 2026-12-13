from __future__ import annotations

import json
from typing import Annotated

from pydantic import Field

from app.core.llm import LLMGateway
from app.core.llm.schema import display_schema_json
from app.core.text import normalize_compact_key
from app.domain.core_memory.schemas import CoreMemory

from .schemas import SettingCreateOutput, SettingID, SettingKind, SettingReplenishOutput, WorldSetting

SETTING_PROMPT_TARGETS = {"summary": 80, "public_facts": 80, "hidden_facts": 80}
_WireFact = Annotated[str, Field(min_length=1)]


class _SettingCreateWire(SettingCreateOutput):
    """Allow only soft text lengths to exceed the product limits during retries."""

    summary: str = Field(min_length=1)
    public_facts: list[_WireFact] = Field(min_length=3, max_length=5)
    hidden_facts: list[_WireFact] = Field(min_length=2, max_length=3)


class _SettingReplenishWire(_SettingCreateWire):
    related_setting_ids: list[SettingID] = Field(max_length=3)


class WorldSettingCreator:
    def __init__(self, llm: LLMGateway):
        self._llm = llm
        self.last_warnings: list[str] = []

    def create(
        self, *, kind: SettingKind, guidance: str, core_memory: CoreMemory,
        existing_settings: list[WorldSetting], turn_index: int, trace_id: str | None = None,
    ) -> WorldSetting:
        return self._generate(
            task="director_setting_create", kind=kind, turn_index=turn_index, trace_id=trace_id,
            existing_settings=existing_settings,
            inputs={
                "guidance": guidance,
                "core_memory_json": core_memory.world_premise().model_dump_json(indent=2),
                "existing_settings_json": json.dumps(
                    [s.dedup_view() for s in existing_settings], ensure_ascii=False, indent=2,
                ),
            },
        )

    def replenish(
        self, *, core_memory: CoreMemory, existing_settings: list[WorldSetting],
        growth_direction_rule: str, growth_context: dict, turn_index: int,
        trace_id: str | None = None,
    ) -> WorldSetting:
        premise = core_memory.world_premise()
        premise.items.extend(item for item in core_memory.items if item.id == "core_story_expectation")
        return self._generate(
            task="director_setting_replenish", kind=("location", "faction")[len(existing_settings) % 2],
            turn_index=turn_index, trace_id=trace_id, existing_settings=existing_settings,
            inputs={
                "growth_direction_rule": growth_direction_rule,
                "growth_context": json.dumps(growth_context, ensure_ascii=False, indent=2),
                "core_memory_json": premise.model_dump_json(indent=2),
                "existing_settings_json": json.dumps(
                    [s.reference_view() for s in existing_settings], ensure_ascii=False, indent=2,
                ),
            },
        )

    def _generate(self, *, task, kind, turn_index, trace_id, existing_settings, inputs) -> WorldSetting:
        replenish = task == "director_setting_replenish"
        schema = SettingReplenishOutput if replenish else SettingCreateOutput
        names = {normalize_compact_key(s.name) for s in existing_settings}
        ids = {s.setting_id for s in existing_settings}
        attempt = 1
        pending = None
        self.last_warnings = []

        def on_attempt_start(number: int) -> None:
            nonlocal attempt
            attempt = number

        def validate_output(output: _SettingCreateWire) -> None:
            nonlocal pending
            if normalize_compact_key(output.name) in names:
                raise ValueError(f"setting name already exists: {output.name}")
            if isinstance(output, _SettingReplenishWire):
                related = output.related_setting_ids
                if len(set(related)) != len(related) or not set(related) <= ids:
                    raise ValueError("related_setting_ids must be distinct IDs from the supplied catalog")

            data = output.model_dump()
            warnings = []
            for field in SETTING_PROMPT_TARGETS:
                values = [data[field]] if field == "summary" else data[field]
                if any(len(value) > 100 for value in values):
                    if attempt == 1:
                        raise ValueError(f"{field} exceeds accept limit 100; return to the prompt target 80")
                    warnings.append(f"{field} truncated to 100")
                    clipped = [value[:100] for value in values]
                    data[field] = clipped[0] if field == "summary" else clipped
            # Truncation can make previously distinct facts identical.
            pending = schema.model_validate(data)
            self.last_warnings = warnings

        self._llm.run(
            task=task,
            input_data={
                **inputs, "kind": kind,
                "output_schema_json": display_schema_json(schema, max_lengths=SETTING_PROMPT_TARGETS),
            },
            output_schema=_SettingReplenishWire if replenish else _SettingCreateWire,
            output_validator=validate_output, on_attempt_start=on_attempt_start,
            temperature=0.9, trace_id=trace_id,
        )
        assert pending is not None, "output_validator not called"
        return WorldSetting(kind=kind, **pending.model_dump(), created_turn=turn_index)
