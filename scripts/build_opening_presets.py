"""Compile reviewed story starts through the normal initialization pipeline.

Run with: PYTHONPATH=. .venv/bin/python scripts/build_opening_presets.py
This is offline authoring: stored content supplies the agent outputs, without
model calls. All runtime writes go to a temporary application directory.
"""

import argparse
import json
import os
from pathlib import Path
import tempfile

ROOT = Path(__file__).resolve().parents[1]


class AuthoredOpening:
    def __init__(self, content):
        self.content = content

    def set_trace_context(self, **_kwargs):
        pass

    def run(self, task, input_data, output_schema, **kwargs):
        if task == "opening_foundation":
            payload = self.content["foundation"]
        elif task == "opening_setting_requirements":
            payload = {"specs": [
                {"kind": setting["kind"], "setting_description": setting["summary"]}
                for setting in self.content["settings"]
            ]}
        elif task == "director_setting_create":
            setting = next(item for item in self.content["settings"]
                           if item["kind"] == input_data["kind"]
                           and item["summary"] == input_data["guidance"])
            payload = {key: value for key, value in setting.items() if key != "kind"}
        elif task == "opening_scene":
            payload = self.content["opening_scene"]
        else:
            raise ValueError(f"Unexpected authoring task: {task}")
        result = output_schema.model_validate(payload)
        if kwargs.get("on_attempt_start"):
            kwargs["on_attempt_start"](1)
        if kwargs.get("output_validator"):
            kwargs["output_validator"](result)
        return result


def save_authored_assets(uow, content, state, scene_text):
    from app.core.text import normalize_compact_key
    from app.domain.director.schemas import DirectorResourceRef
    from app.domain.director_event.schemas import DirectorActorRef, DirectorEvent
    from app.domain.director_npc.schemas import DirectorNPCDraft
    from app.domain.npc_profile.schemas import NPCProfile
    from app.domain.world_setting.schemas import setting_appears_in_text

    settings = {setting.name: setting for setting in uow.world_setting.list_all()}
    folded_text = scene_text.casefold()
    for setting in settings.values():
        if setting_appears_in_text(setting.name, folded_text):
            uow.world_setting.record_mention(setting.setting_id)

    def resolve_settings(data):
        return [settings[name] for name in data.get("source_setting_ids", [])]

    actors = {}
    npc_ids = set()
    used_names = {normalize_compact_key(state.player.name)}
    for key, model, save in (
        ("npcs", NPCProfile, uow.npc_profile.upsert),
        ("director_npcs", DirectorNPCDraft, uow.director_npc.save),
    ):
        for data in content.get(key, []):
            payload = {
                **data,
                "source_setting_ids": [setting.setting_id for setting in resolve_settings(data)],
                "created_turn": 0,
            }
            if model is NPCProfile:
                payload.update(introduced_turn=0, source_scene_ids=[state.scene.scene_id])
                if data.get("last_scene_summary") is not None:
                    payload["last_scene_turn"] = 0
            else:
                payload.update(status="prepared", introduced_turn=None)
            npc = model.model_validate(payload)
            names = {normalize_compact_key(name) for name in [npc.name, *getattr(npc, "aliases", [])]}
            if "" in names or used_names.intersection(names):
                raise ValueError(f"Duplicate or empty NPC name or alias: {npc.name!r}")
            used_names.update(names)
            resource_id = npc.npc_id if model is NPCProfile else npc.draft_id
            if resource_id in npc_ids:
                raise ValueError(f"Duplicate NPC ID: {resource_id!r}")
            npc_ids.add(resource_id)
            save(npc)
            if model is NPCProfile:
                for surface in [npc.name, *npc.aliases]:
                    if surface.casefold() in folded_text:
                        uow.npc_profile.record_mention(resource_id, surface)
            actors[npc.name] = DirectorActorRef(
                name=npc.name,
                ref=DirectorResourceRef(kind="npc", resource_id=resource_id),
            )

    event_ids = set()
    for data in content.get("director_events", []):
        source_settings = resolve_settings(data)
        event_data = {
            **data,
            "created_turn": 0,
            "source_setting_ids": [setting.setting_id for setting in source_settings],
            "actors": [actors[name] for name in dict.fromkeys(data.get("actors", []))],
        }
        duration = event_data.pop("duration_phases", None)
        if duration is not None:
            if "deadline_clock" in event_data or type(duration) is not int or not 1 <= duration <= 140:
                raise ValueError("Specify either deadline_clock or an integer duration_phases in 1–140")
            event_data["deadline_clock"] = state.world_clock.advance_phase(duration)
        event = DirectorEvent.model_validate(event_data)
        if event.stage not in ("hidden", "engaged"):
            raise ValueError("An initial Event must be hidden or engaged")
        if event.event_id in event_ids:
            raise ValueError(f"Duplicate Event ID: {event.event_id!r}")
        event_ids.add(event.event_id)
        fact_ids = event.source_setting_fact_ids
        if fact_ids:
            if len(source_settings) != 1:
                raise ValueError("Event fact references require exactly one source Setting")
            setting = source_settings[0]
            count = len(setting.public_facts) + len(setting.hidden_facts)
            valid_fact_ids = {f"fact_{i}" for i in range(1, count + 1)}
            if len(set(fact_ids)) != len(fact_ids) or not valid_fact_ids.issuperset(fact_ids):
                raise ValueError(f"Invalid or duplicate fact IDs for {setting.name}")
        uow.director_event.save(event)


def build_preset(content, manager, destination):
    from app.domain.action_preview.schemas import ActionPreviewResult
    from app.domain.continuity import ContinuityProjection, ContinuityService
    from app.domain.current_state import CurrentState
    from app.domain.scene_summary.schemas import SceneSummary
    from app.graph.initialization_graph import initialization_stream
    from app.runtime.session import get_campaign_runtime

    save = manager.create(content["public"]["name"])
    runtime = get_campaign_runtime()
    runtime.replace_gateway_factory(lambda: AuthoredOpening(content))
    list(initialization_stream(content))
    pending, = runtime.pending_openings.values()
    record = runtime.initialization.load()
    assert record is not None and record.phase == "opening_pending"
    assert record.foundation is not None

    opening_state = pending.current_state.model_dump()
    for key, value in content["opening_state"].items():
        opening_state[key] = (
            {**opening_state[key], **value}
            if isinstance(opening_state.get(key), dict) and isinstance(value, dict)
            else value
        )
    state = CurrentState.model_validate(opening_state)
    scene = pending.scene_result
    scene_id = state.scene.scene_id
    summary = SceneSummary(
        content=content["opening_summary"], level=1,
        scene_ids=[scene_id], turn_start=0, turn_end=0,
    )
    preview_data = content.get("opening_action_preview")
    preview = ActionPreviewResult.model_validate(preview_data) if preview_data is not None else None
    with runtime.uow(write=True) as uow, uow.transaction() as connection:
        uow.current_state.save(state)
        uow.short_term.add_turn(
            scene_id=scene_id, turn_index=0, user_input="", scene_text=scene.scene_text,
            closing_prompt=scene.closing_prompt, action_preview=preview,
        )
        uow.confirmed_history.upsert_turn(
            scene_id=scene_id, turn_index=0, user_input="", scene_text=scene.scene_text,
        )
        uow.scene_summary.save_one(summary)
        paragraphs = {
            document.paragraph_index: document
            for document in uow.confirmed_history.documents_for_turn(0)
            if document.source_type == "scene_paragraph"
        }
        projection = ContinuityProjection.model_validate({"operations": [
            {
                "operation": "create", "item": entry["item"], "reason": entry["reason"],
                "evidence_ids": [paragraphs[index].document_id for index in entry["evidence_paragraphs"]],
            }
            for entry in content.get("opening_continuity", [])
        ]})
        ContinuityService(None, uow.continuity).apply(
            projection, turn_index=0,
            evidence_documents={doc.document_id: doc for doc in paragraphs.values()},
        )
        save_authored_assets(uow, content, state, scene.scene_text)
        # Record the authored confirmation without capturing a player Undo snapshot.
        runtime.history.record_confirmation(
            connection, pending.turn_id, scene_text=scene.scene_text,
            initialization_fingerprint=record.fingerprint,
            state_after=state.model_dump(mode="json"),
        )
    runtime.initialization.save(record.model_copy(update={"phase": "completed"}))
    runtime.complete_confirmation(pending)
    runtime.pending_openings.remove(pending.turn_id)
    assert runtime.initialization.load().phase == "completed"
    assert not runtime.has_pending_content() and not runtime.history.pending_records()
    assert not runtime.history.status()["can_undo"] and not any(runtime.history.snapshots_dir.iterdir())
    manager.export_to(save.save_id, destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preset", choices=("fantasy", "wuxia", "xianxia"),
                        help="Rebuild only this preset, preserving the other archives.")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="loreloop-preset-build-") as temporary:
        # Set before importing runtime paths, so authoring cannot use real saves.
        os.environ["LORELOOP_DATA_DIR"] = temporary
        from app.runtime.saves import SaveManager
        from app.runtime.session import get_active_campaign_runtime

        destination = ROOT / "app" / "opening_presets"
        destination.mkdir(exist_ok=True)
        manager = SaveManager()
        catalog = {
            item["id"]: item for item in json.loads(
                (destination / "catalog.json").read_text(encoding="utf-8")
            )
        } if args.preset else {}
        try:
            for preset_id in ((args.preset,) if args.preset else ("fantasy", "wuxia", "xianxia")):
                content = json.loads((ROOT / "scripts" / "opening_presets" / f"{preset_id}.json")
                                     .read_text(encoding="utf-8"))
                public = {key: content["public"][key] for key in
                          ("id", "name", "genre", "world", "character", "experience", "opening")}
                assert public["id"] == preset_id
                build_preset(content, manager, destination / f"{preset_id}.zip")
                catalog[preset_id] = public
                print(f"Built {preset_id}: {public['name']} (Turn 0 confirmed)")
        finally:
            runtime = get_active_campaign_runtime()
            if runtime is not None:
                runtime.close()
        (destination / "catalog.json").write_text(
            json.dumps(list(catalog.values()), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )


if __name__ == "__main__":
    main()
