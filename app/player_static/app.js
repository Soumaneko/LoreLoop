import { showConfirmModal } from "./confirmation_dialog.js";
import { createTokenUsageController } from "./token_usage.js";
import { node, $ } from "./player_dom.js";
import { installClientDiagnostics } from "./client_diagnostics.js";
import { isRecordsPollingPaused } from "./records_policy.js";
import { state, activePending, selectedVariant, canChangePlayerState, modeLabels, setMode as setStateMode, readDraft } from "./state.js";
import { playerErrorFeedback } from "./error_feedback.js";
import { request, waitForOperation, requireOperationSuccess, stream } from "./api.js";
import { createManagementWorkspace } from "./management_workspace.js";
import { createCoreMemoryEditor } from "./core_memory_editor.js";
import { createModelSettings } from "./model_settings.js";
import { createInitialization } from "./initialization.js";
import { createAppNavigation } from "./app_navigation.js";
import { createJourneyLibrary } from "./journey_library.js";
import { createPresetHub } from "./preset_hub.js";
import { createPresetEditor } from "./preset_editor.js";
import { createConfirmationActions } from "./confirmation.js";
import { createRecordsDrawer } from "./records.js";
import { createCodexProfile } from "./codex_profile.js";
import { createReadingView } from "./reading_view.js";
import { createPendingScene } from "./pending_scene.js";
import { createTurnActions } from "./turn_actions.js";
import { createEventRewards } from "./event_rewards.js";
import { createCampaignSettings } from "./campaign_settings.js";

const els = {
  worldTime: $("worldTime"),
  worldLocation: $("worldLocation"),
  statusPill: $("statusPill"),
  errorCard: $("errorCard"),
  errorTitle: $("errorTitle"),
  errorMessage: $("errorMessage"),
  dismissErrorBtn: $("dismissErrorBtn"),
  playerInput: $("playerInput"),
  drawer: $("drawer"),
  leftDrawer: $("leftDrawer"),
  drawerBackdrop: $("drawerBackdrop"),
  openDrawerBtn: $("openDrawerBtn"),
  closeDrawerBtn: $("closeDrawerBtn"),
  recordsDrawer: $("recordsDrawer"),
  openCoreMemoryBtn: $("openCoreMemoryBtn"),
  settingInfoDialog: $("settingInfoDialog"),
  tokenUsageDialog: $("tokenUsageDialog"),
  undoBtn: $("undoBtn"),
  redoBtn: $("redoBtn"),
  toast: $("toast"),
  refreshStateBtn: $("refreshStateBtn"),
};

let saveManagerBusy = false;

let resumeJourney = null;

let resumeCreation = null;

let playerWriteBusy = false;

let stateRefreshBusy = false;

const tokenUsage = createTokenUsageController({
  node,
});

installClientDiagnostics();

const setPlayerWriteBusy = value => { playerWriteBusy = value; };

function renderDrawer() {
  records.renderCampaignSummary();
  settings.renderSettings();
}

const codex = createCodexProfile({
  closeRecordsDrawer: (...args) => records.closeRecordsDrawer(...args),
  closeLeftDrawer: (...args) => records.closeLeftDrawer(...args),
  jumpToHistoryTurn: (...args) => reading.jumpToHistoryTurn(...args),
});

const records = createRecordsDrawer({
  openCodexProfile: codex.openCodexProfile,
  buildCodexDisclosure: codex.buildCodexDisclosure,
  showConfirmModal,
  playerActionContext,
  applyUiMode: (...args) => settings.applyUiMode(...args),
  showToast,
  renderExperienceModeToggle: (...args) => settings.renderExperienceModeToggle(...args),
  showError,
  renderControls,
  isRefreshing: () => stateRefreshBusy,
  buildCodexOverview: codex.buildCodexOverview,
  buildCodexDetails: codex.buildCodexDetails,
  appendCodexField: codex.appendCodexField,
  jumpFromCodex: codex.jumpFromCodex,
  autoExpandTextarea: (...args) => turns.autoExpandTextarea(...args),
});

const reading = createReadingView({
  appendHighlightedText: codex.appendHighlightedText,
  tokenUsage,
  getGenerationRun: () => turns.getGenerationRun(),
  getNavigation: () => appNavigation,
  showToast,
  isRefreshing: () => stateRefreshBusy,
  renderControls,
});

const pendingScene = createPendingScene({
  playerActionContext,
  showToast,
  showActivePlayerAction: (...args) => turns.showActivePlayerAction(...args),
  appendHighlightedText: codex.appendHighlightedText,
  confirmTurn: (...args) => confirmTurn(...args),
  retryTurn: (...args) => turns.retryTurn(...args),
  openFeedbackRewrite: (...args) => turns.openFeedbackRewrite(...args),
  retryOpening: (...args) => turns.retryOpening(...args),
  tokenUsage,
  buildSceneInformation: reading.buildSceneInformation,
  setPlayerWriteBusy,
  renderControls,
  showError,
  getNavigation: () => appNavigation,
  showConfirmModal,
  scrollToBottom: reading.scrollToBottom,
  setOperationMode,
  loadAll,
  autoSizeInput: (...args) => turns.autoSizeInput(...args),
});

const rewards = createEventRewards({
  setPlayerWriteBusy, renderControls, showConfirmModal, showToast,
  refreshResources: records.renderCampaignSummary,
  isReading: () => appNavigation.isReading(),
});

const turns = createTurnActions({
  buildPlayerAction: reading.buildPlayerAction,
  playerActionContext,
  renderControls,
  nextGeneratedTurnIndex: reading.nextGeneratedTurnIndex,
  setOperationMode,
  getNavigation: () => appNavigation,
  showError,
  renderAll,
  showToast,
  renderTurnNavigator: reading.renderTurnNavigator,
  scrollToBottom: reading.scrollToBottom,
  handleRuntimeNotice: (...args) => handleRuntimeNotice(...args),
  tokenUsage,
  loadAll,
  allowPendingAction: (...args) => pendingScene.allowPendingAction(...args),
  clearError,
  pendingTarget: (...args) => pendingScene.pendingTarget(...args),
  showConfirmModal,
  isCurrentPendingTarget: (...args) => pendingScene.isCurrentPendingTarget(...args),
  confirmTurn: (...args) => confirmTurn(...args),
});

const settings = createCampaignSettings({
  showToast,
  showError,
  tokenUsage,
  applyArchiveMode: creator => records.applyArchiveMode(creator),
  switchExperienceMode: records.switchExperienceMode,
  renderControls,
  refreshPlayerResolutions: reading.refreshPlayerResolutions,
});

function showToast(message) {
  els.toast.textContent = message;
  els.toast.hidden = false;
  window.clearTimeout(showToast.timer);
  showToast.timer = window.setTimeout(() => { els.toast.hidden = true; }, 2600);
}

function handleRuntimeNotice(event) {
  if (event.step !== "runtime_notice") return false;
  if (!state.lastError && state.uncertainConfirmation?.saveId !== state.activeSave) {
    const atBottom = document.documentElement.scrollHeight - window.innerHeight - window.scrollY < 64;
    showError(null, event.data.message, { runtimeNotice: true });
    if (atBottom) reading.scrollToBottom("instant");
  }
  return true;
}

function showError(
  error,
  fallback = "操作未完成，请查看原因并核实当前状态后再继续。",
  options = {},
) {
  const { runtimeNotice = false } = options;
  const recheckConfirmation = options.recheckConfirmation
    || (state.uncertainConfirmation?.saveId === state.activeSave
      ? els.errorCard.querySelector('[data-retry="confirmation"]')?.onclick : null);
  if (!runtimeNotice) state.lastError = error;
  const feedback = playerErrorFeedback(error, fallback, options);
  if (!runtimeNotice) {
    if (!options.preserveMode) setOperationMode("error");
    else renderControls();
  }
  const title = runtimeNotice ? "系统提示" : feedback.title;
  els.errorTitle.textContent = title;
  els.errorMessage.textContent = feedback.message;
  els.errorCard.hidden = false;
  els.dismissErrorBtn.hidden = Boolean(recheckConfirmation);
  els.errorCard.querySelector(".error-retry-btn")?.remove();
  els.errorCard.querySelector(".error-config-btn")?.remove();
  els.errorCard.querySelector(".error-copy-btn")?.remove();
  const copyButton = document.createElement("button");
  copyButton.className = "error-copy-btn";
  copyButton.type = "button";
  copyButton.textContent = runtimeNotice ? "复制提示信息" : "复制错误信息";
  copyButton.onclick = async () => {
    try {
      await navigator.clipboard.writeText(`${title}\n${feedback.message}`);
      showToast(runtimeNotice ? "提示信息已复制" : "错误信息已复制");
    } catch (_copyError) { showToast("无法自动复制，请选中提示文字复制。"); }
  };
  els.errorCard.appendChild(copyButton);
  if (feedback.action === "openModelConfig") {
    const configBtn = document.createElement("button");
    configBtn.className = "error-config-btn";
    configBtn.type = "button";
    configBtn.textContent = "打开模型设置";
    configBtn.onclick = () => openModelSettings();
    els.errorCard.appendChild(configBtn);
  }
  if (recheckConfirmation || options.retryEntry) {
    const button = document.createElement("button");
    button.className = "error-retry-btn";
    button.dataset.retry = recheckConfirmation ? "confirmation" : "entry";
    button.textContent = recheckConfirmation ? "检查保存状态" : "重试打开存档";
    button.onclick = recheckConfirmation || options.retryEntry;
    els.errorCard.appendChild(button);
  }
  if (!runtimeNotice && !options.preserveScroll) reading.scrollToBottom();
}

function clearError() {
  if (state.uncertainConfirmation?.saveId === state.activeSave) {
    showToast("请先核实上一次确认的结果");
    return;
  }
  const noticeOnly = !state.lastError && !els.errorCard.hidden;
  state.lastError = null;
  els.errorCard.hidden = true;
  els.errorCard.querySelector(".error-retry-btn")?.remove();
  els.errorCard.querySelector(".error-config-btn")?.remove();
  if (noticeOnly) return;
  if (playerActionContext().busy) {
    renderControls();
    return;
  }
  const pending = activePending();
  setOperationMode(!state.modelConfig?.configured ? "needs_model" : state.playerState?.needs_init ? "needs_init" : pending ? "pending" : "idle");
}

function playerActionContext() {
  return {
    reward: !activePending() && state.playerState?.event_reward_offers?.[0],
    mode: state.mode, pending: activePending(), variant: selectedVariant(),
    editing: pendingScene.isEditing(),
    busy: stateRefreshBusy || saveManagerBusy || modelSettings.isBusy() || coreMemoryEditor.isBusy() || records.isSaving() || playerWriteBusy
      || presetHub.isBusy() || presetEditor.isBusy()
      || state.confirmationInFlight || Boolean(turns.getGenerationRun()?.inFlight),
    confirmationUncertain: state.uncertainConfirmation?.saveId === state.activeSave,
  };
}

function renderControls({ updateNavigation = true } = {}) {
  if (stateRefreshBusy) {
    els.refreshStateBtn.setAttribute("aria-busy", "true");
    els.refreshStateBtn.title = "正在刷新状态，请稍候";
    return;
  }
  coreMemoryEditor.refreshControls();
  const context = playerActionContext();
  const canChange = canChangePlayerState(context);
  const busy = !canChange || context.editing;
  const pending = activePending();
  els.statusPill.dataset.mode = state.mode;
  els.statusPill.querySelector("span").textContent = modeLabels[state.mode] || "等待行动";

  turns.renderComposerControls(context, busy);
  rewards.sync(context);
  if (context.reward && state.mode === "idle") els.statusPill.querySelector("span").textContent = "事件已完成";
  const controls = state.playerState?.history_controls || {};
  const pendingIds = (activePending()?.variants || []).map((variant) => variant.turn_id);
  const canRedoPending = pendingIds.some((turnId) => (controls.redo_pending_turn_ids || []).includes(turnId));
  els.undoBtn.disabled = busy || pending || !controls.can_undo;
  els.redoBtn.disabled = busy || (pending && !canRedoPending) || !controls.can_redo;
  const refreshReason = stateRefreshBlockReason();
  els.refreshStateBtn.disabled = Boolean(refreshReason);
  els.refreshStateBtn.title = refreshReason || "重新读取当前存档，保留未发送的行动";
  els.refreshStateBtn.setAttribute("aria-busy", String(stateRefreshBusy));
  settings.renderSettingsControls(busy);
  systemWorkspace.refresh();
  pendingScene.refreshPendingControls();
  turns.refreshSuggestionControls(context);
  initialization.refreshControls();
  if (updateNavigation) reading.renderTurnNavigator();
  journeyLibrary.refreshControls();
  presetHub.refreshControls();
  presetEditor.refreshControls();
  $("modelBackBtn").disabled = pageNavigationBlocked();
  $("currentJourneyNavBtn").disabled = pageNavigationBlocked() || !state.activeSave || !state.saves.some(save => save.save_id === state.activeSave);
  $("libraryModelsBtn").disabled = !canManageModelSettings() || modelSettings.isBusy();
}

function renderHeader() {
  const campaign = state.playerState?.campaign || {};
  const time = campaign.world_time || "";
  const location = campaign.location || "";
  els.worldTime.textContent = time;
  els.worldLocation.textContent = location;
  const parent = els.worldTime?.parentElement;
  if (parent) {
    if (time || location) {
      parent.classList.add("is-ready");
    } else {
      parent.classList.remove("is-ready");
    }
  }
}

function renderSaves() {
  journeyLibrary.update({ saves: state.saves, active: state.activeSave });
}

function renderAll() {
  settings.applyUiMode();
  renderHeader(); reading.renderHistory(); pendingScene.renderPending(); renderDrawer(); renderSaves(); turns.renderSuggestions(); renderControls();
}

function enterModelSetup(config) {
  state.modelConfig = config;
  setOperationMode("needs_model");
}

async function loadAll({ scroll = false, resumeOperation = true, knownModelConfig = null, knownSaves = null, completePlayerWrite = false, preserveView = false } = {}) {
  state.historyPagingEnabled = false;
  const modelConfig = knownModelConfig || await request("/api/player/model-config");
  state.modelConfig = modelConfig;
  const saves = knownSaves || await request("/api/player/saves");
  state.saves = saves.saves || [];
  const previousSaveId = state.activeSave;
  const previousSelection = preserveView ? selectedVariant()?.turn_id : null;
  state.activeSave = saves.active;
  if (previousSaveId !== state.activeSave) {
    appNavigation.invalidateReading();
    state.playerState = null;
    state.suggestions = [];
    els.playerInput.value = "";
    turns.autoSizeInput();
    if (!state.lastError) els.errorCard.hidden = true;
    state.records = null;
    state.events = null;
    state.eventsError = null;
    records.resetArchive();
  }
  const activeSave = state.saves.find(save => save.save_id === state.activeSave);
  if (!modelConfig.configured && !activeSave?.initialized) {
    enterModelSetup(modelConfig);
    renderSaves();
    return;
  }
  if (!state.activeSave) {
    setOperationMode("idle");
    renderSaves();
    return;
  }
  reading.resetNavigation();
  if (
    !state.playerState
    && resumeOperation
    && !turns.getGenerationRun()
    && !["booting", "generating", "confirming", "switching"].includes(state.mode)
  ) {
    setOperationMode("booting");
  }
  renderSaves();

  const recoverableOperations = resumeOperation && modelConfig.configured
    ? (await request("/api/player/operations/recoverable")).operations || []
    : [];
  const firstOperation = recoverableOperations[0] || null;
  const activeGenerationOperation = recoverableOperations.find(
    (operation) => operation.recovery_kind === "generation" && turns.activeOperation(operation),
  );
  if (activeGenerationOperation) {
    turns.restoreGenerationRunPlaceholder(turns.generationRunFromOperation(activeGenerationOperation));
  }
  const recovered = [];
  for (const operation of recoverableOperations) {
    if (turns.activeOperation(operation)) {
      if (operation.recovery_kind === "confirmation") setOperationMode("confirming");
      else setOperationMode("generating");
    }
    try {
      recovered.push(await waitForOperation(operation, {
        onStatus: status => { if (turns.activeOperation(status)) turns.setProgress(status.current_step); },
      }));
    } catch (error) {
      turns.stopStreaming();
      turns.finishGenerationRun();
      setOperationMode("error");
      throw error;
    }
  }
  const playerState = await request("/api/player/state");
  const keepCreationForm = preserveView && previousSaveId === state.activeSave && appNavigation.isCreation();
  if (playerState.needs_init && !keepCreationForm) await initialization.loadDraft(playerState);
  state.playerState = playerState;
  state.experienceMode = playerState.experience_mode || "player";
  state.suggestions = playerState.action_preview?.previews || [];
  const editingIndex = pendingScene.editingVariantIndex();
  const preservedIndex = previousSaveId === state.activeSave && previousSelection
    ? activePending()?.variants?.findIndex(variant => variant.turn_id === previousSelection) : -1;
  state.selectedPendingIndex = editingIndex >= 0 ? editingIndex
    : preservedIndex >= 0 ? preservedIndex : Math.max(0, (activePending()?.variants?.length || 1) - 1);
  turns.updateGenerationTurnIndex(previousSaveId !== state.activeSave);
  // The write result is installed; target-save recovery may now start its own operation.
  if (completePlayerWrite) playerWriteBusy = false;
  setOperationMode(
    !modelConfig.configured ? "needs_model"
      : activeGenerationOperation
      ? "generating"
      : firstOperation?.recovery_kind === "confirmation"
        ? "confirming"
        : firstOperation?.recovery_kind === "initialization"
          ? "generating"
      : playerState.needs_init
        ? "needs_init"
        : activePending()
          ? "pending"
          : "idle",
  );
  renderAll();
  if (state.activeSave) records.refreshRecords();
  if (recovered.length) {
    let autoConfirmTurnId = null;
    for (const operation of recovered) {
      if (operation.recovery_kind === "initialization") {
        await initialization.resumeOperation(operation);
      } else if (operation.recovery_kind === "confirmation") {
        await resumeConfirmationOperation(operation);
      } else if (operation.recovery_kind === "generation") {
        const turnId = await turns.resumeGenerationOperation(operation);
        if (turnId && operation.operation_type === "generation") autoConfirmTurnId = turnId;
      }
    }
    await loadAll({ scroll, resumeOperation: false });
    if (autoConfirmTurnId && selectedVariant()?.turn_id === autoConfirmTurnId) await turns.maybeAutoConfirm();
    return;
  }
  if (!state.playerState?.needs_init && appNavigation.isCreation() && !initialization.isBusy()) await appNavigation.showReading();
  if (scroll) reading.scrollToBottom(scroll, () => { state.historyPagingEnabled = true; });
  else window.requestAnimationFrame(() => { state.historyPagingEnabled = true; });
}

async function bootstrap() {
  initialization.bind();
  turns.initAutoExpandingTextareas();
  modelSettings.bind();
  coreMemoryEditor.bind();
  new ResizeObserver(([entry]) => {
    document.documentElement.style.setProperty("--composer-height", `${entry.target.getBoundingClientRect().height}px`);
  }).observe(els.playerInput.closest(".composer-shell"));
  const actionBars = new ResizeObserver(entries => {
    for (const { target } of entries) {
      const height = target.getBoundingClientRect().height;
      if (height) document.documentElement.style.setProperty(`--${target.dataset.actionBar}-actions-height`, `${height}px`);
    }
  });
  for (const bar of document.querySelectorAll("[data-action-bar]")) actionBars.observe(bar);
  settings.applyUiMode();
  records.restoreRecordsTabPreference();
  await settings.readerPreferences.load();
  journeyLibrary.bind();
  state.modelConfig = await request("/api/player/model-config");
  let saves;
  try { saves = await journeyLibrary.refresh(); }
  catch (_error) { setOperationMode(state.modelConfig.configured ? "error" : "needs_model"); return; }
  await loadAll({ knownModelConfig: state.modelConfig, knownSaves: saves });
}

function canManageModelSettings() {
  return !stateRefreshBusy && !saveManagerBusy && !playerWriteBusy && !records.isSaving() && !coreMemoryEditor.isBusy() && !state.confirmationInFlight
    && !turns.getGenerationRun()?.inFlight
    && state.uncertainConfirmation?.saveId !== state.activeSave
    && !["booting", "generating", "confirming", "switching"].includes(state.mode);
}

const systemWorkspace = createManagementWorkspace({
  pages: {
    systemControlHome: { title: "系统控制" },
    coreMemoryDialog: { title: "世界基础设定", parent: "systemControlHome", width: 820 },
  },
  beforeLeave: page => page === "coreMemoryDialog" ? coreMemoryEditor.canLeave() : true,
  onLeave() {},
  canNavigate: () => !stateRefreshBusy && !saveManagerBusy && !playerWriteBusy && !modelSettings.isBusy() && !coreMemoryEditor.isBusy(),
});

const coreMemoryEditor = createCoreMemoryEditor({
  node, canWrite: () => canChangePlayerState(playerActionContext()),
  onBusyChange: renderControls, showToast, workspace: systemWorkspace, resizeTextarea: turns.autoExpandTextarea,
});

const modelSettings = createModelSettings({
  canManage: canManageModelSettings,
  onBusyChange: renderControls,
  onConfigured: resumeConfiguredJourney,
  async reload(options) {
    try { await loadAll(options); modelSettings.clearSyncError(); }
    catch (error) { setOperationMode("error"); throw error; }
  },
  showToast, showConfirm: showConfirmModal,
  navigation: {
    show: id => appNavigation.show(id === "modelConfigDialog" ? "modelEditor" : "models"),
    isOpen: id => id === "modelConfigDialog" ? appNavigation.isModelEditor() : appNavigation.isModels() && !appNavigation.isModelEditor(),
  },
});

async function openModelSettings(continueCreation = null) {
  const fromCreation = appNavigation.isCreation();
  if (await modelSettings.open() && fromCreation) resumeCreation = continueCreation;
}

function resumeConfiguredJourney() {
  if (!state.modelConfig?.configured) return;
  if (resumeCreation) {
    const continuation = resumeCreation; resumeCreation = null;
    queueMicrotask(async () => {
      try { if (await appNavigation.showCreation()) await continuation(); }
      catch (error) { showError(error); }
    });
    return;
  }
  if (!resumeJourney) return;
  const { id, options } = resumeJourney; resumeJourney = null;
  queueMicrotask(() => enterJourney(id, false, options).catch(error => showError(error)));
}

const initialization = createInitialization({
  setOperationMode, loadAll, acknowledgeHandledOperation: turns.acknowledgeHandledOperation, acknowledgeFailedOperation: turns.acknowledgeFailedOperation,
  showToast, newRequestId: turns.newRequestId,
  navigation: {
    isCreation: () => appNavigation.isCreation(),
    showCreation: () => appNavigation.showCreation(),
    showLibrary: () => appNavigation.showLibrary(),
    showReading: () => appNavigation.showReading(),
  },
  requestModels: openModelSettings,
  onEvent(event) {
    if (handleRuntimeNotice(event)) return true;
    tokenUsage.handleEvent(event);
    turns.setProgress(event.step);
    return false;
  },
});

const appNavigation = createAppNavigation({
  saveId: () => state.activeSave,
  beforeLeave: preparePageNavigation,
  onChange(previous) {
    if (previous === "library") journeyLibrary.clearWelcomeAnimation();
    if (previous === "modelEditor") modelSettings.leaveEditor();
    if (["models", "modelEditor"].includes(previous) && !appNavigation.isModels()) { resumeJourney = null; resumeCreation = null; }
    reading.resetNavigation();
    const notices = $(
      appNavigation.isReading() ? "readingNotices"
      : appNavigation.isModels() ? "modelNotices"
      : appNavigation.isCreation() ? "creationNotices"
      : appNavigation.isPresets() ? "presetHubNotices"
      : appNavigation.isPresetEditor() ? "presetEditorNotices"
      : "libraryNotices"
    );
    notices.append(els.errorCard);
    reading.refreshNavigationObserver({ force: true });
    turns.autoSizeInput();
    journeyLibrary.refreshControls();
    presetHub.refreshControls();
    presetEditor.refreshControls();
  },
});

$("libraryNotices").append(els.errorCard);

function pageNavigationBlocked() {
  return stateRefreshBusy || saveManagerBusy || playerWriteBusy || records.isSaving() || settings.isSavingDifficulty()
    || modelSettings.isBusy() || coreMemoryEditor.isBusy() || presetHub.isBusy() || presetEditor.isBusy()
    || ["booting", "switching"].includes(state.mode);
}

async function preparePageNavigation(destination) {
  if (pageNavigationBlocked()) { showToast("当前操作尚未完成，请稍候"); return false; }
  if (pendingScene.isEditing()) { showToast("请先保存或取消正文编辑"); return false; }
  const saveId = state.activeSave;
  if (appNavigation.isModelEditor() && !await modelSettings.canLeaveEditor()) return false;
  if (appNavigation.isPresetEditor() && !await presetEditor.canLeave()) return false;
  if (appNavigation.isLibrary() && !["models", "modelEditor"].includes(destination) && !await journeyLibrary.canLeave()) return false;
  journeyLibrary.closeMenu();
  if (appNavigation.isCreation() && !await initialization.canLeave()) return false;
  codex.closeCodexProfile({ restoreFocus: false });
  if (document.querySelector("dialog[open]")) return false;
  for (const popover of [els.tokenUsageDialog, els.settingInfoDialog]) {
    if (popover.hidePopover) popover.hidePopover();
    else popover.removeAttribute("open");
  }
  if (els.drawer.classList.contains("open") && !await systemWorkspace.close()) return false;
  if (!await records.closeRecordsDrawer()) return false;
  if (saveId !== state.activeSave || pageNavigationBlocked()) return false;
  records.closeLeftDrawer();
  els.drawerBackdrop.hidden = true;
  return true;
}

const journeyLibrary = createJourneyLibrary({
  state,
  canManage: () => !playerActionContext().busy && !playerActionContext().confirmationUncertain
    && ["idle", "pending", "needs_init", "needs_model", "error"].includes(state.mode),
  canContinue: () => !pageNavigationBlocked(),
  onBusyChange(value) { saveManagerBusy = value; renderControls({ updateNavigation: false }); },
  onEnter: enterJourney,
  async onSync(knownSaves) {
    try { await loadAll({ knownSaves }); }
    catch (error) { setOperationMode("error"); throw error; }
  },
  onModels: () => openModelSettings(),
  onPresets: () => openPresetHub("builtin"),
  onPresetError(error, retry) {
    showError(error, undefined, {
      preserveMode: true,
      preserveScroll: true,
      retryEntry: retry,
    });
    if (retry) els.errorTitle.textContent = "存档已创建，暂时无法打开";
  },
  showConfirm: showConfirmModal, showToast,
});

async function openPresetHub(source = null) {
  if (!appNavigation.isPresets() && !await appNavigation.showPresets()) return;
  await presetHub.open(source);
}

async function openPresetEditor({ presetId = null, tab = "basic", focusCompile = false } = {}) {
  if (!appNavigation.isPresetEditor() && !await appNavigation.showPresetEditor()) return;
  await presetEditor.open({ presetId, tab, focusCompile });
}

const presetHub = createPresetHub({
  canManage: () => !playerActionContext().busy && !playerActionContext().confirmationUncertain
    && ["idle", "pending", "needs_init", "needs_model", "error"].includes(state.mode),
  onBusyChange() { renderControls({ updateNavigation: false }); },
  onStartPreset: (payload) => journeyLibrary.startFromPreset(payload),
  onOpenEditor: openPresetEditor,
  showConfirm: showConfirmModal,
  showToast,
});

const presetEditor = createPresetEditor({
  canManage: () => !playerActionContext().busy && !playerActionContext().confirmationUncertain
    && ["idle", "pending", "needs_init", "needs_model", "error"].includes(state.mode),
  onBusyChange() { renderControls({ updateNavigation: false }); },
  onBack: () => openPresetHub("user"),
  onSaved: (savedId) => presetHub.invalidateUserPresets(savedId),
  onStartPreset: (payload) => journeyLibrary.startFromPreset(payload),
  showConfirm: showConfirmModal,
  showToast,
});

presetEditor.bind();

function setOperationMode(mode) {
  const wasPaused = isRecordsPollingPaused(state.mode);
  setStateMode(mode);
  renderControls();
  if (wasPaused && ["idle", "pending"].includes(mode)) queueMicrotask(records.resumePendingRefresh);
}

const { confirmTurn, resumeConfirmationOperation } = createConfirmationActions({
  state, activePending, selectedVariant, requireOperationSuccess, waitForOperation,
  setMode: setOperationMode, canConfirm: pendingScene.allowPendingAction, refreshControls: renderControls,
  renderAll, readDraft, newRequestId: turns.newRequestId,
  handleConfirmationEvent: turns.handleConfirmationEvent, acknowledgeHandledOperation: turns.acknowledgeHandledOperation, acknowledgeFailedOperation: turns.acknowledgeFailedOperation,
  refreshRecords: records.refreshRecords, refreshRecordsAfterTurn: records.refreshRecords, showToast, showError, clearError, stream,
  request, loadAll, tokenUsage
});

async function changeHistory(action) {
  if (!canChangePlayerState(playerActionContext()) || pendingScene.isEditing()) return;
  const pendingIds = (activePending()?.variants || []).map((variant) => variant.turn_id);
  const historyControls = state.playerState?.history_controls || {};
  if (action === "undo" && !historyControls.can_undo || action === "redo" && !historyControls.can_redo) return;
  const redoPendingIds = historyControls.redo_pending_turn_ids || [];
  if (activePending() && !(action === "redo" && pendingIds.some((id) => redoPendingIds.includes(id)))) return;
  playerWriteBusy = true;
  setOperationMode("switching");
  try { await request(`/api/player/history/${action}`, { method: "POST", body: "{}" }); await loadAll({ scroll: "smooth", completePlayerWrite: true }); showToast(action === "undo" ? "已撤销上一回合" : "已重做回合"); }
  catch (error) { showError(error); }
  finally { playerWriteBusy = false; renderControls(); }
}

async function enterJourney(saveId, alreadyActive = false, options = null) {
  const save = state.saves.find(item => item.save_id === saveId);
  if (!save) throw new Error("这份存档已不在列表中，请重新读取。");
  const offline = !state.modelConfig?.configured;
  if (offline && !save.initialized) {
    resumeJourney = { id: saveId, options };
    await openModelSettings();
    return;
  }
  const canEnter = () => {
    const context = playerActionContext();
    return canChangePlayerState(offline && context.mode === "needs_model" ? { ...context, mode: "idle" } : context);
  };
  if (saveId !== state.activeSave || !state.playerState) {
    if (!canEnter()) return;
    const target = pendingScene.pendingTarget();
    if (!await pendingScene.confirmDiscardUnsavedPendingEdit() || !pendingScene.isCurrentPendingTarget(target) || !canEnter()) return;
    playerWriteBusy = true; setOperationMode("switching");
    try {
      if (!alreadyActive && saveId !== state.activeSave) await request("/api/player/saves/switch", { method: "POST", body: JSON.stringify({ save_id: saveId }) });
      await loadAll({ scroll: "instant", completePlayerWrite: true });
    } catch (error) {
      setOperationMode("error"); throw error;
    } finally { playerWriteBusy = false; renderControls(); }
  }
  if (!state.playerState || state.activeSave !== saveId) return;
  if (options && els.errorCard.querySelector('[data-retry="entry"]')) clearError();
  if (state.playerState.needs_init) {
    await initialization.open();
    if (options?.startOpening && appNavigation.isCreation()) await initialization.startPresetOpening();
    return;
  }
  if (!appNavigation.isReading() && !await appNavigation.showReading()) return;
  if (state.uncertainConfirmation?.saveId === saveId) await els.errorCard.querySelector('[data-retry="confirmation"]')?.onclick();
}

function openDrawer() { systemWorkspace.show(); }

function closeDrawer() { return systemWorkspace.close(); }

els.dismissErrorBtn.onclick = clearError;

const openJourneyLibrary = async event => {
  event.preventDefault();
  event.stopPropagation();
  if (!appNavigation.isLibrary()) appNavigation.showLibrary();
  else {
    if (els.drawer.classList.contains("open") && !await closeDrawer()) return;
    if (await journeyLibrary.home()) $("journeyLibraryTitle").focus({ preventScroll: true });
  }
};

$("journeyLibraryBrand").onclick = openJourneyLibrary;

$("libraryNavBtn").onclick = openJourneyLibrary;

if ($("presetsNavBtn")) $("presetsNavBtn").onclick = () => openPresetHub();

$("currentJourneyNavBtn").onclick = () => {
  if (!appNavigation.isReading() && !appNavigation.isCreation() && !$("currentJourneyNavBtn").disabled) journeyLibrary.continueCurrent();
};

$("libraryModelsBtn").onclick = () => openModelSettings();

els.openDrawerBtn.onclick = openDrawer;

els.closeDrawerBtn.onclick = closeDrawer;

if (els.openCoreMemoryBtn) els.openCoreMemoryBtn.onclick = () => {
  if (state.mode === "switching" || saveManagerBusy) return;
  $("coreMemorySaveName").textContent = state.saves.find(save => save.save_id === state.activeSave)?.name || "当前存档";
  coreMemoryEditor.open();
};

els.drawerBackdrop.onclick = async () => {
  if (els.drawer.classList.contains("open") && !await closeDrawer()) return;
  records.closeLeftDrawer();
  records.closeRecordsDrawer();
};

function backWorkspace() { return systemWorkspace.back(); }

$("workspaceBackBtn").onclick = backWorkspace;

$("modelBackBtn").onclick = () => appNavigation.backModels();

function stateRefreshBlockReason() {
  if (stateRefreshBusy) return "正在刷新状态，请稍候";
  if (playerActionContext().busy || settings.isSavingDifficulty() || state.historyLoading
    || !["idle", "pending", "needs_init", "needs_model", "error"].includes(state.mode)) return "当前操作尚未完成，请稍候";
  if (state.uncertainConfirmation?.saveId === state.activeSave) return "请先核实上一次确认的结果";
  if (pendingScene.isEditing()) return "请先保存或取消正文编辑";
  if (journeyLibrary.hasUnsavedChanges()) return "请先完成或取消当前填写";
  if ((appNavigation.isModelEditor() && modelSettings.hasUnsavedChanges())
    || (systemWorkspace.isOpen("coreMemoryDialog") && coreMemoryEditor.hasUnsavedChanges())
    || records.hasOpenEditor()) return "请先保存或取消未保存的修改";
  return "";
}

async function refreshGameView() {
  const reason = stateRefreshBlockReason();
  if (reason) { showToast(reason); return; }
  stateRefreshBusy = true;
  const scrollY = window.scrollY;
  try {
    renderControls({ updateNavigation: false });
    if (state.activeSave) {
      const recovery = await request("/api/player/operations/recoverable");
      if (recovery.operations?.length) {
        if (await showConfirmModal({
          title: "恢复未完成的操作",
          message: "检测到尚未处理的操作，可读取其最新结果。",
          confirmText: "恢复操作",
        })) {
          stateRefreshBusy = false;
          await loadAll();
        }
        return;
      }
    }
    await loadAll({ resumeOperation: false, preserveView: true });
    window.scrollTo({ top: scrollY, behavior: "instant" });
    clearError();
    showToast(state.activeSave ? "已同步最新故事状态" : "存档列表已更新");
  } catch (error) {
    showError(error, "刷新未完成，请重试。", { preserveMode: true, preserveScroll: true });
  } finally {
    stateRefreshBusy = false;
    renderControls();
    records.refreshRecords();
  }
}

els.refreshStateBtn.onclick = refreshGameView;

document.addEventListener("keydown", (event) => {
  if (
    event.key === "F5"
    || ((event.key === "r" || event.key === "R") && (event.ctrlKey || event.metaKey))
  ) {
    if (!event.shiftKey) {
      event.preventDefault();
      refreshGameView();
      return;
    }
  }

  if (event.key === "Escape") {
    if (event.defaultPrevented) return;
    if (document.querySelector("dialog[open]") || document.querySelector("[popover]:popover-open")) return;
    if (els.drawer.classList.contains("open")) {
      event.preventDefault();
      backWorkspace();
      return;
    }
    if (appNavigation.isModels() || appNavigation.isCreation()) {
      event.preventDefault();
      if (appNavigation.isModels()) appNavigation.backModels(); else appNavigation.showLibrary();
      return;
    }
    let closed = false;
    if (els.leftDrawer?.classList.contains("open")) { records.closeLeftDrawer(); closed = true; }
    if (els.recordsDrawer?.classList.contains("open")) { records.closeRecordsDrawer(); closed = true; }
    if (closed && document.activeElement && document.activeElement.blur) {
      document.activeElement.blur();
    }
  }
});

document.addEventListener("click", (event) => {
  if (event.target.closest("dialog") || event.target.closest("[popover]:open")) return;
  if (event.target.closest("#recordsRail")) return;
  if (els.leftDrawer?.classList.contains("open") && event.target.closest("#leftDrawer")) return;
  if (els.recordsDrawer?.classList.contains("open") && event.target.closest("#recordsDrawer")) return;
  if (event.target.closest(".codex-button")) return; // Prevent interference with other popovers

  if (els.leftDrawer?.classList.contains("open")) records.closeLeftDrawer();
  if (els.recordsDrawer?.classList.contains("open")) records.closeRecordsDrawer();
});

els.undoBtn.onclick = () => changeHistory("undo");

els.redoBtn.onclick = () => changeHistory("redo");

function _findScrollableContainer(target, boundaryElement) {
  let el = target;
  while (el && el !== boundaryElement && el !== document.body && el !== document.documentElement) {
    if (el.scrollHeight > el.clientHeight + 1) {
      const style = window.getComputedStyle(el);
      const overflowY = style.overflowY;
      if (overflowY === "auto" || overflowY === "scroll") {
        return el;
      }
    }
    el = el.parentElement;
  }
  if (boundaryElement && boundaryElement.scrollHeight > boundaryElement.clientHeight + 1) {
    const style = window.getComputedStyle(boundaryElement);
    const overflowY = style.overflowY;
    if (overflowY === "auto" || overflowY === "scroll") {
      return boundaryElement;
    }
  }
  return null;
}

document.addEventListener("wheel", (event) => {
  const scrollableParent = event.target.closest(".drawer, .modal, .codex-modal, .token-usage-popover");
  if (!scrollableParent) return;

  const scrollElem = _findScrollableContainer(event.target, scrollableParent);
  const delta = event.deltaY;

  if (!scrollElem) {
    event.preventDefault();
    return;
  }

  const isAtTop = scrollElem.scrollTop <= 0 && delta < 0;
  const isAtBottom = scrollElem.scrollTop + scrollElem.clientHeight >= scrollElem.scrollHeight - 1 && delta > 0;

  if (isAtTop || isAtBottom) {
    event.preventDefault();
  }
}, { passive: false });

function initDrawerResizers() {
  try {
    const savedLeftW = localStorage.getItem("loreloop_left_drawer_w");
    if (savedLeftW) {
      const val = parseInt(savedLeftW, 10);
      if (val >= 500 && val <= 1200) {
        document.documentElement.style.setProperty("--drawer-left-w", `${val}px`);
      }
    }
    const savedRightW = localStorage.getItem("loreloop_right_drawer_w");
    if (savedRightW) {
      const val = parseInt(savedRightW, 10);
      if (val >= 440 && val <= 1200) {
        document.documentElement.style.setProperty("--drawer-right-w", `${val}px`);
      }
    }
  } catch (_) {}

  const bindResizer = (drawer, side) => {
    if (!drawer) return;
    let handle = drawer.querySelector(`.drawer-resize-handle-${side}`);
    if (!handle) {
      handle = node("div", `drawer-resize-handle drawer-resize-handle-${side}`);
      handle.title = "左右拖拽调整栏宽（双击恢复默认）";
      drawer.appendChild(handle);
    }

    const isRightEdge = side === "right";
    const defaultW = isRightEdge ? 500 : 440;

    handle.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      e.preventDefault();
      e.stopPropagation();

      const startX = e.clientX;
      const startW = drawer.getBoundingClientRect().width;
      const cssVar = isRightEdge ? "--drawer-left-w" : "--drawer-right-w";
      const storageKey = isRightEdge ? "loreloop_left_drawer_w" : "loreloop_right_drawer_w";

      handle.classList.add("is-dragging");
      document.body.classList.add("is-resizing-drawer");

      let currentW = startW;

      const onPointerMove = (moveEvent) => {
        const deltaX = moveEvent.clientX - startX;
        const rawW = isRightEdge ? startW + deltaX : startW - deltaX;
        const minW = Math.min(defaultW, window.innerWidth - 60);
        const maxW = Math.min(window.innerWidth - 120, 960);
        currentW = Math.max(minW, Math.min(maxW, rawW));
        document.documentElement.style.setProperty(cssVar, `${currentW}px`);
      };

      const onPointerUp = () => {
        window.removeEventListener("pointermove", onPointerMove);
        window.removeEventListener("pointerup", onPointerUp);
        window.removeEventListener("pointercancel", onPointerUp);
        handle.classList.remove("is-dragging");
        document.body.classList.remove("is-resizing-drawer");
        try {
          localStorage.setItem(storageKey, String(Math.round(currentW)));
        } catch (_) {}
      };

      window.addEventListener("pointermove", onPointerMove);
      window.addEventListener("pointerup", onPointerUp);
      window.addEventListener("pointercancel", onPointerUp);
    });

    handle.addEventListener("dblclick", (e) => {
      e.preventDefault();
      e.stopPropagation();
      const cssVar = isRightEdge ? "--drawer-left-w" : "--drawer-right-w";
      const storageKey = isRightEdge ? "loreloop_left_drawer_w" : "loreloop_right_drawer_w";
      document.documentElement.style.setProperty(cssVar, `${defaultW}px`);
      try {
        localStorage.removeItem(storageKey);
      } catch (_) {}
      showToast("已恢复默认栏宽");
    });
  };

  bindResizer(els.recordsDrawer, "right");
  bindResizer(els.leftDrawer, "right");
  bindResizer(els.drawer, "left");
}

records.bind();
codex.bind();
reading.bind();
turns.bind();
settings.bind();
initDrawerResizers();

bootstrap().catch(showError);
