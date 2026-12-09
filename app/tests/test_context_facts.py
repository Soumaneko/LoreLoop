from app.tests.factories.stores import open_continuity_store
from app.tests.factories.stores import open_confirmed_history_store
from app.tests.factories.stores import open_npc_profile_store
from app.tests.factories.stores import open_world_setting_store
import json

import pytest

from app.domain.confirmed_history import (
    ConfirmedHistoryStore,
    history_document_text_hash,
)
from app.domain.continuity import ContinuityItem
from app.domain.context_facts import ContextFactsInput, ContextFactsService, ContextHistoryEvidenceSet, ContextHistoryHit, ContextHistoryRetriever, HistoryDiversityPolicy, ContextSearchEntity, ContextSearchIntent, ContextSearchPlan, ContinuityInput, ContinuityInputItem, ContinuitySourceParagraph, SettingRetriever, SettingSelection
from app.domain.context_facts.schemas import AdjacentEvidence, ContextNPC, SupportingEvidence
from app.domain.context_facts.views import build_retrieved_context, project_context_history, project_context_history_payload, project_continuity_input, project_continuity_input_payload, project_settings
from app.domain.current_state import (
    CurrentState,
    InventoryItem,
    PlayerState,
    ResourcesState,
    SceneState,
)
from app.domain.short_term_memory import ShortTermScene
from app.domain.world_setting import WorldSetting

def _state() -> CurrentState:
    return CurrentState(
        scene=SceneState(
            scene_id="scene_001",
            location="客栈上房",
            participants=["萧云痕", "顾晚棠"],
        ),
        player=PlayerState(name="萧云痕"),
        resources=ResourcesState(inventory=[InventoryItem(name="麂皮褡裢")]),
    )

def _upsert_scenes(
    store: ConfirmedHistoryStore,
    scenes: list[ShortTermScene],
) -> None:
    for scene in scenes:
        store.upsert_turn(
            scene_id=scene.scene_id,
            turn_index=scene.turn_index,
            user_input=scene.user_input,
            scene_text=scene.scene_text,
        )


def test_context_history_projection_omits_empty_and_internal_fields():
    evidence = ContextHistoryEvidenceSet(hits=[ContextHistoryHit(
        evidence_id="turn_1_p001",
        source_type="scene_paragraph",
        turn_index=1,
        scene_id="scene_001",
        paragraph_index=1,
        text="顾晚棠点头。",
        matched_intent_ids=["i1"],
        score=0.8,
    )])

    payload = project_context_history_payload(evidence)

    assert payload == [{
        "evidence_id": "turn_1_p001",
        "source_type": "scene_paragraph",
        "turn_index": 1,
        "text": "顾晚棠点头。",
    }]
    assert json.loads(project_context_history(evidence)) == payload

def test_context_history_projection_keeps_nonempty_evidence_context():
    evidence = ContextHistoryEvidenceSet(hits=[ContextHistoryHit(
        evidence_id="turn_1_p002",
        source_type="scene_paragraph",
        turn_index=1,
        scene_id="scene_001",
        paragraph_index=2,
        text="……有界摘录……",
        text_truncated=True,
        original_text_chars=500,
        context_before=[{
            "evidence_id": "turn_1_p001",
            "text": "前文。",
        }],
        context_after=[{
            "evidence_id": "turn_1_p003",
            "text": "后文。",
        }],
        matched_intent_ids=["i1", "i2"],
        matched_entities=["顾晚棠"],
        matched_topics=["账册"],
        score=0.8,
        supporting_evidence_ids=["turn_2_p001"],
        supporting_evidence=[{
            "evidence_id": "turn_2_p001",
            "text": "另一处直接证据。",
        }],
    )])

    record = project_context_history_payload(evidence)[0]

    assert record["text_truncated"] is True
    assert record["original_text_chars"] == 500
    assert record["context_before"] == [{
        "evidence_id": "turn_1_p001",
        "text": "前文。",
    }]
    assert record["context_after"] == [{
        "evidence_id": "turn_1_p003",
        "text": "后文。",
    }]
    assert record["matched_entities"] == ["顾晚棠"]
    assert record["matched_topics"] == ["账册"]
    assert record["supporting_evidence"] == [{
        "evidence_id": "turn_2_p001",
        "text": "另一处直接证据。",
    }]
    assert "matched_intent_ids" not in record


def test_context_history_projection_defers_duplicate_text_to_continuity():
    evidence = ContextHistoryEvidenceSet(hits=[ContextHistoryHit(
        evidence_id="turn_10_p002",
        source_type="scene_paragraph",
        turn_index=10,
        scene_id="scene_010",
        paragraph_index=2,
        text="旧手稿只有怪圈符号。",
        context_before=[{
            "evidence_id": "turn_10_p001",
            "text": "文书上写着鹈鹕号。",
        }],
        context_after=[{
            "evidence_id": "turn_10_p003",
            "text": "文书末尾有签名。",
        }],
        matched_intent_ids=["i1"],
        score=0.5,
    )])

    payload = project_context_history_payload(
        evidence,
        continuity_evidence_ids={"turn_10_p001", "turn_10_p002"},
    )[0]

    assert payload["evidence_id"] == "turn_10_p002"
    assert payload["text_in_continuity"] is True
    assert "text" not in payload
    assert payload["context_before"] == [
        {"evidence_id": "turn_10_p001", "text_in_continuity": True}
    ]
    assert payload["context_after"] == [
        {"evidence_id": "turn_10_p003", "text": "文书末尾有签名。"}
    ]


def test_retrieved_context_keeps_full_duplicate_and_each_evidence_turn():
    history = ContextHistoryEvidenceSet(hits=[ContextHistoryHit(
        evidence_id="turn_10_p002",
        source_type="scene_paragraph",
        turn_index=10,
        scene_id="scene_010",
        text="截断主段",
        text_truncated=True,
        original_text_chars=20,
        score=1.0,
        matched_intent_ids=["i1"],
        context_before=[AdjacentEvidence(evidence_id="turn_10_p001", turn_index=10, text="前文。")],
        context_after=[AdjacentEvidence(evidence_id="turn_10_p003", turn_index=10, text="后文。")],
        supporting_evidence_ids=["turn_2_p001"],
        supporting_evidence=[SupportingEvidence(evidence_id="turn_2_p001", turn_index=2, text="旧证据。")],
    ), ContextHistoryHit(
        evidence_id="turn_12_p001",
        source_type="scene_paragraph",
        turn_index=12,
        scene_id="scene_012",
        text="尚有缺文",
        text_truncated=True,
        original_text_chars=15,
        score=1.0,
        matched_intent_ids=["i1"],
    )])
    continuity = ContinuityInput(
        source_evidence=[ContinuitySourceParagraph(
            evidence_id="turn_10_p002", turn_index=10, text="主段的原文有私下交谈。",
        )],
        items=[ContinuityInputItem(
            id="thread", kind="open_thread", subject="委托", premise="等待送货。",
            source_evidence_ids=["turn_10_p002"],
        )],
    )

    payload = build_retrieved_context(history, continuity, SettingSelection())
    excerpts = payload.confirmed_history_excerpts
    assert [item.evidence_id for item in excerpts] == [
        "turn_2_p001", "turn_10_p001", "turn_10_p002", "turn_10_p003", "turn_12_p001",
    ]
    assert excerpts[0].turn_index == 2
    assert excerpts[2].text == continuity.source_evidence[0].text
    assert excerpts[2].text_truncated is None
    assert payload.active_continuity[0].source_evidence_ids == [excerpts[2].evidence_id]
    assert excerpts[-1].text_truncated is True
    assert excerpts[-1].original_text_chars == 15


def test_history_retriever_caps_entity_owned_hits_independently_of_fact_limit():
    plan = ContextSearchPlan(intents=[
        ContextSearchIntent(
            intent_id="i1",
            focus="entity",
            entities=[ContextSearchEntity(name="顾晚棠")],
        )
    ])
    with open_confirmed_history_store() as store:
        _upsert_scenes(store, [
            ShortTermScene(
                scene_id=f"scene_{turn_index:03d}",
                turn_index=turn_index,
                scene_text=f"顾晚棠在第{turn_index}回合留下了一条线索。",
            )
            for turn_index in range(1, 16)
        ])
        result = ContextHistoryRetriever(store).retrieve(
            plan,
            current_turn_index=16,
        )

    assert len(result.hits) == 3
    assert [hit.turn_index for hit in result.hits] == [15, 14, 13]


def test_history_payload_budget_drops_optional_context_before_main_text():
    plan = ContextSearchPlan(intents=[
        ContextSearchIntent(
            intent_id="i1",
            focus="entity",
            entities=[ContextSearchEntity(name="艾琳")],
        ),
    ])
    with open_confirmed_history_store() as store:
        _upsert_scenes(store, [ShortTermScene(
            scene_id="scene_001",
            turn_index=1,
            scene_text=(
                "艾琳向玩家点头。\n\n"
                "艾琳向玩家点头。\n\n"
                f"没有检索词的邻接说明：{'很长。' * 300}"
            ),
        )])
        full = ContextHistoryRetriever(store).retrieve(plan, current_turn_index=2)
        assert full.hits[0].supporting_evidence
        assert full.hits[0].context_after
        stripped_hit = full.hits[0].model_copy(update={
            "context_before": [],
            "context_after": [],
            "supporting_evidence_ids": [],
            "supporting_evidence": [],
        })
        stripped_payload = ContextHistoryEvidenceSet(hits=[stripped_hit])
        budget = len(project_context_history(stripped_payload))
        bounded = ContextHistoryRetriever(
            store,
            diversity_policy=HistoryDiversityPolicy(
                max_payload_chars=budget,
            ),
        ).retrieve(plan, current_turn_index=2)

    assert len(project_context_history(bounded)) <= budget
    assert bounded.hits[0].text == "艾琳向玩家点头。"
    assert not bounded.hits[0].text_truncated
    assert bounded.hits[0].context_before == []
    assert bounded.hits[0].context_after == []
    assert bounded.hits[0].supporting_evidence == []


def test_context_retrieval_transmits_confirmed_prose_and_public_settings():
    with (
        open_confirmed_history_store() as store,
        open_continuity_store() as continuity_store,
        open_world_setting_store() as setting_store,
        open_npc_profile_store(":memory:") as npc_store,
    ):
        store.upsert_turn(
            scene_id="scene_003",
            turn_index=3,
            user_input="",
            scene_text="顾阁主说盐帮正在客栈外搜查。",
        )
        setting_store.save(WorldSetting(
            kind="location",
            name="客栈上房",
            summary="客栈二层临街的上房，面向盐帮搜查的方向。",
            public_facts=["盐帮暗哨曾在楼下盯防。"],
            hidden_facts=["房梁暗格里藏着盐路账册摹本。"],
            created_turn=1,
        ))
        result = ContextFactsService(
            store, continuity_store, setting_store, npc_store
        ).build(
            ContextFactsInput(
                user_input="我问顾阁主盐帮的最新动向。",
                current_state=_state(),
                matched_anchors=[],
                npcs=[ContextNPC(name="顾晚棠", aliases=["顾阁主"])],
                current_turn_index=4,
        )
            )

    assert [excerpt.text for excerpt in result.retrieved_context.confirmed_history_excerpts] == [
        "顾阁主说盐帮正在客栈外搜查。",
    ]
    setting, = result.retrieved_context.world_settings
    assert setting.public_facts == ["盐帮暗哨曾在楼下盯防。"]
    assert "房梁暗格" not in result.retrieved_context.model_dump_json()


def _seed_continuity_update(
    continuity_store,
    *,
    item_id="thread_manuscript",
    current_state="旧手稿正文含鹈鹕号与盐渍鳞鱼。",
    evidence_ids=("turn_10_p002",),
    with_update=True,
):
    item = ContinuityItem(
        id=item_id,
        kind="open_thread",
        subject="旧手稿的怪圈符号",
        premise="导师手记与旧手稿符号一致。",
        current_state=current_state,
        entities=["旧手稿"],
        created_turn=9,
        updated_turn=10,
    )
    continuity_store.insert(item)
    continuity_store.add_lifecycle_log(
        item_id=item_id,
        operation="create",
        turn_index=9,
        state_delta=None,
        reason="发现旧手稿。",
        evidence=[("turn_9_p001", None)],
    )
    if with_update:
        continuity_store.add_lifecycle_log(
            item_id=item_id,
            operation="update",
            turn_index=10,
            state_delta="确认符号与导师手记一致。",
            reason="延续符号线索。",
            evidence=[(identifier, None) for identifier in evidence_ids],
        )
    return item


def _build_manuscript_context(
    history_store,
    continuity_store,
    setting_store,
    npc_store,
    excluded=frozenset(),
):
    return ContextFactsService(
        history_store, continuity_store, setting_store, npc_store
    ).build(ContextFactsInput(
        user_input="我继续研究旧手稿的怪圈符号。",
        current_state=_state(),
        matched_anchors=[],
        current_turn_index=11,
        exclude_turn_indices=excluded,
    ))


@pytest.mark.parametrize("excluded", [frozenset(), frozenset({10})])
def test_context_facts_continuity_input_uses_update_prose_not_current_state(excluded):
    with (
        open_confirmed_history_store() as store,
        open_continuity_store() as continuity_store,
        open_world_setting_store() as setting_store,
        open_npc_profile_store(":memory:") as npc_store,
    ):
        store.upsert_turn(
            scene_id="scene_010",
            turn_index=10,
            user_input="",
            scene_text="文书上写着鹈鹕号与盐渍鳞鱼。\n\n旧手稿只有怪圈符号。",
        )
        item = _seed_continuity_update(continuity_store)
        result = _build_manuscript_context(
            store, continuity_store, setting_store, npc_store, excluded
        )

    payload = result.retrieved_context.model_dump(mode="json", exclude_none=True)
    assert [
        excerpt for excerpt in payload["confirmed_history_excerpts"]
        if excerpt["evidence_id"] == "turn_10_p002"
    ] == ([] if excluded else [
        {"evidence_id": "turn_10_p002", "turn_index": 10, "text": "旧手稿只有怪圈符号。"}
    ])
    assert payload["active_continuity"] == [{
        "id": item.id,
        "kind": "open_thread",
        "subject": "旧手稿的怪圈符号",
        "premise": "导师手记与旧手稿符号一致。",
        "source_evidence_ids": [] if excluded else ["turn_10_p002"],
        "entities": ["旧手稿"],
    }]
    assert "current_state" not in payload["active_continuity"][0]
    assert result.continuity_warnings == []
    assert result.continuity.items[0].item.id == item.id


@pytest.mark.parametrize("remaining_source", [None, "setting"])
def test_opening_window_excludes_prose_but_retains_public_setting(remaining_source):
    with (
        open_confirmed_history_store() as history,
        open_continuity_store() as continuity,
        open_world_setting_store() as settings,
        open_npc_profile_store(":memory:") as npcs,
    ):
        history.upsert_turn(
            scene_id="opening", turn_index=0, user_input="", scene_text="顾晚棠悄悄提起盐帮。",
        )
        if remaining_source == "setting":
            settings.save(WorldSetting(
                kind="location", name="客栈上房", summary="客栈二层临街的上房。",
                public_facts=["正对码头。"], created_turn=0,
            ))
        result = ContextFactsService(history, continuity, settings, npcs).build(
            ContextFactsInput(
                user_input="在客栈上房问顾晚棠。",
                current_state=_state(),
                current_turn_index=1, exclude_turn_indices=frozenset({0}),
            ),
        )

    assert not result.history_evidence.hits
    assert result.retrieved_context.confirmed_history_excerpts == []
    assert bool(result.retrieved_context.world_settings) == (remaining_source == "setting")


def test_context_facts_continuity_input_reports_missing_update_evidence():
    with (
        open_confirmed_history_store() as store,
        open_continuity_store() as continuity_store,
        open_world_setting_store() as setting_store,
        open_npc_profile_store(":memory:") as npc_store,
    ):
        store.upsert_turn(
            scene_id="scene_010",
            turn_index=10,
            user_input="",
            scene_text="旧手稿只有怪圈符号。",
        )
        _seed_continuity_update(
            continuity_store, evidence_ids=("turn_10_p099",)
        )
        result = _build_manuscript_context(
            store, continuity_store, setting_store, npc_store
        )

    payload = result.retrieved_context.model_dump(mode="json", exclude_none=True)
    assert payload["active_continuity"][0]["source_evidence_ids"] == []
    assert [warning.code for warning in result.continuity_warnings] == [
        "continuity_source_missing"
    ]
    assert "turn_10_p099" in result.continuity_warnings[0].message


def test_context_facts_continuity_input_rejects_rewritten_update_evidence():
    with (
        open_confirmed_history_store() as store,
        open_continuity_store() as continuity_store,
        open_world_setting_store() as setting_store,
        open_npc_profile_store(":memory:") as npc_store,
    ):
        store.upsert_turn(
            scene_id="scene_010",
            turn_index=10,
            user_input="",
            scene_text="旧手稿只有怪圈符号。\n\n旧手稿还有日期批注。",
        )
        original = next(
            document
            for document in store.documents_for_turn(10)
            if document.document_id == "turn_10_p002"
        )
        recorded_hash = history_document_text_hash(original)

        item = ContinuityItem(
            id="thread_manuscript",
            kind="open_thread",
            subject="旧手稿的怪圈符号",
            premise="导师手记与旧手稿符号一致。",
            current_state="旧手稿正文含鹈鹕号与盐渍鳞鱼。",
            entities=["旧手稿"],
            created_turn=9,
            updated_turn=10,
        )
        continuity_store.insert(item)
        continuity_store.add_lifecycle_log(
            item_id=item.id,
            operation="update",
            turn_index=10,
            state_delta="确认符号。",
            reason="延续线索。",
            evidence=[("turn_10_p002", recorded_hash)],
        )
        # Rewriting the turn keeps the document ID but replaces its prose.
        store.upsert_turn(
            scene_id="scene_010",
            turn_index=10,
            user_input="",
            scene_text="码头传来无灯货船的传闻。\n\n柯岚正在誊录特许印签。",
        )
        result = _build_manuscript_context(
            store, continuity_store, setting_store, npc_store
        )

    payload = result.retrieved_context.model_dump(mode="json", exclude_none=True)
    assert payload["active_continuity"][0]["source_evidence_ids"] == []
    assert [warning.code for warning in result.continuity_warnings] == [
        "continuity_source_stale"
    ]
    assert "turn_10_p002" in result.continuity_warnings[0].message


def test_context_facts_continuity_input_rejects_non_scene_and_wrong_turn_evidence():
    with (
        open_confirmed_history_store() as store,
        open_continuity_store() as continuity_store,
        open_world_setting_store() as setting_store,
        open_npc_profile_store(":memory:") as npc_store,
    ):
        store.upsert_turn(
            scene_id="scene_009",
            turn_index=9,
            user_input="",
            scene_text="前情提要。",
        )
        store.upsert_turn(
            scene_id="scene_010",
            turn_index=10,
            user_input="记下文书。",
            scene_text="旧手稿只有怪圈符号。",
        )
        item = ContinuityItem(
            id="thread_manuscript",
            kind="open_thread",
            subject="旧手稿的怪圈符号",
            premise="导师手记与旧手稿符号一致。",
            current_state="旧手稿正文含鹈鹕号与盐渍鳞鱼。",
            entities=["旧手稿"],
            created_turn=9,
            updated_turn=10,
        )
        continuity_store.insert(item)
        continuity_store.add_lifecycle_log(
            item_id=item.id,
            operation="update",
            turn_index=10,
            state_delta="确认符号。",
            reason="延续线索。",
            evidence=[("turn_10_input", None), ("turn_9_p001", None)],
        )
        result = _build_manuscript_context(
            store, continuity_store, setting_store, npc_store
        )

    payload = result.retrieved_context.model_dump(mode="json", exclude_none=True)
    assert payload["active_continuity"][0]["source_evidence_ids"] == []
    assert [warning.code for warning in result.continuity_warnings] == [
        "continuity_source_stale",
        "continuity_source_stale",
    ]
    assert "turn_10_input" in result.continuity_warnings[0].message
    assert "turn_9_p001" in result.continuity_warnings[1].message


def test_context_facts_continuity_input_omits_state_without_update():
    with (
        open_confirmed_history_store() as store,
        open_continuity_store() as continuity_store,
        open_world_setting_store() as setting_store,
        open_npc_profile_store(":memory:") as npc_store,
    ):
        store.upsert_turn(
            scene_id="scene_010",
            turn_index=10,
            user_input="",
            scene_text="旧手稿只有怪圈符号。",
        )
        _seed_continuity_update(continuity_store, with_update=False)
        result = _build_manuscript_context(
            store, continuity_store, setting_store, npc_store
        )

    payload = result.retrieved_context.model_dump(mode="json", exclude_none=True)
    assert payload["active_continuity"][0]["source_evidence_ids"] == []
    assert result.continuity_warnings == []


def test_project_continuity_input_deduplicates_source_evidence():
    continuity = ContinuityInput(
        source_evidence=[ContinuitySourceParagraph(
            evidence_id="turn_2_p001",
            turn_index=2,
            text="正文。",
        )],
        items=[
            ContinuityInputItem(
                id="c1",
                kind="commitment",
                subject="承诺",
                premise="前提。",
                source_evidence_ids=["turn_2_p001"],
            ),
            ContinuityInputItem(
                id="c2",
                kind="open_thread",
                subject="线索",
                premise="前提二。",
                source_evidence_ids=["turn_2_p001"],
            ),
        ],
    )

    payload = project_continuity_input_payload(continuity)

    assert payload["source_evidence"] == [
        {"evidence_id": "turn_2_p001", "text": "正文。"}
    ]
    assert [item["source_evidence_ids"] for item in payload["items"]] == [
        ["turn_2_p001"],
        ["turn_2_p001"],
    ]
    assert json.loads(project_continuity_input(continuity)) == payload


def test_setting_retriever_limits_and_never_exposes_hidden_facts():
    plan = ContextSearchPlan(intents=[
        ContextSearchIntent(
            intent_id="i1",
            focus="entity",
            entities=[ContextSearchEntity(name="顾晚棠")],
        ),
        ContextSearchIntent(
            intent_id="i2",
            focus="topic",
            topics=["帮派"],
        ),
    ])
    with open_world_setting_store() as store:
        store.save_many([
            WorldSetting(
                kind="faction",
                name=f"帮派{index}",
                summary="与当前剧情相关的江湖帮派。",
                public_facts=[f"帮派{index}垄断盐路走私。"],
                hidden_facts=[f"帮派{index}的幕后主人是顾晚棠的生父。"],
                created_turn=1,
            )
            for index in range(1, 7)
        ])
        result = SettingRetriever(store).retrieve(
            user_input="我问顾晚棠这些帮派的情况。",
            current_state=_state(),
            search_plan=plan,
        )
        projected = project_settings(result)

    assert len(result.settings) == 4
    assert result.active_count == 6
    assert all(match.public_facts for match in result.settings)
    assert "生父" not in projected
    payload = json.loads(projected)
    assert len(payload) == 4
    assert all("hidden_facts" not in item for item in payload)


@pytest.mark.parametrize("route", ["input", "location", "entity", "topic"])
def test_setting_retrieval_matches_alias_by_route(route):
    state = _state()
    plan = ContextSearchPlan()
    if route == "location":
        state.scene.location = "暴风城"
    elif route == "entity":
        plan.intents = [ContextSearchIntent(
            intent_id="i1", focus="entity", entities=[ContextSearchEntity(name="暴风城")],
        )]
    elif route == "topic":
        plan.intents = [ContextSearchIntent(intent_id="i1", focus="topic", topics=["暴风城"])]
    with open_world_setting_store() as store:
        setting = WorldSetting(
            kind="faction", name="暴风王国", aliases=["暴风城", "城"],
            summary="王国的政务由王庭主持。", public_facts=["王庭设有书记官。"],
            created_turn=0,
        )
        store.save(setting)
        result = SettingRetriever(store).retrieve(
            user_input="去暴风城" if route == "input" else "城里有什么？",
            current_state=state,
            search_plan=plan,
        )
    match, = result.settings
    assert match.setting_id == setting.setting_id
    assert match.matched_location == (route == "location")
    assert match.matched_name_in_input == (route == "input")
    assert match.matched_entities == (["暴风城"] if route == "entity" else [])
    assert match.matched_topics == (["暴风城"] if route == "topic" else [])


@pytest.mark.parametrize(("link", "mentioned", "expected_score"), [
    ("id", True, 0.35),
    ("faction", True, 0.35),
    ("both", False, 0.15),
    ("partial_faction", True, None),
])
def test_npc_association_retrieval_uses_exact_links_and_focus(link, mentioned, expected_score):
    faction = WorldSetting(
        kind="faction", name="Red Mask", summary="分布于边境的组织。",
        public_facts=["以红布为标志。"], hidden_facts=["首领藏身废矿井。"], created_turn=1,
    )
    npc = ContextNPC(
        name="顾晚棠",
        aliases=["顾阁主"],
        source_setting_ids=[faction.setting_id] if link in {"id", "both"} else [],
        faction="  RED MASK  " if link in {"faction", "both"} else "Red Mask 分支",
    )
    plan = ContextSearchPlan(intents=[ContextSearchIntent(
        intent_id="i1", focus="entity", origin="explicit_input",
        entities=[ContextSearchEntity(name="顾晚棠", aliases=["顾阁主"])],
    )])
    with open_world_setting_store() as store:
        store.save(faction)
        result = SettingRetriever(store).retrieve(
            user_input="我问顾阁主近日见闻。" if mentioned else "我整理行囊。",
            current_state=_state(),
            search_plan=plan,
            npcs=[npc],
        )
    assert [match.score for match in result.settings] == ([] if expected_score is None else [expected_score])
    if expected_score is not None:
        payload, = json.loads(project_settings(result))
        assert payload["public_facts"] == ["以红布为标志。"]
        assert "首领藏身" not in json.dumps(payload, ensure_ascii=False)


def test_linked_settings_compete_with_existing_routes_for_four_slots():
    location = WorldSetting(kind="location", name="客栈上房", summary="临街客房。", public_facts=["二楼正对码头。"], created_turn=1)
    explicit = WorldSetting(kind="faction", name="鹈鹕号", summary="运货商帮。", public_facts=["货船在港口过夜。"], created_turn=1)
    focus = WorldSetting(kind="faction", name="红面罩", summary="山道上的帮派。", public_facts=["常在夜间过境。"], created_turn=1)
    entity = WorldSetting(kind="item", name="摘星图", summary="记载六叶印签的纹样。", public_facts=["纸边有四角星。"], created_turn=1)
    bystander = WorldSetting(kind="faction", name="远山会", summary="雇用石叔与石掌柜。", public_facts=["在渡口设有货栈。"], created_turn=1)
    state = CurrentState(
        scene=SceneState(scene_id="scene_001", location="客栈上房", participants=["顾晚棠", "石叔", "石掌柜"]),
        player=PlayerState(name="萧云痕"),
    )
    links = [
        ContextNPC(name="顾晚棠", aliases=["顾阁主"], source_setting_ids=[focus.setting_id], faction=focus.name),
        ContextNPC(name="石青", aliases=["石叔", "石掌柜"], source_setting_ids=[bystander.setting_id],
                        faction=bystander.name),
    ]
    plan = ContextSearchPlan(intents=[ContextSearchIntent(
        intent_id="i1", focus="entity", entities=[ContextSearchEntity(name="六叶印签")],
    )])
    with open_world_setting_store() as store:
        store.save_many([location, explicit, focus, entity, bystander])
        retriever = SettingRetriever(store)
        result = retriever.retrieve(
            user_input="请她说说鹈鹕号。", current_state=state, search_plan=plan,
            npcs=links, focus_npc_terms=["顾阁主"],
        )
        assert [(match.name, match.score) for match in result.settings] == [
            (location.name, 0.50), (explicit.name, 0.40), (focus.name, 0.35), (entity.name, 0.30),
        ]
        without_location = state.model_copy(update={"scene": state.scene.model_copy(update={"location": "大厅"})})
        result = retriever.retrieve(
            user_input="请她说说鹈鹕号。", current_state=without_location, search_plan=plan,
            npcs=links, focus_npc_terms=["顾阁主"],
        )
    assert (result.settings[-1].name, result.settings[-1].score) == (bystander.name, 0.15)
