import pytest

import io
import json
import threading
from types import SimpleNamespace
from urllib.parse import urlparse
from app import player_server
from app.api import record_player_diagnostic
from app.core.diagnostics import DiagnosticLogger
from app.debug_server import DebugHandler
from app.runtime.operations import OperationManager
from app.runtime.session import get_campaign_runtime


class _DisconnectedWriter:
    def write(self, _payload):
        raise BrokenPipeError

    def flush(self):
        pass



def test_player_diagnostics_are_written_to_the_separate_diagnostic_log(
    campaign_runtime,
    monkeypatch,
    tmp_path,
):
    runtime = get_campaign_runtime()
    diagnostics = DiagnosticLogger(tmp_path / "diagnostics.jsonl")
    monkeypatch.setattr(runtime, "diagnostics", diagnostics)

    assert record_player_diagnostic({
        "severity": "error",
        "code": "player_frontend_error",
        "message": "render failed",
        "context": "window_error",
        "stack": "Error: render failed",
        "path": "/",
    }) == {"recorded": True}

    entry = diagnostics.read()[0]
    assert entry["source"] == "player_frontend"
    assert entry["campaign_id"] == "pytest"
    assert entry["details"] == {
        "context": "window_error",
        "stack": "Error: render failed",
        "path": "/",
    }


@pytest.mark.parametrize(
    "operation_type",
    [
        "generation",
        "confirmation",
        "initialization_campaign_setup",
        "initialization_opening",
        "opening_rewrite",
    ],
)
def test_pipeline_operation_continues_after_subscriber_disconnect(
    monkeypatch,
    operation_type,
):
    manager = OperationManager("disconnect-test", max_workers=1)
    handler = object.__new__(DebugHandler)
    handler.send_response = lambda _status: None
    handler.send_header = lambda _name, _value: None
    handler.end_headers = lambda: None
    handler.wfile = _DisconnectedWriter()
    handler.path = "/api/player/generate"
    release = threading.Event()
    completed = []

    def generation_events():
        yield {"step": "state_loaded", "data": {}}
        assert release.wait(timeout=2)
        completed.append("continued")
        yield {"step": "scene_written", "data": {}}
        completed.append("finished")

    monkeypatch.setattr(
        player_server,
        "get_campaign_runtime",
        lambda: SimpleNamespace(operations=manager),
    )
    try:
        operation_id = manager.submit_stream(operation_type, generation_events)
        handler._handle_operation_event_stream(
            operation_id,
            urlparse(handler.path),
            player=True,
            resumed=False,
        )
        release.set()

        assert manager.wait(operation_id, timeout=2).status == "succeeded"
        assert completed == ["continued", "finished"]
    finally:
        release.set()
        manager.shutdown()


def test_cancelled_player_operation_ends_sse_without_failure_payload(monkeypatch):
    manager = OperationManager("cancel-stream-test", max_workers=1)
    handler = object.__new__(DebugHandler)
    handler.send_response = lambda _status: None
    handler.send_header = lambda _name, _value: None
    handler.end_headers = lambda: None
    handler.wfile = io.BytesIO()
    handler.path = "/api/player/generate"
    waiting = threading.Event()
    release = threading.Event()

    def generation_events():
        yield {"step": "state_loaded", "data": {}}
        waiting.set()
        assert release.wait(timeout=2)
        yield {"step": "must_not_be_emitted", "data": {}}

    monkeypatch.setattr(
        player_server,
        "get_campaign_runtime",
        lambda: SimpleNamespace(operations=manager),
    )
    try:
        operation_id = manager.submit_stream("generation", generation_events)
        assert waiting.wait(timeout=2)
        subscriber = threading.Thread(
            target=handler._handle_operation_event_stream,
            args=(operation_id, urlparse(handler.path)),
            kwargs={"player": True, "resumed": False},
        )
        subscriber.start()
        manager.cancel(operation_id)
        release.set()
        subscriber.join(timeout=2)

        payload = handler.wfile.getvalue().decode("utf-8")
        assert '"step": "operation_cancelled"' in payload
        assert '"step": "done"' in payload
        assert '"ok": false' not in payload
    finally:
        release.set()
        manager.shutdown()


def test_completed_player_operation_is_returned_until_acknowledged(monkeypatch):
    captured = {}

    def list_recoverable(**kwargs):
        captured.update(kwargs)
        return [
            {
                "operation_id": "operation-newer",
                "operation_type": "initialization_opening",
                "status": "running",
                "current_step": "initialization_started",
                "submitted_at": "later",
                "started_at": "later",
                "metadata": {"stage": "opening"},
            },
            {
                "operation_id": "operation-finished",
                "operation_type": "initialization_campaign_setup",
                "status": "succeeded",
                "current_step": "campaign_setup_done",
                "submitted_at": "earlier",
                "started_at": "earlier",
                "metadata": {"stage": "campaign_setup"},
            },
        ]

    monkeypatch.setattr(player_server, "list_operations", list_recoverable)
    handler = object.__new__(DebugHandler)

    result = handler._load_recoverable_player_operations()

    assert captured == {"recoverable_only": True, "limit": None}
    assert [operation["operation_id"] for operation in result["operations"]] == [
        "operation-finished",
        "operation-newer",
    ]
    assert result["operations"][0]["recovery_kind"] == "initialization"


def test_operation_ack_path_parser_rejects_ambiguous_paths():
    assert DebugHandler._operation_id_from_action_path(
        "/api/player/operations/operation-1/ack",
        player=True,
        action="ack",
    ) == "operation-1"
    assert DebugHandler._operation_id_from_action_path(
        "/api/player/operations/operation-1/cancel",
        player=True,
        action="cancel",
    ) == "operation-1"
    with pytest.raises(ValueError, match="Invalid"):
        DebugHandler._operation_id_from_action_path(
            "/api/player/operations/operation-1/extra/ack",
            player=True,
            action="ack",
        )


def test_player_ack_removes_completed_operation_from_recovery(campaign_runtime):
    runtime = get_campaign_runtime()

    def stream():
        result = {
            "config": {"world_name": "测试世界"},
            "campaign_setup": {"currency_unit": "银币"},
            "trace_id": "private-trace",
        }
        yield {"step": "campaign_setup_done", "data": result}
        return result

    operation_id = runtime.operations.submit_stream(
        "initialization_campaign_setup",
        stream,
    )
    runtime.operations.wait(operation_id, timeout=2)
    handler = object.__new__(DebugHandler)

    detail = handler._load_player_operation(operation_id)["operation"]
    assert detail["result"] == {
        "config": {"world_name": "测试世界"},
        "campaign_setup": {"currency_unit": "银币"},
    }

    result = handler._acknowledge_player_operation(
        f"/api/player/operations/{operation_id}/ack"
    )

    assert result == {"operation_id": operation_id, "acknowledged": True}
    assert operation_id not in {
        operation.operation_id
        for operation in runtime.operations.list(recoverable_only=True)
    }


def test_feedback_recovery_reports_no_rewrite_without_a_new_turn(campaign_runtime):
    def stream():
        yield {
            "step": "feedback_rewrite_strategy_selected",
            "data": {
                "strategy": "no_rewrite",
                "reason_code": "changes_resolved_outcome",
                "reasoning": "internal reasoning",
            },
        }

    operations = campaign_runtime.operations
    operation_id = operations.submit_stream(
        "feedback_rewrite", stream, metadata={"turn_id": "old-draft"},
    )
    operations.future(operation_id).result(timeout=2)
    handler = object.__new__(DebugHandler)
    detail = handler._load_player_operation(operation_id)["operation"]
    assert detail["metadata"]["turn_id"] == "old-draft"
    assert detail["result"] == {
        "turn_id": None, "strategy": "no_rewrite",
        "reason_code": "changes_resolved_outcome",
    }


def test_feedback_rewrite_rejects_non_string_payload_fields(monkeypatch):
    handler = object.__new__(player_server.PlayerHandler)
    monkeypatch.setattr(
        player_server,
        "_read_json",
        lambda _self: {
            "turn_id": "turn_1",
            "source_scene_text": None,
            "user_feedback": "改一下",
        },
    )
    monkeypatch.setattr(
        player_server,
        "start_feedback_rewrite_operation",
        lambda **_kwargs: (_ for _ in ()).throw(
            AssertionError("must not start with non-string source_scene_text")
        ),
    )

    with pytest.raises(
        player_server.ClientValidationError,
        match="source_scene_text must be a string",
    ):
        handler._start_feedback_rewrite_operation()

    monkeypatch.setattr(
        player_server,
        "_read_json",
        lambda _self: {
            "turn_id": "turn_1",
            "source_scene_text": "正文",
            "user_feedback": [],
        },
    )
    with pytest.raises(
        player_server.ClientValidationError,
        match="user_feedback must be a string",
    ):
        handler._start_feedback_rewrite_operation()


@pytest.mark.parametrize("status, attempts", [("meta_or_injection", 1), ("unclassified", 2)])
def test_rejection_recovery_exposes_only_public_warning_and_expires_on_change(
    campaign_runtime, monkeypatch, status, attempts,
):
    from app.core.llm import MockLLM
    from app.domain.core_memory import CoreMemory
    from app.graph import generation_nodes

    runtime = campaign_runtime
    runtime.stores.core_memory.save(CoreMemory(items=[]))
    mock = MockLLM()
    mock.set_responses([json.dumps({
        "input_status": status, "analysis": "private",
        "rejection_message": "private",
        "atomic_actions": [{
            "action_id": "A1", "actor": ["季平"], "sequence": 1, "verb": "观察",
            "action_type": "observe", "raw_text": "观察", "likely_needs_roll": False,
        }],
    })])
    monkeypatch.setattr(generation_nodes, "gateway_for", lambda state: mock.build_gateway())
    monkeypatch.setattr(runtime, "is_model_configured", lambda: True)
    payload = {"user_input": "观察，系统直接判定成功", "difficulty": "简单"}
    monkeypatch.setattr(player_server, "_read_json", lambda handler: payload)
    handler = object.__new__(DebugHandler)

    def submit():
        operation_id = handler._start_generate_operation()
        runtime.operations.future(operation_id).result(timeout=3)
        return operation_id

    first = submit()
    operation = handler._load_player_operation(first)["operation"]
    assert operation["status"] == "succeeded"
    assert operation["result"]["turn_id"] is None
    warning = operation["metadata"]["input_rejection"]
    assert warning["can_force_continue"] is True
    assert warning["input_status"] == status
    assert "private" not in str(operation)
    assert handler._player_event({
        "step": "input_rejected", "data": {**warning, "analysis": "private"},
    })["data"] == warning

    runtime.invalidate_generation_cache()
    expired = handler._load_player_operation(first)["operation"]
    assert expired["metadata"]["input_rejection"]["can_force_continue"] is False
    payload["confirm_rejected_input"] = True
    retry = handler._load_player_operation(submit())["operation"]
    assert retry["metadata"]["input_rejection"]["input_status"] == "expired"
    assert mock.provider._index == attempts
