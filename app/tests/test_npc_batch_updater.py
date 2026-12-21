from types import SimpleNamespace
from app.graph import confirmation_nodes
from app.domain.npc_profile.workflows import NPCConfirmedTurnResult, apply_confirmed_npc_turn
from app.domain.core_memory import CoreMemory
from app.tests.factories.director import make_current_state
from app.tests.factories.stores import open_npc_profile_store
import json

import pytest

from app.core.llm import MockLLM

def _gateway(response=None):
    mock = MockLLM()
    if response is not None:
        mock.set_responses([json.dumps(response, ensure_ascii=False)])
    return mock.build_gateway()

from app.core.llm.errors import LLMProviderError
from app.domain.confirmed_history import build_turn_documents
from app.domain.current_state.schemas import (
    CurrentState,
    ParticipantState,
    PlayerState,
    SceneState,
)
from app.domain.npc_profile.batch_updater import (
    NPCBatchUpdater,
    apply_npc_batch_update,
    build_npc_batch_input,
)
from app.domain.npc_profile.change_admission import admit_npc_batch_update
from app.domain.npc_profile.changes import NPCBatchCoverage
from app.domain.npc_profile.identity_resolver import ResolvedNpc
from app.domain.npc_profile.schemas import NPCProfile
from app.domain.npc_profile.selection import select_context_profiles
from app.domain.npc_profile.turn_contract import NPCBatchUpdateEntry, NPCSceneSummaryDraft, ScalarStableChange
from app.domain.scene_writer.schemas import NPCUsage

_SCENE_ID = "scene_001"
_TURN_INDEX = 3
_ADMITTED_AT = "2026-08-12T00:00:00Z"
_PLAYER = "萧云痕"
_SCENE_TEXT = "沈孤鸿走进醉花楼。\n\n沈二在门口守着。"


def _profile(npc_id="npc_001", name="沈孤鸿", *, aliases=None, **kwargs) -> NPCProfile:
    return NPCProfile(
        npc_id=npc_id,
        name=name,
        aliases=list(aliases or []),
        **kwargs,
    )


def _state(*, participants=("沈孤鸿",), location="醉花楼") -> CurrentState:
    return CurrentState(
        scene=SceneState(
            scene_id=_SCENE_ID,
            location=location,
            participants=[
                ParticipantState(name=name) for name in participants
            ],
        ),
        player=PlayerState(name=_PLAYER),
    )


def _evidence(scene_text=_SCENE_TEXT) -> dict:
    return {
        document.document_id: document
        for document in build_turn_documents(
            scene_id=_SCENE_ID,
            turn_index=_TURN_INDEX,
            user_input="",
            scene_text=scene_text,
        )
    }


def _entry(npc_id, *, stable_changes=None, scene_summary=None) -> NPCBatchUpdateEntry:
    return NPCBatchUpdateEntry(
        npc_id=npc_id,
        scene_summary=scene_summary,
        stable_changes=list(stable_changes or []),
    )


def _summary(text=None, evidence=None) -> NPCSceneSummaryDraft:
    return NPCSceneSummaryDraft(
        summary=text or "沈孤鸿让沈二关上醉花楼大门，随后在大堂来回踱步。",
        evidence_ids=list(evidence or ["turn_3_p001"]),
    )


def _role_change(value="醉花楼主", evidence=None, basis="成为醉花楼主") -> ScalarStableChange:
    return ScalarStableChange(
        field="role",
        value=value,
        change_basis=basis,
        evidence_ids=list(evidence or ["turn_3_p001"]),
    )


def _admit(
    updates,
    *,
    entry_warnings=None,
    resolved=("npc_001",),
    mutable=None,
    profiles=None,
    evidence_documents=None,
    current_state=None,
):
    return admit_npc_batch_update(
        updates=updates,
        entry_warnings=list(entry_warnings or []),
        resolved_npc_ids=list(resolved),
        mutable_npc_ids=(
            list(resolved) if mutable is None else list(mutable)
        ),
        profiles=profiles or [_profile()],
        evidence_documents=evidence_documents or _evidence(),
        current_state=current_state or _state(),
        turn_index=_TURN_INDEX,
        scene_id=_SCENE_ID,
        admitted_at=_ADMITTED_AT,
    )


def test_admission_applies_valid_stable_change_and_sync():
    result = _admit(
        [_entry("npc_001", scene_summary=_summary(), stable_changes=[_role_change()])],
        current_state=_state(participants=["沈孤鸿"]),
    )

    updated = {p.npc_id: p for p in result.updated_profiles}
    profile = updated["npc_001"]
    assert profile.role == "醉花楼主"
    assert profile.last_known_location == "醉花楼"
    assert profile.disclosure_level == "face_to_face"
    assert result.warnings == []
    assert isinstance(result.coverage, NPCBatchCoverage)
    assert result.coverage.updated_npcs == 1
    assert result.coverage.synced_npcs == 1


def test_confirmed_presence_alone_upgrades_disclosure_at_unchanged_location():
    present = _profile().model_copy(update={"aliases": ["沈先生"], "last_known_location": "醉花楼"})
    result = _admit(
        [], resolved=(), profiles=[present, NPCProfile(name="未在场的人")],
        current_state=_state(participants=["沈先生"]),
    )

    updated, = result.updated_profiles
    assert updated.npc_id == present.npc_id
    assert updated.disclosure_level == "face_to_face"
    assert result.accepted_profile_changes == []


def test_admission_drops_field_with_invalid_evidence_only():
    result = _admit(
        [
            _entry(
                "npc_001",
                stable_changes=[
                    _role_change(evidence=["turn_3_p099"]),
                    ScalarStableChange(
                        field="faction",
                        value="合欢宗",
                        change_basis="加入合欢宗",
                        evidence_ids=["turn_3_p001"],
                    ),
                ],
            )
        ]
    )

    updated = {p.npc_id: p for p in result.updated_profiles}
    assert updated["npc_001"].role is None
    assert updated["npc_001"].faction == "合欢宗"
    assert "change_evidence_dropped" in {w.code for w in result.warnings}


def test_parse_batch_updates_rejects_known_abilities_but_keeps_other_fields():
    from app.domain.npc_profile.batch_updater import parse_batch_updates

    entries, warnings = parse_batch_updates([{
        "npc_id": "npc_001",
        "stable_changes": [{
            "field": "known_abilities",
            "ability": {"name": "情报打探", "description": "擅长打听消息"},
            "evidence_ids": ["turn_3_p001"],
        }],
    }])

    assert entries[0].stable_changes == []
    assert [warning.code for warning in warnings] == ["invalid_stable_change"]


def test_workflow_resolves_and_applies_to_store():
    gateway = _gateway({
        "updates": [
            {
                "npc_id": "npc_001",
                "stable_changes": [
                    {"field": "role", "value": "醉花楼主", "change_basis": "醉花楼主", "evidence_ids": ["turn_3_p001"]},
                ],
            }
        ]
    })
    with open_npc_profile_store(":memory:") as store:
        store.upsert(_profile(aliases=["沈二", "沈二爷"]))
        result = apply_npc_batch_update(
            npc_store=store,
            gateway=gateway,  # type: ignore[arg-type]
            npc_usages=[NPCUsage(name="沈孤鸿", surfaces=["沈孤鸿", "沈二爷", "他"], presence="appeared")],
            evidence_documents=_evidence(_SCENE_TEXT.replace("沈二在", "沈二爷在")),
            current_state=_state(),
            turn_index=_TURN_INDEX,
            admitted_at=_ADMITTED_AT,
        )

        assert result.saved_ids == ["npc_001"]
        profile = store.get_by_id("npc_001")
        assert profile is not None
        assert profile.role == "醉花楼主"
        assert profile.last_known_location == "醉花楼"
        assert "沈二爷" in profile.aliases
        assert profile.name_hit_count == 1
        assert profile.alias_hit_counts.get("沈二爷") == 1


def test_mentioned_only_npc_excluded_from_batch_and_field_output():
    response = {
        "updates": [
            {
                "npc_id": "npc_001",
                "stable_changes": [
                    {"field": "role", "value": "醉花楼主", "change_basis": "醉花楼主", "evidence_ids": ["turn_3_p001"]},
                ],
            }
        ]
    }
    with open_npc_profile_store(":memory:") as store:
        store.upsert(_profile())
        gateway = _gateway(response)  # type: ignore[arg-type]
        result = apply_npc_batch_update(
            npc_store=store,
            gateway=gateway,  # type: ignore[arg-type]
            npc_usages=[NPCUsage(name="沈孤鸿", surfaces=["沈孤鸿", "沈二爷", "他"], presence="mentioned_only")],
            evidence_documents=_evidence(_SCENE_TEXT.replace("沈二在", "沈二爷在")),
            current_state=_state(),
            turn_index=_TURN_INDEX,
            admitted_at=_ADMITTED_AT,
        )

        assert all(
            change.field != "role" for change in result.accepted_changes
        )
        profile = store.get_by_id("npc_001")
        assert profile is not None
        assert profile.role is None
        assert profile.aliases == []
        assert profile.transient_aliases == {}
        assert result.saved_ids == [profile.npc_id]


@pytest.mark.parametrize("reveal", ["治安官杜汉", "杜汉", None])
def test_descriptive_recall_ends_on_first_formal_mention_or_expiry(reveal):
    state = _state(participants=())
    with open_npc_profile_store() as store:
        profile = _profile(name="治安官杜汉")
        store.upsert(profile)

        def confirm(turn, text, surfaces):
            usages = [
                NPCUsage(name=profile.name, surfaces=surfaces, presence="appeared")
            ] if surfaces else []
            apply_confirmed_npc_turn(
                npc_store=store, gateway=_gateway({"updates": []}),
                npc_usages=usages, current_state=state, user_input="", scene_text=text,
                turn_index=turn, scene_id=_SCENE_ID,
            )
            return store.get_by_id(profile.npc_id)

        def recall(text):
            return select_context_profiles(
                user_input=text, current_state=state, npc_store=store,
            ).npc_profiles

        hidden = confirm(2, "扛着镐的矿工点了点头。有人经过，他没有回头。",
                         ["扛着镐的矿工", "有人", "他", "治安官杜汉"])
        assert hidden.described_in_scene
        assert not hidden.has_formal_mention
        assert hidden.aliases == []
        assert hidden.transient_aliases == {"扛着镐的矿工": 3, "有人": 3}
        assert [npc.npc_id for npc in recall("去盯住那个矿工")] == [profile.npc_id]

        if reveal is None:
            assert confirm(3, "雨停了。", []).transient_aliases
            visible = confirm(4, "天亮了。", [])
            assert not visible.has_formal_mention
        else:
            visible = confirm(3, f"来人自称{reveal}。", ["来人", reveal])
            assert visible.has_formal_mention
            assert visible.aliases == (["杜汉"] if reveal == "杜汉" else [])
            assert confirm(4, "来人又出现了。", ["来人"]).transient_aliases == {}
            assert recall(reveal)
        assert visible.described_in_scene
        assert visible.transient_aliases == {}
        assert not recall("去盯住那个矿工")
        assert not recall("有人来了")


def test_no_usage_never_scans_prose_into_batch():
    response = {
        "updates": [
            {
                "npc_id": "npc_001",
                "stable_changes": [
                    {"field": "role", "value": "醉花楼主", "change_basis": "醉花楼主", "evidence_ids": ["turn_3_p001"]},
                ],
            }
        ]
    }
    with open_npc_profile_store(":memory:") as store:
        store.upsert(_profile())
        gateway = _gateway(response)  # type: ignore[arg-type]
        result = apply_npc_batch_update(
            npc_store=store,
            gateway=gateway,  # type: ignore[arg-type]
            npc_usages=[],
            evidence_documents=_evidence(),
            current_state=_state(),
            turn_index=_TURN_INDEX,
            admitted_at=_ADMITTED_AT,
        )

        assert result.resolution.diagnostics is not None
        assert result.resolution.resolved == ()
        assert all(
            change.field != "role" for change in result.accepted_changes
        )
        profile = store.get_by_id("npc_001")
        assert profile is not None
        assert profile.name_hit_count == 0
        assert profile.role is None


def _run_processor(mock):
    return NPCBatchUpdater(mock.build_gateway()).process(
        resolved=[
            ResolvedNpc(
                npc_id="npc_001",
                canonical_name="沈孤鸿",
                presence="appeared",
                primary_surfaces=("沈孤鸿",),
            )
        ],
        profiles=[_profile()],
        evidence_documents=_evidence(),
        player_name="萧欢",
        turn_index=_TURN_INDEX,
        scene_id=_SCENE_ID,
    )


def test_build_batch_input_provides_roster_and_complete_ordered_paragraphs():
    scene_text = "沈孤鸿走进醉花楼。\n\n门外传来脚步声。\n\n沈二在门口守着。"
    evidence = _evidence(scene_text)
    result = build_npc_batch_input(
        resolved=[
            ResolvedNpc(
                npc_id="npc_001",
                canonical_name="沈孤鸿",
                presence="appeared",
                primary_surfaces=("沈孤鸿", "沈二"),
            )
        ],
        profiles=[_profile(aliases=["沈二"])],
        evidence_documents=dict(reversed(list(evidence.items()))),
        player_name="萧欢",
    )

    payload = json.loads(result["npc_batch_json"])
    assert payload["player_name"] == "萧欢"
    assert [npc["npc_id"] for npc in payload["npcs"]] == ["npc_001"]
    assert payload["npcs"][0]["surfaces"] == ["沈孤鸿", "沈二"]
    assert [paragraph["document_id"] for paragraph in payload["paragraphs"]] == [
        "turn_3_p001",
        "turn_3_p002",
        "turn_3_p003",
    ]
    assert [paragraph["text"] for paragraph in payload["paragraphs"]] == [
        "沈孤鸿走进醉花楼。",
        "门外传来脚步声。",
        "沈二在门口守着。",
    ]


def test_processor_provider_failure_propagates():
    mock = MockLLM()
    mock.set_fail_provider(True)

    with pytest.raises(LLMProviderError):
        _run_processor(mock)


def test_parse_scene_summary_dedupes_evidence_without_truncating():
    from app.domain.npc_profile.batch_updater import parse_batch_updates

    entries, warnings = parse_batch_updates([{
        "npc_id": "npc_001",
        "scene_summary": "沈孤鸿让沈二关上醉花楼大门，随后在大堂来回踱步。",
        "evidence_ids": [
            "turn_3_p001", "turn_3_p001",
            "turn_3_p002", "turn_3_p003", "turn_3_p004",
            "turn_3_p005", "turn_3_p006", "turn_3_p007",
        ],
    }], soft_limits=True)

    assert entries[0].scene_summary is not None
    assert entries[0].scene_summary.evidence_ids == [
        "turn_3_p001",
        "turn_3_p002",
        "turn_3_p003",
        "turn_3_p004",
        "turn_3_p005",
        "turn_3_p006",
        "turn_3_p007",
    ]
    codes = [warning.code for warning in warnings]
    assert "scene_summary_evidence_deduplicated" in codes
    # Parsing does not apply the budget; admission does, on valid pointers only.
    assert "scene_summary_evidence_truncated" not in codes


def test_admission_truncates_scene_summary_to_six_valid_evidence():
    evidence = _evidence(
        "\n\n".join(f"第 {index} 段正文。" for index in range(1, 9))
    )
    summary = _summary(
        evidence=[f"turn_3_p00{index}" for index in range(1, 9)],
    )

    result = _admit(
        [_entry("npc_001", scene_summary=summary)],
        evidence_documents=evidence,
    )

    changes = [
        change
        for change in result.accepted_profile_changes
        if change.field == "last_scene_summary"
    ]
    assert len(changes) == 1
    assert list(changes[0].evidence_ids) == [
        f"turn_3_p00{index}" for index in range(1, 7)
    ]
    truncated = [
        warning
        for warning in result.warnings
        if warning.code == "scene_summary_evidence_truncated"
    ]
    assert len(truncated) == 1
    assert truncated[0].evidence_ids == ("turn_3_p007", "turn_3_p008")


def test_admission_keeps_late_valid_evidence_after_invalid_prefix():
    evidence = _evidence(
        "\n\n".join(f"第 {index} 段正文。" for index in range(1, 9))
    )
    summary = _summary(evidence=[
        "turn_3_p099",  # invalid: not a document of this turn
        "turn_3_p098",  # invalid
        "turn_3_p001",
        "turn_3_p002",
        "turn_3_p003",
        "turn_3_p004",
        "turn_3_p007",  # valid, and beyond the old pre-validation truncation
    ])

    result = _admit(
        [_entry("npc_001", scene_summary=summary)],
        evidence_documents=evidence,
    )

    changes = [
        change
        for change in result.accepted_profile_changes
        if change.field == "last_scene_summary"
    ]
    assert len(changes) == 1
    assert list(changes[0].evidence_ids) == [
        "turn_3_p001",
        "turn_3_p002",
        "turn_3_p003",
        "turn_3_p004",
        "turn_3_p007",
    ]
    codes = [warning.code for warning in result.warnings]
    assert "scene_summary_evidence_dropped" in codes
    assert "scene_summary_evidence_truncated" not in codes


def test_admission_keeps_summary_when_only_late_evidence_valid():
    evidence = _evidence(
        "\n\n".join(f"第 {index} 段正文。" for index in range(1, 9))
    )
    summary = _summary(evidence=[
        "turn_3_p099",
        "turn_3_p098",
        "turn_3_p097",
        "turn_3_p096",
        "turn_3_p095",
        "turn_3_p094",
        "turn_3_p001",  # the only valid pointer, beyond the old budget window
    ])

    result = _admit(
        [_entry("npc_001", scene_summary=summary)],
        evidence_documents=evidence,
    )

    changes = [
        change
        for change in result.accepted_profile_changes
        if change.field == "last_scene_summary"
    ]
    assert len(changes) == 1
    assert list(changes[0].evidence_ids) == ["turn_3_p001"]
    assert "scene_summary_evidence_dropped" in {
        warning.code for warning in result.warnings
    }


def test_admission_keeps_scene_summary_with_one_invalid_evidence():
    result = _admit([
        _entry(
            "npc_001",
            scene_summary=_summary(
                evidence=["turn_3_p001", "turn_9_p099"],
            ),
        ),
    ])

    changes = [
        change
        for change in result.accepted_profile_changes
        if change.field == "last_scene_summary"
    ]
    assert len(changes) == 1
    assert list(changes[0].evidence_ids) == ["turn_3_p001"]
    assert "scene_summary_evidence_dropped" in {
        warning.code for warning in result.warnings
    }


def test_admission_drops_scene_summary_when_all_evidence_invalid():
    result = _admit([
        _entry(
            "npc_001",
            scene_summary=_summary(evidence=["turn_9_p099"]),
        ),
    ])

    assert [
        change
        for change in result.accepted_profile_changes
        if change.field == "last_scene_summary"
    ] == []
    assert "scene_summary_evidence_dropped" in {
        warning.code for warning in result.warnings
    }


def _skip_payload(npc_id: str) -> dict:
    return {
        "npc_id": npc_id,
        "scene_summary": None,
        "evidence_ids": [],
        "stable_changes": [],
    }


def test_explicit_null_scene_summary_skips_without_retry_or_overwrite():
    from app.core.llm.schema import schema_json
    from app.domain.npc_profile.turn_contract import NPCBatchUpdateDisplay

    display_schema = json.loads(schema_json(NPCBatchUpdateDisplay))
    entry_schema = display_schema["$defs"]["NPCBatchUpdateDisplayEntry"]
    assert {"npc_id", "scene_summary", "evidence_ids"} <= set(
        entry_schema["required"]
    )

    profile = _profile("npc_001", "加里克").model_copy(
        update={"last_scene_summary": "上一回合在酒馆门口与兰道尔短促交谈后离开。"}
    )
    resolved = [
        ResolvedNpc(
            npc_id="npc_001",
            canonical_name="加里克",
            presence="appeared",
            primary_surfaces=("加里克",),
        )
    ]
    evidence = _evidence("法雷在柜台方向提到加里克昨天来过，但本轮加里克并未现身。")
    skip_json = json.dumps({"updates": [_skip_payload("npc_001")]}, ensure_ascii=False)

    mock = MockLLM()
    mock.set_responses([skip_json])
    parsed = NPCBatchUpdater(mock.build_gateway()).process(
        resolved=resolved,
        profiles=[profile],
        evidence_documents=evidence,
        player_name="兰道尔",
        turn_index=3,
        scene_id="scene_003",
    )
    assert len(parsed.entries) == 1
    assert parsed.entries[0].scene_summary is None
    assert parsed.entries[0].scene_summary_skipped is True
    assert parsed.entry_warnings == []

    admission = _admit(
        parsed.entries,
        profiles=[profile],
        evidence_documents=evidence,
    )
    assert admission.warnings == []
    assert [
        change
        for change in admission.accepted_profile_changes
        if change.field == "last_scene_summary"
    ] == []
    assert admission.updated_profiles == []

    # Omitting the scene_summary key (rather than explicit null) still retries.
    mock_retry = MockLLM()
    mock_retry.set_responses([
        json.dumps({"updates": [{"npc_id": "npc_001", "stable_changes": []}]}),
        skip_json,
    ])
    parsed_retry = NPCBatchUpdater(mock_retry.build_gateway()).process(
        resolved=resolved,
        profiles=[profile],
        evidence_documents=evidence,
        player_name="兰道尔",
        turn_index=3,
        scene_id="scene_003",
    )
    assert parsed_retry.entries[0].scene_summary_skipped is True
    assert parsed_retry.entry_warnings == []


def test_salvage_prefers_attempt_with_real_summary_over_skip_only_retry():
    vera = _profile("npc_vera", "薇拉")
    garrick = _profile("npc_garrick", "加里克")
    resolved = [
        ResolvedNpc(
            npc_id="npc_vera",
            canonical_name="薇拉",
            presence="appeared",
            primary_surfaces=("薇拉",),
        ),
        ResolvedNpc(
            npc_id="npc_garrick",
            canonical_name="加里克",
            presence="appeared",
            primary_surfaces=("加里克",),
        ),
    ]
    evidence = _evidence("薇拉在角落低声与兰道尔商议潜入矿洞的路线，法雷提到加里克未现身。")

    mock = MockLLM()
    mock.set_responses([
        # Attempt 1: has Vera's real summary, misses Garrick -> validation fails.
        json.dumps(
            {
                "updates": [
                    {
                        "npc_id": "npc_vera",
                        "scene_summary": "薇拉在旅店角落低声与兰道尔商议潜入矿洞的路线与分工。",
                        "evidence_ids": ["turn_3_p001"],
                        "stable_changes": [],
                    }
                ]
            },
            ensure_ascii=False,
        ),
        # Attempt 2: only Garrick's explicit null, misses Vera -> validation fails.
        json.dumps(
            {"updates": [_skip_payload("npc_garrick")]},
            ensure_ascii=False,
        ),
    ])

    parsed = NPCBatchUpdater(mock.build_gateway()).process(
        resolved=resolved,
        profiles=[vera, garrick],
        evidence_documents=evidence,
        player_name="兰道尔",
        turn_index=3,
        scene_id="scene_003",
    )
    assert [entry.npc_id for entry in parsed.entries] == ["npc_vera"]
    assert parsed.entries[0].scene_summary is not None
    assert "薇拉" in parsed.entries[0].scene_summary.summary
