import io
import json
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from app import api, debug_server, player_server
from app.core.client_error import ClientValidationError
from app.core.llm import MockLLM
from app.core.llm.errors import LLMProviderError
from app.domain.core_memory import CampaignSetupProposal
from app.runtime import saves, user_opening_presets
from app.tests.test_custom_opening_preset import _preset_payload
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
    created = _body(_request("POST", BASE, payload))["data"]
    preset_id = created["id"]
    assert str(UUID(preset_id)) == preset_id
    item = f"{BASE}/{preset_id}"
    listed = _body(_request("GET", BASE))["data"]
    assert listed == {"presets": [{
        "id": preset_id, "name": payload["name"], "description": "", "opening_mode": "auto",
    }]}
    assert _body(_request("GET", item))["data"] == created

    export = _request("GET", f"{item}/export")
    assert export.recorded_headers["Content-Disposition"] == f'attachment; filename="opening-preset-{preset_id}.json"'
    document = _body(export)
    assert document["npcs"][1]["hidden_secret"] == "夜里离队"
    assert _body(_request("POST", f"{BASE}/import", document))["data"]["preset"] == document

    payload["name"] = "改名"
    assert _body(_request("POST", item, payload))["data"]["preset"]["name"] == "改名"
    assert _body(_request("DELETE", item))["data"] == {"id": preset_id, "deleted": True}
    assert _request("GET", item).recorded_status == 400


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


def test_saves_create_route_starts_user_preset_by_id(campaign_runtime, repository, tmp_path, monkeypatch):
    manager = saves.SaveManager(tmp_path / "saves", runtime=campaign_runtime)
    monkeypatch.setattr(saves, "_get_save_manager", lambda: manager)
    created = user_opening_presets.create_user_opening_preset(_preset_payload("authored"))
    path = "/api/player/saves/create"
    conflict = _request("POST", path, {"preset_id": "fantasy", "user_preset_id": created["id"]})
    assert conflict.recorded_status == 400 and not manager.list()

    started = _body(_request("POST", path, {"user_preset_id": created["id"]}))["data"]
    assert started["save"]["save_id"] == started["active"]
    assert started["save"]["initialized"] is True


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
        _request("POST", f"{BASE}/campaign-setup", {}, handler_class=handler_class, host="invalid.example:8765"),
    )
    assert all(handler.recorded_status == 403 for handler in denied)
    assert user_opening_presets.get_user_opening_preset(created["id"]) == created
