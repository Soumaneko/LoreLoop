import hashlib
import json
from uuid import UUID

import pytest

from app.core.client_error import ClientValidationError
from app.core.llm import MockLLM
from app.domain.current_state import WorldClock
from app.domain.opening_preset.materialize import OpeningAssets
from app.domain.opening_preset.schemas import OpeningPreset
from app.domain.scene_writer.schemas import SceneWriterResult
from app.graph import confirmation_graph, initialization_graph
from app.graph.opening_rewrite import rewrite_opening_stream
from app.runtime import authored_opening, preset_compiler, user_opening_presets
from app.runtime.initialization import commit_campaign_setup
from app.runtime.initialization_draft import load_initialization_draft, save_initialization_draft
from app.runtime.player_records import load_player_records
from app.runtime.player_state import load_player_state
from app.runtime.saves import SaveManager
from app.tests.factories.domains import make_pending_turn
from app.tests.test_initialization_graph import RecordingGateway, _payload
from app.tests.test_turn_confirmation import _prepare_persistence_test


def _preset_payload(mode):
    base = _payload()
    base["config"]["protagonist_introduction"] = "来自北方的旅人。"
    return {
        **base,
        "schema_version": 1,
        "name": "自定义起点",
        "opening": {
            "mode": mode,
            "location": {"name": "东门", "description": "东门正等人开锁。"},
            "world_clock": {"day": 3, "phase": "黄昏"},
            "participant_keys": ["guard"],
            **({"scene_text": "  东门的守卫林九敲了敲铜钟。\n\n大门还没开。\n"}
               if mode == "authored" else {}),
        },
        "settings": [{
            "key": "gate", "kind": "location", "name": "东门", "summary": "城镇的大门。",
            "public_facts": [{"key": "bell", "text": "门前挂铜钟。"}],
            "hidden_facts": [{"key": "tunnel", "text": "门下有藏身暗道。"}],
        }],
        "npcs": [
            {"key": "guard", "status": "active", "name": "林九", "role": "守卫",
             "appearance": "穿铁甲", "personality_trait": "谨慎", "core_motivation": "守住城门",
             "hidden_secret": "暗中改了班表", "conflict_style": "先交涉", "social_style": "简短",
             "disclosure_level": "intimate", "source_setting_keys": ["gate"]},
            {"key": "reserve", "status": "prepared", "name": "吴行", "role": "巡夜人",
             "appearance": "着蓑衣", "personality_trait": "寡言", "core_motivation": "还债",
             "hidden_secret": "夜里离队", "conflict_style": "退让", "social_style": "慢热"},
        ],
        "events": [{
            "key": "night", "status": "prepared", "title": "夜行探门",
            "subject": "吴行", "conflict_core": "绕开盘查", "location": "东门",
            "active_obstacles": ["守卫轮班", "门锁已换"], "current_situation": ["守卫已调班。"],
            "stakes_and_resolution": {
                "resolution_criteria": "吴行被拦下或离开东门",
                "player_rewards": "取得换班名册",
                "failure_or_ignore_impact": "吴行于夜间出城。",
            },
            "actors": ["reserve"], "source_setting_keys": ["gate"],
            "source_facts": [{"setting_key": "gate", "fact_key": "tunnel"}],
            "duration_phases": 4, "activation_hint": "旅人问及守门安排时",
        }],
    }


def _legacy_event():
    return {
        "key": "watch", "title": "夜巡", "status": "hidden", "duration_phases": 4,
        "opening_hook_ids": ["steps"], "actors": ["guard"],
        "conception": "夜里有人打探东门。", "subject": "吴行", "intent": "离城",
        "plan": "打探守门时辰", "macro_intent": "绕开盘查", "current_situation": ["守卫已调班。"],
        "hook_pool": [{"hook_id": "steps", "kind": "auditory", "content": "夜里听见轻响。",
                       "trigger_anchors": ["东门"]}],
        "world_impact": {"description": "吴行于夜间出城。"},
    }


def _compiled_preset_payload():
    return {**_preset_payload("authored"), "compiled_opening": {"summary": "林九敲钟时，东门还未打开。"}}


def _mock_compiler_gateway(monkeypatch):
    calls = []
    paragraph = "turn_0_p001"
    npc_summary = "林九在东门守候，交代自己已接管城门，并敲响门前的铜钟。"
    responses = {
        "scene_fact_extract": {
            "scene_focus": "东门鸣钟",
            "facts": [{"fact": "林九敲钟。"}],
            "npc_mentions": [{
                "primary_surface": "林九", "evidence_fact_ids": ["f1"],
                "evidence_paragraph_ids": [paragraph],
            }],
        },
        "scene_summarize": {"content": "林九鸣钟，城门仍关闭。"},
        "continuity_project": [{
            "operation": "create",
            "item": {"kind": "open_thread", "subject": "东门", "premise": "东门还没打开。"},
            "reason": "开场留下的局面", "evidence_ids": ["turn_0_p002"],
        }],
        "action_preview": {"previews": [{
            "level": "普通", "label": "向守卫询问", "good_result": "找到入城办法", "risk": "被盘问",
        }]},
    }

    class GatewayFactory:
        is_configured = True

        def __call__(self):
            return self

        def run(self, *, task, input_data, **kwargs):
            calls.append(task)
            if task == "npc_batch_update":
                npc, = json.loads(input_data["npc_batch_json"])
                result = {"updates": [{
                    "npc_id": npc["npc_id"], "scene_summary": npc_summary, "evidence_ids": [paragraph],
                    "stable_changes": [{
                        "field": "role", "value": "新任城门队长", "change_basis": "林九已接管城门",
                        "evidence_ids": [paragraph],
                    }],
                }]}
            else:
                result = responses[task]
            mock = MockLLM()
            mock.set_responses([json.dumps(result)] * 2)
            return mock.build_gateway().run(task=task, input_data=input_data, **kwargs)

    monkeypatch.setattr(preset_compiler, "effective_gateway_factory", GatewayFactory)
    return calls, npc_summary


@pytest.fixture
def preset_manager(campaign_runtime, tmp_path, monkeypatch):
    monkeypatch.setattr(user_opening_presets, "_presets_dir", lambda: tmp_path / "presets")
    return SaveManager(tmp_path / "saves", runtime=campaign_runtime)


def test_authored_opening_has_immutable_baseline_and_independent_assets(
    campaign_runtime, preset_manager, monkeypatch, tmp_path,
):
    from app.runtime.settings import save_dice_display

    payload = _preset_payload("authored")
    payload["npcs"][0]["disclosure_level"] = "remote"
    inventory = [{"name": "铜钥匙", "quantity": 2}, {"name": "干粮", "quantity": 1}]
    payload["opening"]["resources"] = {"inventory": inventory}
    payload["settings"][0]["aliases"] = ["铜钟门"]
    payload["opening"]["scene_text"] = payload["opening"]["scene_text"].replace("东门", "铜钟门")
    payload["opening"]["scene_text"] = payload["opening"]["scene_text"].replace("敲了敲铜钟", "说自己刚成为城门队长，随后敲了敲铜钟")
    active = {**payload["events"][0], "key": "watch", "status": "staged"}
    payload["events"].append(active)
    preset_id = user_opening_presets.create_user_opening_preset(payload)["id"]
    with pytest.raises(ClientValidationError, match="解析"):
        preset_manager.create("", user_preset_id=preset_id)
    calls, npc_summary = _mock_compiler_gateway(monkeypatch)
    events = list(preset_compiler.compile_user_opening_preset_stream(preset_id, payload))
    assert events[-1]["step"] == "preset_compiled"
    assert calls[:2] == ["scene_fact_extract", "scene_summarize"]
    assert set(calls[2:]) == {"continuity_project", "action_preview", "npc_batch_update"}
    assert "turn_0_p" not in json.dumps(events[-1]["data"]["published"]["compiled_opening"])
    assert events[-1]["data"]["published"]["npcs"][0]["role"] == "守卫"

    def unexpected_model():
        pytest.fail("compiled opening requested a model")

    monkeypatch.setattr(preset_compiler, "effective_gateway_factory", unexpected_model)
    campaign_runtime.replace_gateway_factory(unexpected_model)
    save_dice_display({"dice_display": "hidden"})
    first = preset_manager.create("", user_preset_id=preset_id)
    original = payload["opening"]["scene_text"]
    assert first.initialized and first.active
    first_id = campaign_runtime.initialization.load().fingerprint
    assert load_player_state()["dice_display"] == "hidden"
    assert load_player_state()["history"][0]["turn_index"] == 0
    assert campaign_runtime.history.status()["can_undo"] is False
    assert not campaign_runtime.pending_openings.values()

    with campaign_runtime.uow() as uow:
        event, = uow.prepared_event.list_available()
        first_setting, = uow.world_setting.list_all()
        assert first_setting.aliases == ["铜钟门"]
        assert first_setting.hit_count == 1
        draft, = uow.director_npc.list_prepared()
        active_event, = uow.director_event.list_all()
        assert active_event.stage == "staged"
        assert active_event.location == "东门"
        assert event.actors[0].ref.resource_id == draft.draft_id
        assert event.source_setting_ids == [first_setting.setting_id]
        from app.domain.director_event.selector import hidden_fact_id
        assert event.source_setting_fact_ids == [hidden_fact_id(first_setting.hidden_facts[0])]
        opening_state = uow.current_state.load()
        assert opening_state.scene.participant_names == ["卢西安", "林九"]
        assert [item.model_dump() for item in opening_state.resources.inventory] == inventory
        assert uow.confirmed_history.documents_for_turn(0)
        summary, = uow.scene_summary.list_active()
        assert summary.content == "林九鸣钟，城门仍关闭。"
        assert uow.continuity.turn_processed(0)
        thread, = uow.continuity.list_active()
        assert thread.subject == "东门"
        profile, = uow.npc_profile.list_all()
        assert profile.disclosure_level == "face_to_face"
        assert profile.last_scene_turn == 0 and profile.last_scene_summary == npc_summary
        assert profile.role == "新任城门队长"
        change, = (log for log in uow.npc_profile.list_field_change_logs(turn_index=0) if log.field_name == "role")
        assert change.new_value == "新任城门队长"
        assert change.evidence[0].evidence_id == uow.confirmed_history.documents_for_turn(0)[0].document_id
    assert load_player_state()["action_preview"]["previews"][0]["label"] == "向守卫询问"
    assert load_player_state()["history"][0]["scene_text"] == original
    assert "藏身暗道" not in json.dumps(load_player_records(), ensure_ascii=False)
    payload["opening"]["scene_text"] = "后来改过的首章。"
    payload["npcs"][0]["name"] = "林七"
    user_opening_presets.update_user_opening_preset(preset_id, payload)
    second = preset_manager.create("", user_preset_id=preset_id)
    assert second.name == f"{first.name} 2"
    assert preset_manager.active_id == first.save_id
    assert load_player_state()["history"][0]["scene_text"] == original

    preset_manager.switch(second.save_id)
    assert campaign_runtime.initialization.load().fingerprint != first_id
    with campaign_runtime.uow() as uow:
        second_setting, = uow.world_setting.list_all()
        new_state = uow.current_state.load()
        assert second_setting.setting_id != first_setting.setting_id
        assert new_state.scene.participant_names == ["卢西安", "林九"]
        second_profile, = uow.npc_profile.list_all()
        assert second_profile.npc_id != profile.npc_id
        assert second_profile.last_scene_summary == npc_summary
        assert uow.continuity.list_active()[0].id != thread.id
    pending = make_pending_turn(
        turn_id="turn-one", group_id="group-one", state_before=new_state,
        user_input="朝守卫走去", scene_result=SceneWriterResult(scene_text="你踏上了门前石阶。"),
    )
    _prepare_persistence_test(monkeypatch, pending_turn=pending)
    list(confirmation_graph.confirm_stream(pending.turn_id))
    campaign_runtime.undo()
    assert [turn["turn_index"] for turn in load_player_state()["history"]] == [0]
    assert not campaign_runtime.history.status()["can_undo"]

    archive = tmp_path / "authored.zip"
    preset_manager.export_to(first.save_id, archive)
    imported = preset_manager.import_from(archive, "导入副本")
    preset_manager.switch(imported.save_id)
    assert load_player_state()["history"][0]["scene_text"] == original
    with campaign_runtime.uow() as uow:
        assert uow.prepared_event.list_available()[0].template_id == event.template_id
        assert uow.director_event.list_all()[0].stage == "staged"


def test_failed_authored_install_preserves_existing_save(preset_manager, monkeypatch):
    current = preset_manager.create("原旅程")
    preset_id = user_opening_presets.import_user_opening_preset(_compiled_preset_payload())["id"]
    original = authored_opening.commit_authored_opening

    def fail_after_writes(*args, **kwargs):
        original(*args, **kwargs)
        raise OSError("authored installation interrupted")

    monkeypatch.setattr(authored_opening, "commit_authored_opening", fail_after_writes)
    with pytest.raises(OSError, match="installation interrupted"):
        preset_manager.create("", user_preset_id=preset_id)
    assert preset_manager.active_id == current.save_id
    assert {entry.name for entry in preset_manager.root.iterdir() if entry.is_dir()} == {current.save_id}


def test_setup_retry_ignores_compilation_but_preserves_frozen_source(campaign_runtime):
    preset = OpeningPreset.model_validate(_compiled_preset_payload())
    config, proposal = preset.config, preset.campaign_setup
    committed = commit_campaign_setup(config, proposal, opening_preset=preset)
    source = preset.model_copy(update={"compiled_opening": None})
    assert commit_campaign_setup(config, proposal, opening_preset=source) == committed

    changed = source.model_copy(update={"description": "另一个起点"})
    with pytest.raises(RuntimeError, match="cannot be replaced"):
        commit_campaign_setup(config, proposal, opening_preset=changed)
    assert campaign_runtime.initialization.load() == committed


@pytest.mark.parametrize("legacy_assets", [[], ["借用哨所的许可"]], ids=["empty", "nonempty"])
def test_generated_opening_reuses_frozen_context_and_installs_only_on_confirmation(
    campaign_runtime, preset_manager, monkeypatch, legacy_assets,
):
    payload = _preset_payload("auto")
    payload["events"].append(_legacy_event())
    migrated = user_opening_presets.import_user_opening_preset(payload)
    preset_id = migrated["id"]
    payload = migrated["preset"]
    assert payload["events"][1]["status"] == "staged"
    assert "hook_pool" not in payload["events"][1]
    saved = preset_manager.create("", user_preset_id=preset_id)
    draft_path = campaign_runtime.paths.initialization_draft_json
    old_draft = json.loads(draft_path.read_text(encoding="utf-8"))
    old_event = _legacy_event()
    old_event.update(source_setting_keys=["gate"], source_facts=[{"setting_key": "gate", "fact_key": "bell"}])
    old_draft["opening_preset"]["events"][1] = old_event
    draft_path.write_text(json.dumps(old_draft), encoding="utf-8")
    other_save = preset_manager.create("其它旅程", activate=False)
    first_draft = load_initialization_draft()
    assert first_draft["stage"] == "campaign_setup"
    assert first_draft["campaign_setup"]["currency_unit"] == "金币"
    assert "opening_preset" not in first_draft
    assert "夜里离队" not in json.dumps(save_initialization_draft(first_draft), ensure_ascii=False)

    payload["settings"][0]["public_facts"][0]["text"] = "改版事实。"
    user_opening_presets.update_user_opening_preset(preset_id, payload)
    gateway = RecordingGateway(fail_first_opening=True)
    campaign_runtime.replace_gateway_factory(lambda: gateway)
    with pytest.raises(RuntimeError, match="opening failed"):
        list(initialization_graph.initialization_stream({}))
    assert campaign_runtime.initialization.load().opening_preset.settings[0].public_facts[0].text == "门前挂铜钟。"
    record_path = campaign_runtime.paths.initialization_json
    legacy = json.loads(record_path.read_text(encoding="utf-8"))
    assert UUID(legacy["fingerprint"]).version == 4
    legacy["opening_preset"]["events"][1] = old_event
    del legacy["opening_preset"]["description"]
    for setting in legacy["opening_preset"]["settings"]:
        del setting["aliases"]
    frozen = {key: legacy[key] for key in ("config", "campaign_setup", "opening_preset")}
    frozen["opening_preset"] = {
        key: value for key, value in frozen["opening_preset"].items() if key != "compiled_opening"
    }
    frozen["opening_preset"]["opening"]["temporary_assets"] = legacy_assets
    legacy_bytes = json.dumps(frozen, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    legacy["fingerprint"] = hashlib.sha256(legacy_bytes).hexdigest()
    record_path.write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
    preset_manager.switch(other_save.save_id)
    assert campaign_runtime.initialization.load() is None
    assert {item.save_id for item in preset_manager.list()} == {saved.save_id, other_save.save_id}
    preset_manager.switch(saved.save_id)
    campaign_runtime.replace_gateway_factory(lambda: gateway)
    list(initialization_graph.initialization_stream({}))

    assert "temporary_assets" not in json.loads(record_path.read_text(encoding="utf-8"))["opening_preset"]["opening"]
    preset_manager.switch(other_save.save_id)
    preset_manager.switch(saved.save_id)
    campaign_runtime.replace_gateway_factory(lambda: gateway)
    first, = campaign_runtime.pending_openings.values()
    assert first.current_state.world_clock.day == 3
    assert first.current_state.scene.location == "东门"
    assert "temporary_assets" not in first.current_state.resources.model_dump()
    assert first.initialization_fingerprint == legacy["fingerprint"]
    assert campaign_runtime.initialization.load().fingerprint == legacy["fingerprint"]
    list(rewrite_opening_stream(first.turn_id))
    contexts = [data["authored_opening_context_json"] for task, data in gateway.calls
                if task == "opening_scene"]
    assert len(contexts) == 3 and len(set(contexts)) == 1
    assert [task for task, _ in gateway.calls] == ["opening_scene"] * 3
    assert "门前挂铜钟" in contexts[0] and "林九" in contexts[0]
    assert "event_material" not in json.loads(contexts[0])
    for token in ("夜里听见轻响", "绕开盘查", "取得换班名册", "暗道", "吴行", "改了班表", "夜行探门", "改版事实"):
        assert token not in contexts[0]
    with campaign_runtime.uow() as uow:
        assert not uow.world_setting.list_all() and not uow.npc_profile.list_all()
        assert not uow.prepared_event.list_available()

    pending = max(campaign_runtime.pending_openings.values(), key=lambda item: item.version_index)
    assert pending.initialization_fingerprint == legacy["fingerprint"]
    _prepare_persistence_test(monkeypatch, opening_pending=pending)
    original = campaign_runtime.history.record_confirmation

    def fail_confirmation(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("injected confirmation failure")

    with monkeypatch.context() as patch:
        patch.setattr(campaign_runtime.history, "record_confirmation", fail_confirmation)
        with pytest.raises(RuntimeError, match="injected confirmation failure"):
            list(confirmation_graph.confirm_opening_stream(pending.turn_id, scene_text="林九敲响了东门的铜钟。"))
    with campaign_runtime.uow() as uow:
        assert not uow.world_setting.list_all() and not uow.npc_profile.list_all()
        assert not uow.prepared_event.list_available()

    list(confirmation_graph.confirm_opening_stream(pending.turn_id, scene_text="林九敲响了东门的铜钟。"))
    completed = campaign_runtime.initialization.load()
    assert (completed.phase, completed.fingerprint) == ("completed", legacy["fingerprint"])
    assert load_player_state()["history"][0]["scene_text"] == "林九敲响了东门的铜钟。"
    with campaign_runtime.uow() as uow:
        assert len(uow.world_setting.list_all()) == len(uow.npc_profile.list_all()) == 1
        assert len(uow.prepared_event.list_available()) == 1
        event, = uow.director_event.list_active()
        assert event.title == "夜巡" and event.stage == "staged"
        assert event.deadline_clock == pending.current_state.world_clock.advance_phase(4)
        assert event.location == "东门"


@pytest.mark.parametrize("mode", ["auto", "authored"])
@pytest.mark.parametrize("path", [("config", "protagonist_introduction"), ("opening", "location"), ("campaign_setup",)])
def test_opening_preset_requires_complete_setup_in_both_modes(mode, path):
    payload = _preset_payload(mode)
    fields = payload if len(path) == 1 else payload[path[0]]
    del fields[path[-1]]
    with pytest.raises(ValueError, match=path[-1]):
        OpeningPreset.model_validate(payload)


@pytest.mark.parametrize("npc_index", [0, 1], ids=["active", "prepared"])
def test_preset_npcs_require_full_profiles_and_ability_descriptions(npc_index):
    payload = _preset_payload("auto")
    npc = payload["npcs"][npc_index]
    role = npc.pop("role")
    with pytest.raises(ValueError, match="role"):
        OpeningPreset.model_validate(payload)
    npc["role"] = role
    npc["known_abilities"] = [{"name": "巡查"}]
    with pytest.raises(ValueError, match="description"):
        OpeningPreset.model_validate(payload)


@pytest.mark.parametrize("asset,field,value", [
    ("opening", "summary", "作者摘要"),
    ("npcs", "relations", []),
    ("events", "opening_involvement", "在城门介入"),
    ("events", "status", "engaged"),
    ("events", "status", "hidden"),
    ("events", "opening_hook_ids", []),
    ("events", "location", "  "),
    ("events", "active_obstacles", ["只有一个"]),
    ("events", "active_obstacles", ["过多"] * 6),
])
def test_removed_preset_fields_and_event_stage_are_rejected(asset, field, value):
    payload = _preset_payload("authored")
    target = payload[asset] if asset == "opening" else payload[asset][0]
    target[field] = value
    with pytest.raises(ValueError, match=field):
        OpeningPreset.model_validate(payload)


def test_stable_keys_reject_dangling_and_undisclosed_participant():
    payload = _preset_payload("auto")
    payload["opening"]["participant_keys"] = ["reserve"]
    with pytest.raises(ValueError, match=r"opening.participant_keys.0"):
        OpeningPreset.model_validate(payload)
    payload["opening"]["participant_keys"] = ["guard"]
    source = payload["events"][0]["source_facts"][0]
    source["fact_key"] = "bell"
    with pytest.raises(ValueError, match=r"events.0.source_facts.0"):
        OpeningPreset.model_validate(payload)
    source["fact_key"] = "tunnel"
    payload["settings"][0]["hidden_facts"] = []
    with pytest.raises(ValueError, match=r"events.0.source_facts.0"):
        OpeningPreset.model_validate(payload)


def test_structured_event_facts_carry_pins_and_use_initial_fact_budget():
    payload = _preset_payload("auto")
    payload["events"][0]["current_situation"] = [
        {"fact": "守卫已调班。", "pinned": True},
        {"fact": "门锁夜里换过。", "pinned": False},
    ]
    preset = OpeningPreset.model_validate(payload, context={"authoring": True})
    event = preset.events[0]
    assert event.fact_texts() == ["守卫已调班。", "门锁夜里换过。"]
    assert event.pinned_fact_indices() == [0]
    assert event.composition().current_situation == ["守卫已调班。", "门锁夜里换过。"]

    second = {**payload["events"][0], "key": "second"}
    payload["events"].append(second)
    OpeningPreset.model_validate(payload, context={"authoring": True})

    payload["events"][0]["current_situation"] = [
        {"fact": f"新事实{index}。"} for index in range(11)
    ]
    with pytest.raises(ValueError, match="不能超过 10 条"):
        OpeningPreset.model_validate(payload, context={"authoring": True})


def test_legacy_string_event_facts_stay_strings_and_bypass_new_fact_budget():
    payload = _preset_payload("auto")
    facts = [f"旧事实{index}。" for index in range(11)]
    payload["events"][0]["current_situation"] = facts

    preset = OpeningPreset.model_validate(payload)

    assert preset.model_dump(mode="json")["events"][0]["current_situation"] == facts
    assert preset.events[0].pinned_fact_indices() == []
    assert preset.events[0].composition().current_situation == facts


def test_opening_assets_install_pinned_facts_for_active_and_prepared_events(campaign_runtime):
    payload = _preset_payload("auto")
    payload["events"][0]["current_situation"] = [
        {"fact": "暗桩仍在。", "pinned": False},
        {"fact": "渡口封了。", "pinned": True},
    ]
    active = {
        **payload["events"][0],
        "key": "watch",
        "status": "staged",
        "current_situation": [
            {"fact": "守卫已调班。", "pinned": True},
            {"fact": "门锁夜里换过。", "pinned": False},
        ],
    }
    payload["events"].append(active)
    preset = OpeningPreset.model_validate(payload)
    assets = OpeningAssets.resolve(preset, save_id="opening-assets")

    with campaign_runtime.uow(write=True) as uow:
        assets.install_events(uow, clock=WorldClock(day=1, phase="黄昏"))
        prepared, = uow.prepared_event.list_available()
        active_event, = uow.director_event.list_all()

    clock = WorldClock(day=4, phase="黄昏")
    activated = prepared.to_event(turn_index=7, current_clock=clock)
    assert activated.deadline_clock == clock.advance_phase(4)
    assert [fact.pinned for fact in activated.current_situation] == [False, True]
    for event in (active_event, activated):
        assert event.stage == "staged"
        for name in ("location", "conflict_core", "active_obstacles", "stakes_and_resolution"):
            assert event.model_dump()[name] == active[name]
    payload["events"][0]["status"] = "staged"
    with pytest.raises(ValueError, match="最多有一个待切入"):
        OpeningPreset.model_validate(payload)
    assert prepared.pinned_fact_indices == [1]
    assert [fact.fact for fact in active_event.current_situation] == [
        "守卫已调班。", "门锁夜里换过。",
    ]
    assert [fact.pinned for fact in active_event.current_situation] == [True, False]
