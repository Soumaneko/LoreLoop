import json
from concurrent.futures import CancelledError

import pytest

from app.core.llm import MockLLM
from app.core.llm.errors import LLMProviderError
from app.core.llm.gateway import LLMGateway
from app.core.llm.providers import MockProvider
from app.core.llm.schema import schema_json
from app.core.llm.tracing import NullTraceLogger
from app.domain.core_memory import CoreMemory
from app.domain.current_state import (
    CurrentState,
    InventoryItem,
    PlayerState,
    ResourcesState,
    SceneState,
    StateUpdater,
    WorldClock,
)
from app.domain.current_state.changes import (
    calculate_phase_advance,
    compile_frame_operations,
    StateChangeSet,
    StateResolutionOutput,
)
from app.domain.current_state.schemas import FinalSceneFrame


def _state() -> CurrentState:
    return CurrentState(
        scene=SceneState(
            scene_id="scene_009",
            location="酒馆",
            participants=[
                "主角",
                {"name": "米莉"},
            ],
        ),
        world_clock=WorldClock(day=1, phase="深夜"),
        player=PlayerState(
            name="主角",
            visible_status="衣袍沾灰",
        ),
        resources=ResourcesState(
            inventory=[InventoryItem(name="火把", quantity=2)],
            money=20,
            money_unit="金币",
            fixed_assets=["葡萄园"],
        ),
    )


def _paragraphs() -> dict[str, str]:
    return {"turn_1_p001": "测试正文段落，明确记录本轮变化。"}


def _operation(operation_id: str, operation_type: str, **fields) -> dict:
    return {
        "operation_id": operation_id,
        "type": operation_type,
        "reason": "正文段落明确支持该变化。",
        "evidence_paragraph_ids": ["turn_1_p001"],
        **fields,
    }


def _frame(**overrides) -> dict:
    frame = {
        "final_location": None,
        "day_offset": 0,
        "final_phase": None,
        "active_present_npcs": [],
        "departed_npcs": [],
        "evidence_paragraph_ids": [],
    }
    frame.update(overrides)
    return frame


def _update(response: dict, *, state: CurrentState | None = None):
    response = {
        "decision": "正文段落支持以下状态变化。",
        **response,
    }
    response.setdefault("frame", _frame())
    mock = MockLLM()
    mock.set_responses([json.dumps(response, ensure_ascii=False)])
    updater = StateUpdater(mock.build_gateway())
    result = updater.update(
        state or _state(),
        core_memory=CoreMemory(items=[]),
        paragraph_texts=_paragraphs(),
    )
    return result, updater.last_change_set


def test_no_operations_preserve_the_complete_state():
    state = _state()

    result, changes = _update({"operations": []}, state=state)

    assert result == state
    assert changes.decision == "正文段落支持以下状态变化。"
    assert changes.operations == []


def test_frame_relocation_evicts_unlisted_participants():
    result, changes = _update({
        "frame": _frame(
            final_location="城门",
            evidence_paragraph_ids=["turn_1_p001"],
        ),
    })

    assert result.scene.location == "城门"
    assert result.scene.scene_id == "scene_010"
    assert result.scene.participant_names == ["主角"]
    assert result.world_clock == WorldClock(day=1, phase="深夜")
    assert "frame_location" in [
        op.operation_id for op in changes.operations
    ]


























def test_unknown_operation_evidence_is_stripped_without_retry():
    provider = _CountingProvider([
        json.dumps(
            {
                "decision": "资源变动。",
                "frame": _frame(),
                "operations": [
                    {
                        **_operation("op1", "money_delta", delta=5),
                        "evidence_paragraph_ids": ["turn_1_p001", "missing"],
                    }
                ],
            },
            ensure_ascii=False,
        )
    ])
    updater = StateUpdater(_gateway(provider))

    result = updater.update(
        _state(),
        core_memory=CoreMemory(items=[]),
        paragraph_texts=_paragraphs(),
    )

    assert result.resources.money == 25
    assert provider.calls == 1
    assert any(
        warning.code == "state_update_evidence_unknown_stripped"
        for warning in updater.last_warnings
    )
















def test_player_visible_status_change():
    result, _ = _update(
        {
            "operations": [
                _operation(
                    "op1",
                    "player_visible_status_change",
                    visible_status=None,
                ),
            ]
        }
    )

    assert result.player.visible_status is None


def test_resource_deltas_and_asset_operations_are_deterministic():
    result, _ = _update(
        {
            "operations": [
                _operation("op1", "inventory_delta", item="火把", delta=-1),
                _operation("op2", "inventory_delta", item="银钥匙", delta=1),
                _operation("op3", "money_delta", delta=-5),
                _operation("op4", "fixed_asset_remove", asset="葡萄园"),
                _operation("op5", "fixed_asset_add", asset="旧宅"),
            ]
        }
    )

    assert [(item.name, item.quantity) for item in result.resources.inventory] == [
        ("火把", 1),
        ("银钥匙", 1),
    ]
    assert result.resources.money == 15
    assert result.resources.fixed_assets == ["旧宅"]


def test_described_inventory_item_is_not_merged_with_plain_delta():
    from app.domain.current_state.changes import add_described_inventory_item

    state = _state()
    assert state.resources.inventory[0].model_dump() == {"name": "火把", "quantity": 2}

    whistle = add_described_inventory_item(
        state,
        name="铜哨",
        quantity=1,
        description="刻有闪金镇徽记，吹两短一长可唤巡逻镇卫。",
        source_event_id="evt_mine",
    )
    assert whistle.description == "刻有闪金镇徽记，吹两短一长可唤巡逻镇卫。"

    # Adding a plain item of the same name must not merge into the described item.
    result, _ = _update(
        {"operations": [_operation("op1", "inventory_delta", item="铜哨", delta=1)]},
        state=state,
    )
    whistles = [item for item in result.resources.inventory if item.name == "铜哨"]
    assert len(whistles) == 2
    assert whistles[0].description == "刻有闪金镇徽记，吹两短一长可唤巡逻镇卫。"
    assert whistles[0].source_event_id == "evt_mine"
    assert whistles[1].description is None and whistles[1].quantity == 1

    # Removing decrements the plain item first, then falls back to the described item.
    after_first_drop, _ = _update(
        {"operations": [_operation("op1", "inventory_delta", item="铜哨", delta=-1)]},
        state=result,
    )
    remaining = [item for item in after_first_drop.resources.inventory if item.name == "铜哨"]
    assert len(remaining) == 1 and remaining[0].description is not None

    after_second_drop, _ = _update(
        {"operations": [_operation("op1", "inventory_delta", item="铜哨", delta=-1)]},
        state=after_first_drop,
    )
    assert [item for item in after_second_drop.resources.inventory if item.name == "铜哨"] == []

    # Cross-entry deduction: 1 plain + 2 special, removing 2 consumes plain first then 1 special.
    mixed_state = _state()
    add_described_inventory_item(
        mixed_state,
        name="治疗药剂",
        quantity=2,
        description="炼金师特调，饮用后立即止血。",
        source_event_id="evt_mine",
    )
    mixed_state, _ = _update(
        {"operations": [_operation("op1", "inventory_delta", item="治疗药剂", delta=1)]},
        state=mixed_state,
    )
    after_cross_drop, _ = _update(
        {"operations": [_operation("op1", "inventory_delta", item="治疗药剂", delta=-2)]},
        state=mixed_state,
    )
    potions = [item for item in after_cross_drop.resources.inventory if item.name == "治疗药剂"]
    assert len(potions) == 1
    assert potions[0].quantity == 1
    assert potions[0].description == "炼金师特调，饮用后立即止血。"




class _CancellingGateway:
    def run(self, **_kwargs):
        raise CancelledError("user cancelled state update")


class _FailingGateway:
    def run(self, **_kwargs):
        raise LLMProviderError("provider down")


def test_cancellation_is_never_swallowed():
    updater = StateUpdater(_CancellingGateway())

    with pytest.raises(CancelledError):
        updater.update(
            _state(),
            core_memory=CoreMemory(items=[]),
            paragraph_texts=_paragraphs(),
        )

    assert updater.last_warnings == []


def test_provider_error_propagates():
    updater = StateUpdater(_FailingGateway())

    with pytest.raises(LLMProviderError):
        updater.update(
            _state(),
            core_memory=CoreMemory(items=[]),
            paragraph_texts=_paragraphs(),
        )












def test_frame_paragraph_evidence_applies_location():
    state = _state()
    response = {
        "decision": "正文段落证据支持地点变更。",
        "frame": _frame(
            final_location="城门",
            evidence_paragraph_ids=["turn_1_p001"],
        ),
        "operations": [],
    }
    mock = MockLLM()
    mock.set_responses([json.dumps(response, ensure_ascii=False)])
    updater = StateUpdater(mock.build_gateway())
    result = updater.update(
        state,
        core_memory=CoreMemory(items=[]),
        paragraph_texts={"turn_1_p001": "主角离开酒馆前往城门。"},
    )

    assert result.scene.location == "城门"
    assert result.scene.scene_id == "scene_010"




class _CountingProvider(MockProvider):
    def __init__(self, responses=None):
        super().__init__()
        if responses is not None:
            self.set_responses(responses)
        self.calls = 0

    def generate(self, *args, **kwargs):
        self.calls += 1
        return super().generate(*args, **kwargs)


def _gateway(provider):
    return LLMGateway(
        provider=provider,
        prompt_loader=MockLLM().prompt_loader,
        tracer=NullTraceLogger(),
    )


def test_model_schema_lists_only_current_resolution_operations():
    schema = json.loads(schema_json(StateResolutionOutput))
    operations = schema["properties"]["operations"]
    assert set(operations["items"]["discriminator"]["mapping"]) == {
        "player_visible_status_change", "inventory_delta", "money_delta",
        "fixed_asset_add", "fixed_asset_remove",
    }


def test_out_of_scope_model_operations_are_dropped_without_retry():
    response = {
        "decision": "定格人物去留和记录玩家伤势。",
        "frame": _frame(
            active_present_npcs=["米莉", "杰克"],
            evidence_paragraph_ids=["turn_1_p001"],
        ),
        "operations": [
            _operation("op1", "participant_add", name="路人"),
            _operation("op2", "temporary_asset_add", asset="临时通行证"),
            _operation("op3", "temporary_asset_remove", asset="借用许可"),
            _operation("op4", "player_visible_status_change", visible_status="前臂擦伤"),
        ],
    }
    provider = _CountingProvider([json.dumps(response, ensure_ascii=False)])
    updater = StateUpdater(_gateway(provider))

    result = updater.update(
        _state(),
        core_memory=CoreMemory(items=[]),
        paragraph_texts=_paragraphs(),
    )

    assert provider.calls == 1
    assert result.scene.participant_names == ["主角", "米莉", "杰克"]
    assert result.player.visible_status == "前臂擦伤"
    assert [(warning.operation_id, warning.code) for warning in updater.last_warnings] == [
        ("op1", "state_update_operation_compiled_by_frame"),
        ("op2", "state_update_operation_retired"),
        ("op3", "state_update_operation_retired"),
    ]


def _structural_error_operation(operation_id: str) -> dict:
    return {
        "operation_id": operation_id,
        "reason": "缺少 type，属于结构错误。",
        "evidence_paragraph_ids": ["turn_1_p001"],
    }


def test_salvage_uses_second_attempt_valid_subset_only():
    first = {
        "decision": "第一次有合法与非法操作。",
        "frame": _frame(),
        "operations": [
            _operation("op1", "money_delta", delta=1),
            _structural_error_operation("op2"),
        ],
    }
    second = {
        "decision": "第二次只保留合法操作。",
        "frame": _frame(),
        "operations": [
            _operation("op3", "money_delta", delta=5),
            _structural_error_operation("op4"),
        ],
    }
    mock = MockLLM()
    mock.set_responses([
        json.dumps(first, ensure_ascii=False),
        json.dumps(second, ensure_ascii=False),
    ])
    updater = StateUpdater(mock.build_gateway())

    result = updater.update(
        _state(),
        core_memory=CoreMemory(items=[]),
        paragraph_texts=_paragraphs(),
    )

    assert result.scene.location == "酒馆"
    assert result.resources.money == 25
    assert [op.operation_id for op in updater.last_change_set.operations] == ["op3"]
    assert updater.last_warnings[-1].code == "state_update_operation_dropped"
    assert updater.last_warnings[-1].operation_id == "op4"
























def test_over_limit_operations_preserve_first_thirty_valid_ops():
    response = {
        "decision": "超过 30 项。",
        "operations": [
            _operation(f"op{i}", "money_delta", delta=1)
            for i in range(1, 32)
        ],
    }
    mock = MockLLM()
    mock.set_responses([json.dumps(response, ensure_ascii=False)])
    updater = StateUpdater(mock.build_gateway())

    result = updater.update(
        _state(),
        core_memory=CoreMemory(items=[]),
        paragraph_texts=_paragraphs(),
    )

    assert result.resources.money == 50
    assert len(updater.last_change_set.operations) == 30
    assert any(
        warning.code == "state_update_operations_truncated"
        and warning.operation_id == "operations"
        for warning in updater.last_warnings
    )


def test_frame_and_llm_operations_have_no_combined_cap():
    result, changes = _update(
        {
            "frame": _frame(
                active_present_npcs=[f"npc{i:02d}" for i in range(1, 32)],
                evidence_paragraph_ids=["turn_1_p001"],
            ),
            "operations": [
                _operation(f"op{i}", "money_delta", delta=1)
                for i in range(1, 31)
            ],
        }
    )

    assert len(changes.operations) == 61
    assert len(result.scene.participants) == 33
    assert result.resources.money == 50
