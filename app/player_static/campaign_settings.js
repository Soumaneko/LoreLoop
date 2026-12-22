import { createReaderPreferencesController } from "./reader_preferences.js";
import { request } from "./api.js";
import { state, activePending, composerThinkingSupported } from "./state.js";
import { $ } from "./player_dom.js";
import { bindPopoverFallbackDismiss } from "./popover_fallback.js";
import { bindSettingInfoButtons, bindSettingInfoDismiss } from "./setting_info.js";
import { syncCustomSelect, syncCustomSelects, enhanceCustomSelect } from "./custom_select.js";

export function createCampaignSettings({
  showToast,
  showError,
  tokenUsage,
  applyArchiveMode,
  switchExperienceMode,
  renderControls,
  refreshPlayerResolutions,
}) {
  const els = {
    experienceModePlayerBtn: $("experienceModePlayerBtn"),
    experienceModeCreatorBtn: $("experienceModeCreatorBtn"),
    difficultySelect: $("difficultySelect"),
    diceDisplaySelect: $("diceDisplaySelect"),
    canonValidationBtn: $("canonValidationBtn"),
    composerThinkingBtn: $("composerThinkingBtn"),
    composerThinkingBtnDescription: $("composerThinkingBtnDescription"),
    canonInfoBtn: $("canonInfoBtn"),
    tokenUsageInfoBtn: $("tokenUsageInfoBtn"),
    oneClickInfoBtn: $("oneClickInfoBtn"),
    settingInfoDialog: $("settingInfoDialog"),
    settingInfoTitle: $("settingInfoTitle"),
    settingInfoContent: $("settingInfoContent"),
    fontSizeSelect: $("fontSizeSelect"),
    fontFamilySelect: $("fontFamilySelect"),
    themeSelect: $("themeSelect"),
    tokenUsageSelect: $("tokenUsageSelect"),
    oneClickConfirm: $("oneClickConfirm"),
    tokenUsageDialog: $("tokenUsageDialog"),
  };

  const readerPreferences = createReaderPreferencesController({
    elements: {
      fontSize: els.fontSizeSelect,
      fontFamily: els.fontFamilySelect,
      theme: els.themeSelect,
      tokenUsage: els.tokenUsageSelect,
      oneClickConfirm: els.oneClickConfirm,
    },
    request,
    state,
    showToast,
    showError,
    onTokenUsageVisibilityChange: (visible) => {
      if (tokenUsage.isVisible() === visible) return;
      tokenUsage.setVisible(visible);
    },
  });

  const PENDING_RULES_LOCK_REASON = "请先确认或放弃当前草稿后再修改";

  let difficultySaveBusy = false;

  function renderDifficulty() {
    for (const button of $("difficultyOptions").querySelectorAll("button")) {
      const selected = button.dataset.difficulty === els.difficultySelect.value;
      button.classList.toggle("is-active", selected);
      button.setAttribute("aria-pressed", String(selected));
      button.disabled = els.difficultySelect.disabled;
    }
    $("difficultyDescription").textContent = activePending()
      ? PENDING_RULES_LOCK_REASON
      : els.difficultySelect.selectedOptions[0]?.textContent.split(" · ")[1] || "";
  }

  function renderCanonValidation() {
    const enabled = Boolean(state.playerState?.canon_validation_enabled);
    els.canonValidationBtn.checked = enabled;
  }

  function renderComposerThinking() {
    const enabled = Boolean(state.playerState?.composer_thinking_enabled);
    els.composerThinkingBtn.checked = enabled;
  }

  const COMPOSER_THINKING_UNAVAILABLE_REASON =
    "仅支持使用 OpenAI Chat 协议的模型";
  const COMPOSER_THINKING_DESCRIPTION =
    "生成正文时让模型先思考，可能增加等待时间和模型用量";

  function renderExperienceModeToggle() {
    const creator = state.experienceMode === "creator";
    if (els.experienceModePlayerBtn) els.experienceModePlayerBtn.classList.toggle("is-active", !creator);
    if (els.experienceModeCreatorBtn) els.experienceModeCreatorBtn.classList.toggle("is-active", creator);
    els.experienceModePlayerBtn?.setAttribute("aria-pressed", String(!creator));
    els.experienceModeCreatorBtn?.setAttribute("aria-pressed", String(creator));
  }

  function applyUiMode() {
    const creator = state.experienceMode === "creator";
    document.body.dataset.uiMode = creator ? "creator" : "player";
    applyArchiveMode(creator);
    renderExperienceModeToggle();
  }

  function renderSettings() {
    readerPreferences.apply(state.readerPreferences);
    els.difficultySelect.value = state.playerState?.difficulty || "困难";
    els.diceDisplaySelect.value = state.playerState?.dice_display || "outcome";
    renderCanonValidation();
    renderComposerThinking();
    renderDifficulty();
    enhanceCustomSelect(els.diceDisplaySelect);
    enhanceCustomSelect(els.fontSizeSelect);
    enhanceCustomSelect(els.fontFamilySelect);
    enhanceCustomSelect(els.themeSelect);
  }

  function renderSettingsControls(busy) {
    const pending = activePending();
    const ruleLockReason = pending ? PENDING_RULES_LOCK_REASON : "";
    els.difficultySelect.disabled = busy || difficultySaveBusy || Boolean(ruleLockReason);
    renderDifficulty();
    els.diceDisplaySelect.disabled = busy;
    els.canonValidationBtn.disabled = busy || Boolean(ruleLockReason);
    $("canonValidationBtnDescription").textContent = ruleLockReason || "检查新正文是否与已发生事实冲突";
    const composerAvailable = composerThinkingSupported(state.modelConfig);
    els.composerThinkingBtn.disabled = busy || !composerAvailable;
    els.composerThinkingBtnDescription.textContent = composerAvailable
      ? COMPOSER_THINKING_DESCRIPTION : COMPOSER_THINKING_UNAVAILABLE_REASON;
    syncCustomSelects([
      els.diceDisplaySelect,
      els.fontSizeSelect,
      els.fontFamilySelect,
      els.themeSelect,
    ]);
  }
  function isSavingDifficulty() { return difficultySaveBusy; }

  function bind() {
    if (els.experienceModePlayerBtn) els.experienceModePlayerBtn.onclick = () => switchExperienceMode("player");
    if (els.experienceModeCreatorBtn) els.experienceModeCreatorBtn.onclick = () => switchExperienceMode("creator");
    els.tokenUsageDialog.addEventListener("click", (e) => {
      if (e.target === els.tokenUsageDialog) {
        if (els.tokenUsageDialog.hidePopover) els.tokenUsageDialog.hidePopover();
        else els.tokenUsageDialog.removeAttribute("open");
      }
    });
    bindPopoverFallbackDismiss(els.tokenUsageDialog, () => {
      if (els.tokenUsageDialog.hidePopover) els.tokenUsageDialog.hidePopover();
      else els.tokenUsageDialog.removeAttribute("open");
    });
    const settingInfo = bindSettingInfoButtons({
      dialog: els.settingInfoDialog,
      titleEl: els.settingInfoTitle,
      contentEl: els.settingInfoContent,
      buttons: {
        canonInfoBtn: els.canonInfoBtn,
        tokenUsageInfoBtn: els.tokenUsageInfoBtn,
        oneClickInfoBtn: els.oneClickInfoBtn,
      },
      specs: {
        canonInfoBtn: {
          title: "事实一致性校验",
          body: "检查新正文是否与已发生事实冲突。关闭后可节省 Token 和等待时间，但偶发前后矛盾的风险会略微增加。",
        },
        tokenUsageInfoBtn: {
          title: "Token 用量显示",
          body: "在界面上展示模型 Token 消耗，关闭后不影响生成质量或实际费用。",
        },
        oneClickInfoBtn: {
          title: "一键确认",
          body: "正文生成后自动保存本回合；若模型输出波动需要重试，可能会增加少量 Token 消耗。",
        },
      },
    });
    bindSettingInfoDismiss(els.settingInfoDialog, () => settingInfo.hide());
    $("difficultyOptions").onclick = (event) => {
      const button = event.target.closest("button[data-difficulty]");
      if (!button || button.disabled) return;
      els.difficultySelect.value = button.dataset.difficulty;
      els.difficultySelect.dispatchEvent(new Event("change"));
    };
    els.difficultySelect.onchange = async () => {
      if (activePending()) {
        els.difficultySelect.value = state.playerState.difficulty || "困难";
        return;
      }
      const previous = state.playerState.difficulty || "困难";
      const difficulty = els.difficultySelect.value;
      difficultySaveBusy = true;
      renderControls();
      try {
        await request("/api/player/difficulty", { method: "POST", body: JSON.stringify({ difficulty }) });
        state.playerState.difficulty = difficulty;
        showToast("难度已更新");
      } catch (error) {
        els.difficultySelect.value = previous;
        showError(error);
      } finally {
        difficultySaveBusy = false;
        renderControls();
      }
    };
    els.diceDisplaySelect.onchange = async () => {
      const previous = state.playerState.dice_display || "outcome";
      try {
        const result = await request("/api/player/dice-display", {
          method: "POST",
          body: JSON.stringify({ dice_display: els.diceDisplaySelect.value }),
        });
        state.playerState.dice_display = result.dice_display;
        els.diceDisplaySelect.value = result.dice_display;
        syncCustomSelect(els.diceDisplaySelect);
        refreshPlayerResolutions();
        showToast("判定显示方式已更新");
      } catch (error) {
        els.diceDisplaySelect.value = previous;
        syncCustomSelect(els.diceDisplaySelect);
        showError(error);
      }
    };
    els.canonValidationBtn.onchange = async () => {
      if (activePending()) { renderCanonValidation(); return; }
      const enabled = els.canonValidationBtn.checked;
      const previous = !enabled;
      els.canonValidationBtn.disabled = true;
      try {
        const result = await request("/api/player/canon-validation", {
          method: "POST",
          body: JSON.stringify({ enabled }),
        });
        state.playerState.canon_validation_enabled = result.canon_validation_enabled;
        renderCanonValidation();
        showToast(`事实一致性校验已${result.canon_validation_enabled ? "开启" : "关闭"}`);
      } catch (error) {
        state.playerState.canon_validation_enabled = previous;
        renderCanonValidation();
        showError(error);
      } finally {
        renderControls();
      }
    };
    els.composerThinkingBtn.onchange = async () => {
      if (!composerThinkingSupported(state.modelConfig)) {
        renderComposerThinking();
        return;
      }
      const enabled = els.composerThinkingBtn.checked;
      els.composerThinkingBtn.disabled = true;
      try {
        const result = await request("/api/player/composer-thinking", {
          method: "POST",
          body: JSON.stringify({ enabled }),
        });
        state.playerState.composer_thinking_enabled = result.composer_thinking_enabled;
        renderComposerThinking();
        showToast(`正文深度思考已${result.composer_thinking_enabled ? "开启" : "关闭"}`);
      } catch (error) {
        renderComposerThinking();
        showError(error);
      } finally {
        renderControls();
      }
    };
    els.fontSizeSelect.onchange = readerPreferences.save;
    els.fontFamilySelect.onchange = readerPreferences.save;
    els.themeSelect.onchange = readerPreferences.save;
    els.tokenUsageSelect.onchange = () => readerPreferences.save({ silent: true });
    els.oneClickConfirm.onchange = () => readerPreferences.save({ silent: true });
  }

  return {
    bind,
    applyUiMode,
    isSavingDifficulty,
    readerPreferences,
    renderExperienceModeToggle,
    renderSettings,
    renderSettingsControls,
  };
}
