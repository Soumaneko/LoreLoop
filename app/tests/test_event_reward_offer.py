from __future__ import annotations

from contextlib import closing
import sqlite3

import pytest
from pydantic import ValidationError

from app.api import choose_event_reward
from app.core.client_error import ClientValidationError
from app.core.diagnostics import DiagnosticLogger
from app.core.llm.errors import LLMOutputParseError
from app.domain.core_memory import CampaignSetupProposal, CoreMemory, InitConfig
from app.domain.current_state import (
    CurrentState,
    PlayerState,
    ResourcesState,
    SceneState,
)
from app.domain.director.schemas import (
    DirectorSkillExecution,
    DirectorSkillExecutionBatch,
)
from app.domain.director_event.reward_creator import EventRewardOutputWire
from app.domain.director_event.rewards import EventRewardOffer, EventRewardOption
from app.graph.confirmation_nodes import director_event_reward_node
from app.runtime.campaign_migration import (
    ensure_campaign_database,
    validate_campaign_database,
)
from app.runtime.initialization import InitializationRecord
from app.runtime.paths import CampaignPaths
from app.runtime.player_state import load_player_state
from app.runtime.session import get_campaign_runtime
from app.runtime.turn_history import CampaignHistory
from app.runtime.uow import CampaignUnitOfWork
from app.tests.factories.director import make_event, make_review_node_state


def _sample_offer(*, event_id: str = "evt_mine", turn_index: int = 6) -> EventRewardOffer:
    return EventRewardOffer(
        event_id=event_id,
        event_title="法戈第矿洞危机",
        turn_index=turn_index,
        options=[
            EventRewardOption(
                option_id="opt_whistle",
                kind="item",
                title="镇卫铜哨",
                provenance="杜汉认可矿洞侦察报告后解下随身联络哨赠予主角。",
                epilogue_text="杜汉合上账册，顺手解下腰间那枚磨得发亮的铜哨推到你手边：“往后在林子里撞见麻烦，吹两短一长，附近巡逻的弟兄听见就会赶过去。”你将铜哨收进怀里。",
                item_name="镇卫铜哨",
                quantity=1,
                description="刻有闪金镇徽记，吹两短一长可唤附近巡逻镇卫，但会暴露持哨人与闪金镇的往来。",
            ),
            EventRewardOption(
                option_id="opt_gold",
                kind="money",
                title="矿洞调查尾款",
                provenance="杜汉从镇库补齐剩余悬赏金币。",
                epilogue_text="杜汉拉开抽屉数出五枚沉甸甸的金币，连同结清凭证一并递给你：“这是镇上答应的尾款，矿洞这事总算有了交代。”你掂了掂钱袋收好。",
                amount=5,
                unit="金币",
            ),
        ],
    )


def test_event_reward_offer_lifecycle_and_legacy_migration(tmp_path):
    # Model invariants: item requires description; money forbids item fields.
    with pytest.raises(ValidationError):
        EventRewardOption(
            kind="item",
            title="缺描述",
            provenance="测试",
            epilogue_text="测试收尾剧情。",
            item_name="铁剑",
        )
    with pytest.raises(ValidationError):
        EventRewardOption(
            kind="money",
            title="混字段",
            provenance="测试",
            epilogue_text="测试收尾剧情。",
            amount=3,
            item_name="金币袋",
        )

    paths = CampaignPaths.from_data_dir(tmp_path / "save")
    assert ensure_campaign_database(paths) == "created"

    # Legacy save without event_reward_offers table auto-upgrades cleanly.
    with closing(sqlite3.connect(paths.campaign_db)) as conn, conn:
        conn.execute("DROP TABLE event_reward_offers")
        conn.execute("DELETE FROM schema_versions WHERE component='event_reward_offer'")

    validate_campaign_database(paths.campaign_db)
    assert ensure_campaign_database(paths) == "validated"

    offer = _sample_offer()
    with CampaignUnitOfWork(paths, write=True) as stores:
        with stores.transaction():
            stores.event_reward_offer.save(offer)
        assert [o.offer_id for o in stores.event_reward_offer.list_available()] == [offer.offer_id]
        chosen = offer.choose("opt_whistle")
        with pytest.raises(ValueError, match="already chosen"):
            chosen.choose("opt_gold")
        with stores.transaction():
            stores.event_reward_offer.save(chosen)
        assert stores.event_reward_offer.list_available() == []
        loaded = stores.event_reward_offer.get_by_event_id("evt_mine")
        assert loaded is not None
        assert loaded.status == "chosen"
        assert loaded.chosen_option_id == "opt_whistle"

    # Tampered index column is rejected on read.
    with closing(sqlite3.connect(paths.campaign_db)) as conn, conn:
        conn.execute("UPDATE event_reward_offers SET status='available' WHERE offer_id=?", (offer.offer_id,))
    with CampaignUnitOfWork(paths) as stores:
        with pytest.raises(RuntimeError, match="disagrees with its index"):
            stores.event_reward_offer.get_by_id(offer.offer_id)


def test_event_reward_offer_rolls_back_with_turn_snapshot_undo(tmp_path):
    paths = CampaignPaths.from_data_dir(tmp_path / "save")
    ensure_campaign_database(paths)
    history = CampaignHistory(paths.data_dir)
    history.save_pending(
        turn_id="turn-6",
        kind="turn",
        group_id="group-6",
        turn_index=6,
        payload={"turn_id": "turn-6"},
    )
    history.begin_confirmation("turn-6", write_db=True, scene_text=None)
    offer = _sample_offer(turn_index=6)
    with CampaignUnitOfWork(paths, write=True) as stores:
        with stores.transaction():
            stores.event_reward_offer.save(offer)
    with history._campaign_connect() as campaign:
        campaign.execute("BEGIN")
        history.record_confirmation(campaign, "turn-6", scene_text="矿洞调查结案。")
    history.complete_confirmation("turn-6", "group-6")

    with CampaignUnitOfWork(paths) as stores:
        assert len(stores.event_reward_offer.list_available()) == 1

    history.undo()
    with CampaignUnitOfWork(paths) as stores:
        assert stores.event_reward_offer.list_all() == []

    history.redo()
    with CampaignUnitOfWork(paths) as stores:
        restored = stores.event_reward_offer.list_available()
        assert len(restored) == 1 and restored[0].offer_id == offer.offer_id


class _RewardGateway:
    def __init__(self, *, fail: bool = False):
        self.fail = fail
        self.tasks: list[str] = []

    def set_trace_context(self, **_kwargs):
        return None

    def run(self, **kwargs):
        self.tasks.append(kwargs["task"])
        if self.fail:
            raise LLMOutputParseError("model unavailable")
        return EventRewardOutputWire.model_validate({
            "items": [
                {
                    "name": "镇卫铜哨",
                    "quantity": 1,
                    "description": "刻有闪金镇徽记，吹两短一长可唤附近巡逻镇卫。",
                    "provenance": "杜汉认可矿洞侦察报告后赠予。",
                    "epilogue_text": "杜汉把铜哨推到主角手边。",
                },
                {
                    "name": "矿道钥匙",
                    "quantity": 1,
                    "description": "能打开矿洞侧门的旧钥匙。",
                    "provenance": "矿洞监工交出的备用钥匙。",
                    "epilogue_text": "监工交出钥匙后让开了路。",
                },
            ],
            "money": {
                "amount": 5,
                "provenance": "杜汉从镇库补齐悬赏尾款。",
                "epilogue_text": "杜汉数出五枚金币递给主角。",
            },
        })


def _resolved_event(stores, *, title: str, start_stage: str = "active"):
    event = make_event(title=title, stage=start_stage)
    stores.director_event.save(event)
    stores.director_event.resolve_event(
        event.event_id,
        turn_index=6,
        resolved_reason="矿洞调查结案。",
    )
    return event


def _reward_node_state(stores, gateway, executions, *, diagnostics=None):
    state = make_review_node_state(stores, gateway, turn_index=6)
    state["director_executions"] = DirectorSkillExecutionBatch(
        executions=executions
    )
    state["selection_summaries"] = []
    if diagnostics is not None:
        state["runtime_services"].diagnostics = diagnostics
    return state


def _maintain_event_execution(event_id: str, *, stage_before: str, stage_after: str):
    return DirectorSkillExecution(
        request_id=f"req-{event_id}",
        skill="maintain_event",
        output={
            "event_id": event_id,
            "stage_before": stage_before,
            "stage_after": stage_after,
        },
    )


def test_director_event_reward_node_triggers_only_on_active_resolve_and_isolates_failure(
    tmp_path,
):
    paths = CampaignPaths.from_data_dir(tmp_path / "save")
    stores = CampaignUnitOfWork(paths, write=True)
    active = _resolved_event(stores, title="矿洞危机", start_stage="active")
    staged = _resolved_event(stores, title="山道封锁", start_stage="staged")

    gateway = _RewardGateway()
    update = director_event_reward_node(_reward_node_state(
        stores,
        gateway,
        [_maintain_event_execution(
            active.event_id, stage_before="active", stage_after="resolved",
        )],
    ))

    assert gateway.tasks == ["director_event_reward"]
    assert update["events"][0]["step"] == "director_event_reward_created"
    offer = stores.event_reward_offer.get_by_event_id(active.event_id)
    assert offer is not None and offer.status == "available"
    assert stores.event_reward_offer.get_by_event_id(staged.event_id) is None

    staged_update = director_event_reward_node(_reward_node_state(
        stores,
        gateway,
        [_maintain_event_execution(
            staged.event_id, stage_before="staged", stage_after="resolved",
        )],
    ))
    assert staged_update == {}
    assert gateway.tasks == ["director_event_reward"]
    assert stores.event_reward_offer.get_by_event_id(staged.event_id) is None

    failing = _resolved_event(stores, title="风暴将至", start_stage="active")
    diagnostics = DiagnosticLogger(tmp_path / "diagnostics.jsonl")
    failing_gateway = _RewardGateway(fail=True)
    failure_update = director_event_reward_node(_reward_node_state(
        stores,
        failing_gateway,
        [_maintain_event_execution(
            failing.event_id, stage_before="active", stage_after="resolved",
        )],
        diagnostics=diagnostics,
    ))

    assert failing_gateway.tasks == ["director_event_reward"]
    assert failure_update["events"] == [{
        "step": "director_event_reward_failed",
        "data": {"event_id": failing.event_id},
    }]
    assert stores.event_reward_offer.get_by_event_id(failing.event_id) is None
    assert stores.director_event.get_by_id(failing.event_id).stage == "resolved"
    warnings = diagnostics.read(severity="warning", trace_id="confirmation-director")
    assert [entry["code"] for entry in warnings] == ["director_event_reward_failed"]


def _completed_initialization() -> InitializationRecord:
    core_memory = CoreMemory(items=[])
    return InitializationRecord(
        phase="completed",
        fingerprint="reward-test",
        config=InitConfig(
            world_name="测试世界",
            world_style="奇幻",
            ability_system="魔法",
            protagonist_name="主角",
            story_expectation="探索世界。",
        ),
        campaign_setup=CampaignSetupProposal(
            currency_unit="金币",
            public_power_baseline={
                "source": "魔法",
                "prevalence": "少数人掌握",
                "learning_difficulty": "困难",
                "limitation": "不能复活死者。",
            },
            peoples_and_beings=["人类"],
            major_world_conflicts=["边境冲突持续。"],
            dominant_powers=["北方帝国"],
            civilization_baseline="以冷兵器和手工业为主。",
        ),
        core_memory=core_memory,
    )


def test_choose_event_reward_api_updates_resources_and_is_idempotent(campaign_runtime):
    runtime = get_campaign_runtime()
    runtime.stores.core_memory.save(CoreMemory(items=[]))
    runtime.initialization.save(_completed_initialization())
    runtime.stores.current_state.save(CurrentState(
        scene=SceneState(scene_id="scene_6", location="闪金镇"),
        player=PlayerState(name="主角"),
        resources=ResourcesState(money=None, money_unit=None),
    ))

    item_offer = _sample_offer(event_id="evt_mine")
    money_offer = _sample_offer(event_id="evt_gold")
    skip_offer = _sample_offer(event_id="evt_skip")
    for offer in (item_offer, money_offer, skip_offer):
        runtime.stores.event_reward_offer.save(offer)
    item_option = next(o for o in item_offer.options if o.kind == "item")
    money_option = next(o for o in money_offer.options if o.kind == "money")

    cards = load_player_state()["event_reward_offers"]
    card = next(c for c in cards if c["offer_id"] == item_offer.offer_id)
    assert card["status"] == "available"
    assert set(card) == {
        "offer_id", "event_id", "event_title", "turn_index", "status", "options",
    }
    assert "epilogue_text" not in str(card)
    assert set(card["options"][0]) == {
        "option_id", "kind", "title", "provenance", "item_name",
        "quantity", "description", "amount", "unit",
    }

    # Choosing a reward is blocked while a pending turn awaits confirmation.
    from app.tests.factories.domains import make_pending_turn

    runtime.pending_turns.add(make_pending_turn(turn_id="turn-pending-7", turn_index=7))
    with pytest.raises(ClientValidationError, match="待确认"):
        choose_event_reward(
            offer_id=item_offer.offer_id,
            option_id=item_option.option_id,
        )
    assert runtime.stores.event_reward_offer.get_by_id(item_offer.offer_id).status == "available"
    runtime.pending_turns.clear()

    chosen = choose_event_reward(
        offer_id=item_offer.offer_id,
        option_id=item_option.option_id,
    )
    assert chosen["status"] == "chosen"
    assert chosen["epilogue_text"] == item_option.epilogue_text
    assert chosen["chosen_option"]["option_id"] == item_option.option_id
    [item] = runtime.stores.current_state.load().resources.inventory
    assert item.name == item_option.item_name
    assert item.quantity == 1
    assert item.description == item_option.description
    assert item.source_event_id == item_offer.event_id

    with pytest.raises(ClientValidationError, match="已经处理过"):
        choose_event_reward(
            offer_id=item_offer.offer_id,
            option_id=item_option.option_id,
        )

    money_result = choose_event_reward(
        offer_id=money_offer.offer_id,
        option_id=money_option.option_id,
    )
    assert money_result["resources"]["money"] == money_option.amount
    assert money_result["resources"]["money_unit"] == money_option.unit

    skipped = choose_event_reward(offer_id=skip_offer.offer_id)
    assert skipped["status"] == "skipped"
    assert skipped["chosen_option"] is None
    assert skipped["epilogue_text"] is None
    assert skipped["resources"]["money"] == money_option.amount
    assert runtime.stores.event_reward_offer.list_available() == []
    assert load_player_state()["event_reward_offers"] == []


def test_event_reward_creator_truncates_extra_items_and_rejects_inventory_duplicates(tmp_path):
    from app.domain.current_state.schemas import InventoryItem
    from app.domain.director_event.reward_creator import (
        EventRewardCreator,
        EventRewardOutputWire,
        ItemRewardWire,
        MoneyRewardWire,
    )

    class _StubGateway:
        def __init__(self, raw_payload: dict):
            self.raw_payload = raw_payload
            self.calls = 0
            self.last_schema: dict | None = None

        def run(self, *, input_data, output_schema, output_validator=None, **_kwargs):
            import json
            self.calls += 1
            self.last_schema = json.loads(input_data["output_schema_json"])
            parsed = output_schema.model_validate(self.raw_payload)
            if output_validator is not None:
                output_validator(parsed)
            return parsed

    paths = CampaignPaths.from_data_dir(tmp_path / "save")
    stores = CampaignUnitOfWork(paths, write=True)
    event = _resolved_event(stores, title="矿洞危机", start_stage="active")
    state = CurrentState(
        scene=SceneState(scene_id="scene_6", location="闪金镇"),
        player=PlayerState(name="主角"),
        resources=ResourcesState(
            money=20,
            money_unit="金币",
            inventory=[InventoryItem(name="旧铁剑", quantity=1)],
        ),
    )

    def _item(name: str) -> dict:
        return ItemRewardWire(
            name=name,
            quantity=1,
            description="具体用途与限制。",
            provenance="来自本次经历。",
            epilogue_text="你在事后收下了这件物品。",
        ).model_dump()

    money = MoneyRewardWire(
        amount=4,
        provenance="额外酬谢。",
        epilogue_text="你收下了四枚金币。",
    ).model_dump()

    # 3 items + 1 money: model sees strict minItems=2/maxItems=2, while wire parser
    # truncates before item validation so even a malformed 3rd item does not trigger retry.
    gw_extra = _StubGateway({
        "items": [_item("哨兵铜哨"), _item("焦油火绒盒"), {"name": "残缺的第三项"}],
        "money": money,
    })
    offer = EventRewardCreator(gw_extra).create(
        core_memory=CoreMemory(items=[]),
        current_state=state,
        event=event,
        scene_text="矿洞调查结束。",
        recent_summaries=[],
        turn_index=6,
    )
    assert gw_extra.calls == 1
    items_schema = gw_extra.last_schema["properties"]["items"]
    assert items_schema["minItems"] == 2 and items_schema["maxItems"] == 2
    assert [o.title for o in offer.options if o.kind == "item"] == ["哨兵铜哨", "焦油火绒盒"]
    assert [o.amount for o in offer.options if o.kind == "money"] == [4]

    # One of the kept 2 items duplicates an existing inventory item -> validator rejects.
    gw_dup = _StubGateway({
        "items": [_item("旧铁剑"), _item("焦油火绒盒")],
        "money": money,
    })
    with pytest.raises(ValueError, match="duplicates an existing inventory item"):
        EventRewardCreator(gw_dup).create(
            core_memory=CoreMemory(items=[]),
            current_state=state,
            event=event,
            scene_text="矿洞调查结束。",
            recent_summaries=[],
            turn_index=6,
        )
