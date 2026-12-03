export const PROGRESS_LABELS = {
  state_loaded: "正在读取世界状态",
  npc_profiles_loaded: "正在载入人物档案",
  action_parsed: "正在理解你的行动",
  context_facts_done: "前情已检索 · 正在推演结果",
  rolls_done: "检定已结算 · 正在推演",
  action_judgments_done: "判定完成 · 正在构思正文",
  scene_stream_started: "正在书写剧情正文",
  canon_query_started: "正在核对历史事实",
  canon_queries_generated: "正在检索前情记录",
  canon_evidence_retrieved: "前情证据已比对",
  narrative_check_started: "正在检查前后逻辑",
  narrative_checked: "逻辑检查完成",
  narrative_revision_started: "发现逻辑偏差，正在自动修订",
  narrative_revised: "正文修订完成",
  feedback_rewrite_started: "正在理解修改意见",
  feedback_rewrite_strategy_selected: "已确定修改方式",
  opening_rewrite_started: "正在重新生成序章",
  feedback_source_rewrite_done: "局部修订完成",
  feedback_recompose_done: "重新构思完成",
  confirm_started: "正在读取最终正文",
  scene_facts_done: "场景事实已提取 · 正在更新状态",
  state_update_done: "状态已更新 · 正在生成本回合摘要",
  scene_summarized: "摘要已生成 · 正在整理本回合记录",
  continuity_projected: "未决事项已整理",
  npc_profile_updated: "正在更新人物档案",
  action_preview_done: "行动建议已生成",
  npc_profiles_updated: "人物档案已更新",
  campaign_setup_started: "正在生成世界惯例",
  initialization_started: "正在准备开局",
  opening_foundation_ready: "开局环境已就绪",
  opening_settings_started: "正在建立世界设定",
  opening_settings_done: "世界设定已建立",
  opening_scene_done: "序章正文已生成",
  initialization_pending: "正在保存待确认序章",
};

export function progressLabel(step) {
  return PROGRESS_LABELS[step] || "";
}

// The confirmation second wave runs three nodes concurrently, so sibling
// completion events arrive in arbitrary order. The tracker below turns them
// into an accurate "done vs still waiting" label instead of leaving a stale
// sibling label on screen while the wave is stuck on its slowest node.
export const CONFIRMATION_TAIL_STEPS = [
  "action_preview_done",
  "continuity_projected",
  "npc_profile_updated",
];

const CONFIRMATION_TAIL_NAMES = {
  action_preview_done: "下一步方向",
  continuity_projected: "未决事项",
  npc_profile_updated: "人物信息",
};

export function isConfirmationTailStep(step) {
  return CONFIRMATION_TAIL_STEPS.includes(step);
}

export function tailProgressLabel(seenSteps) {
  const seen = new Set(seenSteps || []);
  const done = CONFIRMATION_TAIL_STEPS.filter((step) => seen.has(step)).map(
    (step) => CONFIRMATION_TAIL_NAMES[step],
  );
  const pending = CONFIRMATION_TAIL_STEPS.filter((step) => !seen.has(step)).map(
    (step) => CONFIRMATION_TAIL_NAMES[step],
  );
  if (!pending.length) return "记录整理完成 · 正在写入存档";
  if (!done.length) return `正在整理本回合记录 · 等待${pending.join("、")}`;
  return `已完成${done.join("、")} · 正在等待${pending.join("、")}`;
}
