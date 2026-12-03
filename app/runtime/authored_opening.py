from uuid import uuid4

from app.core.client_error import ClientValidationError
from app.domain.continuity.schemas import ContinuityProjection
from app.domain.continuity.service import ContinuityService
from app.domain.npc_profile.changes import AcceptedNPCAbilityAddChange
from app.domain.npc_profile.schemas import NPCProfile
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
    compiled = preset.compiled_opening
    if compiled is None:
        raise ClientValidationError("该预设尚未完成序章解析，请先在预设编辑器中完成解析。")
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
        documents = [
            document for document in uow.confirmed_history.documents_for_turn(0)
            if document.source_type == "scene_paragraph"
        ]
        ids = {document.paragraph_index: document.document_id for document in documents}
        ContinuityService(None, uow.continuity).apply(
            ContinuityProjection(operations=[entry.resolve(ids) for entry in compiled.continuity]),
            turn_index=0, evidence_documents={document.document_id: document for document in documents},
        )
        changes = []
        for update in compiled.npc_updates:
            profile = uow.npc_profile.get_by_id(assets.npc_ids[update.npc_key])
            fields = profile.model_dump()
            if update.last_scene_summary is not None:
                fields.update(last_scene_summary=update.last_scene_summary, last_scene_turn=0)
            for change in update.field_changes:
                accepted = change.resolve(npc_id=profile.npc_id, name=profile.name, documents=ids)
                if isinstance(accepted, AcceptedNPCAbilityAddChange):
                    fields["known_abilities"].extend(ability.model_dump() for ability in accepted.additions)
                else:
                    fields[accepted.field] = accepted.new_value
                changes.append(accepted)
            uow.npc_profile.upsert(NPCProfile.model_validate(fields))
        uow.npc_profile.record_accepted_field_changes(
            changes=changes, evidence_documents=documents, turn_index=0,
            scene_id=state.scene.scene_id, reset_before_record=True,
        )

    commit_authored_opening(
        paths, record, state, scene,
        turn_id=f"opening:{uuid4()}",
        summary=compiled.summary,
        action_preview=opening.action_preview or compiled.action_preview,
        install_assets=install,
    )
