import { selectedVariant, canUsePending, state, activePending, canChangePlayerState, readDraft, hasDraft, applySavedDraft } from "./state.js";
import { closingPrompt, node, $ } from "./player_dom.js";
import { request } from "./api.js";

export function createPendingScene({
  playerActionContext,
  showToast,
  showActivePlayerAction,
  appendHighlightedText,
  confirmTurn,
  retryTurn,
  openFeedbackRewrite,
  retryOpening,
  tokenUsage,
  buildSceneInformation,
  setPlayerWriteBusy,
  renderControls,
  showError,
  getNavigation,
  showConfirmModal,
  scrollToBottom,
  setOperationMode,
  loadAll,
  autoSizeInput,
}) {
  const els = {
    pendingCard: $("pendingCard"),
    playerInput: $("playerInput"),
  };

  let pendingEditor = null;

  function allowPendingAction(variant = selectedVariant()) {
    if (canUsePending(playerActionContext()) && variant?.turn_id === selectedVariant()?.turn_id) return true;
    if (pendingEditor) showToast("请先保存或取消正文编辑");
    return false;
  }

  function pendingTarget() {
    return { saveId: state.activeSave, turnId: selectedVariant()?.turn_id };
  }

  function isCurrentPendingTarget(target) {
    return target.saveId === state.activeSave && target.turnId === selectedVariant()?.turn_id;
  }

  function _buildVersionControl(pending) {
    const versions = node("div", "version-control");
    const previous = node("button", "", "‹");
    const position = node("span", "", `版本 ${state.selectedPendingIndex + 1} / ${pending.variants.length}`);
    const next = node("button", "", "›");
    previous.type = next.type = "button";
    previous.setAttribute("aria-label", "上一个版本");
    next.setAttribute("aria-label", "下一个版本");
    previous.dataset.pendingAction = "previous";
    next.dataset.pendingAction = "next";
    previous.onclick = () => selectVariant(state.selectedPendingIndex - 1);
    next.onclick = () => selectVariant(state.selectedPendingIndex + 1);
    versions.append(previous, position, next);
    return versions;
  }

  function refreshPendingControls() {
    const pending = activePending();
    if (!pending) return;
    const context = playerActionContext();
    const allowed = canUsePending(context);
    const confirming = state.mode === "confirming";
    const rewriting = !allowed || pending.kind === "opening";
    if (pendingEditor) {
      const locked = !canChangePlayerState(context);
      pendingEditor.editor.disabled = locked;
      pendingEditor.save.disabled = locked;
      pendingEditor.cancel.disabled = locked;
    }
    for (const button of els.pendingCard.querySelectorAll("[data-pending-action]")) {
      const action = button.dataset.pendingAction;
      if (["rephrase", "feedbackRewrite", "reroll", "dropdownTrigger"].includes(action)) {
        button.disabled = rewriting;
      } else if (action === "previous") {
        button.disabled = !allowed || state.selectedPendingIndex === 0;
      } else if (action === "next") {
        button.disabled = !allowed || state.selectedPendingIndex === pending.variants.length - 1;
      } else {
        button.disabled = !allowed;
      }
      if (action === "dropdownTrigger" && button.disabled) {
        button.setAttribute("aria-expanded", "false");
        button.nextElementSibling.hidden = true;
      }
      if (action === "confirm") button.textContent = confirming ? "正在保存……" : "确认本回合";
    }
    const existingProgress = els.pendingCard.querySelector("#confirmationProgress");
    if (!confirming) existingProgress?.remove();
    if (confirming && !existingProgress) {
      const progress = node("div", "confirmation-status");
      progress.id = "confirmationProgress";
      const kicker = node("div", "narrative-kicker confirmation-status-kicker");
      kicker.append(node("span", "quill", "✦"), node("span", "confirmation-progress-label", "正在读取最终正文"));
      progress.appendChild(kicker);
      const toolbar = els.pendingCard.querySelector(".scene-toolbar");
      els.pendingCard.insertBefore(progress, toolbar);
    }
  }

  function renderPending() {
    const pending = activePending();
    if (pendingEditor && isCurrentPendingTarget(pendingEditor) && els.pendingCard.contains(pendingEditor.editor)) {
      refreshPendingControls();
      return;
    }
    pendingEditor = null;
    if (!pending) {
      if (state.mode !== "generating") showActivePlayerAction("");
      els.pendingCard.hidden = true;
      els.pendingCard.replaceChildren();
      return;
    }
    if (state.selectedPendingIndex >= pending.variants.length) {
      state.selectedPendingIndex = pending.variants.length - 1;
    }
    const variant = selectedVariant();
    els.pendingCard.replaceChildren();
    els.pendingCard.hidden = false;

    const defaultPendingText = pending.kind === "opening" ? "故事从这里开始" : "";
    showActivePlayerAction(pending.user_input || defaultPendingText, variant.turn_index);
    const toolbar = node("div", "pending-toolbar");
    const kicker = node("div", "narrative-kicker");
    kicker.append(node("span", "quill", "✦"), node("span", "", pending.kind === "opening" ? "开场 · 待确认" : "新场景 · 待确认"));
    toolbar.append(kicker);

    const display = appendHighlightedText(node("div", "scene-text"), readDraft(variant));
    const question = closingPrompt(variant);
    const closing = question ? node("div", "closing-prompt", question) : null;
    const actions = node("div", "pending-actions");
    const confirm = node("button", "primary-action confirm-button", "确认本回合");
    confirm.dataset.pendingAction = "confirm";
    const edit = node("button", "soft-button", "编辑正文");
    edit.dataset.pendingAction = "edit";
    const restoreOriginal = node("button", "soft-button", "恢复原文");
    restoreOriginal.dataset.pendingAction = "restoreOriginal";
    const rephrase = node("button", "soft-button dropdown-item", "重写正文");
    rephrase.dataset.pendingAction = "rephrase";
    const feedbackRewrite = node("button", "soft-button dropdown-item", "根据意见修改");
    feedbackRewrite.dataset.pendingAction = "feedbackRewrite";
    const reroll = node("button", "soft-button dropdown-item", "重构回合");
    reroll.dataset.pendingAction = "reroll";
    const rewriteOpening = node("button", "soft-button", "重新生成序章");
    rewriteOpening.dataset.pendingAction = "rewriteOpening";
    const discard = node("button", "soft-button danger-button compact-discard", "删除");
    discard.dataset.pendingAction = "discard";

    confirm.onclick = confirmTurn;

    edit.onclick = () => beginEdit(display, closing, actions, variant);

    restoreOriginal.onclick = () => restoreOriginalScene(variant);

    rephrase.title = "保留本次判定结果，仅重写剧情正文";
    rephrase.onclick = () => retryTurn("rephrase");

    feedbackRewrite.title = "按你的意见修改这段正文";
    feedbackRewrite.onclick = openFeedbackRewrite;

    reroll.title = "重新判定本回合行动并重写正文";
    reroll.onclick = () => retryTurn("reroll");

    rewriteOpening.title = "用相同设定重新生成一个序章版本，原版本会保留";
    rewriteOpening.onclick = retryOpening;

    discard.onclick = discardPending;

    const mainActions = node("div", "pending-main-actions");
    mainActions.append(confirm, edit);
    actions.appendChild(mainActions);
    if (hasDraft(variant)) mainActions.appendChild(restoreOriginal);

    if (pending.kind === "opening") {
      mainActions.appendChild(rewriteOpening);
    } else {
      const dropdown = node("div", "rewrite-dropdown");
      const dropdownTrigger = node("button", "soft-button rewrite-dropdown-trigger", "重写选项");
      dropdownTrigger.dataset.pendingAction = "dropdownTrigger";
      const dropdownMenu = node("div", "rewrite-dropdown-menu");
      dropdownMenu.id = "pendingRewriteOptions";
      dropdownMenu.hidden = true;
      dropdownTrigger.setAttribute("aria-controls", dropdownMenu.id);
      dropdownTrigger.setAttribute("aria-expanded", "false");
      dropdownTrigger.onclick = () => {
        if (dropdownTrigger.disabled) return;
        dropdownMenu.hidden = !dropdownMenu.hidden;
        dropdownTrigger.setAttribute("aria-expanded", String(!dropdownMenu.hidden));
        if (!dropdownMenu.hidden) rephrase.focus();
      };
      dropdown.onkeydown = (event) => {
        if (event.key !== "Escape" || dropdownMenu.hidden) return;
        event.preventDefault();
        dropdownMenu.hidden = true;
        dropdownTrigger.setAttribute("aria-expanded", "false");
        dropdownTrigger.focus();
      };
      dropdown.addEventListener("focusout", (event) => {
        if (dropdown.contains(event.relatedTarget)) return;
        dropdownMenu.hidden = true;
        dropdownTrigger.setAttribute("aria-expanded", "false");
      });
      dropdownMenu.append(rephrase, reroll);
      dropdown.append(dropdownTrigger, dropdownMenu);
      mainActions.appendChild(dropdown);
      actions.appendChild(discard);
    }
    els.pendingCard.append(toolbar, display);
    if (closing) els.pendingCard.appendChild(closing);
    const usageData = variant.token_usage || tokenUsage.getVariantUsage(variant.turn_id) || tokenUsage.getCurrentPendingUsage();
    els.pendingCard.appendChild(buildSceneInformation(variant.player_resolution, usageData));
    const sceneToolbar = node("div", "scene-toolbar");
    if (pending.variants.length > 1) sceneToolbar.appendChild(_buildVersionControl(pending));
    sceneToolbar.appendChild(actions);
    els.pendingCard.appendChild(sceneToolbar);
    refreshPendingControls();
  }

  function beginEdit(display, closing, actions, variant) {
    if (!allowPendingAction(variant)) return;
    const editor = node("textarea", "scene-editor");
    editor.value = readDraft(variant);
    const editActions = node("div", "pending-actions");
    const cancel = node("button", "soft-button", "取消");
    const save = node("button", "primary-action", "保存修改");
    display.hidden = true;
    if (closing) closing.hidden = true;
    actions.hidden = true;
    actions.style.display = "none";

    display.after(editor);
    editor.after(editActions);

    pendingEditor = { ...pendingTarget(), editor, save, cancel };
    cancel.onclick = () => {
      if (!canChangePlayerState(playerActionContext()) || !isCurrentPendingTarget(pendingEditor)) return;
      pendingEditor = null;
      renderPending(); renderControls();
    };
    save.onclick = async () => {
      if (!pendingEditor || !canChangePlayerState(playerActionContext()) || !isCurrentPendingTarget(pendingEditor)) return;
      const target = pendingTarget();
      setPlayerWriteBusy(true);
      renderControls();
      try {
        const result = await request("/api/player/pending/edit", {
          method: "POST",
          body: JSON.stringify({
            turn_id: variant.turn_id,
            scene_text: editor.value,
          }),
        });
        if (!isCurrentPendingTarget(target)) return;
        applySavedDraft(selectedVariant(), result);
        pendingEditor = null;
        renderPending();
        showToast("正文修改已保存");
      } catch (error) {
        showError(error, undefined, { pendingPreserved: true });
      } finally {
        setPlayerWriteBusy(false);
        renderControls();
      }
    };
    editActions.append(cancel, save);
    renderControls();
    editor.focus();
    const visit = getNavigation().revision;
    window.setTimeout(() => {
      if (!editor.isConnected || !getNavigation().isReading() || visit !== getNavigation().revision) return;
      const rect = editor.getBoundingClientRect();
      const targetY = window.scrollY + rect.top - 100;
      window.scrollTo({ top: Math.max(0, targetY), behavior: "smooth" });
    }, 30);
  }

  async function restoreOriginalScene(variant) {
    if (!allowPendingAction(variant) || !hasDraft(variant)) return;
    const target = pendingTarget();
    const confirmed = await showConfirmModal({
      title: "恢复版本确认",
      message: "恢复后，当前版本已保存的正文修改将被删除。是否继续？",
      confirmText: "恢复原始正文",
      isDanger: true,
    });
    if (!confirmed || !isCurrentPendingTarget(target) || !allowPendingAction(variant)) return;
    setPlayerWriteBusy(true);
    renderControls();
    try {
      const result = await request("/api/player/pending/edit", {
        method: "POST",
        body: JSON.stringify({
          turn_id: variant.turn_id,
          scene_text: null,
        }),
      });
      if (!isCurrentPendingTarget(target)) return;
      applySavedDraft(selectedVariant(), result);
      renderPending();
      showToast("已恢复该版本的原始正文");
    } catch (error) {
      showError(error, undefined, { pendingPreserved: true });
    } finally {
      setPlayerWriteBusy(false);
      renderControls();
    }
  }

  function selectVariant(index) {
    if (!allowPendingAction()) return;
    const pending = activePending();
    if (!pending || index < 0 || index >= pending.variants.length) return;
    state.selectedPendingIndex = index;
    renderPending();
    renderControls();
    scrollToBottom("instant");
  }

  async function discardPending() {
    const variant = selectedVariant();
    if (!allowPendingAction()) return;
    const target = pendingTarget();
    const confirmed = await showConfirmModal({
      title: "删除待确认段落",
      message: "删除全部未确认版本，并回到输入行动之前？",
      confirmText: "确定删除",
      isDanger: true,
    });
    if (!confirmed || !isCurrentPendingTarget(target) || !allowPendingAction()) return;
    setPlayerWriteBusy(true);
    setOperationMode("switching");
    try {
      const result = await request("/api/player/pending/discard", { method: "POST", body: JSON.stringify({ turn_id: variant.turn_id }) });
      await loadAll({ completePlayerWrite: true }); els.playerInput.value = result.user_input || ""; autoSizeInput(); renderControls(); els.playerInput.focus(); showToast("未确认内容已删除");
    } catch (error) { showError(error, undefined, { pendingPreserved: true }); }
    finally { setPlayerWriteBusy(false); renderControls(); }
  }

  async function confirmDiscardUnsavedPendingEdit() {
    if (!pendingEditor) return true;
    return showConfirmModal({
      title: "放弃当前编辑",
      message: "当前正文仍在编辑，切换存档会丢失尚未保存的修改。是否继续？",
      confirmText: "放弃修改并切换",
      isDanger: true,
    });
  }


  function editingVariantIndex() {
    if (!pendingEditor || pendingEditor.saveId !== state.activeSave) return -1;
    return activePending()?.variants?.findIndex(variant => variant.turn_id === pendingEditor.turnId) ?? -1;
  }

  return {
    allowPendingAction,
    confirmDiscardUnsavedPendingEdit,
    editingVariantIndex,
    isEditing: () => Boolean(pendingEditor),
    isCurrentPendingTarget,
    pendingTarget,
    refreshPendingControls,
    renderPending,
  };
}
