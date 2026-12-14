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
    assert json.loads(inputs["action_judgments_json"]) == [context.action_judgments[0].model_dump(mode="json")]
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
