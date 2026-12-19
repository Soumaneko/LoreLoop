from types import SimpleNamespace
from typing import Callable

from app.domain.core_memory import CoreMemory
from app.domain.current_state import CurrentState, PlayerState, SceneState, WorldClock
from app.domain.director import DirectorDecisionBatch, DirectorObservation
from app.domain.director_event.composition import DirectorEventComposition
from app.domain.director_event.schemas import DirectorEvent
from app.domain.director_npc import DirectorNPCDraft


def run_generation_director_agent(**kwargs):
    from app.domain.director.generation import DirectorGenerationExecutor

    return DirectorGenerationExecutor(**kwargs).run()


def make_decision_batch(**kwargs) -> DirectorDecisionBatch:
    return DirectorDecisionBatch(**kwargs)


def make_director_observation(phase: str = "generation") -> DirectorObservation:
    return DirectorObservation(
        phase=phase,  # type: ignore[arg-type]
        turn_index=3,
        player_input="前往码头调查。",
        core_memory={"world_name": "测试世界"},
        current_state={"scene": {"location": "旧码头"}},
    )


def make_current_state() -> CurrentState:
    return CurrentState(
        scene=SceneState(
            scene_id="scene_1",
            location="河岸社区",
            participants=["主角"],  # type: ignore[list-item]
        ),
        player=PlayerState(name="主角"),
    )


def make_director_npc() -> DirectorNPCDraft:
    from app.domain.director_npc.schemas import KnownAbility

    return DirectorNPCDraft(
        name="林澈",
        role="社区医生",
        appearance="常穿深色风衣。",
        personality_trait="见人先问诊，习惯主动掌握对方近况",
        known_abilities=[KnownAbility(name="急救", description="处理外伤与常见急症")],
        core_motivation="保护社区居民。",
        hidden_secret="曾目击一宗未结案件。",
        conflict_style="先协商后行动。",
        social_style="克制而友善。",
        created_turn=2,
    )


def make_npc_output():
    return {
        "creation_reason": "港镇日常需要熟悉潮路的船工。",
        "identity": {
            "core_motivation": "保住家族赖以生存的小船。",
            "hidden_secret": "偶然发现旧盐仓暗渠仍有人使用。",
            "role": "潮路船工",
            "faction": None,
        },
        "behavior": {
            "conflict_style": "先避让，退无可退时正面交涉。",
            "social_style": "寡言但会直接指出航路风险。",
            "personality_trait": "开口必先谈潮水与船况，从不闲聊",
        },
        "shell": {
            "known_abilities": [
                {"name": "辨潮", "description": "凭云色与浪头判断潮汐"},
                {"name": "操舟", "description": "熟练驾驶小船穿过险滩"},
            ],
            "appearance": "皮肤被海风晒得黝黑。",
            "name": "周汐",
        },
    }


def make_event_composition(
    title: str = "无灯船",
    *,
    duration_phases: int = 7,
    **changes,
) -> DirectorEventComposition:
    values: dict = dict(
        subject="陷空山脚猎户",
        conflict_core="猎户为封住山道与主角正面相撞。",
        location="陷空山脚及山道口",
        active_obstacles=["山道被削尖木桩封死。", "猎户轮班放哨，惊动即合围。"],
        pre_entry_facts=["猎户已在山道设卡。"],
        stakes_and_resolution={
            "resolution_criteria": "猎户撤去山道封锁",
            "player_rewards": "一条可通行的山路与猎户的欠情",
            "failure_or_ignore_impact": "山道彻底封闭，往来商旅绕行",
        },
        title=title,
        duration_phases=duration_phases,
    )
    values.update(changes)
    return DirectorEventComposition(**values)


def make_event_selection_output(actor_roles: list[dict] | None = None, **changes) -> dict:
    return {
        "current_story_direction": "一条围绕河岸码头旧案的复仇线。",
        "conception": "山道猎户封锁要道，逼迫过往者选边。",
        "actor_roles": actor_roles or [],
        "additional_npcs": [],
        **make_event_composition().model_dump(mode="json"),
        **changes,
    }


def make_event(
    *,
    title: str = "无灯船",
    turn_index: int = 1,
    current_clock: WorldClock | None = None,
    actors=None,
    source_setting_ids=None,
    source_setting_fact_ids=None,
    stage: str | None = None,
    **changes,
) -> DirectorEvent:
    event = make_event_composition(title=title, **changes).to_event(
        turn_index=turn_index,
        current_clock=current_clock or WorldClock(),
        actors=actors or [],
        source_setting_ids=source_setting_ids or [],
        source_setting_fact_ids=source_setting_fact_ids or [],
    )
    if stage is not None:
        event = event.model_copy(update={"stage": stage})
    return event


def make_review_selection(title: str = "无灯船", **changes) -> DirectorEventComposition:
    return make_event_composition(title=title, **changes)


def seed_deadline_event(stores, *, stage="staged"):
    event = make_event(stage=stage)
    with stores.director_event as store:
        return store.save(event)


def make_intrude_event():
    return make_event(title="商路封锁")


def make_review_node_state(
    stores,
    gateway,
    *,
    turn_index=3,
    world_clock: WorldClock | None = None,
):
    updated_state = make_current_state()
    if world_clock is not None:
        updated_state.world_clock = world_clock
    return {
        "write_db": True,
        "pipeline_input": SimpleNamespace(
            user_input="深夜去旧码头看看。",
            turn_index=turn_index,
        ),
        "cache": {},
        "trace_id": "confirmation-director",
        "runtime_services": SimpleNamespace(
            stores=stores,
            gateway=lambda **kwargs: gateway,
        ),
        "core_memory": CoreMemory(items=[]),
        "updated_state": updated_state,
        "effective_scene_text": "深夜码头。",
        "recent_summaries": [],
        "events": [],
    }


def replenishment_output(**changes):
    return {
        "name": "雁群岛", "summary": "北方海岸外的群岛。",
        "public_facts": ["每年秋季有雁群迁徙。", "岛民以养殖为生。", "海礁终年可见。"],
        "hidden_facts": ["西岛有温泉。", "东部礁群附近的潮流方向改变了。"],
        "related_setting_ids": [], **changes,
    }


class ScriptedDirectorGateway:
    """A scripted gateway that answers each Director task from a fixed payload.

    Records the task ids and input payloads it was called with so tests can
    assert on what was observed and executed.
    """

    def __init__(
        self,
        *,
        decision: dict | None = None,
        npc_plan: dict | None = None,
        event_plan: dict | None = None,
        npc_output: dict | Callable[[dict], dict] | None = None,
        backfill_output: dict | None = None,
        event_selection_output: dict | None = None,
        event_review_output: dict | None = None,
        event_update_output: dict | None = None,
        setting_output: dict | None = None,
    ):
        self.npc_plan = npc_plan
        self.event_plan = event_plan
        self.decision = decision
        self.npc_output = npc_output
        self.backfill_output = backfill_output
        self.event_selection_output = event_selection_output
        self.event_composition_output = None
        self.event_review_output = event_review_output
        self.event_update_output = event_update_output
        self.setting_output = setting_output
        self.tasks: list[str] = []
        self.input_data: list[dict] = []

    def run(self, **kwargs):
        task = kwargs["task"]
        self.tasks.append(task)
        self.input_data.append(kwargs.get("input_data") or {})
        if task == "director_npc_plan" and self.npc_plan is not None:
            payload = self.npc_plan
        elif task == "director_agent_decide_generation":
            payload = dict(self.decision)
            payload.setdefault("requests", [])
        elif task == "director_event_plan" and self.event_plan is not None:
            payload = self.event_plan
        elif task == "director_event_design" and self.event_selection_output is not None:
            payload = {key: value for key, value in self.event_selection_output.items()
                       if key in kwargs["output_schema"].model_fields}
        elif task == "director_event_compose" and self.event_selection_output is not None:
            if self.event_composition_output is not None:
                output = self.event_composition_output
                payload = output(kwargs["input_data"]) if callable(output) else output
            else:
                payload = {key: value for key, value in self.event_selection_output.items()
                           if key in kwargs["output_schema"].model_fields}
        elif task in {"director_event_update", "director_event_update_staged"}:
            if self.event_update_output is not None:
                raw = (
                    self.event_update_output(kwargs.get("input_data") or {})
                    if callable(self.event_update_output)
                    else self.event_update_output
                )
            else:
                raw = {
                    "reason": "本轮局势照旧，事件维持原状。",
                    "resolve": False,
                    "fact_updates": [],
                    "invalidate_fact_ids": [],
                    "add_actor_npc_ids": [],
                }
            payload = {
                key: value
                for key, value in raw.items()
                if key in kwargs["output_schema"].model_fields
            }
        elif task == "director_event_expire" and (
            self.event_review_output is not None
        ):
            payload = self.event_review_output
        elif task == "director_npc_create" and self.npc_output is not None:
            payload = (
                self.npc_output(kwargs.get("input_data") or {})
                if callable(self.npc_output) else self.npc_output
            )
        elif task == "npc_profile_backfill" and self.backfill_output is not None:
            payload = self.backfill_output
        elif task == "director_setting_replenish":
            payload = replenishment_output()
        elif task == "director_setting_create" and self.setting_output is not None:
            payload = (
                self.setting_output(kwargs.get("input_data") or {})
                if callable(self.setting_output)
                else self.setting_output
            )
        else:
            raise AssertionError(f"unexpected Director integration task: {task}")
        result = kwargs["output_schema"].model_validate(payload)
        validator = kwargs.get("output_validator")
        if validator is not None:
            validator(result)
        return result
