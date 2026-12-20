"""Public application API used by the debug server and local tools."""

from typing import Any

from app.core.client_error import ClientValidationError
from app.core.crash_logging import _redact_known_secrets
from app.core.llm.errors import LLMProviderError
from app.domain.core_memory import CampaignSetupAgent, CampaignSetupProposal
from app.graph.confirmation_graph import confirm_stream
from app.graph.generation_graph import (
    feedback_rewrite_stream,
    generate_turn_stream,
    rephrase_turn_stream,
    reroll_turn_stream,
)
from app.graph.initialization_graph import initialization_stream
from app.graph.opening_rewrite import rewrite_opening_stream
from app.graph.initialization_helpers import (
    generate_campaign_setup_stream,
    preview_initialization_config,
    validate_initialization_config,
)
from app.runtime.debug_state import load_debug_state
from app.runtime.player_records import (
    load_player_events as _load_player_events,
    load_player_records as _load_player_records,
    update_player_record as _update_player_record,
)
from app.runtime.core_memory import (
    load_core_memory_items as _load_core_memory_items,
    save_core_memory_items as _save_core_memory_items,
)
from app.runtime.player_state import (
    choose_event_reward as _choose_event_reward,
    load_player_history,
    load_player_state,
)
from app.runtime.settings import (
    current_rules,
    save_canon_validation,
    save_dice_display,
    save_difficulty,
    save_experience_mode,
    save_max_chars,
)
from app.runtime.reader_preferences import (
    load_reader_preferences,
    save_reader_preferences,
)
from app.runtime.model_config import (
    activate_model_config,
    delete_model_config,
    effective_gateway_factory,
    list_model_configs,
    model_config_status,
    save_model_config,
    test_model_connection,
)
from app.runtime.models_dev_catalog import catalog_response as model_presets
from app.runtime.opening_presets import list_opening_presets
from app.runtime.preset_compiler import compile_user_opening_preset_stream
from app.runtime.user_opening_presets import (
    create_user_opening_preset,
    delete_user_opening_preset,
    discard_user_opening_preset_draft,
    import_user_opening_preset,
    export_user_opening_preset,
    get_user_opening_preset,
    list_user_opening_presets,
    update_user_opening_preset,
    validate_user_opening_preset_import,
)
from app.runtime.initialization_draft import (
    load_initialization_draft,
    save_initialization_draft,
)
from app.runtime.saves import (
    copy_save,
    create_save,
    delete_save,
    export_save_archive,
    import_save_archive,
    list_saves,
    rename_save,
    switch_save,
)
from app.runtime.session import get_campaign_runtime
from app.runtime.operation_models import OperationStatus
from app.runtime.operation_types import operation_policy
from app.runtime.operations import maintenance_job_payload


def _submit_managed_operation(
    operation_type: str,
    stream_factory,
    /,
    *args,
    request_id: str | None = None,
    metadata: dict | None = None,
    **kwargs,
) -> str:
    policy = operation_policy(operation_type)
    runtime = get_campaign_runtime()
    with runtime.operation_submission():
        if not runtime.is_model_configured():
            raise ClientValidationError("请先在模型设置中配置并测试连接")
        return runtime.operations.submit_stream(
            policy.operation_type,
            stream_factory,
            *args,
            request_id=request_id,
            exclusive_key=policy.exclusive_key,
            metadata=metadata,
            **kwargs,
        )


def start_generation_operation(
    user_input: str,
    *,
    request_id: str | None = None,
    difficulty: str | None = None,
    max_chars: int | None = None,
    confirm_rejected_input: bool = False,
) -> str:
    with get_campaign_runtime().operation_submission():
        rules = current_rules(difficulty=difficulty, max_chars=max_chars)
        return _submit_managed_operation(
            "generation",
            generate_turn_stream,
            user_input,
            rules=rules,
            confirm_rejected_input=confirm_rejected_input,
            request_id=request_id,
            metadata={"user_input": user_input, "difficulty": rules.difficulty},
        )


def _start_pending_variant_operation(
    operation_type: str,
    stream_factory,
    turn_id: str,
    *,
    request_id: str | None = None,
) -> str:
    runtime = get_campaign_runtime()
    with runtime.operation_submission():
        pending = runtime.pending_turns.get(turn_id)
        if pending is None:
            raise ClientValidationError("Pending turn not found. Generate a scene before retrying.")
        return _submit_managed_operation(
            operation_type,
            stream_factory,
            turn_id,
            request_id=request_id,
            metadata={
                "turn_id": turn_id,
                "group_id": pending.group_id,
                "user_input": pending.user_input,
                "retry_mode": operation_type,
            },
        )


def start_rephrase_operation(
    turn_id: str,
    *,
    request_id: str | None = None,
) -> str:
    return _start_pending_variant_operation(
        "rephrase",
        rephrase_turn_stream,
        turn_id,
        request_id=request_id,
    )


def start_reroll_operation(
    turn_id: str,
    *,
    request_id: str | None = None,
) -> str:
    return _start_pending_variant_operation(
        "reroll",
        reroll_turn_stream,
        turn_id,
        request_id=request_id,
    )


def start_feedback_rewrite_operation(
    turn_id: str,
    *,
    source_scene_text: str,
    user_feedback: str,
    request_id: str | None = None,
) -> str:
    runtime = get_campaign_runtime()
    with runtime.operation_submission():
        pending = runtime.pending_turns.get(turn_id)
        if pending is None:
            raise ClientValidationError("Pending turn not found. Generate a scene before rewriting.")
        return _submit_managed_operation(
            "feedback_rewrite",
            feedback_rewrite_stream,
            turn_id,
            source_scene_text=source_scene_text,
            user_feedback=user_feedback,
            request_id=request_id,
            metadata={
                "turn_id": turn_id,
                "group_id": pending.group_id,
                "user_input": pending.user_input,
            },
        )


def start_opening_rewrite_operation(
    turn_id: str,
    *,
    request_id: str | None = None,
) -> str:
    runtime = get_campaign_runtime()
    with runtime.operation_submission():
        pending = runtime.pending_openings.get(turn_id)
        if pending is None:
            raise ClientValidationError("Pending opening not found.")
        variants = runtime.pending_openings.variants(pending.group_id)
        version_index = max(item.version_index for item in variants) + 1
        return _submit_managed_operation(
            "opening_rewrite",
            rewrite_opening_stream,
            turn_id,
            request_id=request_id,
            metadata={
                "turn_id": turn_id,
                "group_id": pending.group_id,
                "version_index": version_index,
                "opening": True,
                "user_input": "",
            },
        )


def start_confirmation_operation(
    turn_id: str,
    *,
    write_db: bool = True,
    scene_text: str | None = None,
    request_id: str | None = None,
) -> str:
    runtime = get_campaign_runtime()
    with runtime.operation_submission():
        pending = runtime.pending_turns.get(turn_id)
        opening = runtime.pending_openings.get(turn_id)
        selected = pending or opening
        if selected is None:
            raise ClientValidationError("Pending turn not found. Generate a scene before confirming.")
        return _submit_managed_operation(
            "confirmation",
            confirm_stream,
            turn_id,
            write_db=write_db,
            scene_text=scene_text,
            request_id=request_id,
            metadata={
                "turn_id": turn_id,
                "kind": "turn" if pending is not None else "opening",
                "user_input": getattr(selected, "user_input", ""),
                "write_db": write_db,
                "group_id": selected.group_id,
            },
        )


def save_pending_scene_edit(
    turn_id: str,
    scene_text: str | None,
) -> dict:
    return get_campaign_runtime().save_pending_scene_edit(turn_id, scene_text)


def choose_event_reward(
    offer_id: str,
    option_id: str | None = None,
) -> dict:
    """Deterministically apply the player's Event aftermath reward choice."""
    return _choose_event_reward(offer_id=offer_id, option_id=option_id)


def load_player_records(view: str = "general") -> dict:
    """Return the player-visible archive projection for the records drawer."""
    return _load_player_records(view=view)


def update_player_record(
    kind: str,
    record_id: str,
    payload: dict | None,
    view: str = "general",
) -> dict:
    """Update one existing continuity/NPC/Setting record from the player UI."""
    return _update_player_record(kind, record_id, payload, view=view)


def load_player_events() -> dict:
    """Return the creator-mode read-only Director Event browse projection."""
    return _load_player_events()


def load_core_memory_items() -> dict:
    """Return the creator-mode Core Memory item editor projection."""
    return _load_core_memory_items()


def save_core_memory_items(payload: dict) -> dict:
    """Persist the curated Core Memory item list from the creator editor."""
    return _save_core_memory_items(payload)


def record_player_diagnostic(payload: dict[str, Any]) -> dict[str, bool]:
    severity = str(payload.get("severity", "error")).strip().lower()
    if severity not in {"warning", "error"}:
        raise ClientValidationError("severity must be warning or error")
    code = str(payload.get("code", "player_frontend_error")).strip()
    if not code or len(code) > 120:
        raise ClientValidationError("diagnostic code must contain 1-120 characters")
    message = str(payload.get("message", "")).strip()
    if not message:
        raise ClientValidationError("diagnostic message is required")
    runtime = get_campaign_runtime()
    logger = runtime.diagnostics
    log = logger.warning if severity == "warning" else logger.error
    log(
        source="player_frontend",
        code=code,
        message=message[:2000],
        campaign_id=runtime.campaign_id,
        details={
            "context": str(payload.get("context", ""))[:120],
            "stack": str(payload.get("stack", ""))[:8000],
            "path": str(payload.get("path", ""))[:500],
        },
    )
    return {"recorded": True}


def generate_preset_campaign_setup(payload: dict[str, Any]) -> CampaignSetupProposal:
    config = validate_initialization_config(payload)
    if not config.protagonist_introduction:
        raise ClientValidationError("请先填写主角介绍。")
    factory = effective_gateway_factory()
    if not factory.is_configured:
        raise ClientValidationError("请先在模型设置中配置并测试连接，再生成世界惯例。")
    try:
        return CampaignSetupAgent(factory()).generate(config=config)
    except LLMProviderError as exc:
        raise type(exc)(_redact_known_secrets(str(exc), secrets=(factory.config.api_key,))) from None


def start_campaign_setup_operation(
    payload: dict,
    *,
    request_id: str | None = None,
) -> str:
    return _submit_managed_operation(
        "initialization_campaign_setup",
        generate_campaign_setup_stream,
        payload,
        request_id=request_id,
        metadata={"stage": "campaign_setup"},
    )


def start_initialization_operation(
    payload: dict,
    *,
    request_id: str | None = None,
) -> str:
    return _submit_managed_operation(
        "initialization_opening",
        initialization_stream,
        payload,
        request_id=request_id,
        metadata={"stage": "opening"},
    )


def get_operation(operation_id: str) -> dict | None:
    operation = get_campaign_runtime().operations.get(operation_id)
    return operation.as_dict() if operation is not None else None


def acknowledge_operation(operation_id: str) -> dict:
    return get_campaign_runtime().operations.acknowledge(operation_id).as_dict()


def cancel_operation(operation_id: str) -> dict:
    runtime = get_campaign_runtime()
    operation = runtime.operations.get(operation_id)
    if operation is None:
        raise ClientValidationError("Operation not found")
    policy = operation_policy(operation.operation_type)
    if not policy.player_visible or not policy.cancellable:
        raise ClientValidationError("This operation cannot be cancelled")
    return runtime.operations.cancel(operation_id).as_dict()


def list_operations(
    *,
    status: OperationStatus | None = None,
    operation_type: str | None = None,
    active_only: bool = False,
    recoverable_only: bool = False,
    limit: int | None = 100,
) -> list[dict]:
    return [
        operation.as_dict()
        for operation in get_campaign_runtime().operations.list(
            status=status,
            operation_type=operation_type,
            active_only=active_only,
            recoverable_only=recoverable_only,
            limit=limit,
        )
    ]


def get_maintenance_job(job_id: str) -> dict | None:
    operation = get_campaign_runtime().operations.get(job_id)
    if operation is None or operation.operation_type != "maintenance_scene_summary":
        return None
    return maintenance_job_payload(operation)


def list_maintenance_jobs(
    *,
    status: OperationStatus | None = None,
    job_type: str | None = None,
    limit: int = 100,
) -> list[dict]:
    if job_type not in (None, "scene_summary"):
        return []
    return [
        maintenance_job_payload(operation)
        for operation in get_campaign_runtime().operations.list(
            status=status, operation_type="maintenance_scene_summary", limit=limit,
        )
    ]


def undo_last_turn() -> dict:
    return get_campaign_runtime().undo()


def redo_last_turn() -> dict:
    return get_campaign_runtime().redo()


def discard_pending_turn(turn_id: str) -> dict:
    return get_campaign_runtime().discard_pending_turn(turn_id)


__all__ = [
    "acknowledge_operation",
    "cancel_operation",
    "choose_event_reward",
    "create_save",
    "copy_save",
    "compile_user_opening_preset_stream",
    "create_user_opening_preset",
    "delete_save",
    "delete_user_opening_preset",
    "discard_user_opening_preset_draft",
    "import_user_opening_preset",
    "export_save_archive",
    "export_user_opening_preset",
    "discard_pending_turn",
    "get_operation",
    "get_maintenance_job",
    "get_user_opening_preset",
    "import_save_archive",
    "load_debug_state",
    "load_player_history",
    "load_player_records",
    "load_player_state",
    "load_initialization_draft",
    "load_reader_preferences",
    "list_user_opening_presets",
    "activate_model_config",
    "delete_model_config",
    "list_model_configs",
    "model_config_status",
    "model_presets",
    "list_maintenance_jobs",
    "list_operations",
    "list_saves",
    "rename_save",
    "preview_initialization_config",
    "redo_last_turn",
    "save_dice_display",
    "save_canon_validation",
    "save_difficulty",
    "save_experience_mode",
    "load_player_events",
    "load_core_memory_items",
    "save_core_memory_items",
    "save_initialization_draft",
    "save_max_chars",
    "save_model_config",
    "save_pending_scene_edit",
    "record_player_diagnostic",
    "save_reader_preferences",
    "start_confirmation_operation",
    "start_generation_operation",
    "start_feedback_rewrite_operation",
    "start_initialization_operation",
    "start_opening_rewrite_operation",
    "start_rephrase_operation",
    "start_reroll_operation",
    "start_campaign_setup_operation",
    "generate_preset_campaign_setup",
    "switch_save",
    "test_model_connection",
    "undo_last_turn",
    "update_player_record",
    "update_user_opening_preset",
    "validate_user_opening_preset_import",
]
