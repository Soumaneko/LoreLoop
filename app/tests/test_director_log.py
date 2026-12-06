from app.tests.factories.stores import open_director_log_store
import json
from app.domain.director.log import assemble_director_log_entry
from app.domain.director.schemas import DirectorDecisionBatch
from app.runtime.paths import CampaignPaths
from app.runtime.uow import CampaignUnitOfWork


def test_assemble_entry_shape(tmp_path):
    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    decision = DirectorDecisionBatch(reasoning="引入林澈。")
    entry = assemble_director_log_entry(
        turn_index=3,
        phase="generation",
        decision=decision,
        stores=stores,
    )
    assert entry["turn_index"] == 3
    assert entry["phase"] == "generation"
    assert entry["reasoning"] == decision.reasoning


def test_recent_director_log_store_upserts_prunes_and_orders(monkeypatch):
    monkeypatch.setattr(
        "app.domain.director.log_store.utc_now",
        lambda: "2026-01-01T00:00:00+00:00",
    )
    with open_director_log_store() as store:
        store.save_entries([
            {"turn_index": 1, "phase": "generation", "reasoning": "g1", "measures": "m1"},
            {"turn_index": 1, "phase": "confirmation", "reasoning": "c1", "measures": "m1c"},
            {"turn_index": 2, "phase": "generation", "reasoning": "g2", "measures": "m2"},
            {"turn_index": 3, "phase": "generation", "reasoning": "g3", "measures": "m3"},
            {"turn_index": 4, "phase": "generation", "reasoning": "g4", "measures": "m4"},
            {"turn_index": 4, "phase": "confirmation", "reasoning": "c4", "measures": "m4c"},
            {"turn_index": 5, "phase": "generation", "reasoning": "g5", "measures": "m5"},
            {"turn_index": 5, "phase": "confirmation", "reasoning": "c5", "measures": "m5c"},
        ])

        assert store.count() == 5

        recent = store.recent()
        assert len(recent) == 5
        assert recent[0]["turn_index"] == 5
        assert recent[0]["phase"] == "confirmation"
        assert recent[1]["turn_index"] == 5
        assert recent[1]["phase"] == "generation"

        store.save_entries([{
            "turn_index": 5,
            "phase": "confirmation",
            "reasoning": "c5b",
            "measures": "m5cb",
        }])
        overwritten = next(
            item for item in store.recent()
            if item["turn_index"] == 5 and item["phase"] == "confirmation"
        )
        assert overwritten["reasoning"] == "c5b"


def test_generated_director_log_survives_pending_restore_and_confirmation(campaign_runtime, monkeypatch):
    from types import SimpleNamespace

    from app.domain.action.schemas import ActionParseResult
    from app.domain.core_memory import CoreMemory
    from app.domain.plot_outline.schemas import PlotOutlineResult
    from app.domain.scene_writer.schemas import SceneWriterResult
    from app.graph import generation_graph, generation_nodes
    from app.graph.confirmation_lifecycle import ConfirmationFinalizer
    from app.graph.generation_helpers import assemble_narrative_context
    from app.runtime.services import RuntimeServices
    from app.runtime.settings import CampaignRules
    from app.tests.factories.director import ScriptedDirectorGateway

    runtime = campaign_runtime
    runtime.stores.core_memory.save(CoreMemory(items=[]))
    gateway = ScriptedDirectorGateway(decision={"reasoning": "继续观察林澈。", "requests": []})

    def compose(state):
        return {
            "context": assemble_narrative_context(
                user_input=state["user_input"],
                current_state=state["current_state"],
                action_judgments=state["action_judgments"],
                core_memory=state["core_memory"],
                retrieved_context=state["retrieved_context"],
                director_stage=state["director_stage"],
            ),
            "outline": PlotOutlineResult(scene_stopping_point="林澈站在门边。"),
            "scene_result": SceneWriterResult(scene_text="林澈站在门边。"),
        }

    monkeypatch.setattr(generation_nodes, "gateway_for", lambda _: gateway)
    monkeypatch.setattr(generation_graph, "parse_action_node", lambda _: {"action_parse_result": ActionParseResult()})
    monkeypatch.setattr(generation_graph, "compose_narrative_node", compose)
    generation_graph.build_generation_graph.cache_clear()
    try:
        events = list(generation_graph.generate_turn_stream(
            "观察门边。", rules=CampaignRules(canon_validation_enabled=False),
        ))
    finally:
        generation_graph.build_generation_graph.cache_clear()

    turn_id = next(event["data"]["turn_id"] for event in events if event["step"] == "scene_written")
    generated = {
        "turn_index": 1, "phase": "generation", "reasoning": "继续观察林澈。", "measures": "无措施",
    }
    assert runtime.pending_turns.get(turn_id).director_log_entry == generated
    record, = runtime.history.pending_records()
    assert json.loads(record["payload_json"])["director_log_entry"] == generated
    with runtime.stores.director_log as store:
        assert store.recent() == []

    runtime.pending_turns.clear()
    runtime._restore_pending_transactions()
    pending = runtime.pending_turns.get(turn_id)
    assert pending.director_log_entry == generated
    finalizer = ConfirmationFinalizer(runtime=runtime, committer=None, scheduler=None, event_builder=None)
    with runtime.uow() as stores, stores.transaction():
        finalizer._write_recent_director_log({
            "write_db": True,
            "trace_id": "trace-log",
            "pipeline_input": SimpleNamespace(turn_index=pending.turn_index),
            "pending": pending,
            "director_decision": DirectorDecisionBatch(reasoning="确认端决定培育事件。", requests=[]),
            "runtime_services": RuntimeServices(stores=stores, gateway_factory=lambda: gateway),
        })
    with runtime.stores.director_log as store:
        recent = {entry["phase"]: entry for entry in store.recent()}
    assert set(recent) == {"generation", "confirmation"}
    assert recent["generation"] == generated
    assert recent["confirmation"]["turn_index"] == pending.turn_index


def test_confirmation_entry_records_actual_execution_results(tmp_path):
    from app.domain.director.schemas import (
        DirectorSkillExecution,
        DirectorSkillExecutionBatch,
    )

    stores = CampaignUnitOfWork(CampaignPaths.from_data_dir(tmp_path))
    executions = DirectorSkillExecutionBatch(executions=[
        DirectorSkillExecution(
            request_id="r1",
            skill="create_event",
            output={
                "event_id": "director_event_abc",
                "new_npc_ids": ["director_npc_1"],
                "actor_names": ["周汐"],
            },
        ),
        DirectorSkillExecution(
            request_id="r2",
            skill="create_npc",
            output={"npc_id": "director_npc_2", "name": "柴行简"},
        ),
    ])
    entry = assemble_director_log_entry(
        turn_index=4,
        phase="confirmation",
        decision=DirectorDecisionBatch(reasoning="创建事件与人物。", requests=[]),
        stores=stores,
        executions=executions,
    )

    assert "director_event_abc" in entry["measures"]
    assert "周汐" in entry["measures"]
    assert "柴行简" in entry["measures"]
