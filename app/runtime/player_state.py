from __future__ import annotations

from typing import Any

from app.core.client_error import ClientValidationError
from app.domain.current_state.changes import add_described_inventory_item
from app.domain.world_setting.schemas import setting_match_terms
from .current_state_access import load_effective_current_state
from .serialization import model_data
from .session import CampaignRuntime, get_campaign_runtime
from .settings import current_rules


PLAYER_HISTORY_PAGE_SIZE = 5
HISTORY_NAVIGATION_EXCERPT_LENGTH = 32


def _project_reward_offer(offer) -> dict[str, Any]:
    return {
        "offer_id": offer.offer_id,
        "event_id": offer.event_id,
        "event_title": offer.event_title,
        "turn_index": offer.turn_index,
        "status": offer.status,
        "options": [
            {
                "option_id": option.option_id,
                "kind": option.kind,
                "title": option.title,
                "provenance": option.provenance,
                "item_name": option.item_name,
                "quantity": option.quantity,
                "description": option.description,
                "amount": option.amount,
                "unit": option.unit,
            }
            for option in offer.options
        ],
    }


def _project_history(turns) -> list[dict[str, Any]]:
    return [
        {
            "turn_index": turn.turn_index,
            "user_input": turn.user_input,
            "scene_text": turn.scene_text,
            "closing_prompt": turn.closing_prompt,
            "action_preview": model_data(turn.action_preview),
            "player_resolution": model_data(turn.player_resolution),
            "token_usage": turn.token_usage,
        }
        for turn in turns
    ]


def _user_input_excerpt(user_input: str) -> str:
    text = " ".join(user_input.split())
    if len(text) <= HISTORY_NAVIGATION_EXCERPT_LENGTH:
        return text
    return f"{text[:HISTORY_NAVIGATION_EXCERPT_LENGTH - 1]}…"


def _history_navigation(runtime: CampaignRuntime) -> list[dict[str, Any]]:
    with runtime.uow() as uow:
        with uow.short_term as short_store:
            entries = short_store.list_navigation_entries()
    return [
        {
            "turn_index": turn_index,
            "user_input_excerpt": _user_input_excerpt(user_input),
        }
        for turn_index, user_input in entries
    ]


def _project_text_highlights(
    runtime: CampaignRuntime,
    *,
    texts: list[str],
    player_name: str,
) -> list[dict[str, Any]]:
    folded_text = "\n".join(texts).casefold()
    if not folded_text:
        return []

    candidates: list[tuple[str, str, dict[str, Any] | None]] = []
    with runtime.uow() as uow:
        with uow.npc_profile as store:
            for profile in store.list_all():
                public_profile = {
                    "kind": "npc",
                    "name": profile.name,
                    "aliases": list(profile.aliases),
                    "role": profile.role,
                    "appearance": profile.appearance,
                    "personality_trait": profile.personality_trait,
                    "known_abilities": [
                        ability.model_dump(mode="json")
                        for ability in profile.known_abilities
                    ],
                    "faction": profile.faction,
                    "last_known_location": profile.last_known_location,
                    "last_scene_summary": profile.last_scene_summary,
                    "last_scene_turn": profile.last_scene_turn,
                }
                candidates.extend(
                    (surface, "npc", public_profile)
                    for surface in [profile.name, *profile.aliases]
                )
    with runtime.uow() as uow:
        with uow.world_setting as store:
            for setting in store.list_all():
                terms = setting_match_terms(setting)
                if not terms:
                    continue
                public_profile = {
                    "kind": "setting",
                    "setting_kind": setting.kind,
                    "setting_id": setting.setting_id,
                    "name": setting.name,
                    "aliases": list(setting.aliases),
                    "summary": setting.summary,
                    "public_facts": list(setting.public_facts),
                }
                candidates.extend(
                    (term, "setting", public_profile) for term in terms
                )
    projected: list[dict[str, Any]] = []
    seen: set[str] = set()
    player_key = player_name.strip().casefold()
    # Surfaces are deduplicated by text with NPC candidates added first, so a
    # Setting sharing a name with an NPC deterministically loses: NPC wins.
    for raw_surface, kind, profile in candidates:
        surface = str(raw_surface).strip()
        key = surface.casefold()
        if (
            not surface
            or key == player_key
            or key in seen
            or key not in folded_text
        ):
            continue
        seen.add(key)
        item = {
            "surface": surface,
            "kind": kind,
        }
        if profile is not None:
            item["profile"] = profile
        projected.append(item)
    projected.sort(key=lambda item: len(item["surface"]), reverse=True)
    return projected


def _history_page(runtime: CampaignRuntime, *, before_turn_index=None, limit=5):
    with runtime.uow() as uow:
        with uow.short_term as short_store:
            history, has_more = short_store.list_page(
                before_turn_index=before_turn_index,
                limit=limit,
            )
    projected_history = _project_history(history)
    with runtime.uow() as uow:
        with uow.current_state as state_store:
            player_name = state_store.load_or_default().player.name
    return {
        "history": projected_history,
        "highlights": _project_text_highlights(
            runtime,
            texts=[turn["scene_text"] for turn in projected_history],
            player_name=player_name,
        ),
        "pagination": {
            "has_more": has_more,
            "oldest_turn_index": history[0].turn_index if history else None,
            "page_size": limit,
        },
    }


def load_player_state() -> dict[str, Any]:
    """Return the allow-listed campaign projection used by the player UI."""
    runtime = get_campaign_runtime()
    with runtime.campaign_access():
        return _load_player_state(runtime)


def load_player_history(
    *,
    before_turn_index: int | None = None,
    limit: int = PLAYER_HISTORY_PAGE_SIZE,
) -> dict[str, Any]:
    """Return an allow-listed page of confirmed prose for upward loading."""
    if limit < 1 or limit > 20:
        raise ValueError("history limit must be between 1 and 20")
    runtime = get_campaign_runtime()
    with runtime.campaign_access():
        return _history_page(
            runtime,
            before_turn_index=before_turn_index,
            limit=limit,
        )


def load_confirmation_outcome(save_id: str, turn_id: str) -> dict[str, str]:
    """Read this variant's durable confirmation result, including after restart."""
    runtime = get_campaign_runtime()
    if not runtime._lifecycle_lock.acquire(blocking=False):
        return {"outcome": "in_progress"}
    try:
        if not save_id or not turn_id or save_id != runtime.campaign_id:
            return {"outcome": "unknown"}
        if runtime.stores.is_closed and runtime.history.get_control_state()["restore_target"] is not None:
            return {"outcome": "unknown"}
        record = runtime.history.get_transaction(turn_id)
        status = record["status"] if record else None
        if status != "completed" and any(
            operation.operation_type == "confirmation"
            and operation.metadata.get("turn_id") == turn_id
            for operation in runtime.operations.list(active_only=True)
        ):
            return {"outcome": "in_progress"}
        outcome = {
            "completed": "confirmed",
            "failed": "not_confirmed",
            "awaiting_confirm": "not_confirmed",
            "confirming": "in_progress",
        }.get(status, "unknown")
        return {"outcome": outcome}
    finally:
        runtime._lifecycle_lock.release()


def _pending_scene_projection(pending) -> dict[str, str | None]:
    original = getattr(pending, "original_scene_text", None)
    current = pending.scene_result.scene_text
    return {
        "scene_text": original if original is not None else current,
        "saved_scene_text": current if original is not None else None,
    }


def _load_player_state(runtime: CampaignRuntime) -> dict[str, Any]:
    stores = runtime.stores
    core_memory = stores.core_memory.load()
    current_state = load_effective_current_state(runtime)
    initialization = runtime.initialization.load()
    if initialization is None and core_memory is not None:
        raise RuntimeError("CoreMemory exists without an initialization record")
    history_page = _history_page(runtime, limit=PLAYER_HISTORY_PAGE_SIZE)
    history = history_page["history"]

    rules = current_rules()
    pending_groups = []
    group_ids = list(dict.fromkeys(
        pending.group_id for pending in runtime.pending_turns.values()
    ))
    for group_id in group_ids:
        variants = runtime.pending_turns.variants(group_id)
        if not variants:
            continue
        pending_groups.append({
            "kind": "turn",
            "group_id": group_id,
            "user_input": variants[0].user_input,
            "variants": [
                {
                    "turn_id": variant.turn_id,
                    "version_index": variant.version_index,
                    "turn_index": variant.turn_index,
                    **_pending_scene_projection(variant),
                    "closing_prompt": variant.scene_result.closing_prompt,
                    "player_resolution": model_data(
                        getattr(variant, "player_resolution", None)
                    ),
                    "token_usage": getattr(variant, "token_usage", None),
                }
                for variant in variants
            ],
        })

    opening_group_ids = list(dict.fromkeys(
        opening.group_id for opening in runtime.pending_openings.values()
    ))
    pending_openings = []
    for group_id in opening_group_ids:
        variants = runtime.pending_openings.variants(group_id)
        if not variants:
            continue
        pending_openings.append({
            "kind": "opening",
            "group_id": group_id,
            "user_input": "",
            "variants": [{
                "turn_id": opening.turn_id,
                "version_index": opening.version_index,
                "turn_index": 0,
                **_pending_scene_projection(opening),
                "closing_prompt": opening.scene_result.closing_prompt,
                "token_usage": getattr(opening, "token_usage", None),
            } for opening in variants],
        })
    pending = [*pending_groups, *pending_openings]
    highlight_texts = [turn["scene_text"] for turn in history]
    highlight_texts.extend(
        variant["scene_text"]
        for group in pending
        for variant in group["variants"]
    )

    scene = current_state.scene
    player = current_state.player
    resources = current_state.resources
    initialization_phase = (
        initialization.phase if initialization is not None else "config"
    )
    initialization_completed = initialization_phase == "completed"
    needs_init = not initialization_completed and not pending_openings
    return {
        "save": {
            "save_id": runtime.campaign_id,
            "initialized": initialization_completed,
        },
        "needs_init": needs_init,
        "initialization": {
            "phase": initialization_phase,
            "config": (
                model_data(initialization.config)
                if initialization is not None
                else None
            ),
            "campaign_setup": (
                model_data(initialization.campaign_setup)
                if initialization is not None
                else None
            ),
        },
        "difficulty": rules.difficulty,
        "dice_display": rules.dice_display,
        "canon_validation_enabled": rules.canon_validation_enabled,
        "composer_thinking_enabled": rules.composer_thinking_enabled,
        "experience_mode": rules.experience_mode,
        "campaign": {
            "turn_index": history[-1]["turn_index"] if history else 0,
            "world_time": current_state.world_clock.label,
            "location": scene.location,
            "participants": scene.participant_names,
            "player": {
                "name": player.name,
                "visible_status": player.visible_status,
            },
            "resources": model_data(resources),
        },
        "history": history,
        "history_navigation": _history_navigation(runtime),
        "action_preview": (
            history[-1]["action_preview"] if history else None
        ),
        "history_pagination": history_page["pagination"],
        "highlights": _project_text_highlights(
            runtime,
            texts=highlight_texts,
            player_name=player.name,
        ),
        "pending": pending,
        "event_reward_offers": [
            _project_reward_offer(offer)
            for offer in stores.event_reward_offer.list_available()
        ],
        "history_controls": {
            key: value
            for key, value in runtime.history.status().items()
            if key in {
                "can_undo",
                "can_redo",
                "undo_count",
                "redo_count",
                "redo_pending_turn_ids",
            }
        },
    }


def choose_event_reward(
    offer_id: str,
    option_id: str | None = None,
) -> dict[str, Any]:
    runtime = get_campaign_runtime()
    with runtime.campaign_access():
        if runtime.has_pending_content():
            raise ClientValidationError("当前存在待确认内容，请先处理后再选择事件尾声奖励。")
        if runtime.has_active_operations():
            raise ClientValidationError("当前有进行中的回合操作，请稍后再选择事件尾声奖励。")
        stores = runtime.stores
        clean_offer_id = (offer_id or "").strip()
        if not clean_offer_id:
            raise ClientValidationError("这条事件尾声奖励不存在。")
        offer = stores.event_reward_offer.get_by_id(clean_offer_id)
        if offer is None:
            raise ClientValidationError("这条事件尾声奖励不存在。")
        if offer.status != "available":
            raise ClientValidationError("这条事件尾声奖励已经处理过了。")

        if option_id is None:
            with stores.transaction():
                updated = offer.skip()
                stores.event_reward_offer.save(updated)
                current_state = stores.current_state.load()
                result = {
                    "offer_id": offer.offer_id,
                    "event_id": offer.event_id,
                    "event_title": offer.event_title,
                    "status": "skipped",
                    "chosen_option": None,
                    "epilogue_text": None,
                    "resources": (
                        model_data(current_state.resources)
                        if current_state is not None
                        else None
                    ),
                }
        else:
            clean_option_id = option_id.strip()
            selected = next(
                (
                    option
                    for option in offer.options
                    if option.option_id == clean_option_id
                ),
                None,
            )
            if selected is None:
                raise ClientValidationError("所选奖励选项不存在。")
            with stores.transaction():
                updated = offer.choose(clean_option_id)
                current_state = stores.current_state.load()
                if current_state is None:
                    raise RuntimeError("CurrentState is missing")
                updated_state = current_state.model_copy(deep=True)
                if selected.kind == "item":
                    add_described_inventory_item(
                        updated_state,
                        name=selected.item_name,
                        quantity=selected.quantity or 1,
                        description=selected.description,
                        source_event_id=offer.event_id,
                    )
                elif selected.kind == "money":
                    updated_state.resources.money = (
                        (updated_state.resources.money or 0)
                        + (selected.amount or 0)
                    )
                    if (
                        updated_state.resources.money_unit is None
                        and selected.unit
                    ):
                        updated_state.resources.money_unit = selected.unit
                stores.current_state.save(updated_state)
                stores.event_reward_offer.save(updated)
                result = {
                    "offer_id": offer.offer_id,
                    "event_id": offer.event_id,
                    "event_title": offer.event_title,
                    "status": "chosen",
                    "chosen_option": model_data(selected),
                    "epilogue_text": selected.epilogue_text,
                    "resources": model_data(updated_state.resources),
                }
        runtime.invalidate_generation_cache()
        return result


def player_saves_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Keep public save metadata, including operation results, without server paths."""
    def public_save(save: dict[str, Any]) -> dict[str, Any]:
        return {
            key: value
            for key, value in save.items()
            if key in {
                "save_id",
                "name",
                "active",
                "initialized",
                "last_played_at",
                "turn_count",
                "protagonist_name",
                "location",
            }
        }

    result = {
        "active": payload.get("active"),
        "saves": [public_save(save) for save in payload.get("saves", [])],
    }
    if "save" in payload:
        result["save"] = public_save(payload["save"])
    return result
