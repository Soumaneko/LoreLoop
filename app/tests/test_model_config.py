import json
import os
import stat
import sys
import uuid
import pytest
from app.core.llm.config import SharedGatewayFactory
from app.core.llm.providers import CONNECTION_TEST_TIMEOUT_SECONDS
from app.core.llm.providers import FORMAL_LLM_CALL_TIMEOUT_SECONDS
from app.core.llm.providers import LLMProvider, ProviderResult
from app.runtime.model_config import (
    MODEL_CONFIG_FORMAT_VERSION,
    ModelConfigSet,
    ModelConfigStore,
    StoredModelConfig,
    _connection_test_provider,
    activate_model_config,
    delete_model_config,
    effective_gateway_factory,
    list_model_configs,
    save_model_config,
    test_model_connection as check_model_connection,
)
from app.runtime.paths import CampaignPaths
from app.runtime.secret_protection import DPAPICurrentUserProtector, SecretProtectionError
from app.runtime.session import CampaignRuntime


class _ReversibleProtector:
    scheme = "test-current-user"

    def protect(self, secret):
        return f"protected:{secret[::-1]}"

    def unprotect(self, protected):
        if not protected.startswith("protected:"):
            raise RuntimeError("invalid protected value")
        return protected.removeprefix("protected:")[::-1]


def _service_payload(**overrides):
    return {
        "api_key": "local-secret",
        "base_url": "https://example.test/v1",
        "model": "story-model",
        "thinking": True,
        "protocol": "openai_chat",
        "preset_id": "custom",
        "model_id": "",
        "name": "测试服务",
        **overrides,
    }


def _empty_set():
    return ModelConfigSet((), "")


class _SuccessfulProvider(LLMProvider):
    def __init__(self, captured, config):
        self.captured = captured
        self.captured["config"] = config

    def generate(self, prompt, *, model, temperature):
        self.captured.update({
            "prompt": prompt,
            "model": model,
            "temperature": temperature,
        })
        return ProviderResult(content="connection ok")


class _Runtime:
    def __init__(self, store):
        self.store = store
        self.campaign_id = "test-campaign"
        self.factory = None
        self.persisted_when_swapped = False

    def replace_gateway_factory(self, factory, *, persist):
        persist()
        self.persisted_when_swapped = self.store.path.exists()
        self.factory = factory


def test_v3_load_round_trips_protected_keys_per_service(tmp_path, monkeypatch):
    path = tmp_path / "model_config.json"
    protector = _ReversibleProtector()
    store = ModelConfigStore(path, secret_protector=protector)
    def unavailable(_value):
        raise SecretProtectionError("protection unavailable")

    services = ModelConfigSet((
        store.resolve_draft(_service_payload(name="A"), _empty_set()),
        store.resolve_draft(
            _service_payload(
                api_key="second-key",
                name="B",
                preset_id="moonshot",
                model_id="kimi-k3",
            ),
            _empty_set(),
        ),
    ), "")
    with monkeypatch.context() as patch:
        patch.setattr(protector, "unprotect", unavailable)
        store.save_set(services)
        with pytest.raises(SecretProtectionError, match="unavailable"):
            store.load_set()
    previous = path.read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(protector, "protect", unavailable)
        with pytest.raises(SecretProtectionError, match="unavailable"):
            store.save_set(services)
        assert path.read_bytes() == previous

    persisted = json.loads(path.read_text(encoding="utf-8"))
    assert persisted["api_key_protection"] == "test-current-user"
    assert "local-secret" not in path.read_text(encoding="utf-8")
    assert "second-key" not in path.read_text(encoding="utf-8")
    for service in persisted["services"]:
        assert service["api_key_protected"].startswith("protected:")

    persisted["services"][0]["thinking"] = True  # Legacy global toggle.
    path.write_text(json.dumps(persisted), encoding="utf-8")
    reloaded = store.load_set()
    assert reloaded.services[0].gateway_config().thinking is None
    keys = {s.name: s.api_key for s in reloaded.services}
    assert keys == {"A": "local-secret", "B": "second-key"}


def test_list_projection_has_no_keys_and_marks_active(tmp_path):
    store = ModelConfigStore(tmp_path / "model_config.json")
    first = store.resolve_draft(_service_payload(name="A"), _empty_set())
    second = store.resolve_draft(
        _service_payload(
            api_key="second-key",
            name="B",
            preset_id="moonshot",
            model_id="kimi-k3",
        ),
        _empty_set(),
    )
    store.save_set(ModelConfigSet((first, second), second.config_id))

    payload = list_model_configs(store=store)

    assert payload["active_config_id"] == second.config_id
    blob = json.dumps(payload)
    assert "local-secret" not in blob
    assert "second-key" not in blob
    by_name = {s["name"]: s for s in payload["services"]}
    assert by_name["B"]["has_api_key"] is True
    assert by_name["B"]["active"] is True
    assert by_name["example.test · story-model"]["active"] is False
    # Full edit projection is present so the edit form can repopulate.
    assert by_name["B"]["protocol"] == "openai_chat"
    assert by_name["B"]["base_url"] == "https://example.test/v1"
    assert "thinking" not in by_name["B"]
    assert by_name["B"]["model_id"] == "kimi-k3"


def test_new_service_requires_its_own_key(tmp_path):
    store = ModelConfigStore(tmp_path / "model_config.json")
    store.save_set(ModelConfigSet((
        store.resolve_draft(_service_payload(api_key="active-key"), _empty_set()),
    ), ""))
    config_set = store.load_set()
    config_set = config_set.set_active(config_set.services[0].config_id)

    with pytest.raises(ValueError, match="API Key"):
        store.resolve_draft(
            _service_payload(api_key="", preset_id="moonshot"),
            config_set,
        )


def test_edit_same_endpoint_reuses_key(tmp_path):
    store = ModelConfigStore(tmp_path / "model_config.json")
    service = store.resolve_draft(
        _service_payload(api_key="keep-key", name="A"), _empty_set()
    )
    store.save_set(ModelConfigSet((service,), service.config_id))
    config_set = store.load_set()

    edited = store.resolve_draft(
        _service_payload(
            config_id=service.config_id, api_key="", model="new-model", name="A",
        ),
        config_set,
    )

    assert edited.api_key == "keep-key"
    assert edited.model == "new-model"


def test_edit_changed_endpoint_requires_new_key(tmp_path):
    store = ModelConfigStore(tmp_path / "model_config.json")
    service = store.resolve_draft(
        _service_payload(api_key="keep-key", name="A"), _empty_set()
    )
    store.save_set(ModelConfigSet((service,), service.config_id))
    config_set = store.load_set()

    with pytest.raises(ValueError, match="请填写此服务的 API Key"):
        store.resolve_draft(
            _service_payload(
                config_id=service.config_id,
                api_key="",
                base_url="https://other.test/v1",
                name="A",
            ),
            config_set,
        )


def test_edit_cannot_change_provider_identity(tmp_path):
    store = ModelConfigStore(tmp_path / "model_config.json")
    service = store.resolve_draft(
        _service_payload(api_key="keep-key", name="A", preset_id="moonshot"),
        _empty_set(),
    )
    store.save_set(ModelConfigSet((service,), service.config_id))
    config_set = store.load_set()

    with pytest.raises(ValueError, match="Provider 身份"):
        store.resolve_draft(
            _service_payload(
                config_id=service.config_id,
                api_key="",
                preset_id="openai",
                name="A",
            ),
            config_set,
        )


def test_duplicate_non_custom_provider_rejected(tmp_path):
    store = ModelConfigStore(tmp_path / "model_config.json")
    service = store.resolve_draft(
        _service_payload(api_key="k1", name="A", preset_id="moonshot"),
        _empty_set(),
    )
    store.save_set(ModelConfigSet((service,), service.config_id))
    config_set = store.load_set()

    with pytest.raises(ValueError, match="已存在使用此 Provider 的服务"):
        store.resolve_draft(
            _service_payload(api_key="k2", preset_id="moonshot"),
            config_set,
        )

    assert store.load_set() == config_set


def test_multiple_custom_services_allowed(tmp_path):
    store = ModelConfigStore(tmp_path / "model_config.json")
    a = store.resolve_draft(_service_payload(api_key="k1", name="自定义一"), _empty_set())
    b = store.resolve_draft(_service_payload(api_key="k2", name="自定义二"), _empty_set())
    store.save_set(ModelConfigSet((a, b), a.config_id))

    config_set = store.load_set()
    assert len(config_set.services) == 2
    assert config_set.active_config_id == a.config_id


def test_activate_swaps_runtime_and_persists(tmp_path):
    store = ModelConfigStore(tmp_path / "model_config.json")
    a = store.resolve_draft(_service_payload(api_key="k1", name="A"), _empty_set())
    b = store.resolve_draft(
        _service_payload(api_key="k2", name="B", preset_id="moonshot"), _empty_set()
    )
    store.save_set(ModelConfigSet((a, b), a.config_id))
    runtime = _Runtime(store)

    activate_model_config(b.config_id, store=store, runtime=runtime)

    assert runtime.persisted_when_swapped is True
    assert isinstance(runtime.factory, SharedGatewayFactory)
    assert runtime.factory.config.model == "story-model"
    assert store.load_set().active_config_id == b.config_id


def test_delete_active_is_rejected(tmp_path):
    store = ModelConfigStore(tmp_path / "model_config.json")
    a = store.resolve_draft(_service_payload(api_key="k1", name="A"), _empty_set())
    store.save_set(ModelConfigSet((a,), a.config_id))

    with pytest.raises(ValueError, match="不能删除当前正在使用"):
        delete_model_config(a.config_id, store=store, runtime=object())


def test_delete_inactive_removes_it(tmp_path):
    store = ModelConfigStore(tmp_path / "model_config.json")
    a = store.resolve_draft(_service_payload(api_key="k1", name="A"), _empty_set())
    b = store.resolve_draft(
        _service_payload(api_key="k2", name="B", preset_id="moonshot"), _empty_set()
    )
    store.save_set(ModelConfigSet((a, b), a.config_id))

    delete_model_config(b.config_id, store=store, runtime=object())

    config_set = store.load_set()
    assert len(config_set.services) == 1
    assert config_set.active_config_id == a.config_id


def test_delete_unknown_config_id_is_rejected(tmp_path):
    store = ModelConfigStore(tmp_path / "model_config.json")

    with pytest.raises(ValueError, match="未知的服务配置"):
        delete_model_config("nope", store=store, runtime=object())


def test_activate_unknown_config_id_is_rejected(tmp_path):
    store = ModelConfigStore(tmp_path / "model_config.json")

    with pytest.raises(ValueError, match="未知的服务配置"):
        activate_model_config("nope", store=store, runtime=object())


def test_activate_without_key_is_rejected(tmp_path):
    store = ModelConfigStore(tmp_path / "model_config.json")
    service = StoredModelConfig(config_id="cid", name="A", api_key="")
    store.save_set(ModelConfigSet((service,), service.config_id))

    with pytest.raises(ValueError, match="缺少 API Key"):
        activate_model_config(service.config_id, store=store, runtime=object())


def test_saved_but_not_enabled_service_is_not_used(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "environment-secret")
    store = ModelConfigStore(tmp_path / "model_config.json")
    service = store.resolve_draft(_service_payload(api_key="k1", name="A"), _empty_set())
    store.save_set(ModelConfigSet((service,), ""))

    config_set = store.load_set()
    assert config_set.active_config_id == ""
    assert config_set.active() is None
    # No active service: effective config is the environment bootstrap,
    # never the first saved service.
    effective = store.load_effective()
    assert effective.api_key == "environment-secret"
    assert effective.model != service.model


def test_unknown_config_id_is_rejected_on_save(tmp_path):
    store = ModelConfigStore(tmp_path / "model_config.json")

    with pytest.raises(ValueError, match="未知的服务配置"):
        save_model_config(
            _service_payload(config_id="does-not-exist", name="A"),
            store=store,
            runtime=object(),
        )


def test_unknown_config_id_is_rejected_on_test(tmp_path):
    store = ModelConfigStore(tmp_path / "model_config.json")

    result = check_model_connection(
        _service_payload(config_id="does-not-exist", name="A"),
        store=store,
        provider_factory=lambda _config: _SuccessfulProvider({}, _config),
    )

    assert result["success"] is False
    assert result["error"]["code"] == "api_key_missing"
    assert "未知的服务配置" in result["error"]["message"]


def test_custom_services_need_no_name_and_display_safe_target(tmp_path):
    store = ModelConfigStore(tmp_path / "model_config.json")
    payload = _service_payload(preset_id="custom", base_url="https://user:password@example.test/v1?key=secret")
    payload.pop("name")
    save_model_config(payload, store=store)
    save_model_config(payload, store=store)
    rows = list_model_configs(store=store)["services"]
    assert len(rows) == 2
    assert rows[0]["config_id"] != rows[1]["config_id"]
    assert rows[0]["name"] == "example.test · story-model"


def test_save_new_persists_and_swaps_when_activate(tmp_path):
    store = ModelConfigStore(tmp_path / "model_config.json")
    runtime = _Runtime(store)

    payload = save_model_config(
        _service_payload(api_key="k1", name="A", activate=True),
        store=store,
        runtime=runtime,
    )

    assert runtime.persisted_when_swapped is True
    assert isinstance(runtime.factory, SharedGatewayFactory)
    assert store.load_set().services[0].api_key == "k1"
    assert payload["active_config_id"] == store.load_set().services[0].config_id


def test_save_new_without_activate_does_not_swap(tmp_path):
    store = ModelConfigStore(tmp_path / "model_config.json")
    runtime = _Runtime(store)

    save_model_config(
        _service_payload(api_key="k1", name="A", activate=False),
        store=store,
        runtime=runtime,
    )

    assert runtime.factory is None
    assert runtime.persisted_when_swapped is False


def test_model_service_can_be_enabled_with_no_campaign(tmp_path, monkeypatch):
    from app.runtime import session

    monkeypatch.setattr(session, "_default_runtime", None)
    monkeypatch.setattr(session, "default_campaign_paths", lambda: None)
    store = ModelConfigStore(tmp_path / "model_config.json")
    created = save_model_config(_service_payload(activate=True), store=store)
    assert created["active_config_id"] == created["services"][0]["config_id"]

    updated = save_model_config(_service_payload(model="another-model"), store=store)
    next_id = updated["services"][1]["config_id"]
    activate_model_config(next_id, store=store)
    assert store.load_effective().model == "another-model"
    assert session.current_campaign_runtime() is None


def test_edit_active_service_hot_swaps(tmp_path):
    store = ModelConfigStore(tmp_path / "model_config.json")
    a = store.resolve_draft(_service_payload(api_key="k1", name="A"), _empty_set())
    store.save_set(ModelConfigSet((a,), a.config_id))
    runtime = _Runtime(store)

    save_model_config(
        _service_payload(
            config_id=a.config_id, api_key="", model="new-model", name="A",
        ),
        store=store,
        runtime=runtime,
    )

    assert runtime.persisted_when_swapped is True
    assert isinstance(runtime.factory, SharedGatewayFactory)
    assert runtime.factory.config.model == "new-model"


def test_save_rejects_missing_key_on_new(tmp_path):
    store = ModelConfigStore(tmp_path / "model_config.json")

    with pytest.raises(ValueError, match="需要填写 API Key"):
        save_model_config(
            _service_payload(api_key="", name="A"),
            store=store,
            runtime=object(),
        )


def test_connection_check_uses_unsaved_candidate_and_reports_latency(tmp_path):
    captured = {}
    result = check_model_connection(
        _service_payload(),
        store=ModelConfigStore(tmp_path / "missing.json"),
        provider_factory=lambda config: _SuccessfulProvider(captured, config),
    )

    assert result["success"] is True
    assert result["model"] == "story-model"
    assert result["protocol"] == "openai_chat"
    assert result["latency_ms"] >= 0
    assert captured["config"].api_key == "local-secret"
    assert captured["model"] == "story-model"


def test_connection_check_does_not_save(tmp_path):
    store = ModelConfigStore(tmp_path / "model_config.json")
    captured = {}

    check_model_connection(
        _service_payload(),
        store=store,
        provider_factory=lambda config: _SuccessfulProvider(captured, config),
    )

    assert not store.path.exists()


def test_connection_error_is_classified_without_leaking_key(tmp_path):
    class FailingProvider(LLMProvider):
        def generate(self, *_args, **_kwargs):
            raise RuntimeError("provider rejected local-secret")

    result = check_model_connection(
        _service_payload(),
        store=ModelConfigStore(tmp_path / "missing.json"),
        provider_factory=lambda _config: FailingProvider(),
    )

    assert result["success"] is False
    assert result["error"]["code"] == "provider_error"
    assert "local-secret" not in json.dumps(result)
    assert "[REDACTED]" in result["error"]["message"]


def test_connection_error_classifies_forbidden_response(tmp_path):
    class ForbiddenProvider(LLMProvider):
        def generate(self, *_args, **_kwargs):
            raise RuntimeError("403 Forbidden")

    result = check_model_connection(
        _service_payload(),
        store=ModelConfigStore(tmp_path / "missing.json"),
        provider_factory=lambda _config: ForbiddenProvider(),
    )

    assert result["success"] is False
    assert result["error"]["code"] == "permission_denied"


def test_environment_is_bootstrap_when_no_local_config(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "environment-secret")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://env.example/v1")
    monkeypatch.setenv("OPENAI_MODEL", "env-model")
    monkeypatch.setenv("OPENAI_THINKING", "enabled")

    factory = effective_gateway_factory(
        store=ModelConfigStore(tmp_path / "missing.json")
    )

    assert factory.config.api_key == "environment-secret"
    assert factory.config.base_url == "https://env.example/v1"
    assert factory.config.model == "env-model"
    assert factory.config.thinking is None
    assert factory.config.protocol == "openai_chat"


def test_provider_specific_request_profiles_stay_isolated():
    opencode = StoredModelConfig(
        api_key="k",
        model="deepseek-v4-flash",
        preset_id="opencode-go",
    ).gateway_config()
    deepseek = StoredModelConfig(
        api_key="k",
        model="deepseek-v4-flash",
        base_url="https://api.deepseek.com",
        preset_id="deepseek",
    ).gateway_config()
    other = StoredModelConfig(
        api_key="k", model="story-model", preset_id="moonshot"
    ).gateway_config()

    assert opencode.request_profile == "opencode_go"
    assert opencode.thinking is None
    assert opencode.reasoning_effort == "none"
    assert deepseek.request_profile == "deepseek"
    assert deepseek.thinking == "disabled"
    assert other.request_profile is None
    assert other.reasoning_effort is None
    other_provider = SharedGatewayFactory(config=other)._get_components()[0]
    assert "extra_headers" not in other_provider._model_settings(0.0)


def test_custom_official_deepseek_url_disables_thinking():
    config = StoredModelConfig(
        api_key="k",
        model="deepseek-v4-flash",
        base_url="https://api.deepseek.com",
        preset_id="custom",
    ).gateway_config()
    provider = SharedGatewayFactory(config=config)._get_components()[0]

    assert provider._model_settings(0.0)["extra_body"] == {
        "thinking": {"type": "disabled"}
    }


def test_opencode_go_non_deepseek_does_not_receive_reasoning_effort():
    config = StoredModelConfig(
        api_key="k",
        model="mimo-v2.5",
        preset_id="opencode-go",
    ).gateway_config()

    assert config.reasoning_effort is None


def test_opencode_go_headers_follow_bound_session():
    factory = SharedGatewayFactory(
        config=StoredModelConfig(
            api_key="k", model="mimo-v2.5", preset_id="opencode-go"
        ).gateway_config(),
        session_id="save-a",
    )
    provider = factory._get_components()[0]

    assert provider._model_settings(0.0)["extra_headers"] == {
        "x-opencode-session": "save-a",
        "User-Agent": "LoreLoop/1.0",
    }
    factory.set_session_id("save-b")
    assert provider._model_settings(0.0)["extra_headers"][
        "x-opencode-session"
    ] == "save-b"


def test_opencode_go_empty_session_shares_process_uuid():
    config = StoredModelConfig(
        api_key="k", model="mimo-v2.5", preset_id="opencode-go"
    ).gateway_config()
    first = SharedGatewayFactory(config=config)._get_components()[0]
    second = SharedGatewayFactory(
        config=config, session_id=""
    )._get_components()[0]

    first_session = first._model_settings(0.0)["extra_headers"][
        "x-opencode-session"
    ]
    second_session = second._model_settings(0.0)["extra_headers"][
        "x-opencode-session"
    ]

    assert first_session
    assert first_session == second_session
    uuid.UUID(first_session)


def test_custom_opencode_go_url_is_recognized_by_exact_host_and_go_segment():
    def profile_for(base_url):
        return StoredModelConfig(
            api_key="k",
            model="mimo-v2.5",
            base_url=base_url,
            preset_id="custom",
        ).gateway_config().request_profile

    for base_url in (
        "https://opencode.ai/zen/go/v1",
        "https://opencode.ai/inference/go/openai/v1",
        "https://opencode.ai/go",
    ):
        assert profile_for(base_url) == "opencode_go"

    for base_url in (
        "https://opencode.ai/zen/v1",
        "https://api.opencode.ai/zen/go/v1",
        "https://opencode.ai.evil.test/zen/go/v1",
        "https://notopencode.ai/zen/go/v1",
    ):
        assert profile_for(base_url) is None

    assert profile_for("https://api.deepseek.com") == "deepseek"


def test_connection_test_uses_independent_session_uuid():
    config = StoredModelConfig(
        api_key="k", model="mimo-v2.5", preset_id="opencode-go"
    )

    first = getattr(
        _connection_test_provider(config), "_model_settings"
    )(0.0)["extra_headers"]["x-opencode-session"]
    second = getattr(
        _connection_test_provider(config), "_model_settings"
    )(0.0)["extra_headers"]["x-opencode-session"]

    assert first != second
    uuid.UUID(first)
    uuid.UUID(second)


def test_formal_gateway_config_defaults_to_project_timeout():
    config = StoredModelConfig(api_key="k", model="story-model").gateway_config()

    assert config.timeout == FORMAL_LLM_CALL_TIMEOUT_SECONDS


def test_connection_test_keeps_its_own_short_timeout():
    provider = _connection_test_provider(
        StoredModelConfig(api_key="k", model="story-model")
    )

    assert provider.timeout_seconds == CONNECTION_TEST_TIMEOUT_SECONDS
    assert provider.timeout_seconds is not None
    assert (
        provider.timeout_seconds < FORMAL_LLM_CALL_TIMEOUT_SECONDS
    )


def test_environment_bootstrap_uses_service_off_mapping(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "environment-secret")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://api.deepseek.com")
    monkeypatch.delenv("OPENAI_THINKING", raising=False)

    factory = effective_gateway_factory(
        store=ModelConfigStore(tmp_path / "missing.json")
    )

    assert factory.config.thinking == "disabled"


def test_damaged_local_config_falls_back_to_environment(tmp_path, monkeypatch):
    path = tmp_path / "model_config.json"
    path.write_text("{not-json", encoding="utf-8")
    monkeypatch.setenv("OPENAI_API_KEY", "environment-secret")
    monkeypatch.setenv("OPENAI_MODEL", "environment-model")

    store = ModelConfigStore(path)
    effective = store.load_effective()

    assert effective.api_key == "environment-secret"
    assert effective.model == "environment-model"


def test_runtime_hot_swap_rebuilds_services_for_future_work(tmp_path):
    original = SharedGatewayFactory(
        config=StoredModelConfig(api_key="k", model="story-model").gateway_config()
    )
    replacement = SharedGatewayFactory(
        config=StoredModelConfig(
            api_key="k",
            model="new-model",
            preset_id="opencode-go",
        ).gateway_config()
    )
    runtime = CampaignRuntime(
        "model-config-test",
        paths=CampaignPaths.from_data_dir(tmp_path / "campaign"),
        gateway_factory=original,
    )
    try:
        previous_services = runtime.services

        runtime.replace_gateway_factory(replacement)

        assert runtime.gateway_factory is replacement
        assert runtime.services is not previous_services
        assert runtime.services.gateway_factory is replacement
        provider = replacement._get_components()[0]
        assert provider._model_settings(0.0)["extra_headers"][
            "x-opencode-session"
        ] == "model-config-test"
    finally:
        runtime.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows DPAPI only")
def test_windows_dpapi_current_user_round_trip():
    protector = DPAPICurrentUserProtector()

    protected = protector.protect("测试-api-key")

    assert protected
    assert "测试-api-key" not in protected
    assert protector.unprotect(protected) == "测试-api-key"


def test_plaintext_persist_uses_0600_permissions(tmp_path):
    store = ModelConfigStore(tmp_path / "model_config.json")
    store.save_set(ModelConfigSet((
        store.resolve_draft(_service_payload(name="A"), _empty_set()),
    ), ""))
    if os.name != "nt":
        assert stat.S_IMODE(store.path.stat().st_mode) == 0o600


def test_v3_rejects_unknown_protocol_in_service(tmp_path):
    path = tmp_path / "model_config.json"
    path.write_text(json.dumps({
        "format_version": MODEL_CONFIG_FORMAT_VERSION,
        "active_config_id": "x",
        "services": [{
            "config_id": "x",
            "name": "A",
            "protocol": "deepseek_native",
            "model": "m",
        }],
    }), encoding="utf-8")
    store = ModelConfigStore(path)

    with pytest.raises(ValueError, match="protocol must be one of"):
        store.load_set()


def test_unreadable_config_keeps_original_file(tmp_path):
    path = tmp_path / "model_config.json"
    original = '{"format_version": 99, "services": []}'
    path.write_text(original, encoding="utf-8")

    with pytest.raises(SecretProtectionError, match="Unsupported model configuration version"):
        ModelConfigStore(path).load_set()

    assert path.read_text(encoding="utf-8") == original
