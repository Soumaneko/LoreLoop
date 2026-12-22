import json

import pytest

from app.core.llm.gateway import LLMGateway
from app.core.llm.prompts import PromptLoader
from app.core.llm.providers import MockProvider
from app.core.llm.tracing import NullTraceLogger
from app.core.llm.schema import schema_json
from app.domain.core_memory.schemas import CoreMemory
from app.domain.current_state.schemas import CurrentState, PlayerState, SceneState
from app.domain.narrative_composer.runner import composer_context_input, run_narrative_composition
from app.domain.narrative_composer.schemas import NarrativeComposerContext, NarrativeComposerResult
from app.domain.action_judgment.schemas import ActionJudgment
from app.domain.npc_profile.schemas import NPCProfileDirectorView


def _context() -> NarrativeComposerContext:
    return NarrativeComposerContext(
        user_input="观察四周",
        current_state=CurrentState(
            scene=SceneState(scene_id="s1", location="广场", participants=["萧欢"]),
            player=PlayerState(name="萧欢"),
        ),
        action_judgments=[ActionJudgment(
            action_id="A1",
            sequence=1,
            actor=["萧欢"],
            action_type="observe",
            action_text="观察四周",
            resolution_source="automatic",
            outcome_band="success",
        )],
        core_memory=CoreMemory(items=[]),
    )


def _gateway(output: dict) -> LLMGateway:
    provider = MockProvider()
    provider.set_responses([json.dumps(output, ensure_ascii=False)] * 3)
    return LLMGateway(
        provider=provider,
        prompt_loader=PromptLoader(),
        tracer=NullTraceLogger(),
    )


def _output() -> dict:
    return {
        "scene_text": "你环顾广场，人群的动静逐一落入眼中。",
        "npc_usages": [],
        "director_usages": [],
    }


@pytest.mark.parametrize("presence", ["appeared", "mentioned_only"])
def test_composer_preserves_judgment_input_and_scene_receipts(presence):
    context = _context()
    context.npc_profiles = [NPCProfileDirectorView(name="赵七")]
    output = _output()
    output["scene_text"] += "中年汉子，老赵。" if presence == "appeared" else "你听说了中年汉子老赵的事。"
    # Surplus archive names stay available for offline review without rejecting prose.
    output["npc_usages"] = [{"name": "赵七", "surfaces": ["中年汉子", "老赵", "赵七"], "presence": presence}]
    output["director_usages"] = ["event_1", "unmatched"]
    prose = output["scene_text"]
    gateway = _gateway(output)
    result = run_narrative_composition(gateway, context=context)
    fields = json.loads(schema_json(NarrativeComposerResult))["properties"]
    assert list(fields) == ["scene_text", "npc_usages", "director_usages"]
    inputs = composer_context_input(context, (), 1)
    assert json.loads(inputs["action_judgments_json"]) == [{
        "actor": ["萧欢"],
        "action_type": "observe",
        "action_text": "观察四周",
        "resolution_source": "automatic",
        "outcome_band": "success",
        "risk_level": "medium",
    }]
    assert result.scene_text == prose
    assert result.npc_usages[0].presence == presence
    assert result.npc_usages[0].name == "赵七"
    assert "赵七" not in result.scene_text
    assert "赵七" in result.npc_usages[0].surfaces
    scene = result.to_scene_result()
    assert scene.closing_prompt == ""
    assert scene.usages_for_text(prose) == result.npc_usages
    assert result.director_usages == output["director_usages"]
    assert scene.director_usages_for_text(scene.scene_text) == result.director_usages
    assert scene.director_usages_for_text(scene.scene_text + "编辑后的正文") == []
    legacy = scene.model_dump(exclude={"director_usages", "npc_usages_text_hash"})
    assert type(scene).model_validate(legacy).director_usages_for_text(scene.scene_text) == []


@pytest.mark.parametrize("invalid", [{"scene_text": "  "}, {"closing_prompt": "下一步？"},
                                      {"npc_usages": None}, {"director_usages": None}])
def test_composer_retries_invalid_scene(invalid):
    output = _output()
    gateway = _gateway(output)
    gateway.provider.set_responses([json.dumps({**output, **invalid}, ensure_ascii=False),
                                    json.dumps(output, ensure_ascii=False)])
    attempts = []
    result = run_narrative_composition(gateway, context=_context(), on_stream_start=attempts.append)
    assert attempts == [1, 2]
    assert result.scene_text == output["scene_text"]


def test_composer_context_input_strips_internal_ids_and_maps_continuity_refs():
    from app.domain.context_facts.schemas import (
        ContinuityInputItem,
        RetrievedContext,
        RetrievedExcerpt,
        RetrievedSetting,
    )
    from app.domain.core_memory import CoreMemory, CoreMemoryItem
    from app.domain.current_state.schemas import InventoryItem
    from app.domain.director.schemas import DirectorStageMaterial, DirectorStageResult
    from app.domain.short_term_memory.schemas import ShortTermScene

    context = _context()
    context.core_memory = CoreMemory(items=[
        CoreMemoryItem(
            id="cm_world_1",
            kind="world_invariant",
            strength="hard_constraint",
            source="campaign_setup",
            content="低魔世界，无瞬移法术。",
        ),
        CoreMemoryItem(
            id="cm_pref_1",
            kind="narrative_preference",
            strength="strong_preference",
            source="player",
            content="保持克制写实文风。",
        ),
    ])
    context.current_state.resources.inventory.append(
        InventoryItem(
            name="治安官信符",
            quantity=1,
            description="黄铜腰牌，可证明来历。",
            source_event_id="director_event_abc",
        )
    )
    context.retrieved_context = RetrievedContext(
        confirmed_history_excerpts=[
            RetrievedExcerpt(evidence_id="turn_1_p001", turn_index=1, text="你在酒馆听见矿洞异动。"),
            RetrievedExcerpt(evidence_id="turn_2_p003", turn_index=2, text="薇拉与你约定赏金平分。"),
        ],
        active_continuity=[
            ContinuityInputItem(
                id="cont_1",
                kind="commitment",
                subject="赏金平分",
                premise="事成后分薇拉一半赏金。",
                source_evidence_ids=["turn_2_p003", "turn_9_missing"],
                entities=["薇拉", "萧欢"],
                location="酒馆",
            ),
            ContinuityInputItem(
                id="cont_2",
                kind="open_thread",
                subject="矿洞异动",
                premise="查清矿洞深处动静。",
                source_evidence_ids=[],
                entities=["矿洞"],
            ),
        ],
        world_settings=[
            RetrievedSetting(
                setting_id="setting_001",
                kind="location",
                name="法戈第矿洞",
                summary="镇北旧矿洞。",
                public_facts=["近来矿工撤离。"],
            )
        ],
    )
    context.director_stage = DirectorStageResult(
        reasoning="投放事件素材。",
        materials=[
            DirectorStageMaterial(
                kind="event",
                resource_id="event_123",
                payload={
                    "event_id": "event_123",
                    "title": "暗巷截货",
                    "created_turn": 1,
                    "source_setting_ids": ["setting_001"],
                    "location": "暗巷",
                },
            )
        ]
    )
    recent = (ShortTermScene(scene_id="scene_005", turn_index=5, scene_text="上一轮正文。"),)

    inputs = composer_context_input(context, recent, 6)

    core_memory = json.loads(inputs["core_memory_json"])
    assert core_memory == {
        "hard_constraint": {"world_invariant": ["低魔世界，无瞬移法术。"]},
        "strong_preference": {"narrative_preference": ["保持克制写实文风。"]},
    }

    state = json.loads(inputs["current_state_json"])
    assert "scene_id" not in state["scene"]
    assert state["resources"]["inventory"] == [{
        "name": "治安官信符",
        "quantity": 1,
        "description": "黄铜腰牌，可证明来历。",
    }]

    assert json.loads(inputs["recent_scenes_json"]) == [
        {"turn_index": 5, "scene_text": "上一轮正文。"}
    ]

    excerpts = json.loads(inputs["confirmed_history_excerpts_json"])
    assert excerpts == [
        {"turn_index": 1, "text": "你在酒馆听见矿洞异动。"},
        {"ref": "p1", "turn_index": 2, "text": "薇拉与你约定赏金平分。"},
    ]
    continuity = json.loads(inputs["active_continuity_json"])
    assert continuity == [
        {
            "kind": "commitment",
            "subject": "赏金平分",
            "premise": "事成后分薇拉一半赏金。",
            "source_refs": ["p1"],
            "location": "酒馆",
        },
        {
            "kind": "open_thread",
            "subject": "矿洞异动",
            "premise": "查清矿洞深处动静。",
        },
    ]
    settings = json.loads(inputs["world_settings_json"])
    assert settings == [{
        "kind": "location",
        "name": "法戈第矿洞",
        "summary": "镇北旧矿洞。",
        "public_facts": ["近来矿工撤离。"],
    }]

    stage = json.loads(inputs["director_stage_json"])
    assert stage == [{
        "kind": "event",
        "resource_id": "event_123",
        "payload": {"title": "暗巷截货", "location": "暗巷"},
    }]
