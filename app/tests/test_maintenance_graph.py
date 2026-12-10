import json
from contextlib import nullcontext
from types import SimpleNamespace

from app.core.diagnostics import DiagnosticLogger
from app.core.llm import MockLLM
from app.domain.core_memory import CoreMemory
from app.domain.scene_summary.maintenance import SceneSummaryMaintenanceResult
from app.domain.scene_summary.schemas import SceneSummary
from app.domain.scene_summary.summarizer import SceneSummaryWarning
from app.graph import maintenance_graph
from app.graph import maintenance_helpers, maintenance_nodes
from app.runtime.session import get_campaign_runtime
from app.tests.factories.stores import open_scene_summary_store


def _save_l1_summary(store, turn):
    store.save_one(
        SceneSummary(
            id=f"l1-{turn}",
            level=1,
            content=f"第{turn}回合摘要。",
            scene_ids=[f"scene_{turn:03d}"],
            turn_start=turn,
            turn_end=turn,
        )
    )


def test_scene_summary_graph_preserves_recursive_condensation(
    monkeypatch,
    configure_runtime_services,
):
    mock = MockLLM()
    mock.set_responses(
        [
            json.dumps({"content": "L2 汇总。"}, ensure_ascii=False),
            json.dumps({"content": "L3 汇总。"}, ensure_ascii=False),
        ]
    )
    store = open_scene_summary_store(":memory:")
    for turn in (2, 1, 3, 4, 5):
        _save_l1_summary(store, turn)
    store.save_one(
        SceneSummary(
            id="l2-existing",
            level=2,
            content="旧 L2 摘要。",
            source_ids=["old-l1"],
            scene_ids=["scene_001"],
            turn_start=1,
            turn_end=1,
        )
    )

    configure_runtime_services(scene_summary=lambda: nullcontext(store))
    monkeypatch.setattr(
        maintenance_nodes,
        "maintenance_gateway",
        lambda **_kwargs: mock.build_gateway(),
    )

    try:
        services = get_campaign_runtime().services
        state = maintenance_helpers.prepare_scene_summary_state(
            "trace-2",
            2,
            core_memory=CoreMemory(items=[]),
            threshold=2,
            services=services,
        )
        result = maintenance_graph.build_scene_summary_maintenance_graph().invoke(state)

        assert len(result["result"].created_summaries) == 2
        assert len(result["result"].condensed_ids) == 2
        assert [summary.id for summary in store.list_uncondensed(1)] == [
            "l1-3",
            "l1-4",
            "l1-5",
        ]
        assert store.count_uncondensed(2) == 0
        assert store.count_uncondensed(3) == 1
    finally:
        store.close()


def test_scene_summary_maintenance_keeps_recent_three_l1_summaries(
    campaign_runtime,
    configure_runtime_services,
):
    mock = MockLLM()
    mock.set_responses(
        [json.dumps({"content": "L2 汇总。"}, ensure_ascii=False)]
    )
    configure_runtime_services(gateway_factory=mock.build_gateway)
    store = campaign_runtime.stores.scene_summary
    core_memory = CoreMemory(items=[])
    for turn in range(1, 10):
        _save_l1_summary(store, turn)
    for turn in range(10, 13):
        _save_l1_summary(store, turn)
        maintenance_graph.run_scene_summary_maintenance(
            f"trace-{turn}", turn, core_memory=core_memory,
        )
        assert store.count_uncondensed(1) == turn
        assert store.count_uncondensed(2) == 0

    _save_l1_summary(store, 13)
    maintenance_graph.run_scene_summary_maintenance(
        "trace-13", 13, core_memory=core_memory,
    )

    recent = store.get_recent(5)
    assert [
        (summary.level, summary.turn_start, summary.turn_end)
        for summary in recent
    ] == [(1, 13, 13), (1, 12, 12), (1, 11, 11), (2, 1, 10)]
    assert recent[-1].source_ids == [f"l1-{turn}" for turn in range(1, 11)]


class _TraceGateway:
    def __init__(self):
        self.context = {}

    def set_trace_context(self, **kwargs):
        self.context.update(kwargs)


class _TraceStore:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None


class _TraceSceneSummaryStore(_TraceStore):
    def save_one(self, summary):
        return summary.id

    def should_condense(self, _level, *, threshold):
        return False


class _TraceSceneSummarizer:
    def __init__(self, _gateway):
        pass

    def summarize_turn(self, **kwargs):
        return SceneSummary(
            id="summary-7",
            level=1,
            content="摘要",
            scene_ids=[kwargs["scene_id"]],
            turn_start=kwargs["turn_index"],
            turn_end=kwargs["turn_index"],
        )


def test_scene_summary_maintenance_sets_turn_trace_context(
    monkeypatch,
    configure_runtime_services,
):
    gateway = _TraceGateway()
    configure_runtime_services(
        gateway_factory=lambda: gateway,
        scene_summary=_TraceSceneSummaryStore,
    )
    monkeypatch.setattr(
        maintenance_nodes,
        "SceneSummarizer",
        _TraceSceneSummarizer,
    )

    maintenance_graph.run_scene_summary_maintenance(
        "trace-7",
        7,
        core_memory=CoreMemory(items=[]),
    )

    assert gateway.context == {
        "turn_index": 7,
        "session_type": "maintenance",
    }


def test_scene_summary_condense_skip_emits_diagnostic_and_keeps_sources(
    monkeypatch,
    tmp_path,
):
    store = open_scene_summary_store(":memory:")
    for turn in range(1, 6):
        _save_l1_summary(store, turn)

    class _SkipSummarizer:
        def __init__(self, _gateway):
            self.last_warnings = [SceneSummaryWarning(
                code="scene_summary_condense_skipped",
                message="skip condense",
            )]

        def condense(self, **_kwargs):
            return None

    monkeypatch.setattr(maintenance_nodes, "SceneSummarizer", _SkipSummarizer)
    diagnostics = DiagnosticLogger(tmp_path / "diagnostics.jsonl")
    state = {
        "events": [],
        "runtime_services": SimpleNamespace(
            gateway=lambda **_kwargs: object(),
            stores=SimpleNamespace(scene_summary=nullcontext(store)),
            diagnostics=diagnostics,
        ),
        "trace_id": "trace-maintenance",
        "turn_index": 1,
        "core_memory": CoreMemory(items=[]),
        "threshold": 2,
        "result": SceneSummaryMaintenanceResult(),
    }

    result = maintenance_nodes.scene_summary_condense_node(state)

    assert result["result"].condensed_ids == []
    assert store.count_uncondensed(1) == 5
    assert store.count_uncondensed(2) == 0
    diagnostic = diagnostics.read(trace_id="trace-maintenance")[0]
    assert diagnostic["source"] == "scene_summary"
    assert diagnostic["code"] == "scene_summary_condense_skipped"
    store.close()
