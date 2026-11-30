from uuid import uuid4

from app.domain.core_memory import build_core_memory
from app.domain.opening_preset.materialize import OpeningAssets, build_preset_foundation, build_opening_state
from app.domain.opening_preset.schemas import OpeningPreset
from app.domain.scene_summary.schemas import SceneSummary
from app.domain.scene_writer.schemas import SceneWriterResult

from .initialization import InitializationRecord, InitializationStore, initialization_fingerprint
from .paths import CampaignPaths
from .turn_history import CampaignHistory
from .uow import CampaignUnitOfWork


def commit_authored_opening(
    paths, record, state, scene, *, turn_id, summary, action_preview, install_assets,
):
    """Install an already accepted opening without recording a Turn 0 Undo point."""
    scene_id = state.scene.scene_id
    history = CampaignHistory(paths.data_dir)
    with CampaignUnitOfWork(paths, write=True) as uow, uow.transaction() as connection:
        uow.current_state.save(state)
        uow.short_term.add_turn(
            scene_id=scene_id, turn_index=0, user_input="", scene_text=scene.scene_text,
            closing_prompt=scene.closing_prompt, action_preview=action_preview,
        )
        uow.confirmed_history.upsert_turn(
            scene_id=scene_id, turn_index=0, user_input="", scene_text=scene.scene_text,
        )
        uow.scene_summary.save_one(SceneSummary(
            content=summary, level=1, scene_ids=[scene_id], turn_start=0, turn_end=0,
        ))
        install_assets(uow)
        history.record_authored_opening(
            connection, turn_id, scene_text=scene.scene_text,
            initialization_fingerprint=record.fingerprint,
            state_after=state.model_dump(mode="json"),
        )
    InitializationStore(paths.initialization_json).save(record.model_copy(update={"phase": "completed"}))


def build_user_authored_opening(paths: CampaignPaths, save_id: str, preset: OpeningPreset) -> None:
    proposal = preset.campaign_setup
    opening = preset.opening
    assert opening.scene_text is not None
    foundation = build_preset_foundation(preset)
    state = build_opening_state(preset.config, proposal, foundation, preset)
    record = InitializationRecord(
        phase="opening_pending",
        fingerprint=initialization_fingerprint(preset.config, proposal, preset),
        config=preset.config,
        campaign_setup=proposal,
        core_memory=build_core_memory(preset.config, proposal),
        foundation=foundation,
    )
    with CampaignUnitOfWork(paths, write=True) as uow:
        uow.core_memory.save(record.core_memory)

    assets = OpeningAssets.resolve(preset, save_id=save_id)
    scene = SceneWriterResult(scene_text=opening.scene_text, closing_prompt=opening.closing_prompt)

    def install(uow):
        assets.install_settings_and_npcs(uow, scene_id=state.scene.scene_id)
        assets.install_events(uow, clock=state.world_clock)
        assets.record_authored_mentions(uow, scene.scene_text)

    commit_authored_opening(
        paths, record, state, scene,
        turn_id=f"opening:{uuid4()}",
        summary=scene.scene_text[:1200],
        action_preview=opening.action_preview,
        install_assets=install,
    )
