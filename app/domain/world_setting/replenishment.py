"""Choose the growth direction and build only the context allowed for it."""

from app.domain.context_facts.schemas import ContextSearchPlan
from app.domain.context_facts.setting_retriever import SettingRetriever
from app.domain.director_event.selector import (
    EVENT_SETTING_WINDOW_SIZE, event_eligible_setting_ids, recent_resolved_events,
)
from app.domain.views import scene_summary_rows, strip_empty

from .schemas import WorldSetting


_GROWTH_RULES = {
    "deepen": "纵向深化：必须以 anchor_setting 为唯一深化对象，从其公开事实出发，挖掘其形成原因或深层机制，按指定类型引出完整区域或具有独立立场的群体。近期剧情仅作背景，不得替换锚点或拆出已有势力的下属部门。",
    "connect": "横向关联：在同一活动格局内引入第三方独立群体或地点。须具备独立立场或独立存在价值，而非已有势力的下属分部或临时小队。",
    "expand": "向外拓展：顺着主角当前位置与世界格局，引入紧邻当前活动范围之外的新外部变量，开辟新舞台或外部势力。须与当前范围自然衔接、可达可闻，体量与已有设定齐平。",
}


def replenishment_inputs(
    *, settings: list[WorldSetting], events, turn_index: int, strategy: str,
    current_state, summaries, user_input: str,
) -> dict | None:
    available = event_eligible_setting_ids(settings, events)
    if strategy == "threshold" and len(available) >= EVENT_SETTING_WINDOW_SIZE:
        return None

    # Consumption happens at creation, including activation of a prepared template.
    exhausted = set()
    if any(event.created_turn == turn_index for event in events):
        previous = [event for event in events if event.created_turn != turn_index]
        exhausted = event_eligible_setting_ids(settings, previous) - available
    if strategy == "on_exhaustion" and available and not exhausted:
        return None

    direction = ("deepen", "connect", "expand")[len(settings) % 3] if settings else "expand"
    if direction == "expand":
        context = {"location": current_state.scene.location}
    else:
        context = {
            "current_state": strip_empty(current_state.model_dump(mode="json")),
            "recent_summaries": scene_summary_rows(summaries),
            "recent_events": [
                *[event.model_dump(include={"title", "stage", "subject", "conflict_core"})
                  for event in events if event.is_active()],
                *recent_resolved_events(events),
            ],
        }
        if direction == "deepen":
            candidates = [s for s in settings if s.setting_id in exhausted] or settings
            matches = SettingRetriever.score_settings(
                candidates, user_input="\n".join([user_input, *(s.content for s in summaries)]),
                current_state=current_state, search_plan=ContextSearchPlan(), npcs=[],
            )
            anchor = max(matches, key=lambda m: (m.score, m.setting_id))
            context["anchor_setting"] = anchor.model_dump(
                include={"setting_id", "kind", "name", "summary", "public_facts"},
            )

    return {"growth_direction_rule": _GROWTH_RULES[direction], "growth_context": context}
