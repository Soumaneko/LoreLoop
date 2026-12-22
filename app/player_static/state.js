export const state = {
  mode: "booting",
  playerState: null,
  modelConfig: null,
  saves: [],
  activeSave: null,
  selectedPendingIndex: 0,
  suggestions: [],
  lastError: null,
  uncertainConfirmation: null,
  confirmationInFlight: false,
  historyLoading: false,
  historyPagingEnabled: false,
  records: null,
  recordsDrawerOpen: false,
  experienceMode: "player",
  events: null,
  eventsError: null,
  readerPreferences: {
    font_size: "18",
    font_family: "serif",
    theme: "dark",
    show_token_usage: false,
    one_click_confirm: false,
  },
};

export const modeLabels = {
  booting: "载入中",
  needs_model: "等待模型配置",
  needs_init: "等待启程",
  idle: "等待行动",
  generating: "世界回应中",
  pending: "等待确认",
  confirming: "正在确认",
  switching: "切换存档",
  error: "需要处理",
};

export function setMode(mode) {
  if (!(mode in modeLabels)) {
    throw new Error(`Unknown player mode: ${mode}`);
  }
  state.mode = mode;
}

export function activePending() {
  return state.playerState?.pending?.[0] || null;
}

export function selectedVariant() {
  const pending = activePending();
  return pending?.variants?.[state.selectedPendingIndex] || null;
}

export function readDraft(variant) {
  return variant?.saved_scene_text ?? variant?.scene_text ?? "";
}

export function hasDraft(variant) {
  return variant?.saved_scene_text !== null
    && variant?.saved_scene_text !== undefined;
}

export function applySavedDraft(variant, payload) {
  if (!variant || !payload) return;
  variant.scene_text = payload.scene_text ?? variant.scene_text;
  variant.saved_scene_text = payload.saved_scene_text ?? null;
}

export function shouldAutoConfirmTurn({ enabled, pendingKind }) {
  if (enabled !== true) return false;
  if (pendingKind === "opening") return false;
  return pendingKind === "turn" || pendingKind === undefined;
}

export function composerThinkingSupported(modelConfig) {
  return modelConfig?.configured === true && modelConfig?.protocol === "openai_chat";
}

export function canChangePlayerState({ mode, busy, confirmationUncertain }) {
  return !busy && !confirmationUncertain && ["idle", "pending", "needs_init", "error"].includes(mode);
}

export function canUsePending(context) {
  return canChangePlayerState(context) && context.mode !== "needs_init"
    && Boolean(context.pending && context.variant) && !context.editing;
}

export function canSubmitPlayerInput(context, text) {
  if (!text.trim()) return false;
  return context.pending
    ? canUsePending(context) && context.pending.kind !== "opening"
    : canChangePlayerState(context) && context.mode === "idle" && !context.editing;
}
