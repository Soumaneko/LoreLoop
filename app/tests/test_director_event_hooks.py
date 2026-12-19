import json

import pytest

from app.domain.director_event.schemas import DirectorActorRef
from app.domain.core_memory import CoreMemory
from app.runtime.paths import CampaignPaths
from app.runtime.uow import CampaignUnitOfWork
from app.tests.factories.director import (
    ScriptedDirectorGateway,
    make_current_state,
    make_event,
    run_generation_director_agent,
)


def _staged_event(actors=None):
    return make_event(
        title="无灯船",
        actors=actors or [
            DirectorActorRef(name="林澈"),
            DirectorActorRef(name="顾晚棠"),
        ],
    )


@pytest.mark.parametrize("case", [
    "unknown_actor", "blank_actor", "active_event", "missing_event",
])
def test_trigger_event_rejects_invalid_staged_event_or_actor(tmp_path, case):
    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    staged = _staged_event()
    stores.director_event.save(staged)
    event_id = staged.event_id
    actors = ["林澈"]
    if case == "unknown_actor":
        actors = ["老板娘法雷"]
    elif case == "blank_actor":
        actors = [" "]
    elif case == "active_event":
        active = make_event(title="已切入", stage="active")
        stores.director_event.save(active)
        event_id = active.event_id
    elif case == "missing_event":
        event_id = "missing-event"

    gateway = ScriptedDirectorGateway(decision={
        "reasoning": "尝试切入事件。",
        "requests": [{
            "request_id": "event_1", "skill": "trigger_event",
            "arguments": {"event_id": event_id, "actors": actors},
            "guidance": "让事件演员直接逼近。",
        }],
    })
    from app.domain.director.generation import DirectorGenerationExecutor

    executor = DirectorGenerationExecutor(
        gateway=gateway, stores=stores, core_memory=CoreMemory(items=[]),
        current_state=make_current_state(), user_input="观察码头。",
        context_facts=[], recent_summaries=[], turn_index=3,
        trace_id="generation-trigger", npc_profiles=[],
    )
    stage, decision = executor.run()

    assert decision.requests == []
    assert stage.materials == []
    assert any(
        warning.code in {"director_request_dropped", "director_decision_fallback", "director_request_execution_failed"}
        for warning in executor.last_warnings
    )
    saved = stores.director_event.get_by_id(staged.event_id)
    assert saved is not None and saved.stage == "staged"


def test_generation_skips_failed_trigger_execution(tmp_path, monkeypatch):
    from app.domain.director import generation
    from app.domain.director.skills import DirectorRequestRejected

    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    staged = _staged_event()
    stores.director_event.save(staged)
    gateway = ScriptedDirectorGateway(decision={
        "reasoning": "切入事件。",
        "requests": [{
            "request_id": "event_1", "skill": "trigger_event",
            "arguments": {"event_id": staged.event_id, "actors": ["林澈"]},
            "guidance": "林澈从巷口逼近。",
        }],
    })

    def reject(*args, **kwargs):
        raise DirectorRequestRejected("injected trigger rejection")

    monkeypatch.setattr(generation, "_trigger_event", reject)
    executor = generation.DirectorGenerationExecutor(
        gateway=gateway, stores=stores, core_memory=CoreMemory(items=[]),
        current_state=make_current_state(), user_input="观察码头。", context_facts=[],
        recent_summaries=[], turn_index=3, trace_id="generation-director", npc_profiles=[],
    )
    stage, decision = executor.run()

    assert stage.materials == []
    assert decision.requests == []
    assert [warning.code for warning in executor.last_warnings] == [
        "director_request_execution_failed",
    ]


def test_trigger_event_keeps_material_limits_and_actor_subset(tmp_path):
    from app.core.llm import MockLLM

    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    staged = _staged_event()
    stores.director_event.save(staged)

    mock = MockLLM()
    mock.set_responses([json.dumps({
        "reasoning": "谋" * 750,
        "requests": [{
            "request_id": "evt_1",
            "skill": "trigger_event",
            "arguments": {"event_id": staged.event_id, "actors": ["顾晚棠"]},
        }],
    })])
    stage, _decision = run_generation_director_agent(
        gateway=mock.build_gateway(), stores=stores, core_memory=CoreMemory(items=[]),
        current_state=make_current_state(), user_input="打听码头传闻。",
        context_facts=[], recent_summaries=[], turn_index=3,
        trace_id="generation-director", npc_profiles=[],
    )

    material, = stage.materials
    assert stage.reasoning == "谋" * 750
    assert material.kind == "event"
    assert material.resource_id == staged.event_id
    assert material.payload["event_id"] == staged.event_id
    assert [actor["name"] for actor in material.payload["actors"]] == ["顾晚棠"]
    saved = stores.director_event.get_by_id(staged.event_id)
    assert saved is not None and saved.stage == "staged"


@pytest.mark.parametrize("receipt", ["accepted", "unused", "edited"])
def test_only_accepted_trigger_activates_before_maintenance(tmp_path, receipt):
    import hashlib
    from types import SimpleNamespace

    from app.domain.director import DirectorStageMaterial, DirectorStageResult
    from app.domain.scene_writer import SceneWriterResult
    from app.graph.confirmation_graph import build_confirmation_director_graph
    from app.tests.factories.director import make_review_node_state

    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    event = _staged_event()
    stores.director_event.save(event)
    gateway = ScriptedDirectorGateway(decision={"reasoning": "观察局势。", "requests": []})
    state = make_review_node_state(stores, gateway)
    prose = "顾晚棠从船上跳下。"
    state["pipeline_input"].scene_result = SceneWriterResult(
        scene_text=prose, director_usages=[] if receipt == "unused" else [event.event_id],
        npc_usages_text_hash=hashlib.sha256(prose.encode()).hexdigest(),
    )
    state.update(
        effective_scene_text="船上没有人。" if receipt == "edited" else prose,
        pending=SimpleNamespace(director_stage=DirectorStageResult(
            reasoning="切入事件。", materials=[DirectorStageMaterial(
                kind="event", resource_id=event.event_id, guidance="顾晚棠下船。",
                payload={"event_id": event.event_id},
            )],
        )),
    )
    result = build_confirmation_director_graph().invoke(state)
    assert not result.get("node_errors")
    expected = "active" if receipt == "accepted" else "staged"
    assert gateway.tasks[0] == (
        "director_event_update" if expected == "active" else "director_event_update_staged"
    )
    assert json.loads(gateway.input_data[0]["event_json"])["stage"] == expected
    observed, = json.loads(
        gateway.input_data[gateway.tasks.index("director_agent_decide_confirmation")][
            "director_observation_json"
        ]
    )["resources"]["events"]
    assert observed["stage"] == expected
    assert stores.director_event.get_by_id(event.event_id).stage == expected
