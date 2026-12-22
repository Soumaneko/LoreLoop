import threading
import pytest
from app.runtime import settings as runtime_settings
from app.runtime.reader_preferences import ReaderPreferencesStore
from app.runtime.reader_preferences import load_reader_preferences
from app.runtime.reader_preferences import save_reader_preferences
from app.runtime.settings import current_rules
from app.runtime.settings import load_settings
from app.runtime.settings import save_canon_validation
from app.runtime.settings import save_composer_thinking
from app.runtime.settings import save_dice_display
from app.runtime.settings import save_experience_mode


def test_dice_display_setting_is_global_and_normalized(monkeypatch):
    monkeypatch.setattr("app.runtime.session._default_runtime", None)
    assert save_dice_display({"dice_display": "full"}) == {
        "dice_display": "full"
    }
    assert load_settings()["dice_display"] == "full"
    assert save_dice_display({"dice_display": "invalid"}) == {
        "dice_display": "outcome"
    }
    from app.runtime.session import current_campaign_runtime
    assert current_campaign_runtime() is None


def test_pipeline_settings_have_product_defaults_and_are_persisted(campaign_runtime):
    assert current_rules().composer_thinking_enabled is True
    assert save_canon_validation({"enabled": True}) == {
        "canon_validation_enabled": True,
    }
    assert load_settings()["canon_validation_enabled"] is True
    assert save_composer_thinking({"enabled": False}) == {
        "composer_thinking_enabled": False,
    }
    assert load_settings()["composer_thinking_enabled"] is False
    assert current_rules().composer_thinking_enabled is False
    assert save_composer_thinking({"enabled": "invalid"}) == {
        "composer_thinking_enabled": True,
    }
    assert current_rules().composer_thinking_enabled is True


def test_experience_mode_is_global_and_defaults_to_player(campaign_runtime):
    assert current_rules().experience_mode == "player"
    epoch = campaign_runtime.generation_cache_epoch
    with campaign_runtime.save_task():
        assert save_experience_mode({"experience_mode": "creator"}) == {
            "experience_mode": "creator",
        }
    assert campaign_runtime.generation_cache_epoch > epoch
    assert current_rules().experience_mode == "creator"
    assert load_settings()["experience_mode"] == "creator"
    assert save_experience_mode({"experience_mode": "invalid"}) == {
        "experience_mode": "player",
    }
    assert current_rules().experience_mode == "player"


def test_public_setting_updates_do_not_lose_each_other(campaign_runtime, monkeypatch):
    runtime_settings.CAMPAIGN_SETTINGS_FILE.write_text('{"removed_feature": {"enabled": true}}')
    original_write = runtime_settings._write_settings
    first_write_started = threading.Event()
    allow_first_write = threading.Event()
    second_call_started = threading.Event()
    errors = []

    def blocking_write(path, settings):
        if (
            settings.get("experience_mode") == "creator"
            and not first_write_started.is_set()
        ):
            first_write_started.set()
            if not allow_first_write.wait(timeout=2):
                raise TimeoutError("test did not release first write")
        original_write(path, settings)

    monkeypatch.setattr(runtime_settings, "_write_settings", blocking_write)

    def run_first_write():
        try:
            save_experience_mode({"experience_mode": "creator"})
        except Exception as exc:  # pragma: no cover - asserted below
            errors.append(exc)

    def run_second_write():
        try:
            second_call_started.set()
            save_canon_validation({"enabled": True})
        except Exception as exc:  # pragma: no cover - asserted below
            errors.append(exc)

    first_thread = threading.Thread(target=run_first_write)
    first_thread.start()
    assert first_write_started.wait(timeout=2)

    second_thread = threading.Thread(target=run_second_write)
    second_thread.start()
    assert second_call_started.wait(timeout=2)
    second_thread.join(timeout=0.05)
    assert second_thread.is_alive()
    allow_first_write.set()
    first_thread.join(timeout=2)
    second_thread.join(timeout=2)

    assert not first_thread.is_alive()
    assert not second_thread.is_alive()
    assert errors == []
    assert load_settings()["removed_feature"] == {"enabled": True}
    assert load_settings()["experience_mode"] == "creator"
    assert load_settings()["canon_validation_enabled"] is True


def test_reader_preferences_are_application_global_and_normalized(tmp_path, campaign_runtime):
    store = ReaderPreferencesStore(tmp_path / ".app" / "reader_preferences.json")
    assert load_reader_preferences(store=store)["font_size"] == "18"
    assert save_reader_preferences({
        "font_size": "16.5",
        "font_family": "kaiti",
        "theme": "sepia",
        "show_token_usage": True,
        "one_click_confirm": True,
    }, store=store) == {
        "font_size": "16.5",
        "font_family": "kaiti",
        "theme": "sepia",
        "show_token_usage": True,
        "one_click_confirm": True,
    }
    assert load_reader_preferences(store=store) == {
        "font_size": "16.5",
        "font_family": "kaiti",
        "theme": "sepia",
        "show_token_usage": True,
        "one_click_confirm": True,
    }
    assert not {
        "font_size", "font_family", "theme", "show_token_usage",
        "one_click_confirm",
    } & load_settings().keys()
    assert save_reader_preferences({
        "font_size": "invalid",
        "font_family": "bad",
        "theme": "none",
    }, store=store) == {
        "font_size": "18",
        "font_family": "serif",
        "theme": "dark",
        "show_token_usage": False,
        "one_click_confirm": False,
    }


def test_failed_global_write_preserves_saved_rules(campaign_runtime, monkeypatch):
    save_dice_display({"dice_display": "hidden"})
    default_path = runtime_settings.CAMPAIGN_SETTINGS_FILE
    original_defaults = default_path.read_bytes()
    replace = runtime_settings.os.replace

    def deny_default_write(source, destination):
        if destination == default_path:
            raise PermissionError("injected campaign defaults write failure")
        replace(source, destination)

    with monkeypatch.context() as patch:
        patch.setattr(runtime_settings.os, "replace", deny_default_write)
        with pytest.raises(PermissionError, match="injected"):
            save_dice_display({"dice_display": "full"})

    assert load_settings()["dice_display"] == "hidden"
    assert default_path.read_bytes() == original_defaults


@pytest.mark.parametrize("malformed", ["{", "[]"])
def test_malformed_global_rules_rebuild_on_next_edit(malformed):
    config = runtime_settings.CAMPAIGN_SETTINGS_FILE
    config.write_text(malformed, encoding="utf-8")
    assert current_rules() == runtime_settings.CampaignRules()
    assert save_experience_mode({"experience_mode": "creator"}) == {"experience_mode": "creator"}
    assert current_rules() == runtime_settings.CampaignRules(experience_mode="creator")


def test_unreadable_global_rules_allow_play_but_cannot_be_overwritten(campaign_runtime, monkeypatch):
    config = runtime_settings.CAMPAIGN_SETTINGS_FILE
    save_dice_display({"dice_display": "hidden"})
    original = config.read_bytes()
    read_text = type(config).read_text

    def unreadable(path, *args, **kwargs):
        if path == config:
            raise PermissionError("injected global settings read failure")
        return read_text(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(type(config), "read_text", unreadable)
        assert current_rules() == runtime_settings.CampaignRules()
        with pytest.raises(PermissionError, match="injected"):
            save_experience_mode({"experience_mode": "creator"})

    assert config.read_bytes() == original
    assert any(
        event["source"] == "campaign_settings_read"
        for event in campaign_runtime.diagnostics.read(severity="error")
    )


def test_one_click_confirm_defaults_to_off(tmp_path):
    store = ReaderPreferencesStore(tmp_path / ".app" / "reader_preferences.json")
    assert load_reader_preferences(store=store)["one_click_confirm"] is False
    assert ReaderPreferencesStore(store.path).load().one_click_confirm is False
