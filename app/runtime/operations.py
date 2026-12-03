from __future__ import annotations

import concurrent.futures
import copy
import threading
import time
import uuid
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable

from app.core.cancellation import (
    CancellationToken,
    bind_cancellation_token,
    raise_if_cancelled,
    reset_cancellation_token,
)
from app.core.diagnostics import DiagnosticLogger, NullDiagnosticLogger, record_local_failure
from app.core.client_error import ClientValidationError, describe_error
from app.runtime.runtime_feedback import notices_from_event
from app.core.llm.errors import LLMProviderError
from app.core.llm.provider_classification import classify_provider_error
from app.core.llm.token_usage import (
    bind_token_usage_sink,
    bind_token_usage_trace,
    reset_token_usage_sink,
    reset_token_usage_traces,
)
from app.runtime.operation_types import OPERATION_POLICIES, PLAYER_OPERATION_TYPES
from app.runtime.operation_models import (
    TERMINAL_OPERATION_STATUSES,
    OperationCancellationResult,
    OperationEvent,
    OperationEventBatch,
    OperationEventBuffer,
    OperationSnapshot,
    OperationStatus,
    operation_timestamp,
)


@dataclass
class _OperationRecord:
    operation_id: str
    campaign_id: str
    operation_type: str
    status: OperationStatus
    submitted_at: str
    event_buffer: OperationEventBuffer
    started_at: str | None = None
    finished_at: str | None = None
    acknowledged_at: str | None = None
    current_step: str | None = None
    request_id: str | None = None
    exclusive_key: str | None = None
    result: Any = None
    error_type: str | None = None
    error_message: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    cancellation: CancellationToken = field(default_factory=CancellationToken)
    usage_trace_ids: set[str] = field(default_factory=set)

    def snapshot(self) -> OperationSnapshot:
        return OperationSnapshot(
            operation_id=self.operation_id,
            campaign_id=self.campaign_id,
            operation_type=self.operation_type,
            status=self.status,
            submitted_at=self.submitted_at,
            started_at=self.started_at,
            finished_at=self.finished_at,
            acknowledged_at=self.acknowledged_at,
            current_step=self.current_step,
            request_id=self.request_id,
            result=copy.deepcopy(self.result),
            error_type=self.error_type,
            error_message=self.error_message,
            metadata=copy.deepcopy(self.metadata),
        )


class OperationManager:
    """Own long-running pipeline execution independently from HTTP clients."""

    def __init__(
        self,
        campaign_id: str,
        *,
        max_workers: int = 2,
        max_history: int = 200,
        max_events_per_operation: int = 100,
        diagnostics: DiagnosticLogger | NullDiagnosticLogger | None = None,
        history=None,
    ) -> None:
        if max_workers < 1:
            raise ValueError("max_workers must be >= 1")
        if max_history < 1:
            raise ValueError("max_history must be >= 1")
        if max_events_per_operation < 1:
            raise ValueError("max_events_per_operation must be >= 1")
        self.campaign_id = campaign_id
        self.diagnostics = diagnostics or NullDiagnosticLogger()
        self.history = history
        self.executor = concurrent.futures.ThreadPoolExecutor(max_workers=max_workers)
        self._max_history = max_history
        self._max_events_per_operation = max_events_per_operation
        self._guard = threading.RLock()
        self._condition = threading.Condition(self._guard)
        self._records: OrderedDict[str, _OperationRecord] = OrderedDict()
        self._futures: dict[str, concurrent.futures.Future] = {}
        self._request_index: dict[str, str] = {}
        self._exclusive_index: dict[str, str] = {}
        self._shutdown = False

    def submit_stream(
        self,
        operation_type: str,
        stream_factory: Callable,
        /,
        *args,
        request_id: str | None = None,
        exclusive_key: str | None = None,
        metadata: dict[str, Any] | None = None,
        **kwargs,
    ) -> str:
        clean_type = str(operation_type).strip()
        if not clean_type:
            raise ValueError("operation_type cannot be empty")
        clean_request_id = str(request_id).strip() if request_id is not None else None
        if request_id is not None and not clean_request_id:
            raise ValueError("request_id cannot be empty")
        clean_exclusive_key = (
            str(exclusive_key).strip() if exclusive_key is not None else None
        )
        if exclusive_key is not None and not clean_exclusive_key:
            raise ValueError("exclusive_key cannot be empty")
        with self._condition:
            if self._shutdown:
                raise RuntimeError("operation manager is shut down")
            if clean_request_id is not None:
                existing_id = self._request_index.get(clean_request_id)
                if existing_id is not None:
                    existing = self._records[existing_id]
                    if existing.operation_type != clean_type:
                        raise ValueError(
                            "request_id is already used by a different operation type"
                        )
                    return existing_id
            if clean_exclusive_key is not None:
                active_id = self._exclusive_index.get(clean_exclusive_key)
                if active_id is not None:
                    raise ClientValidationError("已有任务正在执行，请等待当前任务完成。")

            operation_id = uuid.uuid4().hex
            record = _OperationRecord(
                operation_id=operation_id,
                campaign_id=self.campaign_id,
                operation_type=clean_type,
                status="queued",
                submitted_at=operation_timestamp(),
                request_id=clean_request_id,
                exclusive_key=clean_exclusive_key,
                metadata=copy.deepcopy(metadata or {}),
                event_buffer=OperationEventBuffer(
                    operation_id,
                    max_events=self._max_events_per_operation,
                ),
            )
            self._records[operation_id] = record
            if clean_request_id is not None:
                self._request_index[clean_request_id] = operation_id
            if clean_exclusive_key is not None:
                self._exclusive_index[clean_exclusive_key] = operation_id
            try:
                future = self.executor.submit(
                    self._run_stream,
                    operation_id,
                    stream_factory,
                    args,
                    kwargs,
                )
            except BaseException:
                self._remove_record_locked(operation_id)
                raise
            self._futures[operation_id] = future
            self._condition.notify_all()
            return operation_id

    def submit_callable(
        self,
        operation_type: str,
        fn: Callable,
        /,
        *args,
        request_id: str | None = None,
        exclusive_key: str | None = None,
        metadata: dict[str, Any] | None = None,
        **kwargs,
    ) -> str:
        def callable_stream():
            result = fn(*args, **kwargs)
            if False:
                yield None
            return result

        return self.submit_stream(
            operation_type,
            callable_stream,
            request_id=request_id,
            exclusive_key=exclusive_key,
            metadata=metadata,
        )

    def future(self, operation_id: str) -> concurrent.futures.Future:
        with self._guard:
            self._require_record_locked(operation_id)
            future = self._futures.get(operation_id)
            if future is None:
                raise RuntimeError("operation future is no longer available")
            return future

    def emit(
        self,
        operation_id: str,
        step: str,
        data: dict[str, Any] | None = None,
    ) -> OperationEvent:
        with self._condition:
            record = self._require_record_locked(operation_id)
            if record.status in TERMINAL_OPERATION_STATUSES:
                raise RuntimeError("cannot append events to a terminal operation")
            event = record.event_buffer.append(step, data)
            if event.step != "runtime_notice":
                record.current_step = event.step
            if step in {"scene_written", "initialization_pending"} and data:
                if data.get("group_id"):
                    record.metadata.setdefault("group_id", data["group_id"])
                if data.get("turn_id"):
                    record.metadata["generated_turn_id"] = data["turn_id"]
            if step == "feedback_rewrite_strategy_selected" and data:
                record.metadata["rewrite_decision"] = {
                    key: data.get(key) for key in ("strategy", "reason_code")
                }
            trace_id = (data or {}).get("trace_id")
            if trace_id and not record.metadata.get("trace_id"):
                record.metadata["trace_id"] = str(trace_id)
            if trace_id and bind_token_usage_trace(str(trace_id)):
                record.usage_trace_ids.add(str(trace_id))
            self._condition.notify_all()
            return event

    def _emit_llm_usage(
        self,
        operation_id: str,
        raw_data: dict[str, Any],
    ) -> None:
        with self._condition:
            record = self._require_record_locked(operation_id)
            if record.status in TERMINAL_OPERATION_STATUSES:
                return
            data = dict(raw_data)
            data.pop("_call_id", None)
            task = str(data.get("task", "")).strip()
            if not task:
                return
            call_index = data.get("call_index")
            if (
                not isinstance(call_index, int)
                or isinstance(call_index, bool)
                or call_index < 1
            ):
                return
            record.event_buffer.append("llm_usage", data)
            self._condition.notify_all()

    def get(self, operation_id: str) -> OperationSnapshot | None:
        with self._guard:
            record = self._records.get(operation_id)
            return record.snapshot() if record is not None else None

    def list(
        self,
        *,
        status: OperationStatus | None = None,
        operation_type: str | None = None,
        active_only: bool = False,
        recoverable_only: bool = False,
        limit: int | None = 100,
    ) -> list[OperationSnapshot]:
        if limit is not None and limit < 1:
            return []
        with self._guard:
            snapshots = [
                record.snapshot()
                for record in reversed(self._records.values())
                if (status is None or record.status == status)
                and (operation_type is None or record.operation_type == operation_type)
                and (
                    not active_only
                    or record.status not in TERMINAL_OPERATION_STATUSES
                )
                and (
                    not recoverable_only
                    or record.status not in TERMINAL_OPERATION_STATUSES
                    or (
                        record.operation_type in PLAYER_OPERATION_TYPES
                        and record.acknowledged_at is None
                    )
                )
            ]
        return snapshots if limit is None else snapshots[:limit]

    def acknowledge(self, operation_id: str) -> OperationSnapshot:
        with self._condition:
            record = self._require_record_locked(operation_id)
            if record.status not in TERMINAL_OPERATION_STATUSES:
                raise RuntimeError("cannot acknowledge an active operation")
            if record.acknowledged_at is None:
                record.acknowledged_at = operation_timestamp()
                self._trim_history_locked()
                self._condition.notify_all()
            return record.snapshot()

    def cancel(self, operation_id: str) -> OperationCancellationResult:
        with self._condition:
            record = self._require_record_locked(operation_id)
            if record.status in TERMINAL_OPERATION_STATUSES:
                return OperationCancellationResult(
                    operation_id=operation_id,
                    status="already_completed",
                    operation_status=record.status,
                )

            already_requested = record.cancellation.requested
            if not record.cancellation.request():
                return OperationCancellationResult(
                    operation_id=operation_id,
                    status="already_completed",
                    operation_status=record.status,
                )

            future = self._futures.get(operation_id)
            if record.status == "queued" and future is not None and future.cancel():
                self._finish(operation_id, status="cancelled")
                return OperationCancellationResult(
                    operation_id=operation_id,
                    status="cancelled",
                    operation_status="cancelled",
                )

            if not already_requested:
                record.event_buffer.append("cancellation_requested", {})
                record.current_step = "cancellation_requested"
            self._condition.notify_all()
            return OperationCancellationResult(
                operation_id=operation_id,
                status="cancellation_requested",
                operation_status=record.status,
            )

    def cancel_active(self, *, stop_accepting_new: bool = False) -> int:
        """Cancel current work, optionally closing the submission gate atomically."""
        with self._condition:
            if stop_accepting_new:
                self._shutdown = True
            operation_ids = [
                record.operation_id
                for record in self._records.values()
                if record.status not in TERMINAL_OPERATION_STATUSES
            ]
            self._condition.notify_all()
        for operation_id in operation_ids:
            self.cancel(operation_id)
        return len(operation_ids)

    def status_counts(self, *, operation_type: str | None = None) -> dict[str, int]:
        with self._guard:
            return dict(Counter(
                record.status for record in self._records.values()
                if operation_type is None or record.operation_type == operation_type
            ))

    def read_events(
        self,
        operation_id: str,
        *,
        after_sequence: int = 0,
        wait_timeout: float | None = None,
    ) -> OperationEventBatch:
        if wait_timeout is not None and wait_timeout < 0:
            raise ValueError("wait_timeout must be >= 0")
        deadline = None if wait_timeout is None else time.monotonic() + wait_timeout
        with self._condition:
            while True:
                record = self._require_record_locked(operation_id)
                window = record.event_buffer.read(after_sequence=after_sequence)
                if (
                    window.events
                    or record.status in TERMINAL_OPERATION_STATUSES
                    or wait_timeout is None
                ):
                    return self._event_batch(record, window)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return self._event_batch(record, window)
                self._condition.wait(remaining)

    def wait(
        self,
        operation_id: str,
        *,
        timeout: float | None = None,
    ) -> OperationSnapshot:
        with self._guard:
            record = self._require_record_locked(operation_id)
            future = self._futures.get(operation_id)
            if future is None:
                return record.snapshot()
        try:
            future.result(timeout=timeout)
        except concurrent.futures.TimeoutError:
            raise
        except Exception:
            pass
        snapshot = self.get(operation_id)
        if snapshot is None:
            raise KeyError(f"operation not found: {operation_id}")
        return snapshot

    def wait_for_idle(self, *, operation_type: str | None = None) -> None:
        while True:
            with self._guard:
                futures = [
                    future for operation_id, future in self._futures.items()
                    if not future.done() and (
                        operation_type is None
                        or self._records[operation_id].operation_type == operation_type
                    )
                ]
            if not futures:
                return
            concurrent.futures.wait(futures)

    def shutdown(self, *, wait: bool = True) -> None:
        with self._condition:
            self._shutdown = True
            self._condition.notify_all()
        self.executor.shutdown(wait=wait)

    def _publish_notice(self, operation_id: str, code: str, message: str) -> None:
        operation = self.get(operation_id)
        notice = {"notice_id": f"{operation_id}:{code}", "code": code, "message": message,
                  "operation_type": operation.operation_type, "created_at": operation_timestamp()}
        if self.history is not None:
            try:
                notice = self.history.record_runtime_notice(operation_id, operation.operation_type, code, message)
            except Exception as exc:
                notice["message"] += "\n运行提示未能保存。" + record_local_failure(
                    exc, source="runtime_notice", logger=self.diagnostics, operation_id=operation_id,
                )
        self.emit(operation_id, "runtime_notice", notice)

    def _run_stream(
        self,
        operation_id: str,
        stream_factory: Callable,
        args: tuple,
        kwargs: dict,
    ) -> Any:
        with self._condition:
            record = self._require_record_locked(operation_id)
            record.status = "running"
            record.started_at = operation_timestamp()
            self._condition.notify_all()
        stream = None
        cancelled = False
        context_token = bind_cancellation_token(record.cancellation)
        usage_context_token = bind_token_usage_sink(
            lambda data: self._emit_llm_usage(operation_id, data)
        )
        try:
            raise_if_cancelled()
            stream = iter(stream_factory(*args, **kwargs))
            while True:
                raise_if_cancelled()
                try:
                    raw_event = next(stream)
                except StopIteration as stop:
                    result = stop.value
                    break
                raise_if_cancelled()
                if not isinstance(raw_event, dict):
                    raise TypeError("operation stream events must be dicts")
                step = raw_event.get("step")
                data = raw_event.get("data", {})
                self.emit(operation_id, step, data)
                for notice in notices_from_event(step, data):
                    self._publish_notice(operation_id, notice["code"], notice["message"])
            if record.operation_type == "maintenance_scene_summary" and isinstance(result, dict):
                for notice in notices_from_event("maintenance_finished", result):
                    self._publish_notice(operation_id, notice["code"], notice["message"])
            raise_if_cancelled()
        except concurrent.futures.CancelledError:
            cancelled = True
        except BaseException as exc:
            with self._guard:
                failed = self._records.get(operation_id)
                metadata = dict(failed.metadata) if failed is not None else {}
                current_step = failed.current_step if failed is not None else None
                operation_type = failed.operation_type if failed is not None else None
            details = {
                key: metadata[key]
                for key in (
                    "turn_id",
                    "group_id",
                    "kind",
                    "stage",
                )
                if metadata.get(key) is not None
            }
            if current_step is not None:
                details["current_step"] = current_step
            if isinstance(exc, LLMProviderError):
                provider_code, provider_message = classify_provider_error(exc)
                error_type = provider_code
                error_message = provider_message
                details["error_type"] = provider_code
                details["provider_error_type"] = type(exc).__name__
                details["provider_message"] = str(exc)
            else:
                error_type = "ClientValidationError" if isinstance(exc, ClientValidationError) else type(exc).__name__
                error_message = exc.public_message if isinstance(exc, ClientValidationError) else str(exc)
                details["error_type"] = error_type
            diagnostic = record_local_failure(
                exc, source="operation_manager", logger=self.diagnostics,
                trace_id=metadata.get("trace_id"), operation_id=operation_id,
                campaign_id=self.campaign_id, operation_type=operation_type,
                turn_index=metadata.get("turn_index"), details=details,
            )
            _, public_code, public_message = describe_error(exc)
            from app.core.crash_logging import _redact_known_secrets
            public_message = _redact_known_secrets(
                public_message, secrets=getattr(self.diagnostics, "secrets", ()),
            )
            with self._guard:
                self._records[operation_id].metadata["public_failure"] = {
                    "code": public_code, "message": public_message + "\n" + diagnostic,
                }
            notice_message = public_message
            if operation_type == "confirmation":
                notice_message = "确认任务未正常结束，请核实确认结果。" + notice_message
            elif operation_type == "maintenance_scene_summary":
                notice_message = "后台摘要整理未完成；已确认的回合仍然有效。" + notice_message
            self._publish_notice(operation_id, public_code, notice_message + "\n" + diagnostic)
            self._finish(
                operation_id,
                status="failed",
                error_type=error_type,
                error_message=error_message,
            )
            raise
        finally:
            if stream is not None:
                close = getattr(stream, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception:
                        pass
            reset_token_usage_traces(record.usage_trace_ids)
            reset_token_usage_sink(usage_context_token)
            reset_cancellation_token(context_token)
        if cancelled:
            self._finish(operation_id, status="cancelled")
            return None
        self._finish(operation_id, status="succeeded", result=result)
        return result

    def _finish(
        self,
        operation_id: str,
        *,
        status: OperationStatus,
        result: Any = None,
        error_type: str | None = None,
        error_message: str | None = None,
    ) -> None:
        with self._condition:
            record = self._records.get(operation_id)
            if record is None:
                return
            record.status = status
            record.finished_at = operation_timestamp()
            record.result = copy.deepcopy(result)
            record.error_type = error_type
            record.error_message = error_message
            if status == "succeeded":
                self._retire_previous_results(record)
            if record.exclusive_key is not None:
                active_id = self._exclusive_index.get(record.exclusive_key)
                if active_id == operation_id:
                    self._exclusive_index.pop(record.exclusive_key, None)
            self._trim_history_locked()
            self._condition.notify_all()

    def _trim_history_locked(self) -> None:
        while len(self._records) > self._max_history:
            removable_id = next(
                (
                    operation_id
                    for operation_id, record in self._records.items()
                    if record.status in TERMINAL_OPERATION_STATUSES
                    and self._futures[operation_id].done()
                ),
                None,
            )
            if removable_id is None:
                return
            self._remove_record_locked(removable_id)

    def _retire_previous_results(self, completed: _OperationRecord) -> None:
        if completed.operation_type not in PLAYER_OPERATION_TYPES:
            return
        if completed.metadata.get("write_db") is False:
            return
        group_id = completed.metadata.get("group_id")
        policy = OPERATION_POLICIES[completed.operation_type]
        for record in self._records.values():
            if record.operation_id == completed.operation_id:
                break
            if (
                record.status not in TERMINAL_OPERATION_STATUSES
                or record.acknowledged_at is not None
                or record.operation_type not in PLAYER_OPERATION_TYPES
            ):
                continue
            same_type = (
                record.operation_type == completed.operation_type
                and record.metadata.get("group_id") == group_id
            )
            revised_draft = (
                completed.current_step == "scene_written"
                and policy.recovery_kind == "generation"
                and OPERATION_POLICIES[record.operation_type].recovery_kind == "generation"
                and group_id is not None and record.metadata.get("group_id") == group_id
            )
            retried_generation = (
                completed.operation_type == record.operation_type == "generation"
                and record.status in {"failed", "cancelled"}
                and record.metadata.get("group_id") is None
            )
            confirmed_draft = (
                completed.operation_type == "confirmation"
                and group_id is not None and record.metadata.get("group_id") == group_id
            )
            finished_setup = (
                completed.operation_type == "initialization_opening"
                and record.operation_type == "initialization_campaign_setup"
            )
            if same_type or revised_draft or retried_generation or confirmed_draft or finished_setup:
                record.acknowledged_at = completed.finished_at

    def _remove_record_locked(self, operation_id: str) -> None:
        record = self._records.pop(operation_id, None)
        self._futures.pop(operation_id, None)
        if record is not None and record.request_id is not None:
            self._request_index.pop(record.request_id, None)
        if record is not None and record.exclusive_key is not None:
            active_id = self._exclusive_index.get(record.exclusive_key)
            if active_id == operation_id:
                self._exclusive_index.pop(record.exclusive_key, None)

    def _require_record_locked(self, operation_id: str) -> _OperationRecord:
        record = self._records.get(operation_id)
        if record is None:
            raise KeyError(f"operation not found: {operation_id}")
        return record

    @staticmethod
    def _event_batch(
        record: _OperationRecord,
        window: OperationEventWindow,
    ) -> OperationEventBatch:
        return OperationEventBatch(
            operation_id=record.operation_id,
            status=record.status,
            current_step=record.current_step,
            events=window.events,
            first_available_sequence=window.first_available_sequence,
            last_sequence=window.last_sequence,
            truncated=window.truncated,
        )


def maintenance_job_payload(operation: OperationSnapshot) -> dict[str, Any]:
    return {
        **operation.as_dict(),
        "job_id": operation.operation_id,
        "job_type": operation.operation_type.removeprefix("maintenance_"),
        "trace_id": operation.metadata.get("trace_id"),
        "turn_index": operation.metadata.get("turn_index"),
    }
