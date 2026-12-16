import json
import pytest

from app.core.llm import MockLLM
from app.domain.director import DirectorAgent
from app.domain.director import DirectorSkillRequest
from app.domain.director import DirectorSkillService

from app.tests.factories.director import (
    make_decision_batch,
    make_director_observation,
)
from app.tests.factories.director_schemas import (
    SkillCreateEventArguments,
    SkillCreateNPCArguments,
    SkillEventSelectionArguments,
)


def test_skill_service_exposes_only_skills_available_in_phase():
    service = DirectorSkillService()
    service.register(
        name="trigger_event",
        description="切入 staged 事件。",
        phases={"generation", "confirmation"},
        mutates=False,
        arguments_model=SkillEventSelectionArguments,
        handler=lambda arguments, guidance=None: {"event_id": arguments.event_id},
    )
    service.register(
        name="create_event",
        description="创建新的导演事件。",
        phases={"confirmation"},
        mutates=True,
        arguments_model=SkillCreateEventArguments,
        handler=lambda arguments, guidance=None: {"title": arguments.title},
    )

    assert [
        spec.name for spec in service.specs_for_phase("generation")
    ] == ["trigger_event"]
    assert [
        spec.name for spec in service.specs_for_phase("confirmation")
    ] == ["trigger_event", "create_event"]


def test_skill_service_rejects_duplicate_requests_and_invalid_resources():
    service = DirectorSkillService()

    def validate_event(arguments):
        if arguments.event_id != "event_1":
            raise ValueError("unknown event")

    service.register(
        name="trigger_event",
        description="切入 staged 事件。",
        phases={"generation"},
        mutates=False,
        arguments_model=SkillEventSelectionArguments,
        handler=lambda arguments, guidance=None: None,
        arguments_validator=validate_event,
    )
    duplicate = make_decision_batch(
        reasoning="错误地重复请求。",
        requests=[
            DirectorSkillRequest(
                request_id="one",
                skill="trigger_event",
                arguments={"event_id": "event_1"},
                guidance="切入事件。",
            ),
            DirectorSkillRequest(
                request_id="two",
                skill="trigger_event",
                arguments={"event_id": "event_1"},
                guidance="切入事件。",
            ),
        ],
    )

    with pytest.raises(ValueError, match="duplicate director skill request"):
        service.validate_batch(duplicate, phase="generation")

    unknown = make_decision_batch(
        reasoning="引用了不存在的资源。",
        requests=[
            DirectorSkillRequest(
                request_id="three",
                skill="trigger_event",
                arguments={"event_id": "event_missing"},
                guidance="切入事件。",
            ),
        ],
    )
    with pytest.raises(ValueError, match="unknown event"):
        service.validate_batch(unknown, phase="generation")


def test_structured_guidance_forwards_name_purpose_and_discards_description():
    from app.domain.director import DirectorGuidance

    service = DirectorSkillService()
    service.register(
        name="create_npc",
        description="创建新的导演 NPC。",
        phases={"confirmation"},
        mutates=True,
        arguments_model=SkillCreateNPCArguments,
        handler=lambda arguments, guidance=None: {"name": arguments.name},
    )
    batch = make_decision_batch(
        reasoning="用结构化指导创建一个 NPC。",
        requests=[
            DirectorSkillRequest(
                request_id="npc_1",
                skill="create_npc",
                arguments={"name": "林澈"},
                guidance=DirectorGuidance(
                    name="林澈",
                    purpose="社区常驻的可靠医生。",
                    description="这是一行以内的背景蜜罐。",
                ),
            ),
        ],
    )

    missing = batch.model_copy(deep=True)
    missing.requests[0].guidance = None
    with pytest.raises(ValueError, match="require guidance"):
        service.validate_batch(missing, phase="confirmation")
    executed = service.execute_batch(batch, phase="confirmation")

    assert executed.executions[0].guidance == "林澈: 社区常驻的可靠医生。"
    assert "蜜罐" not in executed.executions[0].guidance


def test_director_agent_uses_registered_skill_and_validates_selection():
    service = DirectorSkillService()
    service.register(
        name="trigger_event",
        description="切入 staged 事件。",
        phases={"generation"},
        mutates=False,
        arguments_model=SkillEventSelectionArguments,
        handler=lambda arguments, guidance=None: None,
    )
    mock = MockLLM()
    mock.set_responses([
        """
        {
          "reasoning": "码头行动适合切入已有事件。",
          "requests": [
            {
              "request_id": "request_1",
              "skill": "trigger_event",
              "arguments": {"event_id": "event_1"},
              "guidance": "通过码头异动直接切入事件现场。"
            }
          ]
        }
        """
    ])

    result = DirectorAgent(mock.build_gateway(), service).decide_generation(
        make_director_observation(),
        trace_id="director-agent-test",
    )

    assert result.requests[0].guidance is None
    assert result.requests[0].skill == "trigger_event"
    assert result.requests[0].arguments == {"event_id": "event_1"}


@pytest.mark.parametrize("phase,available,rejected,historical,shown_rule,hidden_rule", [
    ("generation", ["introduce_npc", "reveal_npc_secret"], "trigger_event",
     "create_event", "## 人物引入 introduce_npc", "## 事件切入 trigger_event"),
    ("generation", ["trigger_event"], "create_event",
     "maintain_event", "## 事件切入 trigger_event", "## 人物引入 introduce_npc"),
    ("confirmation", ["create_npc"], "create_event",
     "trigger_event", "绝不用于正文已出场角色", "主动造物与局势推进"),
    ("confirmation", ["create_npc", "maintain_event"], "create_event",
     "trigger_event", "绝不用于正文已出场角色", "## 人物引入 introduce_npc"),
])
def test_decision_prompt_and_retry_use_current_skill_registry(
    monkeypatch, phase, available, rejected, historical, shown_rule, hidden_rule,
):
    from app.domain.director.skill_specs import register_skill

    service = DirectorSkillService()
    for name in available:
        register_skill(service, name, handler=lambda *_: None)
    mock = MockLLM()
    mock.set_responses([
        json.dumps({"reasoning": "尝试调度。", "requests": [{
            "request_id": "guess", "skill": rejected, "arguments": {}, "guidance": "调度。",
        }]}),
        json.dumps({"reasoning": "本轮无需干预。", "requests": []}),
    ])
    prompts = []
    generate = mock.provider.generate

    def capture(prompt, **kwargs):
        prompts.append(prompt)
        return generate(prompt, **kwargs)

    monkeypatch.setattr(mock.provider, "generate", capture)
    history = [{"skill": historical, "reasoning": f"曾调用 {historical}，角色听见市集传闻。"}]
    observation = make_director_observation().model_copy(update={
        "phase": phase,
        "recent_director_log": history,
    })
    agent = DirectorAgent(mock.build_gateway(), service)
    decide = agent.decide_generation if phase == "generation" else agent.decide_confirmation
    assert decide(observation).requests == []

    first, retry = prompts
    documents = [
        json.loads(document.split("```", 1)[0]) for document in first.split("```json\n")[1:]
    ]
    if phase == "generation":
        recorded_history, _, registered, schema = documents
    else:
        schema, registered, recorded_history, _ = documents
    request = schema["$defs"][DirectorSkillRequest.__name__]
    if phase == "generation":
        assert "guidance" not in request["properties"]
    else:
        assert "guidance" in request["required"]
    field = request["properties"]["skill"]
    assert field["enum"] == [spec["name"] for spec in registered] == available
    assert recorded_history == history
    assert shown_rule in first.split("# 输出 Schema", 1)[0]
    assert hidden_rule not in first
    assert all(shown_rule not in spec["description"] for spec in registered)
    assert f"unknown director skill: {rejected}; available skills: {available}" in retry


def test_batch_validation_surfaces_real_arguments_error():
    from app.domain.director.agent import _batch_valid
    from app.domain.director.skill_specs import CreateNPCArguments

    service = DirectorSkillService()
    service.register(
        name="create_npc",
        description="创建人物。",
        phases={"confirmation"},
        mutates=True,
        arguments_model=CreateNPCArguments,
        handler=lambda arguments, guidance=None: {},
    )
    request = DirectorSkillRequest(
        request_id="event_1",
        skill="create_npc",
        arguments={
            "setting_requirements": [],
        },
        guidance="建立独立环境事件。",
    )

    valid, message = _batch_valid(service, [request], "confirmation")

    assert valid is False
    assert message is not None
    assert "setting_requirements" in message

    valid, message = _batch_valid(service, [request, request], "confirmation")
    assert not valid
    assert "request_id must be unique" in message
