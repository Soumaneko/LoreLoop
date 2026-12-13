from app.tests.factories.stores import open_world_setting_store

import pytest
from pydantic import ValidationError

from app.domain.core_memory import CoreMemory, CoreMemoryItem
from app.domain.world_setting import SettingCreateOutput, WorldSetting, WorldSettingCreator


def _setting(**updates) -> WorldSetting:
    data = {
        "kind": "faction",
        "name": "听潮院",
        "summary": "沿海城镇间共享航路情报的松散组织。",
        "public_facts": ["成员多为船主与领航员。"],
        "hidden_facts": ["核心议事人刻意隐瞒一条废弃航道。"],
        "created_turn": 3,
    }
    data.update(updates)
    return WorldSetting(**data)


class _Gateway:
    def __init__(self, response: dict):
        self.response = response
        self.calls = []

    def run(self, **kwargs):
        self.calls.append(kwargs)
        if "on_attempt_start" in kwargs and kwargs["on_attempt_start"] is not None:
            kwargs["on_attempt_start"](1)
        result = kwargs["output_schema"].model_validate(self.response)
        if "output_validator" in kwargs and kwargs["output_validator"] is not None:
            kwargs["output_validator"](result)
        return result


def test_setting_reference_view_omits_facts():
    setting = _setting()
    assert setting.reference_view() == {
        "setting_id": setting.setting_id,
        "kind": setting.kind,
        "name": setting.name,
        "summary": setting.summary,
    }


def test_setting_dedup_view_omits_id_and_facts():
    setting = _setting()
    assert setting.dedup_view() == {
        "kind": setting.kind,
        "name": setting.name,
        "summary": setting.summary,
    }


def test_static_setting_store_round_trip_and_rejects_duplicate_name():
    store = open_world_setting_store()
    setting = _setting()
    store.save(setting)

    assert store.get_by_id(setting.setting_id) == setting
    with pytest.raises(ValueError, match="already exists"):
        store.save(_setting(name=" 听 潮院 "))
    store.close()


@pytest.mark.parametrize(("second_name", "related_ids", "error"), [
    (" 北港 ", [], "already exists"),
    ("南港", ["setting_missing"], "unknown related setting IDs: setting_missing"),
], ids=["name_collision", "missing_related_setting"])
def test_setting_store_save_many_rolls_back_entire_batch(second_name, related_ids, error):
    store = open_world_setting_store()
    existing = _setting()
    store.save(existing)
    first = _setting(name="北港", kind="location")
    second = _setting(name=second_name, kind="lore", related_setting_ids=related_ids)

    with pytest.raises(ValueError, match=error):
        store.save_many([first, second])

    assert store.list_all() == [existing]
    store.close()


def test_setting_store_record_mention_increments_hit_count():
    store = open_world_setting_store()
    setting = _setting()
    store.save(setting)

    assert store.get_by_id(setting.setting_id).hit_count == 0
    assert store.record_mention(setting.setting_id) is True
    assert store.record_mention(setting.setting_id) is True
    assert store.get_by_id(setting.setting_id).hit_count == 2
    assert store.record_mention("setting_missing") is False
    store.close()


def test_setting_store_requires_existing_explicit_relations():
    store = open_world_setting_store()
    with pytest.raises(ValueError, match="unknown related"):
        store.save(_setting(related_setting_ids=["setting_missing"]))
    store.close()


def test_creator_freely_builds_complete_setting_from_limited_guidance():
    gateway = _Gateway({
        "name": "听潮院",
        "summary": "沿海城镇间共享航路情报的松散组织。",
        "public_facts": ["成员多为船主与领航员。", "每月举办集市。", "主事每年轮换。"],
        "hidden_facts": ["核心议事人刻意隐瞒一条废弃航道。", "潮汐账册里存有古代海图。"],
    })
    core_memory = CoreMemory(items=[CoreMemoryItem(
        id="world",
        kind="world_invariant",
        strength="hard_constraint",
        source="player",
        content="这是一个以航海贸易为主的人类世界。",
    )])

    setting = WorldSettingCreator(gateway).create(
        kind="faction",
        guidance="创建一个调查异常航迹的组织",
        core_memory=core_memory,
        existing_settings=[_setting(name="潮讯社"), _setting(name="远帆会")],
        turn_index=3,
    )

    assert setting.name == "听潮院"
    assert setting.kind == "faction"
    assert (
        gateway.calls[0]["input_data"]["guidance"]
        == "创建一个调查异常航迹的组织"
    )
    existing_json = gateway.calls[0]["input_data"]["existing_settings_json"]
    assert "潮讯社" in existing_json
    assert "远帆会" in existing_json
    assert "public_facts" not in existing_json
    assert "hidden_facts" not in existing_json


def _premise_core_memory() -> CoreMemory:
    return CoreMemory(items=[
        CoreMemoryItem(
            id="core_world_identity",
            kind="world_invariant",
            strength="hard_constraint",
            source="player",
            content="当前世界名为「大乾江湖」，世界风格为：武侠\n能力体系为：武学",
        ),
        CoreMemoryItem(
            id="core_player_identity",
            kind="protagonist_invariant",
            strength="hard_constraint",
            source="player",
            content="主角是顾平生，男性，21岁。",
        ),
        CoreMemoryItem(
            id="core_player_abilities",
            kind="ability_rule",
            strength="hard_constraint",
            source="player",
            content="主角的特殊能力：\n- 执念拓印：应承未了心愿即立因果契约",
        ),
        CoreMemoryItem(
            id="core_story_expectation",
            kind="narrative_preference",
            strength="strong_preference",
            source="player",
            content="玩家期望：以了愿客的身份浪迹天涯，白嫖天下绝学。",
        ),
        CoreMemoryItem(
            id="core_public_power_baseline",
            kind="ability_rule",
            strength="hard_constraint",
            source="campaign_setup",
            content="公开力量来源：武学\n社会普及率：较为常见",
        ),
    ])


def _open_foundation():
    from app.domain.opening_foundation import OpeningFoundation

    return OpeningFoundation.model_validate({
        "version": 1,
        "starting_location": {
            "name": "临江渡口",
            "description": "大乾东南水路要冲。",
        },
        "protagonist_opening_situation": "顾平生在酒楼落座。",
        "initial_resources": {
            "inventory": [],
            "money": 10,
            "fixed_assets": [],
        },
    })


def test_world_setting_creator_receives_only_world_premise():
    gateway = _Gateway({
        "name": "临江渡口",
        "summary": "大乾东南水路枢纽。",
        "public_facts": ["码头由漕帮管理。", "货船日落停靠。", "周围遍布盐田。"],
        "hidden_facts": ["河底有古船。", "漕帮仓库遭潮水侵蚀。"],
    })

    WorldSettingCreator(gateway).create(
        kind="location",
        guidance="临江渡口——水路枢纽",
        core_memory=_premise_core_memory(),
        existing_settings=[],
        turn_index=0,
    )

    sent = gateway.calls[0]["input_data"]["core_memory_json"]
    assert "顾平生" not in sent
    assert "执念拓印" not in sent
    assert "了愿客" not in sent
    assert "大乾江湖" in sent
    assert "公开力量来源" in sent


def test_opening_setting_agent_receives_only_world_premise():
    from app.domain.opening_setting import OpeningSettingAgent

    gateway = _Gateway({
        "specs": [
            {"kind": "faction", "setting_description": "掌控商路的商会。"},
            {"kind": "location", "setting_description": "一座贸易港。"},
        ],
    })

    OpeningSettingAgent(gateway).generate(
        foundation=_open_foundation(),
        core_memory=_premise_core_memory(),
    )

    sent = gateway.calls[0]["input_data"]["core_memory_json"]
    assert "顾平生" not in sent
    assert "执念拓印" not in sent
    assert "了愿客" not in sent
    assert "大乾江湖" in sent
    assert "公开力量来源" in sent


def test_setting_requires_concrete_non_overlapping_facts():
    with pytest.raises(ValidationError):
        SettingCreateOutput(name="空壳", summary="没有事实。")
    with pytest.raises(ValidationError):
        SettingCreateOutput(
            name="冲突",
            summary="事实冲突。",
            public_facts=["同一事实", "乙", "丙"],
            hidden_facts=["同一事实", "丁"],
        )


def test_setting_appears_in_text_strips_surrounding_whitespace():
    from app.domain.world_setting.schemas import setting_appears_in_text

    folded = "莱尔走进灰烬图书馆。".casefold()
    assert setting_appears_in_text("灰烬图书馆", folded) is True
    assert setting_appears_in_text("  灰烬图书馆  ", folded) is True


def test_setting_appears_in_text_single_char_and_empty_boundaries():
    from app.domain.world_setting.schemas import setting_appears_in_text

    folded = "知道大道说道。".casefold()
    assert setting_appears_in_text("道", folded) is False
    assert setting_appears_in_text("大道", folded) is True
    assert setting_appears_in_text("", folded) is False
    assert setting_appears_in_text("不存在", folded) is False


def test_setting_appears_in_text_preserves_unicode_single_char_rule():
    from app.domain.world_setting.schemas import setting_appears_in_text

    folded = "正午的太阳把桥影投在河面上。".casefold()
    assert setting_appears_in_text("ß", "大桥下出现 SS 字样。".casefold()) is False
    assert setting_appears_in_text("ss", "大桥下出现 SS 字样。".casefold()) is True
    assert setting_appears_in_text("道", "知道大道说道。".casefold()) is False


def test_setting_aliases_normalize_and_round_trip_through_store():
    setting = _setting(aliases=[" 暴风城 ", "听潮院", "暴风城", "", " 闪金镇 "])
    assert setting.aliases == ["暴风城", "闪金镇"]

    store = open_world_setting_store()
    store.save(setting)

    loaded = store.get_by_id(setting.setting_id)
    assert loaded == setting
    assert loaded.aliases == ["暴风城", "闪金镇"]
    store.close()


@pytest.mark.parametrize("aliases", ["旧书库", [23]])
def test_setting_aliases_require_a_list_of_strings(aliases):
    with pytest.raises(ValueError, match="aliases"):
        _setting(aliases=aliases)


def test_setting_aliases_default_to_empty_for_legacy_payloads():
    setting = WorldSetting.model_validate({
        "kind": "location",
        "name": "暴风王国",
        "summary": "东部王国的王城。",
        "public_facts": ["王城由石墙环绕。"],
        "created_turn": 0,
    })
    assert setting.aliases == []


def test_setting_matches_text_uses_stripped_name_and_aliases():
    from app.domain.world_setting.schemas import (
        setting_match_terms,
        setting_matches_text,
    )

    setting = _setting(
        name="暴风王国",
        aliases=["暴风城", " 闪金镇 ", "城"],
    )
    assert setting_match_terms(setting) == ["暴风王国", "暴风城", "闪金镇"]
    assert setting_matches_text(setting, "旅人从暴风城前往闪金镇。".casefold()) is True
    assert setting_matches_text(setting, "王城守卫拦住了旅人。".casefold()) is False
    assert setting_matches_text(setting, "进城的人很多。".casefold()) is False


def test_setting_public_view_exposes_aliases_without_hidden_facts():
    setting = _setting(aliases=["暴风城"])

    view = setting.public_view()

    assert view["aliases"] == ["暴风城"]
    assert view["public_facts"] == setting.public_facts
    assert "hidden_facts" not in view
    assert "aliases" not in setting.director_view()


@pytest.mark.parametrize("count,direction,kind", [
    (1, "横向关联", "faction"), (2, "向外拓展", "location"),
    (3, "纵向深化", "faction"), (4, "横向关联", "location"),
    (5, "向外拓展", "faction"), (6, "纵向深化", "location"),
])
def test_replenishment_rotates_by_total_and_isolates_context(count, direction, kind):
    import json
    from app.domain.scene_summary.schemas import SceneSummary
    from app.domain.world_setting.replenishment import replenishment_inputs
    from app.tests.factories.director import make_current_state, make_event, replenishment_output

    settings = [_setting(name=f"码头{i}", hidden_facts=[]) for i in range(count)]
    settings[0].hidden_facts = ["不能出现在补货输入中的秘密"]
    state = make_current_state()
    gateway = _Gateway(replenishment_output(related_setting_ids=[settings[0].setting_id]))
    inputs = replenishment_inputs(
        settings=settings, events=[make_event()], strategy="threshold", turn_index=4,
        current_state=state, user_input="调查码头0",
        summaries=[SceneSummary(content="刚刚确认的摘要", level=1, turn_start=4, turn_end=4)],
    )
    result = WorldSettingCreator(gateway).replenish(
        core_memory=_premise_core_memory(), existing_settings=settings, turn_index=4, **inputs,
    )
    assert result.kind == kind and result.related_setting_ids == [settings[0].setting_id]
    data = gateway.calls[0]["input_data"]
    assert data["kind"] == kind and data["growth_direction_rule"].startswith(direction)
    assert "了愿客" in data["core_memory_json"]
    assert "顾平生" not in data["core_memory_json"] and "执念拓印" not in data["core_memory_json"]
    assert "不能出现在补货输入中的秘密" not in str(data)
    assert json.loads(data["existing_settings_json"]) == [s.reference_view() for s in settings]
    context = json.loads(data["growth_context"])
    if direction == "向外拓展":
        assert context == {"location": state.scene.location}
        return
    assert context["current_state"]["scene"]["location"] == state.scene.location
    assert context["recent_summaries"][0]["content"] == "刚刚确认的摘要"
    assert context["recent_events"][0]["title"] == "无灯船"
    if direction == "纵向深化":
        assert context["anchor_setting"] == {
            **settings[0].reference_view(), "public_facts": settings[0].public_facts,
        }
    else:
        assert "anchor_setting" not in context


@pytest.mark.parametrize("invalid", [
    {"public_facts": ["甲", "乙"]}, {"hidden_facts": ["甲"]},
    {"related_setting_ids": ["missing"]}, {"related_setting_ids": ["s", "s"]},
    {"name": "听 潮院"},
])
def test_replenishment_retries_invalid_output_before_truncating_soft_text(invalid):
    import json
    from app.core.llm import MockLLM
    from app.tests.factories.director import replenishment_output

    mock = MockLLM()
    mock.set_responses([
        json.dumps(replenishment_output(**invalid), ensure_ascii=False),
        json.dumps(replenishment_output(summary="长" * 101), ensure_ascii=False),
    ])
    creator = WorldSettingCreator(mock.build_gateway())
    result = creator.replenish(
        core_memory=_premise_core_memory(), existing_settings=[_setting(setting_id="s")],
        turn_index=4, growth_direction_rule="横向关联", growth_context={},
    )
    assert result.summary == "长" * 100
    assert creator.last_warnings == ["summary truncated to 100"]
