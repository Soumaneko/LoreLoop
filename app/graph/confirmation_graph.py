from __future__ import annotations

from concurrent.futures import CancelledError
from functools import cache, wraps
from typing import Callable

from langgraph.graph import END, START, StateGraph

from app.runtime.session import (
    get_campaign_runtime,
)
from app.runtime.uow import CampaignUnitOfWork

from .confirmation_cache import ConfirmationCache
from .confirmation_helpers import (
    finalize_confirmation_state_after_commit,
    finalize_confirmation_state_in_transaction,
    merge_confirmation_node_update,
    prepare_confirmation_second_wave,
    prepare_confirmation_state,
)
from .confirmation_nodes import (
    action_preview_node,
    continuity_project_node,
    director_agent_confirm_node,
    director_event_expiry_node,
    director_event_activation_node,
    director_event_reward_node,
    director_npc_plan_node,
    director_staged_expiry_node,
    npc_profile_update_node,
    scene_summarize_node,
    setting_appearance_update_node,
    setting_replenishment_node,
    state_update_node,
)
from .confirmation_state import ConfirmationPipelineInput, ConfirmationState


ConfirmationNode = Callable[[ConfirmationState], ConfirmationState]


def capture_confirmation_node_errors(
    node_name: str,
    node: ConfirmationNode,
) -> ConfirmationNode:
    @wraps(node)
    def wrapped(state: ConfirmationState) -> ConfirmationState:
        try:
            return node(state)
        except CancelledError:
            raise
        except Exception as exc:
            return {
                "node_errors": [{"node": node_name, "exception": exc}],
            }

    return wrapped


@cache
def build_confirmation_first_wave_graph():
    graph = StateGraph(ConfirmationState)
    graph.add_node(
        "state_update",
        capture_confirmation_node_errors("state_update", state_update_node),
    )
    graph.add_node(
        "scene_summarize",
        capture_confirmation_node_errors("scene_summarize", scene_summarize_node),
    )

    graph.add_edge(START, "state_update")
    graph.add_edge("state_update", "scene_summarize")
    graph.add_edge("scene_summarize", END)

    return graph.compile()


@cache
def build_confirmation_second_wave_graph():
    graph = StateGraph(ConfirmationState)
    graph.add_node(
        "action_preview",
        capture_confirmation_node_errors("action_preview", action_preview_node),
    )
    graph.add_node(
        "continuity_project",
        capture_confirmation_node_errors(
            "continuity_project",
            continuity_project_node,
        ),
    )
    graph.add_node(
        "npc_profile_update",
        capture_confirmation_node_errors(
            "npc_profile_update",
            npc_profile_update_node,
        ),
    )
    graph.add_node(
        "setting_appearance_update",
        capture_confirmation_node_errors(
            "setting_appearance_update",
            setting_appearance_update_node,
        ),
    )

    # Continuity inputs are preloaded before this graph, so Action Preview and
    # Continuity are pure computation while NPC Profile is the only connection
    # user in the parallel wave. Setting appearance writes after the join;
    # store-level SAVEPOINTs therefore never interleave on the shared connection.
    graph.add_edge(START, "action_preview")
    graph.add_edge(START, "continuity_project")
    graph.add_edge(START, "npc_profile_update")
    graph.add_edge(
        ["action_preview", "continuity_project", "npc_profile_update"],
        "setting_appearance_update",
    )
    graph.add_edge("setting_appearance_update", END)

    return graph.compile()


@cache
def build_confirmation_director_graph():
    graph = StateGraph(ConfirmationState)
    graph.add_node(
        "director_event_activation",
        capture_confirmation_node_errors(
            "director_event_activation", director_event_activation_node,
        ),
    )
    graph.add_node(
        "director_event_expiry",
        capture_confirmation_node_errors(
            "director_event_expiry",
            director_event_expiry_node,
        ),
    )
    graph.add_node(
        "director_staged_expiry",
        capture_confirmation_node_errors(
            "director_staged_expiry", director_staged_expiry_node,
        ),
    )
    graph.add_node(
        "director_agent_confirm",
        capture_confirmation_node_errors(
            "director_agent_confirm",
            director_agent_confirm_node,
        ),
    )
    graph.add_node(
        "director_event_reward",
        capture_confirmation_node_errors(
            "director_event_reward",
            director_event_reward_node,
        ),
    )
    graph.add_node(
        "director_npc_plan",
        capture_confirmation_node_errors("director_npc_plan", director_npc_plan_node),
    )
    graph.add_node(
        "setting_replenishment",
        capture_confirmation_node_errors("setting_replenishment", setting_replenishment_node),
    )
    graph.add_edge(START, "director_event_activation")
    graph.add_edge("director_event_activation", "director_agent_confirm")
    graph.add_edge("director_agent_confirm", "director_event_reward")
    graph.add_edge("director_event_reward", "director_event_expiry")
    graph.add_edge("director_event_expiry", "director_staged_expiry")
    graph.add_edge("director_staged_expiry", "director_npc_plan")
    graph.add_edge("director_npc_plan", "setting_replenishment")
    graph.add_edge("setting_replenishment", END)
    return graph.compile()


def stream_confirmation_graph(graph, state: ConfirmationState):
    for update in graph.stream(state, stream_mode="updates"):
        for node_update in update.values():
            # LangGraph streams an empty node update as None.
            if node_update is not None:
                yield from merge_confirmation_node_update(state, node_update)
    if state.get("node_errors"):
        raise state["node_errors"][0]["exception"]


def stream_confirmation_pipeline(
    pipeline_input: ConfirmationPipelineInput,
    *,
    write_db: bool = True,
    scene_text: str | None = None,
    journaled: bool = False,
):
    """Stream one confirmation.

    Every canonical write of a real confirmation runs inside one
    ``BEGIN IMMEDIATE ... COMMIT`` transaction on the campaign database. A fresh
    operation-level unit of work owns the transaction for the whole pipeline so
    the graph nodes, the Director executor, the finalizer and the saved confirmation
    fact write to the same connection. Draft cleanup, undo publication and
    maintenance scheduling follow the campaign commit.
    """
    runtime = get_campaign_runtime()
    uow = runtime.uow(write=write_db)
    opening_assets = None
    if write_db and pipeline_input.complete_initialization:
        initialization = runtime.initialization.load()
        if initialization and initialization.opening_preset is not None:
            from app.domain.opening_preset.materialize import OpeningAssets

            opening_assets = OpeningAssets.resolve(initialization.opening_preset, save_id=runtime.campaign_id)
    event_count = 0
    commit_result = None
    with uow:
        with uow.transaction(immediate=write_db):
            if opening_assets is not None:
                opening_assets.install_settings_and_npcs(
                    uow, scene_id=pipeline_input.state_before.scene.scene_id,
                )
            state: ConfirmationState = prepare_confirmation_state(
                pipeline_input,
                write_db=write_db,
                scene_text=scene_text,
                journaled=journaled,
                stores=uow,
            )
            for event in state.get("events", []):
                event_count += 1
                yield event

            first_wave_graph = build_confirmation_first_wave_graph()
            second_wave_graph = build_confirmation_second_wave_graph()
            for event in stream_confirmation_graph(first_wave_graph, state):
                event_count += 1
                yield event

            state = prepare_confirmation_second_wave(state)
            state["node_errors"] = []
            for event in state.get("events", [])[event_count:]:
                event_count += 1
                yield event

            for event in stream_confirmation_graph(second_wave_graph, state):
                event_count += 1
                yield event

            if opening_assets is not None:
                opening_assets.record_npc_mentions(uow, state["effective_scene_text"])
                opening_assets.install_events(uow, clock=state["updated_state"].world_clock)
            director_graph = build_confirmation_director_graph()
            for event in stream_confirmation_graph(director_graph, state):
                event_count += 1
                yield event

            state, commit_result = finalize_confirmation_state_in_transaction(
                state
            )

        state = finalize_confirmation_state_after_commit(state, commit_result)
        for event in state.get("events", [])[event_count:]:
            event_count += 1
            yield event


def confirm_stream(
    turn_id: str,
    write_db: bool = True,
    scene_text: str | None = None,
):
    runtime = get_campaign_runtime()
    if runtime.pending_openings.get(turn_id) is not None:
        yield from confirm_opening_stream(
            turn_id,
            write_db=write_db,
            scene_text=scene_text,
        )
        return
    yield from confirm_turn_stream(
        turn_id,
        write_db=write_db,
        scene_text=scene_text,
    )


def confirm_turn_stream(
    turn_id: str,
    write_db: bool = True,
    scene_text: str | None = None,
):
    lock = get_campaign_runtime().confirmation_lock
    with lock:
        yield from _confirm_turn_stream_locked(
            turn_id,
            write_db=write_db,
            scene_text=scene_text,
        )


def _confirm_turn_stream_locked(
    turn_id: str,
    write_db: bool = True,
    scene_text: str | None = None,
):
    runtime = get_campaign_runtime()
    pending = runtime.pending_turns.get(turn_id)
    if pending is None:
        raise ValueError("Pending turn not found. Generate a scene before confirming.")

    yield from _confirm_pipeline_locked(
        ConfirmationPipelineInput(
            turn_id=turn_id,
            pending=pending,
            state_before=pending.state_before,
            scene_result=pending.scene_result,
            user_input=pending.user_input,
            turn_index=pending.turn_index,
            stale_message=(
                "Pending turn is stale because CurrentState changed after generation. "
                "Generate the turn again before confirming."
            ),
        ),
        write_db=write_db,
        scene_text=scene_text,
    )


def _confirm_pipeline_locked(
    pipeline_input: ConfirmationPipelineInput,
    write_db: bool = True,
    scene_text: str | None = None,
):
    runtime = get_campaign_runtime()
    journaled = runtime.begin_confirmation(
        pipeline_input.pending,
        write_db=write_db,
        scene_text=scene_text,
    )
    try:
        yield from stream_confirmation_pipeline(
            pipeline_input,
            write_db=write_db,
            scene_text=scene_text,
            journaled=journaled,
        )
    except BaseException as exc:
        if journaled:
            try:
                runtime.fail_confirmation(pipeline_input.turn_id, exc)
            finally:
                ConfirmationCache(
                    pipeline_input.pending.confirmation_cache
                ).reset_for_rollback()
        raise


def confirm_opening_stream(
    turn_id: str,
    write_db: bool = True,
    scene_text: str | None = None,
):
    lock = get_campaign_runtime().confirmation_lock
    with lock:
        yield from _confirm_opening_stream_locked(
            turn_id,
            write_db=write_db,
            scene_text=scene_text,
        )


def _confirm_opening_stream_locked(
    turn_id: str,
    write_db: bool = True,
    scene_text: str | None = None,
):
    runtime = get_campaign_runtime()
    pending = runtime.pending_openings.get(turn_id)
    if pending is None:
        raise ValueError("Pending opening not found. Initialize again before confirming.")

    initialization = runtime.initialization.load()
    if (
        initialization is None
        or initialization.phase != "opening_pending"
        or initialization.fingerprint != pending.initialization_fingerprint
        or initialization.foundation is None
    ):
        raise RuntimeError("Pending opening does not match initialization state")
    yield from _confirm_pipeline_locked(
        ConfirmationPipelineInput(
            turn_id=turn_id,
            pending=pending,
            state_before=pending.current_state,
            scene_result=pending.scene_result,
            user_input="",
            turn_index=0,
            stale_message=(
                "Pending opening is stale because initialization state changed. "
                "Initialize again before confirming."
            ),
            clear_short_term_before_save=True,
            clear_confirmed_history_before_save=True,
            clear_continuity_before_save=True,
            confirm_started_extra={"opening": True},
            finish_extra={"opening": True},
            complete_initialization=True,
        ),
        write_db=write_db,
        scene_text=scene_text,
    )
