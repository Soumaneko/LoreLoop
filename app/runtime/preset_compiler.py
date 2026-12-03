"""Compile portable authored Turn 0 projections without a campaign runtime."""

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from app.core.client_error import ClientValidationError
from app.core.crash_logging import _redact_known_secrets
from app.core.llm.errors import LLMProviderError
from app.core.time import utc_now
from app.domain.action_preview import ActionPreviewAgent
from app.domain.confirmed_history import build_turn_documents
from app.domain.continuity.projector import ContinuityProjector
from app.domain.core_memory import build_core_memory
from app.domain.npc_profile.batch_updater import apply_npc_batch_update
from app.domain.npc_profile.store import NPCProfileStore
from app.domain.opening_preset.materialize import OpeningAssets, build_opening_state, build_preset_foundation
from app.domain.opening_preset.schemas import (
    CompiledContinuityEntry,
    CompiledNPCFieldChange,
    CompiledNPCUpdate,
    CompiledOpening,
    OpeningPreset,
)
from app.domain.scene_facts.extractor import SceneFactExtractor
from app.domain.scene_facts.schemas import SceneFactExtractInput, SceneParagraphInput
from app.domain.scene_summary.summarizer import SceneSummarizer
from app.domain.scene_writer.schemas import NPCUsage

from .model_config import effective_gateway_factory
from .sqlite import connect_sqlite
from .user_opening_presets import prepare_user_opening_preset_compile, publish_compiled_user_opening_preset


def _npc_usages(preset, text):
    usages = []
    folded = text.casefold()
    for npc in preset.npcs:
        if npc.status != "active":
            continue
        surfaces = [name for name in [npc.name, *npc.aliases] if name.casefold() in folded]
        if surfaces:
            usages.append(NPCUsage(
                name=npc.name, surfaces=surfaces,
                presence="appeared" if npc.key in preset.opening.participant_keys else "mentioned_only",
            ))
    return usages


def _compile_npcs(preset, gateway, state, scene_facts, usages, evidence, paragraphs, trace_id):
    assets = OpeningAssets.resolve(preset, save_id="compile")
    store = NPCProfileStore(connect_sqlite(":memory:"), owns_connection=True)
    try:
        active = [npc for npc in preset.npcs if npc.status == "active"]
        for npc in active:
            store.upsert(assets.active_profile(npc, scene_id=state.scene.scene_id))
        result = apply_npc_batch_update(
            npc_store=store, gateway=gateway, scene_facts=scene_facts, npc_usages=usages,
            evidence_documents=evidence, current_state=state, turn_index=0,
            admitted_at=utc_now(), trace_id=trace_id,
        )
        changes_by_id = {}
        for change in result.accepted_changes:
            changes_by_id.setdefault(change.npc_id, []).append(CompiledNPCFieldChange(
                **change.model_dump(exclude={"npc_id", "canonical_name", "field", "turn_index", "evidence_ids"}),
                field_name=change.field,
                evidence_paragraphs=list(dict.fromkeys(paragraphs[key] for key in change.evidence_ids)),
            ))
        updates = []
        for npc in active:
            npc_id = assets.npc_ids[npc.key]
            profile = store.get_by_id(npc_id)
            changes = changes_by_id.get(npc_id, [])
            if profile.last_scene_summary or changes:
                updates.append(CompiledNPCUpdate(
                    npc_key=npc.key, last_scene_summary=profile.last_scene_summary, field_changes=changes,
                ))
        return updates
    finally:
        store.close()


def compile_authored_opening_preset_stream(preset: OpeningPreset, *, factory):
    text = preset.opening.scene_text
    assert text is not None
    state = build_opening_state(preset.config, preset.campaign_setup, build_preset_foundation(preset), preset)
    core = build_core_memory(preset.config, preset.campaign_setup)
    scene_id = state.scene.scene_id
    trace_id = str(uuid4())
    documents = build_turn_documents(scene_id=scene_id, turn_index=0, user_input="", scene_text=text)
    evidence = {doc.document_id: doc for doc in documents}
    paragraphs = {doc.document_id: doc.paragraph_index for doc in documents}
    usages = _npc_usages(preset, text)

    yield {"step": "scene_facts"}
    facts = SceneFactExtractor(factory()).extract(SceneFactExtractInput(
        scene_text=text, core_memory=core, current_state=state,
        scene_paragraphs=[SceneParagraphInput(document_id=doc.document_id, text=doc.text) for doc in documents],
        used_npcs=[usage.model_dump() for usage in usages],
    ), trace_id=trace_id)
    yield {"step": "scene_summary"}
    summarizer = SceneSummarizer(factory())
    summary = summarizer.summarize_turn(
        scene_text=text, current_state=state, core_memory=core, scene_id=scene_id,
        turn_index=0, trace_id=trace_id,
    )
    if any(warning.code == "scene_summary_fallback" for warning in summarizer.last_warnings):
        raise ClientValidationError("模型未能生成可用的序章摘要，请重试解析。")

    with ThreadPoolExecutor(max_workers=3) as pool:
        yield {"step": "continuity"}
        continuity_task = pool.submit(
            lambda: ContinuityProjector(factory()).project(
                current_documents=documents, active_items=[], trace_id=trace_id,
            ),
        )
        preview_task = None
        if preset.opening.action_preview is None:
            yield {"step": "action_preview"}
            preview_task = pool.submit(
                lambda: ActionPreviewAgent(factory()).generate(
                    current_state=state, core_memory=core, recent_summaries=[summary],
                    scene_facts=facts, scene_text=text, trace_id=trace_id,
                ),
            )
        yield {"step": "npc_profile"}
        npc_task = pool.submit(
            lambda: _compile_npcs(preset, factory(), state, facts, usages, evidence, paragraphs, trace_id),
        )
        continuity = [
            CompiledContinuityEntry(
                item=operation.item, reason=operation.reason,
                evidence_paragraphs=list(dict.fromkeys(paragraphs[key] for key in operation.evidence_ids)),
            )
            for operation in continuity_task.result().operations
            if operation.operation == "create" and all(key in evidence for key in operation.evidence_ids)
        ]
        preview = preview_task.result() if preview_task else None
        updates = npc_task.result()
    return CompiledOpening(
        summary=summary.content, action_preview=preview if preview and preview.previews else None,
        continuity=continuity, npc_updates=updates,
    )


def compile_user_opening_preset_stream(preset_id, payload):
    source = prepare_user_opening_preset_compile(preset_id, payload)
    yield {"step": "draft_saved"}
    factory = effective_gateway_factory()
    if not factory.is_configured:
        raise ClientValidationError("请先在【模型服务】中配置并测试连接，再解析序章。")
    try:
        compiled = yield from compile_authored_opening_preset_stream(source, factory=factory)
    except LLMProviderError as exc:
        raise type(exc)(_redact_known_secrets(str(exc), secrets=(factory.config.api_key,))) from None
    preset = OpeningPreset.model_validate({**source.model_dump(), "compiled_opening": compiled})
    yield {"step": "publishing"}
    yield {"step": "preset_compiled", "data": publish_compiled_user_opening_preset(
        preset_id, preset, source_draft=source,
    )}
