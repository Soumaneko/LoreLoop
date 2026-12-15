import io
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from app import api, debug_server, player_server
from app.core.client_error import ClientValidationError
from app.core.llm import MockLLM
from app.core.llm.errors import LLMProviderError
from app.domain.core_memory import CampaignSetupProposal
from app.runtime import preset_compiler, saves, user_opening_presets
from app.tests.test_custom_opening_preset import _compiled_preset_payload, _legacy_event, _mock_compiler_gateway, _preset_payload
from app.tests.test_server_security import _body, _make_handler


BASE = "/api/player/opening-presets/user"


@pytest.fixture
def repository(tmp_path, monkeypatch):
    directory = tmp_path / "config" / "opening_presets"
    monkeypatch.setattr(user_opening_presets, "_presets_dir", lambda: directory)
    return directory


def _request(method, path, body=None, *, handler_class=player_server.DesktopPlayerHandler, **options):
    handler = _make_handler(path=path, handler_class=handler_class, **options)
    if handler_class == player_server.DesktopPlayerHandler:
        def send_error(status):
            handler.recorded_status = status
        handler.send_error = send_error
    if body is not None:
        encoded = json.dumps(body).encode()
        handler.headers["Content-Length"] = str(len(encoded))
        handler.rfile = io.BytesIO(encoded)
    getattr(handler, f"do_{method}")()
    return handler


def test_user_preset_crud_and_export_import_round_trip(repository):
    payload = _preset_payload("auto")
    payload["opening"]["temporary_assets"] = ["矿洞通行令"]
    payload["settings"][0]["aliases"] = [" 铜钟门 ", "铜钟门", "东门", ""]
    created = _body(_request("POST", BASE, payload))["data"]
    preset_id = created["id"]
    assert "temporary_assets" not in created["preset"]["opening"]
    assert str(UUID(preset_id)) == preset_id
    item = f"{BASE}/{preset_id}"
    listed = _body(_request("GET", BASE))["data"]
    assert listed == {"presets": [{
        "id": preset_id, "name": payload["name"], "description": "", "opening_mode": "auto",
        "has_published": True, "has_draft": False,
    }]}
    assert _body(_request("GET", item))["data"] == created

    export = _request("GET", f"{item}/export")
    assert export.recorded_headers["Content-Disposition"] == f'attachment; filename="opening-preset-{preset_id}.json"'
    document = _body(export)
    assert "temporary_assets" not in document["opening"]
    assert document["settings"][0]["aliases"] == ["铜钟门"]
    assert document["npcs"][1]["hidden_secret"] == "夜里离队"
    imported = _body(_request("POST", f"{BASE}/import", payload))["data"]["preset"]
    assert "temporary_assets" not in imported["opening"]
    assert imported["events"] == document["events"] == payload["events"]
    assert _body(_request("POST", f"{BASE}/import", document))["data"]["preset"] == document

    payload["name"] = "改名"
    assert _body(_request("POST", item, payload))["data"]["preset"]["name"] == "改名"
    assert _body(_request("DELETE", item))["data"] == {"id": preset_id, "deleted": True}
    assert _request("GET", item).recorded_status == 400


def test_legacy_public_event_reference_is_editable_but_cannot_be_silently_dropped(repository):
    payload = _preset_payload("auto")
    event = _legacy_event()
    event.update(source_setting_keys=["gate"], source_facts=[{"setting_key": "gate", "fact_key": "bell"}])
    payload["events"] = [event]
    preset_id = str(uuid4())
    repository.mkdir(parents=True)
    path = repository / f"{preset_id}.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    draft = user_opening_presets.get_user_opening_preset(preset_id)["preset"]
    assert draft["events"][0]["source_facts"] == event["source_facts"]
    assert draft["events"][0]["status"] == "staged"
    with pytest.raises(ClientValidationError, match="只能引用隐藏事实"):
        user_opening_presets.load_published_user_opening_preset(preset_id)
    with pytest.raises(ClientValidationError, match="只能引用隐藏事实"):
        user_opening_presets.validate_user_opening_preset_import(payload)
    assert json.loads(path.read_text(encoding="utf-8")) == payload
    draft["events"][0]["source_facts"] = []
    user_opening_presets.update_user_opening_preset(preset_id, draft)
    assert user_opening_presets.load_published_user_opening_preset(preset_id).events[0].location == "东门"


def test_preset_fact_budget_is_per_event_and_legacy_imports_keep_their_rows(repository):
    payload = _preset_payload("auto")
    first, = payload["events"]
    first["current_situation"] = [
        {"fact": "通行承诺仍然有效。", "pinned": True},
        *[f"初始事实 {index}" for index in range(5)],
    ]
    payload["events"].append({**first, "key": "second", "title": "河口事件"})
    assert _body(_request("POST", BASE, payload))["data"]["preset"]["events"][1]["current_situation"] == first["current_situation"]

    first["current_situation"] = [f"历史事实 {index}" for index in range(11)]
    assert _request("POST", BASE, payload).recorded_status == 400
    validated = _body(_request("POST", f"{BASE}/import", payload))["data"]["preset"]
    assert validated["events"][0]["current_situation"] == first["current_situation"]


def test_preset_authoring_and_import_reserve_room_for_dynamic_facts(repository):
    payload = _preset_payload("auto")
    event, = payload["events"]
    facts = [{"fact": f"长期约定 {index}", "pinned": True} for index in range(5)]
    event["current_situation"] = facts + [f"普通事实 {index}" for index in range(5)]
    created = _request("POST", BASE, payload)
    assert created.recorded_status == 200
    preset_id = _body(created)["data"]["id"]

    event["current_situation"][-1] = {"fact": "第六条约定", "pinned": True}
    for path in (BASE, f"{BASE}/import", f"{BASE}/import/save"):
        response = _request("POST", path, payload)
        assert response.recorded_status == 400
        assert "长期事实最多 5 条" in json.dumps(_body(response), ensure_ascii=False)
    with pytest.raises(ClientValidationError, match="长期事实最多 5 条"):
        user_opening_presets._save_user_opening_preset(
            str(uuid4()), payload, must_exist=False, importing=True,
        )
    assert {path.name for path in repository.glob("*.json")} == {f"{preset_id}.json"}

    (repository / f"{preset_id}.json").write_text(json.dumps(payload), encoding="utf-8")
    loaded = _body(_request("GET", f"{BASE}/{preset_id}"))["data"]["preset"]
    assert loaded["events"][0]["current_situation"] == event["current_situation"]


@pytest.mark.parametrize("kind", ["auto", "compiled", "draft"])
def test_confirmed_preset_import_persists_the_requested_version(repository, kind):
    payload = (
        _compiled_preset_payload() if kind == "compiled"
        else _preset_payload("authored" if kind == "draft" else "auto")
    )
    if kind == "compiled":
        payload["npcs"][0]["attitude_to_player"] = "熟络亲近"
        payload["compiled_opening"]["npc_updates"] = [{
            "npc_key": payload["npcs"][0]["key"],
            "field_changes": [
                {"field_name": "attitude_to_player", "new_value": "熟络亲近", "source": "current_state_sync"},
                {"field_name": "last_known_location", "new_value": "东门", "source": "current_state_sync"},
            ],
        }]
    validated = _body(_request("POST", f"{BASE}/import", payload))["data"]["preset"]
    assert not list(repository.glob("*.json"))
    if kind == "compiled":
        assert "attitude_to_player" not in validated["npcs"][0]
        changes = validated["compiled_opening"]["npc_updates"][0]["field_changes"]
        assert [change["field_name"] for change in changes] == ["last_known_location"]

    path = BASE if kind == "draft" else f"{BASE}/import/save"
    saved = _body(_request("POST", path, validated))["data"]
    assert saved["has_published"] is (kind != "draft")
    assert saved["has_draft"] is (kind == "draft")
    suffix = ".draft.json" if kind == "draft" else ".json"
    assert [file.name for file in repository.glob("*.json")] == [saved["id"] + suffix]
    assert _body(_request("GET", f"{BASE}/{saved['id']}"))["data"] == saved
    assert saved["preset"] == validated


def test_import_accepts_one_complete_preset_and_only_validates(repository):
    preset = _preset_payload("auto")
    path = f"{BASE}/import"
    validated = _body(_request("POST", path, preset))["data"]["preset"]
    assert validated["events"][0]["actors"] == ["reserve"]
    assert validated["npcs"][0]["source_setting_keys"] == ["gate"]

    assets = {key: preset[key] for key in ("schema_version", "settings", "npcs", "events")}
    for invalid, error_text in (
        (assets, "config"),
        ([preset, preset], "JSON 对象"),
        ({"draft": preset, "documents": [preset, preset]}, "未知字段"),
        ({key: value for key, value in preset.items() if key != "schema_version"}, "schema_version"),
    ):
        failure = _request("POST", path, invalid)
        assert failure.recorded_status == 400
        assert error_text in _body(failure)["error"]["message"]

    preset["settings"] *= 2
    failure = _request("POST", path, preset)
    assert failure.recorded_status == 400
    message = _body(failure)["error"]["message"]
    assert "settings" in message and "藏身暗道" not in message
    assert not list(repository.glob("*.json"))


@pytest.mark.parametrize("outcome", ["success", "unconfigured", "provider_failure"])
def test_preset_campaign_setup_is_independent_of_saves(monkeypatch, outcome):
    def unexpected_campaign():
        pytest.fail("preset generation accessed the active campaign")

    monkeypatch.setattr(api, "get_campaign_runtime", unexpected_campaign)
    monkeypatch.setattr(player_server, "get_campaign_runtime", unexpected_campaign)
    preset = _preset_payload("auto")
    proposal = CampaignSetupProposal.model_validate(preset["campaign_setup"]).model_dump(mode="json")
    path = f"{BASE}/campaign-setup"
    calls = []
    secret = "private-test-credential"

    class Factory:
        is_configured = outcome != "unconfigured"
        config = SimpleNamespace(api_key=secret)

        def __call__(self):
            calls.append("model")
            if outcome == "provider_failure":
                raise LLMProviderError(f"unexpected provider failure: {secret}")
            mock = MockLLM()
            mock.set_responses([json.dumps(proposal)])
            return mock.build_gateway()

    monkeypatch.setattr(api, "effective_gateway_factory", Factory)
    invalid = _request("POST", path, {**preset["config"], "protagonist_introduction": " "})
    assert invalid.recorded_status == 400
    assert "主角介绍" in _body(invalid)["error"]["message"]
    assert calls == []

    result = _request("POST", path, preset["config"])
    if outcome == "success":
        assert _body(result)["data"] == {"campaign_setup": proposal}
        assert calls == ["model"]
    elif outcome == "unconfigured":
        assert result.recorded_status == 400
        assert "模型设置" in _body(result)["error"]["message"]
        assert calls == []
    else:
        assert result.recorded_status == 500
        assert _body(result)["error"]["code"] == "provider_error"
        assert secret not in _body(result)["error"]["message"]
        assert calls == ["model"]



def test_authored_preset_versions_and_legacy_files(repository):
    payload = _compiled_preset_payload()
    item = _body(_request("POST", f"{BASE}/import/save", payload))["data"]
    path = f"{BASE}/{item['id']}"
    assert item["has_published"] and not item["has_draft"]

    payload["name"] = "改名"
    renamed = _body(_request("POST", path, payload))["data"]
    assert renamed["published"]["name"] == "改名"
    assert renamed["published"]["compiled_opening"] == item["published"]["compiled_opening"]
    assert not renamed["has_draft"]

    payload["opening"]["scene_text"] += "潮声渐近。"
    saved = _body(_request("POST", path, payload))["data"]
    assert saved["has_published"] and saved["has_draft"]
    assert saved["draft"]["compiled_opening"] is None
    assert _body(_request("GET", f"{path}/export")) == renamed["published"]
    assert _body(_request("DELETE", f"{path}/draft"))["data"] == renamed

    legacy_id = str(uuid4())
    legacy = repository / f"{legacy_id}.json"
    old = _preset_payload("authored")
    legacy.write_text(json.dumps(old))
    detail = _body(_request("GET", f"{BASE}/{legacy_id}"))["data"]
    assert not detail["has_published"] and detail["has_draft"]
    assert not (repository / f"{legacy_id}.draft.json").exists()
    assert _request("DELETE", f"{BASE}/{legacy_id}/draft").recorded_status == 400
    _request("DELETE", f"{BASE}/{legacy_id}")
    assert not legacy.exists()


@pytest.mark.parametrize("interruption", ["disconnect", "changed_draft", "model_unavailable", "cleanup_failed"])
def test_compile_interruption_preserves_published_and_draft(repository, monkeypatch, interruption):
    original = user_opening_presets.import_user_opening_preset(_compiled_preset_payload())
    payload = _preset_payload("authored")
    payload["description"] = "编译时的草稿"
    key = original["id"]
    published_path = repository / f"{key}.json"
    original_bytes = (json.dumps(original["published"], ensure_ascii=False) + "\n").encode()
    published_path.write_bytes(original_bytes)
    path = f"{BASE}/{key}/compile"
    _mock_compiler_gateway(monkeypatch)
    if interruption == "model_unavailable":
        monkeypatch.setattr(preset_compiler, "effective_gateway_factory",
                            lambda: SimpleNamespace(is_configured=False))
    elif interruption == "cleanup_failed":
        unlink = Path.unlink

        def fail_draft_cleanup(path, *args, **kwargs):
            if path.name == f"{key}.draft.json":
                raise PermissionError("injected draft removal failure")
            return unlink(path, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", fail_draft_cleanup)

    write_event = player_server.PlayerHandler._write_sse_payload

    def write_at_publication(handler, event):
        if event.get("step") == "publishing":
            if interruption == "changed_draft":
                user_opening_presets.update_user_opening_preset(
                    key, {**payload, "description": "更新的草稿"},
                )
            if interruption == "disconnect":
                raise BrokenPipeError
        write_event(handler, event)

    monkeypatch.setattr(player_server.PlayerHandler, "_write_sse_payload", write_at_publication)
    response = _request("POST", path, payload)
    assert response.recorded_headers["Content-Type"] == "text/event-stream"
    frames = [json.loads(line[6:]) for line in response.wfile.getvalue().decode().splitlines()
              if line.startswith("data: ")]
    assert all(event.get("step") != "preset_compiled" for event in frames)
    if interruption == "model_unavailable":
        assert "模型服务" in frames[-1]["error"]["message"]
    elif interruption == "changed_draft":
        assert "草稿在解析期间已变更" in frames[-1]["error"]["message"]
    elif interruption == "cleanup_failed":
        assert frames[-1]["error"]["code"] == "file_access_failed"
    else:
        assert all(event.get("step") != "publishing" for event in frames)
    detail = user_opening_presets.get_user_opening_preset(key)
    assert detail["published"] == original["published"]
    assert published_path.read_bytes() == original_bytes
    assert detail["draft"]["description"] == ("更新的草稿" if interruption == "changed_draft" else payload["description"])


def test_compile_stream_publishes_and_preserves_authored_preview(repository, monkeypatch):
    payload = _preset_payload("authored")
    abilities = [{"name": "听声辨位", "description": "通过脚步声判断方位。"}]
    payload["npcs"][0]["known_abilities"] = abilities
    payload["opening"]["action_preview"] = {"previews": [{
        "level": "普通", "label": "询问去处", "good_result": "知道去哪", "risk": "引来盘问",
    }]}
    key = user_opening_presets.create_user_opening_preset(payload)["id"]
    path = f"{BASE}/{key}"
    assert _body(_request("GET", path))["data"]["draft"]["npcs"][0]["known_abilities"] == abilities
    assert _body(_request("GET", f"{path}/export"))["npcs"][0]["known_abilities"] == abilities
    calls, _ = _mock_compiler_gateway(monkeypatch)
    response = _request("POST", f"{path}/compile", payload, handler_class=debug_server.DebugHandler)
    frames = [json.loads(line[6:]) for line in response.wfile.getvalue().decode().splitlines()
              if line.startswith("data: ")]
    assert [event["step"] for event in frames][-2:] == ["preset_compiled", "done"]
    assert "action_preview" not in calls
    result = frames[-2]["data"]
    assert result["has_published"] and not result["has_draft"]
    assert result["published"]["npcs"][0]["known_abilities"] == abilities
    assert result["published"]["opening"]["action_preview"] == payload["opening"]["action_preview"]
    assert result["published"]["compiled_opening"]["action_preview"] is None

    original_text = result["published"]["opening"]["scene_text"]
    result["published"]["opening"]["scene_text"] = original_text.replace("铜钟", "铜铃")
    imported = _body(_request("POST", f"{BASE}/import/save", result["published"]))["data"]
    assert imported["has_published"] and not imported["has_draft"]
    assert imported["published"]["compiled_opening"] == result["published"]["compiled_opening"]


def test_compiler_deduplicates_portable_evidence_in_order(repository, monkeypatch):
    payload = _preset_payload("authored")
    key = user_opening_presets.create_user_opening_preset(payload)["id"]
    _mock_compiler_gateway(monkeypatch)

    project = preset_compiler.ContinuityProjector.project
    update = preset_compiler.apply_npc_batch_update

    def repeat_continuity_evidence(self, **kwargs):
        projection = project(self, **kwargs)
        entry, = projection.operations
        first, second = kwargs["current_documents"]
        entry.evidence_ids = [second.document_id, first.document_id, second.document_id]
        return projection

    def repeat_npc_evidence(**kwargs):
        result = update(**kwargs)
        change = next(change for change in result.accepted_changes if change.field == "role")
        first, second = kwargs["evidence_documents"]
        change.evidence_ids = (first, second, first)
        return result

    monkeypatch.setattr(preset_compiler.ContinuityProjector, "project", repeat_continuity_evidence)
    monkeypatch.setattr(preset_compiler, "apply_npc_batch_update", repeat_npc_evidence)
    events = list(preset_compiler.compile_user_opening_preset_stream(key, payload))
    compiled = events[-1]["data"]["published"]["compiled_opening"]
    assert compiled["continuity"][0]["evidence_paragraphs"] == [2, 1]
    npc, = compiled["npc_updates"]
    role_change = next(change for change in npc["field_changes"] if change["field_name"] == "role")
    assert role_change["evidence_paragraphs"] == [1, 2]


@pytest.mark.parametrize("invalid", ["auto", "npc_key", "paragraph"])
def test_import_rejects_invalid_compiled_references(repository, invalid):
    payload = _compiled_preset_payload()
    if invalid == "auto":
        payload["opening"] = _preset_payload("auto")["opening"]
    else:
        payload["compiled_opening"]["npc_updates"] = [{
            "npc_key": "reserve" if invalid == "npc_key" else "guard",
            "field_changes": [{
                "field_name": "role", "new_value": "队长", "change_basis": "正式上任",
                "evidence_paragraphs": [3],
            }],
        }]
    result = _request("POST", f"{BASE}/import/save", payload)
    assert result.recorded_status == 400
    assert not list(repository.glob("*.json"))


def test_saves_create_route_starts_user_preset_by_id(campaign_runtime, repository, tmp_path, monkeypatch):
    manager = saves.SaveManager(tmp_path / "saves", runtime=campaign_runtime)
    monkeypatch.setattr(saves, "_get_save_manager", lambda: manager)
    payload = _compiled_preset_payload()
    payload["settings"][0]["related_setting_keys"] = ["watch"]
    payload["settings"].append({
        "key": "watch", "kind": "faction", "name": "守夜队", "summary": "负责城门夜间巡逻。",
        "public_facts": [{"key": "patrol", "text": "守夜队每晚经过东门。"}],
        "related_setting_keys": ["gate"],
    })
    active_ability = {"name": "听声辨位", "description": "通过脚步声判断方位。"}
    prepared_ability = {"name": "辨认足迹", "description": "能识别夜路上的新脚印。"}
    payload["npcs"][0]["known_abilities"] = [active_ability]
    payload["npcs"][1]["known_abilities"] = [prepared_ability]
    created = user_opening_presets.import_user_opening_preset(payload)
    path = "/api/player/saves/create"
    conflict = _request("POST", path, {"preset_id": "fantasy", "user_preset_id": created["id"]})
    assert conflict.recorded_status == 400 and not manager.list()

    response = _body(_request("POST", path, {"user_preset_id": created["id"]}))
    assert response["ok"], response
    started = response["data"]
    assert started["save"]["save_id"] == started["active"]
    assert started["save"]["initialized"] is True
    with campaign_runtime.uow() as uow:
        settings = {setting.name: setting for setting in uow.world_setting.list_all()}
        assert settings["东门"].related_setting_ids == [settings["守夜队"].setting_id]
        assert settings["守夜队"].related_setting_ids == [settings["东门"].setting_id]
        profile, = uow.npc_profile.list_all()
        prepared, = uow.director_npc.list_prepared()
        assert [ability.model_dump() for ability in profile.known_abilities] == [active_ability]
        assert [ability.model_dump() for ability in prepared.known_abilities] == [prepared_ability]
        assert uow.continuity.turn_processed(0)
        assert not uow.npc_profile.list_field_change_logs(turn_index=0)
        with closing(sqlite3.connect(uow.paths.campaign_db)) as conn:
            assert conn.execute("SELECT turn_index FROM npc_field_change_processed_turns").fetchall() == [(0,)]


def test_noncanonical_ids_and_symlinks_cannot_open_or_modify_files(repository):
    repository.mkdir(parents=True)
    target = repository.parent / "outside.json"
    target.write_text(json.dumps(_preset_payload("auto")), encoding="utf-8")
    original = target.read_bytes()
    linked_id = str(uuid4())
    (repository / f"{linked_id}.json").symlink_to(target)

    for invalid in ("../escape", linked_id.upper(), f" {linked_id}", None):
        with pytest.raises(ClientValidationError, match="规范 UUID"):
            user_opening_presets.load_user_opening_preset(invalid)
    for method, body in (("GET", None), ("POST", _preset_payload("auto")), ("DELETE", None)):
        failure = _request(method, f"{BASE}/{linked_id}", body)
        assert failure.recorded_status == 400
        assert "符号链接" in _body(failure)["error"]["message"]
    assert target.read_bytes() == original
    assert _body(_request("GET", BASE))["data"] == {"presets": []}

    linked_directory = repository.with_name("linked")
    linked_directory.symlink_to(repository, target_is_directory=True)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(user_opening_presets, "_presets_dir", lambda: linked_directory)
        with pytest.raises(ClientValidationError, match="预设目录不能是符号链接"):
            user_opening_presets.create_user_opening_preset(_preset_payload("auto"))


@pytest.mark.parametrize("handler_class", [debug_server.DebugHandler, player_server.DesktopPlayerHandler])
def test_preset_routes_apply_token_and_host(repository, handler_class):
    created = user_opening_presets.create_user_opening_preset(_preset_payload("auto"))
    item = f"{BASE}/{created['id']}"
    denied = (
        _request("GET", f"{item}/export", handler_class=handler_class, auth=None),
        _request("DELETE", item, handler_class=handler_class, host="invalid.example:8765"),
        _request("DELETE", item, handler_class=handler_class, auth="wrong"),
        _request("POST", f"{BASE}/campaign-setup", {}, handler_class=handler_class, auth=None),
        _request("POST", f"{item}/compile", {}, handler_class=handler_class, auth=None),
        _request("POST", f"{BASE}/campaign-setup", {}, handler_class=handler_class, host="invalid.example:8765"),
    )
    assert all(handler.recorded_status == 403 for handler in denied)
    assert user_opening_presets.get_user_opening_preset(created["id"]) == created
