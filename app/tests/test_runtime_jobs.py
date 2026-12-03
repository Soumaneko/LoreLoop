import threading

import pytest

from app.graph import generation_graph
from app.runtime.operations import OperationManager, maintenance_job_payload
from app.tests.factories.domains import make_pending_turn


def test_maintenance_uses_operation_results_and_diagnostics():
    manager = OperationManager("campaign-1", max_workers=1)
    try:
        def maintain(*, trace_id):
            return trace_id

        success = manager.submit_callable(
            "maintenance_scene_summary", maintain, trace_id="trace-ok",
            metadata={"trace_id": "trace-ok", "turn_index": 3},
        )
        assert manager.future(success).result(timeout=2) == "trace-ok"

        def fail():
            raise ValueError("broken")

        failure = manager.submit_callable("maintenance_scene_summary", fail)
        with pytest.raises(ValueError, match="broken"):
            manager.future(failure).result(timeout=2)

        successful_job = maintenance_job_payload(manager.get(success))
        assert successful_job["status"] == "succeeded"
        assert successful_job["trace_id"] == "trace-ok"
        assert successful_job["turn_index"] == 3
        assert successful_job["started_at"] is not None
        assert successful_job["finished_at"] is not None
        failed_job = manager.get(failure)
        assert failed_job.status == "failed"
        assert failed_job.error_type == "ValueError"
        assert failed_job.error_message == "broken"
        assert manager.status_counts(operation_type="maintenance_scene_summary") == {
            "succeeded": 1, "failed": 1,
        }
        assert manager.list(recoverable_only=True) == []
    finally:
        manager.shutdown()


def test_save_lifecycle_drains_maintenance_scheduled_by_accepted_confirmation(campaign_runtime, monkeypatch):
    runtime = campaign_runtime
    manager = OperationManager(runtime.campaign_id, max_workers=1)
    runtime.operations.shutdown()
    runtime.operations = manager
    started = threading.Event()
    release = threading.Event()
    maintained = threading.Event()
    pending = make_pending_turn()
    runtime.pending_turns.add(pending)
    save_thread = threading.get_ident()

    def maintain():
        with runtime.uow() as uow:
            assert uow.current_state.load() is None
        maintained.set()

    def confirm():
        started.set()
        assert release.wait(timeout=2)
        assert runtime.begin_confirmation(pending, write_db=True, scene_text=None)
        runtime.invalidate_generation_cache()
        manager.submit_callable("maintenance_scene_summary", maintain)

    wait_for_idle = manager.wait_for_idle

    def release_then_drain(**kwargs):
        # Only release the confirmation once the save task owns lifecycle admission.
        if threading.get_ident() == save_thread:
            release.set()
        else:
            assert kwargs == {"operation_type": "maintenance_scene_summary"}
        wait_for_idle(**kwargs)

    monkeypatch.setattr(manager, "wait_for_idle", release_then_drain)
    operation = manager.submit_callable("confirmation", confirm)
    assert started.wait(timeout=2)
    try:
        with runtime.save_task(reject_active_operations=False):
            assert manager.get(operation).status == "succeeded"
            assert maintained.is_set()
    finally:
        release.set()


def test_compiled_generation_graph_reuses_configuration():
    builder = generation_graph.build_generation_graph
    builder.cache_clear()
    try:
        enabled = builder(canon_validation_is_enabled=True)
        assert builder(canon_validation_is_enabled=True) is enabled
        assert builder(canon_validation_is_enabled=False) is not enabled
    finally:
        builder.cache_clear()
