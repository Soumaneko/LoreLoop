from app.domain.scene_writer.schemas import SceneWriterResult
from app.tests.factories.domains import make_pending_turn
import pytest

from types import SimpleNamespace
from app.debug_server import DebugHandler
from app.domain.core_memory import CampaignSetupProposal
from app.domain.core_memory import CoreMemory
from app.domain.core_memory import CoreMemoryItem
from app.domain.core_memory import InitConfig
from app.domain.current_state import CurrentState
from app.domain.current_state import PlayerState
from app.domain.current_state import ResourcesState
from app.domain.current_state import SceneState
from app.domain.current_state import WorldClock
from app.domain.npc_profile.schemas import NPCProfile
from app.domain.world_setting.schemas import WorldSetting
from app.runtime.player_state import load_player_history
from app.runtime.player_state import load_player_state
from app.runtime.player_state import player_saves_payload
from app.runtime.initialization import InitializationRecord
from app.runtime.settings import save_composer_thinking
from app.runtime.session import get_campaign_runtime

from app.tests.factories.domains import (
    make_action_preview,
    make_player_resolution,
)


def test_player_state_is_allow_listed_and_restores_pending_content(campaign_runtime):
    runtime = get_campaign_runtime()
    core_memory = CoreMemory(items=[
        CoreMemoryItem(
            id="secret",
            kind="world_invariant",
            strength="hard_constraint",
            source="player",
            content="不可泄露",
        )
    ])
    runtime.stores.core_memory.save(core_memory)
    runtime.initialization.save(InitializationRecord(
        phase="completed",
        fingerprint="test-fingerprint",
        config=InitConfig(
            world_name="测试世界",
            world_style="奇幻",
            ability_system="魔法",
            protagonist_name="莱尔",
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
            peoples_and_beings=["人类", "精灵"],
            major_world_conflicts=["帝国扩张持续挤压边境诸国。"],
            dominant_powers=["北方帝国", "圣辉教会"],
            civilization_baseline="以马车、冷兵器和手工业为主。",
        ),
        core_memory=core_memory,
    ))
    with runtime.stores.current_state as store:
        store.save(CurrentState(
            scene=SceneState(
                scene_id="scene_7",
                location="老橡树镇",
                participants=[
                    "莱尔",
                    {
                        "name": "埃利奥",
                        "attitude_to_player": "表面友好，实际警惕",
                    },
                ],
            ),
            world_clock=WorldClock(day=4, phase="晚上"),
            player=PlayerState(name="莱尔"),
            resources=ResourcesState(money=17, money_unit="金币"),
        ))
    with runtime.stores.short_term as store:
        store.add_turn(
            "scene_7",
            6,
            "询问木偶的事。",
            "莱尔在图书馆找到了木偶师埃利奥。",
            "继续追问吗？",
            action_preview=make_action_preview(),
            player_resolution=make_player_resolution(),
            token_usage={
                "generation": {
                    "input_tokens": 120,
                    "output_tokens": 30,
                    "total_tokens": 150,
                },
                "confirmation": {
                    "input_tokens": 40,
                    "output_tokens": 10,
                    "total_tokens": 50,
                },
            },
        )
    with runtime.stores.npc_profile as store:
        store.upsert(NPCProfile(
            name="埃利奥",
            aliases=["木偶师", "莱尔"],
            role="流浪木偶师",
            hidden_secret="不应投影的 NPC 秘密",
            last_scene_summary="他在图书馆当众修好了木偶。",
            last_scene_turn=6,
        ))
    with runtime.stores.world_setting as store:
        store.save(WorldSetting(
            kind="location",
            name="图书馆",
            summary="一座石砌的公共图书馆。",
            public_facts=["登记读者可借阅。"],
            hidden_facts=["地下层保存未登记档案。"],
            created_turn=1,
        ))
    runtime.pending_turns.add(make_pending_turn(
        turn_id="turn-v1",
        group_id="group-1",
        version_index=1,
        turn_index=7,
        user_input="继续追问。",
        difficulty="普通",
        scene_result=SceneWriterResult(
            scene_text="埃利奥终于开口。",
            closing_prompt="你准备如何回应？",
        ),
        token_usage={
            "generation": {
                "input_tokens": 90,
                "output_tokens": 20,
                "total_tokens": 110,
            },
            "confirmation": None,
        },
    ))

    save_composer_thinking({"enabled": False})
    payload = load_player_state()

    assert set(payload) == {
        "save", "needs_init", "difficulty", "campaign", "history",
        "history_navigation", "history_pagination", "highlights", "pending",
        "history_controls", "action_preview", "dice_display",
        "canon_validation_enabled", "composer_thinking_enabled",
        "experience_mode", "initialization", "event_reward_offers",
    }
    assert payload["campaign"]["participants"] == ["莱尔", "埃利奥"]
    assert "attitude_to_player" not in str(payload["campaign"])
    assert "表面友好，实际警惕" not in str(payload)
    assert "暗中恐惧" not in str(payload)
    assert "不可泄露" not in str(payload)
    assert "流浪木偶师" in str(payload)
    assert "不应投影的 NPC 秘密" not in str(payload)
    assert {item["surface"] for item in payload["highlights"]} == {
        "木偶师", "埃利奥", "图书馆",
    }
    assert {item["kind"] for item in payload["highlights"]} == {"npc", "setting"}
    npc_highlight = next(
        item for item in payload["highlights"] if item["kind"] == "npc"
    )
    assert npc_highlight["profile"]["last_scene_summary"] == "他在图书馆当众修好了木偶。"
    assert npc_highlight["profile"]["last_scene_turn"] == 6
    setting_highlight = next(
        item for item in payload["highlights"] if item["kind"] == "setting"
    )
    assert setting_highlight["profile"]["setting_kind"] == "location"
    assert "地下层保存未登记档案。" not in str(payload)
    assert not any(
        item["surface"] == "莱尔"
        for item in payload["highlights"]
    )
    assert payload["pending"][0]["variants"][0]["closing_prompt"] == "你准备如何回应？"
    assert payload["pending"][0]["variants"][0]["token_usage"]["generation"][
        "total_tokens"
    ] == 110
    assert payload["action_preview"] == make_action_preview().model_dump(mode="json")
    assert payload["history"][0]["player_resolution"] == make_player_resolution().model_dump(mode="json")
    assert payload["history"][0]["token_usage"]["generation"]["total_tokens"] == 150
    assert payload["history"][0]["token_usage"]["confirmation"]["total_tokens"] == 50
    assert payload["history_navigation"] == [{
        "turn_index": 6,
        "user_input_excerpt": "询问木偶的事。",
    }]
    assert payload["dice_display"] == "outcome"
    assert payload["canon_validation_enabled"] is False
    assert payload["composer_thinking_enabled"] is False
    assert payload["experience_mode"] == "player"


def test_text_highlights_exclude_single_char_settings_and_prefer_npc_on_collision(campaign_runtime):
    from app.runtime.player_state import _project_text_highlights

    runtime = get_campaign_runtime()
    with runtime.stores.npc_profile as store:
        store.upsert(NPCProfile(
            name="商会",
            role="行商首领",
            transient_aliases={"扛着镐的矿工": 2},
        ))
    with runtime.stores.world_setting as store:
        setting_id = store.save(WorldSetting(
            kind="lore",
            name="道",
            aliases=["大道遗训", "法"],
            summary="修行之途。",
            public_facts=["道法自然。"],
            created_turn=1,
        ))
        store.save(WorldSetting(
            kind="faction",
            name="商会",
            summary="北境的商帮。",
            public_facts=["收取商税。"],
            created_turn=1,
        ))

    items = _project_text_highlights(
        runtime,
        texts=["扛着镐的矿工听说了商会的规矩，也听闻道法自然与大道遗训。"],
        player_name="莱尔",
    )

    surfaces = {item["surface"]: item for item in items}
    assert "道" not in surfaces
    assert "法" not in surfaces
    assert "扛着镐的矿工" not in surfaces
    assert surfaces["大道遗训"]["profile"]["setting_id"] == setting_id
    assert surfaces["商会"]["kind"] == "npc"
    assert not any(
        item["kind"] == "setting"
        for item in items
        if item["surface"] == "商会"
    )

    again = _project_text_highlights(
        runtime,
        texts=["扛着镐的矿工听说了商会的规矩，也听闻道法自然与大道遗训。"],
        player_name="莱尔",
    )
    assert [item["surface"] for item in again] == [item["surface"] for item in items]


def test_player_history_loads_five_turn_pages_oldest_to_newest(campaign_runtime):
    runtime = get_campaign_runtime()
    with runtime.stores.short_term as store:
        for turn_index in range(1, 13):
            store.add_turn(
                f"scene-{turn_index}",
                turn_index,
                f"行动 {turn_index}",
                f"正文 {turn_index}",
            )

    initial = load_player_state()
    assert [turn["turn_index"] for turn in initial["history"]] == [8, 9, 10, 11, 12]
    assert [item["turn_index"] for item in initial["history_navigation"]] == list(range(1, 13))
    assert initial["history_pagination"]["has_more"] is True

    previous = load_player_history(before_turn_index=8, limit=5)
    assert [turn["turn_index"] for turn in previous["history"]] == [3, 4, 5, 6, 7]
    assert previous["pagination"]["has_more"] is True

    oldest = load_player_history(before_turn_index=3, limit=5)
    assert [turn["turn_index"] for turn in oldest["history"]] == [1, 2]
    assert oldest["pagination"]["has_more"] is False


def test_player_history_navigation_normalizes_and_truncates_user_input(campaign_runtime):
    runtime = get_campaign_runtime()
    with runtime.stores.short_term as store:
        store.add_turn("opening", 0, "", "开场正文")
        store.add_turn(
            "scene-1",
            1,
            "  这是一个包含换行\n和   多余空白、并且长度明显超过导航摘要上限的玩家行动输入  ",
            "第一回合正文",
        )

    navigation = load_player_state()["history_navigation"]

    assert navigation == [
        {"turn_index": 0, "user_input_excerpt": ""},
        {
            "turn_index": 1,
            "user_input_excerpt": "这是一个包含换行 和 多余空白、并且长度明显超过导航摘要上限的…",
        },
    ]
    assert len(navigation[1]["user_input_excerpt"]) == 32


def test_player_history_navigation_preserves_sparse_turn_indexes(campaign_runtime):
    runtime = get_campaign_runtime()
    with runtime.stores.short_term as store:
        store.add_turn("scene-2", 2, "第二回合行动", "第二回合正文")
        store.add_turn("scene-7", 7, "第七回合行动", "第七回合正文")

    assert load_player_state()["history_navigation"] == [
        {"turn_index": 2, "user_input_excerpt": "第二回合行动"},
        {"turn_index": 7, "user_input_excerpt": "第七回合行动"},
    ]


def test_player_history_navigation_is_empty_without_confirmed_turns(campaign_runtime):
    assert load_player_state()["history_navigation"] == []


def test_player_event_projection_removes_internal_generation_data():
    event = DebugHandler._player_event({
        "step": "scene_written",
        "data": {
            "turn_id": "turn-1",
            "group_id": "group-1",
            "version_index": 2,
            "turn_index": 7,
            "trace_id": "private-trace",
            "context": {
                "director_stage": {
                    "reasoning": "secret",
                    "materials": [],
                }
            },
            "scene_result": {
                "scene_text": "公开正文",
                "closing_prompt": "接下来怎么办？",
                "next_action_directions": ["private"],
            },
        },
    })

    assert event == {
        "step": "scene_written",
        "data": {
            "turn_id": "turn-1",
            "group_id": "group-1",
            "version_index": 2,
            "turn_index": 7,
            "scene_text": "公开正文",
            "closing_prompt": "接下来怎么办？",
        },
    }
    assert "private" not in str(event)


def test_player_event_projection_exposes_milestone_data_safely():
    action_event = DebugHandler._player_event({
        "step": "action_parsed",
        "data": {
            "action_parse_result": {
                "atomic_actions": [
                    {
                        "action_id": "act-1",
                        "verb": "回想",
                        "target": "姚沉璧的警告",
                        "raw_text": "回想姚沉璧说过什么",
                        "method": "心神冥想",
                        "condition": "安全",
                        "risk_level": "low",
                        "likely_needs_roll": False,
                    }
                ],
                "retrieval_topics": ["secret_topic"],
            },
        },
    })
    assert action_event == {
        "step": "action_parsed",
        "data": {
            "action_parse_result": {
                "atomic_actions": [
                    {
                        "verb": "回想",
                        "target": "姚沉璧的警告",
                        "raw_text": "回想姚沉璧说过什么",
                    }
                ],
            },
        },
    }
    assert "secret_topic" not in str(action_event)
    assert "likely_needs_roll" not in str(action_event)

    rolls_event = DebugHandler._player_event({
        "step": "rolls_done",
        "data": {
            "roll_results": [
                {
                    "action_id": "act-1",
                    "sequence": 0,
                    "actor": ["萧欢"],
                    "action_type": "breakthrough",
                    "dice": "1d20+2",
                    "value": 18,
                    "dice_sides": 20,
                    "raw_value": 16,
                    "all_raw_values": [16],
                    "roll_hint": "GM hint",
                    "modifiers": [{"label": "境界优势", "value": 2, "reason": "GM reasoning"}],
                }
            ],
            "internal_roll_config": {"seed": 123},
        },
    })
    assert rolls_event == {
        "step": "rolls_done",
        "data": {
            "roll_results": [
                {
                    "dice": "1d20+2",
                    "value": 18,
                    "dice_sides": 20,
                    "raw_value": 16,
                }
            ],
        },
    }
    assert "seed" not in str(rolls_event)
    assert "GM reasoning" not in str(rolls_event)
    assert "all_raw_values" not in str(rolls_event)

    judgment_event = DebugHandler._player_event({
        "step": "action_judgments_done",
        "data": {
            "action_judgments": [{
                "action_id": "act-1",
                "action_type": "breakthrough",
                "outcome_band": "success",
                "risk_level": "high",
            }],
        },
    })
    assert judgment_event == {
        "step": "action_judgments_done",
        "data": {
            "action_judgments": [{
                "action_type": "breakthrough",
                "outcome_band": "success",
            }],
        },
    }
    assert "risk_level" not in str(judgment_event)


def test_player_event_projection_preserves_revision_stream_marker():
    event = DebugHandler._player_event({
        "step": "scene_stream_started",
        "data": {
            "attempt": 2,
            "revision": True,
            "trace_id": "private-trace",
        },
    })

    assert event == {
        "step": "scene_stream_started",
        "data": {
            "attempt": 2,
            "version_index": None,
            "revision": True,
        },
    }


def test_player_event_projection_exposes_state_update_warnings():
    event = DebugHandler._player_event({
        "step": "finish",
        "data": {
            "turn_id": "turn-1",
            "status": "committed",
            "action_preview": {"previews": []},
            "state_update_warnings": [{
                "operation_id": "fallback",
                "operation_type": "state_update",
                "target": "",
                "code": "state_update_fallback",
                "message": "State update fell back to the previous state: bad",
            }],
            "state_before": {"private": True},
        },
    })

    assert event == {
        "step": "finish",
        "data": {
            "turn_id": "turn-1",
            "status": "committed",
            "action_preview": {"previews": []},
            "state_update_warnings": [{
                "operation_id": "fallback",
                "operation_type": "state_update",
                "target": "",
                "code": "state_update_fallback",
                "message": "State update fell back to the previous state: bad",
            }],
        },
    }
    assert "state_before" not in str(event)


def test_player_event_projection_exposes_only_safe_llm_usage_counts():
    event = DebugHandler._player_event({
        "step": "llm_usage",
        "data": {
            "task": "narrative_compose",
            "call_index": 2,
            "attempt": 1,
            "input_tokens": 1200,
            "output_tokens": 340,
            "total_tokens": 1540,
            "cached_tokens": 600,
            "cache_creation_tokens": 0,
            "cache_hit_rate": 0.5,
            "reported": True,
            "trace_id": "private-trace",
            "prompt": "private prompt",
            "raw_output": "private output",
        },
    })

    assert event == {
        "step": "llm_usage",
        "data": {
            "task": "narrative_compose",
            "call_index": 2,
            "attempt": 1,
            "input_tokens": 1200,
            "output_tokens": 340,
            "total_tokens": 1540,
            "cached_tokens": 600,
            "cache_creation_tokens": 0,
            "cache_hit_rate": 0.5,
            "reported": True,
        },
    }
    assert "private" not in str(event)


def test_player_campaign_setup_event_exposes_only_editable_result():
    event = DebugHandler._player_event({
        "step": "campaign_setup_done",
        "data": {
            "config": {"protagonist_name": "莱尔"},
            "campaign_setup": {
                "version": 2,
                "currency_unit": "银币",
                "public_power_baseline": {
                    "source": "魔法",
                    "prevalence": "少数人掌握",
                    "learning_difficulty": "困难",
                    "limitation": "不能复活死者。",
                },
                "peoples_and_beings": ["人类", "精灵"],
                "major_world_conflicts": ["帝国扩张持续挤压边境诸国。"],
                "dominant_powers": ["北方帝国", "圣辉教会"],
                "civilization_baseline": "以马车、冷兵器和手工业为主。",
            },
            "core_memory": {"items": [{"content": "internal"}]},
            "trace_id": "private-trace",
        },
    })

    assert event == {
        "step": "campaign_setup_done",
        "data": {
            "config": {"protagonist_name": "莱尔"},
            "campaign_setup": {
                "version": 2,
                "currency_unit": "银币",
                "public_power_baseline": {
                    "source": "魔法",
                    "prevalence": "少数人掌握",
                    "learning_difficulty": "困难",
                    "limitation": "不能复活死者。",
                },
                "peoples_and_beings": ["人类", "精灵"],
                "major_world_conflicts": ["帝国扩张持续挤压边境诸国。"],
                "dominant_powers": ["北方帝国", "圣辉教会"],
                "civilization_baseline": "以马车、冷兵器和手工业为主。",
            },
        },
    }


def test_player_operation_projection_is_allow_listed():
    operation = DebugHandler._player_operation({
        "operation_id": "operation-1",
        "operation_type": "generation",
        "status": "running",
        "current_step": "action_parsed",
        "submitted_at": "now",
        "started_at": "now",
        "result": {"private": "result"},
        "error_message": "private error",
        "metadata": {
            "user_input": "调查钟楼",
            "turn_id": "turn-1",
            "trace_id": "private-trace",
        },
    })

    assert operation == {
        "operation_id": "operation-1",
        "operation_type": "generation",
        "status": "running",
        "current_step": "action_parsed",
        "submitted_at": "now",
        "started_at": "now",
        "recovery_kind": "generation",
        "metadata": {
            "user_input": "调查钟楼",
            "turn_id": "turn-1",
        },
    }
    assert "private" not in str(operation)


@pytest.mark.parametrize("has_result", [False, True])
def test_player_save_payload_removes_server_root(has_result):
    raw_payload = {
        "active": "8e4e1da7-00a0-4a63-83c7-d6726694077a",
        "root": "/private/server/path",
        "saves": [{
            "save_id": "8e4e1da7-00a0-4a63-83c7-d6726694077a",
            "name": "莱尔",
            "active": True,
            "initialized": True,
            "last_played_at": "now",
            "turn_count": 3,
            "protagonist_name": "莱尔",
            "location": "北门",
            "path": "/private/server/path/莱尔",
        }],
    }
    if has_result:
        raw_payload["save"] = {
            **raw_payload["saves"][0],
            "save_id": "ae664e46-adfc-4055-a2e4-689138d75265",
            "active": False,
        }
    payload = player_saves_payload(raw_payload)

    assert "root" not in payload
    assert "path" not in payload["saves"][0]
    if has_result:
        assert payload["save"] == {key: value for key, value in raw_payload["save"].items() if key != "path"}
        assert payload["save"]["save_id"] != payload["active"]
    else:
        assert "save" not in payload
