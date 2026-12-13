"""Read-only, bundled story starts. Save identity belongs to SaveManager."""

import json
from pathlib import Path

from app.core.client_error import ClientValidationError
from app.runtime.app_paths import PACKAGE_ROOT

PRESETS_DIR = PACKAGE_ROOT / "opening_presets"


def list_opening_presets() -> dict:
    return {"presets": json.loads((PRESETS_DIR / "catalog.json").read_text(encoding="utf-8"))}


def opening_preset(preset_id: str) -> tuple[dict, Path]:
    for preset in list_opening_presets()["presets"]:
        if isinstance(preset_id, str) and preset_id == preset["id"]:
            return preset, PRESETS_DIR / f"{preset['id']}.zip"
    raise ClientValidationError("这个预设不存在，请重新选择故事开局。")


def prepare_bundled_events(staging: Path) -> None:
    """Adapt the packaged Turn 0 rows only in the new save's staging directory."""
    from app.domain.director_event.prepared import bundled_event
    from .campaign_migration import prepare_existing_database
    from .paths import CampaignPaths
    from .uow import CampaignUnitOfWork

    paths = CampaignPaths.from_data_dir(staging)
    prepare_existing_database(paths.campaign_db)
    with CampaignUnitOfWork(paths, write=True) as uow, uow.transaction() as conn:
        for row in conn.execute("SELECT event_json FROM director_events WHERE stage='hidden'").fetchall():
            data = json.loads(row[0])
            settings = [uow.world_setting.get_by_id(key) for key in data["source_setting_ids"]]
            uow.director_event.save(bundled_event(data, settings))
