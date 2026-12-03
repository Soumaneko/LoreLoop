import json
import os
import threading
from dataclasses import dataclass
from typing import Any

from app.domain.roll.schemas import Difficulty


DICE_DISPLAY_MODES = {"hidden", "outcome", "full"}
DEFAULT_DICE_DISPLAY = "outcome"
DEFAULT_CANON_VALIDATION_ENABLED = False
EXPERIENCE_MODES = {"player", "creator"}
DEFAULT_EXPERIENCE_MODE = "player"
_SETTINGS_LOCK = threading.RLock()


def normalize_dice_display(value: Any) -> str:
    mode = str(value or "").strip()
    return mode if mode in DICE_DISPLAY_MODES else DEFAULT_DICE_DISPLAY


def normalize_boolean(value: Any, *, default: bool) -> bool:
    return value if isinstance(value, bool) else default


def normalize_experience_mode(value: Any) -> str:
    mode = str(value or "").strip()
    return mode if mode in EXPERIENCE_MODES else DEFAULT_EXPERIENCE_MODE


def normalize_difficulty(value: Any) -> Difficulty:
    value = str(value).strip()
    return value if value in ("简单", "普通", "困难") else "困难"


def normalize_max_chars(value: Any) -> int:
    try:
        return max(100, min(5000, int(value)))
    except (TypeError, ValueError, OverflowError):
        return 1500


@dataclass(frozen=True)
class CampaignRules:
    difficulty: Difficulty = "困难"
    dice_display: str = DEFAULT_DICE_DISPLAY
    max_chars: int = 1500
    canon_validation_enabled: bool = DEFAULT_CANON_VALIDATION_ENABLED
    experience_mode: str = DEFAULT_EXPERIENCE_MODE

    @classmethod
    def from_settings(cls, settings: dict[str, Any]) -> "CampaignRules":
        return cls(
            difficulty=normalize_difficulty(settings.get("difficulty")),
            dice_display=normalize_dice_display(settings.get("dice_display")),
            max_chars=normalize_max_chars(settings.get("max_chars")),
            canon_validation_enabled=normalize_boolean(
                settings.get("canon_validation_enabled"), default=DEFAULT_CANON_VALIDATION_ENABLED,
            ),
            experience_mode=normalize_experience_mode(settings.get("experience_mode")),
        )


def current_rules(*, difficulty: Any = None, max_chars: Any = None) -> CampaignRules:
    settings = load_settings()
    if difficulty is not None:
        settings["difficulty"] = difficulty
    if max_chars is not None:
        settings["max_chars"] = max_chars
    return CampaignRules.from_settings(settings)


def _settings_path():
    from .session import get_campaign_runtime

    return get_campaign_runtime().paths.settings_json


def load_settings() -> dict[str, Any]:
    with _SETTINGS_LOCK:
        try:
            payload = json.loads(_settings_path().read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                return {}
            return payload
        except (FileNotFoundError, json.JSONDecodeError, ValueError):
            return {}


def _write_settings(settings: dict[str, Any]) -> None:
    with _SETTINGS_LOCK:
        settings_path = _settings_path()
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = settings_path.with_name(f".{settings_path.name}.tmp")
        try:
            temporary.write_text(
                json.dumps(
                    settings,
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            os.replace(temporary, settings_path)
        finally:
            temporary.unlink(missing_ok=True)


def _update_settings(updates: dict[str, Any]) -> dict[str, Any]:
    from .session import get_campaign_runtime

    runtime = get_campaign_runtime()

    def merge_and_write() -> dict[str, Any]:
        with _SETTINGS_LOCK:
            settings = load_settings()
            settings.update(updates)
            _write_settings(settings)
            runtime.invalidate_generation_cache()
            return settings

    with runtime.operation_submission():
        return merge_and_write()


def save_difficulty(payload: dict[str, Any]) -> dict[str, str]:
    difficulty = normalize_difficulty(payload.get("difficulty"))
    _update_settings({"difficulty": difficulty})
    return {"difficulty": difficulty}


def save_dice_display(payload: dict[str, Any]) -> dict[str, str]:
    dice_display = normalize_dice_display(payload.get("dice_display"))
    _update_settings({"dice_display": dice_display})
    return {"dice_display": dice_display}


def save_canon_validation(payload: dict[str, Any]) -> dict[str, bool]:
    enabled = normalize_boolean(
        payload.get("enabled"),
        default=DEFAULT_CANON_VALIDATION_ENABLED,
    )
    _update_settings({"canon_validation_enabled": enabled})
    return {"canon_validation_enabled": enabled}


def save_experience_mode(payload: dict[str, Any]) -> dict[str, str]:
    mode = normalize_experience_mode(payload.get("experience_mode"))
    _update_settings({"experience_mode": mode})
    return {"experience_mode": mode}


def save_max_chars(payload: dict[str, Any]) -> dict[str, int]:
    max_chars = normalize_max_chars(payload.get("max_chars"))
    _update_settings({"max_chars": max_chars})
    return {"max_chars": max_chars}
