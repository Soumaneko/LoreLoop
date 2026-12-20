import { node, $ } from "./player_dom.js";
import { selectedVariant, canSubmitPlayerInput, state, activePending, readDraft, shouldAutoConfirmTurn } from "./state.js";
import { PROGRESS_LABELS as progressLabels, isConfirmationTailStep, tailProgressLabel } from "./progress_labels.js";
import { cancelOperation, acknowledgeOperation, requireOperationSuccess, stream } from "./api.js";
import { outcomeLabels } from "./roll_labels.js";

export function createTurnActions({
  buildPlayerAction,
  playerActionContext,
  renderControls,
  nextGeneratedTurnIndex,
  setOperationMode,
  getNavigation,
  showError,
  renderAll,
  showToast,
  renderTurnNavigator,
  scrollToBottom,
  handleRuntimeNotice,
  tokenUsage,
  loadAll,
  allowPendingAction,
  clearError,
  pendingTarget,
  showConfirmModal,
  isCurrentPendingTarget,
  confirmTurn,
}) {
  const els = {
    activePlayerAction: $("activePlayerAction"),
    streamingCard: $("streamingCard"),
    streamingText: $("streamingText"),
    streamingLabel: $("streamingLabel"),
    stopGenerationBtn: $("stopGenerationBtn"),
    pendingCard: $("pendingCard"),
    suggestions: $("suggestions"),
    suggestionList: $("suggestionList"),
    playerInput: $("playerInput"),
    generateBtn: $("generateBtn"),
    inputHint: $("inputHint"),
    composerModeBadge: $("composerModeBadge"),
    composerHelp: $("composerHelp"),
    feedbackRewriteDialog: $("feedbackRewriteDialog"),
    feedbackRewriteForm: $("feedbackRewriteForm"),
    feedbackRewriteInput: $("feedbackRewriteInput"),
    feedbackRewriteCancelBtn: $("feedbackRewriteCancelBtn"),
    difficultySelect: $("difficultySelect"),
  };

  let streamBuffer = "";

  let streamFrame = 0;

  let activeGenerationRun = null;

  let confirmationTailSeen = new Set();

  function setInputHintText(actionText) {
    if (!els.inputHint) return;
    els.inputHint.replaceChildren(
      node("kbd", "", "Ctrl"),
      document.createTextNode(" / "),
      node("kbd", "", "⌘"),
      document.createTextNode(" + "),
      node("kbd", "", "Enter"),
      document.createTextNode(` ${actionText}`),
    );
  }

  function showActivePlayerAction(text, turnIndex = activeGenerationRun?.turnIndex ?? selectedVariant()?.turn_index) {
    els.activePlayerAction.replaceChildren();
    if (text) els.activePlayerAction.appendChild(buildPlayerAction(text, turnIndex));
    els.activePlayerAction.hidden = !text;
  }

  function autoExpandTextarea(textarea) {
    if (!textarea) return;
    textarea.style.height = "0px";
    const scrollHeight = textarea.scrollHeight;
    const computed = window.getComputedStyle(textarea);
    const minHeight = parseFloat(computed.minHeight) || 0;
    const maxHeight = parseFloat(computed.maxHeight) || Infinity;
    const lineHeight = parseFloat(computed.lineHeight) || 20;
    const verticalPadding = (parseFloat(computed.paddingTop) || 0) + (parseFloat(computed.paddingBottom) || 0);
    const floor = Math.max(minHeight, lineHeight + verticalPadding);
    const targetHeight = Math.min(Math.max(scrollHeight, floor), maxHeight);
    textarea.style.height = `${targetHeight}px`;
    textarea.style.overflowY = scrollHeight > maxHeight ? "auto" : "hidden";
  }

  function initAutoExpandingTextareas() {
    document.addEventListener("input", (event) => {
      if (event.target && event.target.tagName === "TEXTAREA") {
        autoExpandTextarea(event.target);
      }
    });

    window.addEventListener("resize", () => {
      document.querySelectorAll("textarea").forEach(autoExpandTextarea);
    }, { passive: true });

    document.querySelectorAll("textarea").forEach(autoExpandTextarea);
  }

  function setTextareaValueWithUndo(textarea, text) {
    textarea.focus();
    textarea.select();
    let inserted = false;
    try {
      inserted = document.execCommand("insertText", false, text);
    } catch (_e) {
      inserted = false;
    }
    if (!inserted) {
      textarea.value = text;
      textarea.dispatchEvent(new Event("input", { bubbles: true }));
    }
    autoExpandTextarea(textarea);
  }

  function canUseSuggestion(context, text) {
    return !context.pending && canSubmitPlayerInput(context, text);
  }

  function refreshSuggestionControls(context = playerActionContext()) {
    const replacing = els.playerInput.value.length > 0;
    for (const button of els.suggestionList.querySelectorAll(".suggestion-pick")) {
      button.disabled = !canUseSuggestion(context, button.dataset.suggestionInput);
      button.textContent = replacing ? "替换输入" : "填入行动";
      button.setAttribute("aria-label", `${button.textContent}：${button.dataset.suggestionInput}`);
    }
  }

  function renderSuggestions() {
    els.suggestionList.replaceChildren();
    els.suggestions.hidden = state.suggestions.length === 0 || Boolean(activePending());
    state.suggestions.forEach((preview) => {
      const item = node("article", "suggestion-item");
      const header = node("div", "suggestion-header");
      const directionType = preview.level || "建议";
      const pick = node("button", "suggestion-pick", "填入行动");
      pick.type = "button";
      pick.dataset.suggestionInput = preview.label;
      pick.onclick = () => {
        if (!canUseSuggestion(playerActionContext(), preview.label)) return;
        setTextareaValueWithUndo(els.playerInput, preview.label);
        autoSizeInput();
        renderControls();
      };
      header.append(node("span", "suggestion-type", directionType), pick);
      const results = node("dl", "suggestion-results");
      if (preview.good_result) results.append(node("dt", "", "收益"), node("dd", "", preview.good_result));
      if (preview.risk) results.append(node("dt", "suggestion-risk", "风险"), node("dd", "", preview.risk));
      item.append(header, node("h3", "suggestion-title", preview.label), results);
      els.suggestionList.appendChild(item);
    });
    refreshSuggestionControls();
  }

  function activeOperation(operation) {
    return operation && !["succeeded", "failed", "cancelled"].includes(operation.status);
  }

  function generationRunFromOperation(operation) {
    if (!operation || operation.recovery_kind !== "generation") return null;
    return {
      operationId: operation.operation_id || null,
      operationType: operation.operation_type || "generation",
      userInput: operation.metadata?.user_input || "",
      turnIndex: nextGeneratedTurnIndex(),
      cancellationRequested: operation.current_step === "cancellation_requested",
    };
  }

  function restoreGenerationRunPlaceholder(run) {
    if (!run) return false;
    prepareGenerationRun(
      run.operationType || "generation",
      run.userInput || "",
      run.operationId || null,
      {
        turnIndex: run.turnIndex ?? nextGeneratedTurnIndex(),
        cancellationRequested: Boolean(run.cancellationRequested),
      },
    );
    setOperationMode("generating");
    showActivePlayerAction(activeGenerationRun.userInput);
    startStreaming(
      activeGenerationRun.cancellationRequested
        ? "正在停止生成"
        : "正在恢复生成进度",
    );
    return true;
  }

  function setProgress(step) {
    const label = progressLabels[step];
    if (label) els.streamingLabel.textContent = label;
    if (label && getNavigation().isLibrary() && $("journeyLibraryStatus")) $("journeyLibraryStatus").textContent = label;
    const confirmationLabel = document.querySelector("#confirmationProgress .confirmation-progress-label");
    if (label && confirmationLabel) confirmationLabel.textContent = label;
  }

  function prepareGenerationRun(operationType, userInput, operationId = null, options = {}) {
    activeGenerationRun = {
      operationId,
      operationType,
      userInput: userInput || "",
      turnIndex: options.turnIndex ?? selectedVariant()?.turn_index ?? nextGeneratedTurnIndex(),
      cancellationRequested: Boolean(options.cancellationRequested),
      cancelled: false,
      inFlight: true,
    };
  }

  function finishGenerationRun() {
    activeGenerationRun = null;
    els.stopGenerationBtn.hidden = true;
    els.stopGenerationBtn.disabled = true;
    els.stopGenerationBtn.textContent = "停止生成";
    renderControls();
  }

  function updateGenerationRunFromEvent(event) {
    if (!activeGenerationRun) return;
    if (event.step === "operation_started") {
      activeGenerationRun.operationId = event.data?.operation_id || activeGenerationRun.operationId;
      activeGenerationRun.operationType = event.data?.operation_type || activeGenerationRun.operationType;
      els.stopGenerationBtn.disabled = !activeGenerationRun.operationId;
    } else if (event.step === "cancellation_requested") {
      activeGenerationRun.cancellationRequested = true;
      els.streamingLabel.textContent = "正在停止生成";
    } else if (event.step === "operation_cancelled") {
      activeGenerationRun.cancelled = true;
    }
  }

  async function stopActiveGeneration() {
    const run = activeGenerationRun;
    if (!run?.operationId || run.cancellationRequested) return;
    run.cancellationRequested = true;
    els.stopGenerationBtn.disabled = true;
    els.stopGenerationBtn.textContent = "正在停止……";
    els.streamingLabel.textContent = "正在停止生成";
    els.streamingText.replaceChildren();
    try {
      const result = await cancelOperation(run.operationId);
      if (result.status === "already_completed") {
        run.cancellationRequested = false;
        els.stopGenerationBtn.textContent = "停止生成";
        els.streamingLabel.textContent = "生成已经完成，正在载入";
      }
    } catch (error) {
      run.cancellationRequested = false;
      els.stopGenerationBtn.disabled = false;
      els.stopGenerationBtn.textContent = "停止生成";
      showError(error, undefined, { preserveMode: true });
    }
  }

  function settleCancelledGeneration({ retryMode = null, userInput = "" } = {}) {
    stopStreaming();
    if (retryMode) {
      setOperationMode("pending");
      renderAll();
    } else {
      showActivePlayerAction("");
      els.playerInput.value = userInput;
      autoSizeInput();
      setOperationMode("idle");
      renderControls();
      els.playerInput.focus();
    }
    showToast("已停止生成");
  }

  function startStreaming(label = "正在书写剧情正文") {
    streamBuffer = "";
    if (streamFrame) window.cancelAnimationFrame(streamFrame);
    streamFrame = 0;
    els.streamingText.replaceChildren();
    els.streamingLabel.textContent = label;
    els.streamingCard.hidden = false;
    if (activeGenerationRun && (activeGenerationRun.operationType !== "generation" || els.activePlayerAction.hidden)) {
      const action = activeGenerationRun.userInput || activePending()?.user_input
        || (selectedVariant()?.turn_index === 0 ? "故事从这里开始" : "");
      showActivePlayerAction(action);
    }
    els.stopGenerationBtn.hidden = false;
    els.stopGenerationBtn.disabled = !activeGenerationRun?.operationId
      || activeGenerationRun.cancellationRequested;
    els.stopGenerationBtn.textContent = activeGenerationRun?.cancellationRequested
      ? "正在停止……"
      : "停止生成";
    els.pendingCard.hidden = true;
    renderTurnNavigator();
  }

  function appendStreamingText(delta) {
    if (!delta) return;
    streamBuffer += delta;
    if (streamFrame) return;
    streamFrame = window.requestAnimationFrame(() => {
      if (streamBuffer) els.streamingText.appendChild(document.createTextNode(streamBuffer));
      streamBuffer = "";
      streamFrame = 0;
    });
  }

  function flushStreamingText() {
    if (streamFrame) window.cancelAnimationFrame(streamFrame);
    streamFrame = 0;
    if (streamBuffer) els.streamingText.appendChild(document.createTextNode(streamBuffer));
    streamBuffer = "";
  }

  function stopStreaming() {
    flushStreamingText();
    els.streamingCard.hidden = true;
    renderTurnNavigator();
  }

  function newRequestId() {
    if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
    return `request-${Date.now()}-${Math.random().toString(16).slice(2)}`;
  }

  async function acknowledgeHandledOperation(operationId) {
    if (!operationId) return;
    try {
      await acknowledgeOperation(operationId);
    } catch (_ackError) {
      // Keep the terminal Operation recoverable for the next refresh.
    }
  }

  async function acknowledgeFailedOperation(error, operationId = null) {
    if (error?.operationTerminal) await acknowledgeHandledOperation(operationId || error.operationId);
  }

  function handleGenerationEvent(event, { retryMode = null } = {}) {
    if (handleRuntimeNotice(event)) return;
    tokenUsage.handleEvent(event);
    updateGenerationRunFromEvent(event);
    setProgress(event.step);
    if (event.step === "action_parsed") {
      const parsed = event.data?.action_parse_result;
      const firstAction = parsed?.atomic_actions?.[0];
      if (firstAction) {
        const desc = [firstAction.verb, firstAction.target].filter(Boolean).join(" ");
        if (desc) {
          els.streamingLabel.textContent = `正在解析：尝试「${desc}」`;
        }
      }
    }
    if (event.step === "context_facts_done") {
      els.streamingLabel.textContent = "前情已检索 · 正在推演因果";
    }
    if (event.step === "rolls_done") {
      const rolls = event.data?.roll_results || [];
      const mode = state.playerState?.dice_display || "outcome";
      const values = mode === "full" ? rolls.map((roll) => {
        const value = roll.value ?? roll.raw_value;
        return value == null ? "未记录" : `${value}${roll.dice_sides ? `/${roll.dice_sides}` : ""}`;
      }).join("、") : "";
      els.streamingLabel.textContent = values ? `骰点 ${values} · 正在结算行动判定` : "正在结算行动判定";
    }
    if (event.step === "action_judgments_done") {
      const judgments = event.data?.action_judgments || [];
      const mode = state.playerState?.dice_display || "outcome";
      const outcomes = mode !== "hidden" ? judgments.map((judgment) => outcomeLabels[judgment.outcome_band] || "已判定").join("、") : "";
      els.streamingLabel.textContent = outcomes
        ? `行动判定：${outcomes} · 正在构思正文`
        : "行动判定完成 · 正在构思正文";
    }
    if (event.step === "feedback_rewrite_strategy_selected") {
      const strategy = event.data?.strategy;
      if (strategy === "revise_from_source") els.streamingLabel.textContent = "正在基于原文修订正文";
      if (strategy === "recompose") els.streamingLabel.textContent = "正在重新构思剧情正文";
    }
    if (event.step === "scene_stream_started") startStreaming(
      event.data?.rewrite_mode === "recompose"
        ? "正在重新构思剧情正文"
        : retryMode === "feedback_rewrite"
          ? "正在基于原文修订正文"
        : event.data?.revision
        ? "发现逻辑偏差，正在自动修订正文"
        : retryMode === "rephrase"
          ? "正在重写正文"
          : retryMode === "reroll"
            ? "正在重构回合"
          : "正在书写剧情正文",
    );
    if (event.step === "scene_text_delta") {
      appendStreamingText(event.data?.delta || "");
    }
  }

  async function handleInputRejection(rejection, operationId, userInput, suggestions, retryMode = null) {
    stopStreaming();
    showActivePlayerAction("");
    const needsConfirmation = ["off_topic", "meta_or_injection", "unclassified"].includes(rejection.input_status);
    const canForce = needsConfirmation && !retryMode && rejection.can_force_continue === true;
    const confirmed = await showConfirmModal({
      title: needsConfirmation ? "请确认本回合输入" : "请重新发送",
      message: rejection.rejection_message,
      cancelText: retryMode ? "保留原稿" : "返回修改",
      confirmText: canForce ? "仍要发送" : null,
      isDanger: false,
    });
    await acknowledgeHandledOperation(operationId);
    if (canForce && confirmed) return true;
    if (retryMode) {
      setOperationMode("pending");
      renderAll();
    } else {
      els.playerInput.value = userInput;
      autoSizeInput();
      state.suggestions = suggestions;
      setOperationMode("idle");
      renderSuggestions();
      renderControls();
      els.playerInput.focus();
    }
    return false;
  }

  async function resumeGenerationOperation(operation) {
    const retryMode = operation.operation_type !== "generation" ? operation.operation_type : null;
    const userInput = operation.metadata?.user_input || "";
    stopStreaming();
    finishGenerationRun();
    if (operation.status === "cancelled") {
      settleCancelledGeneration({ retryMode, userInput });
      await acknowledgeHandledOperation(operation.operation_id);
      return null;
    }
    try {
      const result = requireOperationSuccess(operation);
      const rejection = operation.metadata?.input_rejection;
      if (rejection) {
        const suggestions = state.suggestions.slice();
        if (await handleInputRejection(rejection, operation.operation_id, userInput, suggestions, retryMode)) {
          await runGenerationRequest(userInput, operation.metadata.difficulty, suggestions, true);
        }
        return null;
      }
      await acknowledgeHandledOperation(operation.operation_id);
      if (result?.strategy === "no_rewrite") {
        showToast(feedbackNoRewriteMessage(result.reason_code));
      } else if (retryMode && result?.turn_id) {
        showToast("已生成新版本");
      }
      return result?.turn_id;
    } catch (error) {
      if (!retryMode && userInput) {
        els.playerInput.value = userInput;
        autoSizeInput();
      }
      showError(error, undefined, { pendingPreserved: Boolean(retryMode) });
      await acknowledgeFailedOperation(error);
      return null;
    }
  }

  function handleConfirmationEvent(event) {
    if (handleRuntimeNotice(event)) return;
    tokenUsage.handleEvent(event);
    if (event.step === "confirm_started") confirmationTailSeen = new Set();
    if (isConfirmationTailStep(event.step)) {
      confirmationTailSeen.add(event.step);
      const label = tailProgressLabel([...confirmationTailSeen]);
      els.streamingLabel.textContent = label;
      const confirmationLabel = document.querySelector("#confirmationProgress .confirmation-progress-label");
      if (confirmationLabel) confirmationLabel.textContent = label;
    } else {
      setProgress(event.step);
    }
    if (event.step === "action_preview_done" || event.step === "finish") {
      const previews = event.data?.action_preview?.previews;
      if (previews) state.suggestions = previews;
    }
    if (event.step === "finish") {
      const warnings = event.data?.state_update_warnings || [];
      const fallback = warnings.find(
        (warning) => warning && warning.code === "state_update_fallback",
      );
      if (fallback) {
        showToast("本回合已保存，但角色与环境状态未能自动更新");
      }
    }
  }

  async function recoverGenerationAfterDisconnect(error) {
    if (!error.operationId || error.operationTerminal) return false;
    try {
      await loadAll({ scroll: "smooth" });
    } catch (lookupError) {
      stopStreaming();
      setOperationMode("error");
      showError(lookupError);
    }
    return true;
  }

  async function rewriteFromFeedbackText(userFeedback) {
    const pending = activePending(); const variant = selectedVariant();
    if (!allowPendingAction() || pending.kind === "opening" || !userFeedback) return;
    if (els.feedbackRewriteDialog?.open) els.feedbackRewriteDialog.close();
    prepareGenerationRun("feedback_rewrite", pending.user_input || "");
    setOperationMode("generating");
    startStreaming("正在分析修改意见");
    scrollToBottom("smooth");
    let decision = null;
    try {
      const operationId = await stream("/api/player/feedback-rewrite", {
        turn_id: variant.turn_id,
        source_scene_text: readDraft(variant),
        user_feedback: userFeedback,
        request_id: newRequestId(),
      }, (event) => {
        if (event.step === "feedback_rewrite_strategy_selected") decision = event.data;
        handleGenerationEvent(event, { retryMode: "feedback_rewrite" });
      });
      if (activeGenerationRun) activeGenerationRun.inFlight = false;
      if (activeGenerationRun?.cancelled) {
        await acknowledgeHandledOperation(operationId);
        settleCancelledGeneration({ retryMode: "feedback_rewrite" });
        return;
      }
      stopStreaming();
      await loadAll({ scroll: decision?.strategy === "no_rewrite" ? "instant" : "smooth", resumeOperation: false });
      await acknowledgeHandledOperation(operationId);
      els.feedbackRewriteInput.value = "";
      if (decision?.strategy !== "no_rewrite") {
        const pendingAfterRewrite = activePending();
        if (pendingAfterRewrite) {
          const latest = pendingAfterRewrite.variants[pendingAfterRewrite.variants.length - 1];
          if (latest) tokenUsage.saveVariantGenerationUsage(latest.turn_id);
        }
        showToast("已生成新版本");
      } else {
        showToast(feedbackNoRewriteMessage(decision.reason_code));
      }
    } catch (error) {
      if (await recoverGenerationAfterDisconnect(error)) return;
      stopStreaming(); setOperationMode("pending"); renderAll(); showError(error, undefined, { pendingPreserved: true });
      await acknowledgeFailedOperation(error);
    } finally {
      finishGenerationRun();
    }
  }

  async function rewriteFromFeedback() {
    const userFeedback = els.feedbackRewriteInput.value.trim();
    await rewriteFromFeedbackText(userFeedback);
  }

  async function generateTurn() {
    const userInput = els.playerInput.value.trim();
    const pending = activePending();
    const context = playerActionContext();
    if (context.reward || !canSubmitPlayerInput(context, userInput)) return;
    if (pending) {
      els.playerInput.value = "";
      autoSizeInput();
      await rewriteFromFeedbackText(userInput);
      return;
    }
    if (!userInput || state.mode !== "idle") return;
    const suggestions = state.suggestions.slice();
    const difficulty = els.difficultySelect.value;
    if (await runGenerationRequest(userInput, difficulty, suggestions)) {
      await runGenerationRequest(userInput, difficulty, suggestions, true);
    }
  }

  async function runGenerationRequest(userInput, difficulty, suggestions, force = false) {
    let rejection = null;
    prepareGenerationRun("generation", userInput);
    clearError();
    setOperationMode("generating");
    showActivePlayerAction(userInput);
    els.playerInput.value = "";
    autoSizeInput();
    state.suggestions = [];
    renderSuggestions();
    renderControls();
    startStreaming(force ? "正在执行已确认的行动" : "正在解析行动意图");
    scrollToBottom("smooth");
    try {
      const operationId = await stream("/api/player/generate", {
        user_input: userInput,
        difficulty,
        ...(force ? {confirm_rejected_input: true} : {}),
        request_id: newRequestId(),
      }, (event) => {
        if (event.step === "input_rejected") rejection = event.data;
        else handleGenerationEvent(event);
      });
      if (activeGenerationRun) activeGenerationRun.inFlight = false;
      if (activeGenerationRun?.cancelled) {
        await acknowledgeHandledOperation(operationId);
        settleCancelledGeneration({ userInput });
        return;
      }
      if (rejection) {
        return await handleInputRejection(rejection, operationId, userInput, suggestions);
      }
      stopStreaming();
      await loadAll({ scroll: "smooth", resumeOperation: false });
      await acknowledgeHandledOperation(operationId);
      const pendingAfterGen = activePending();
      if (pendingAfterGen) {
        const latest = pendingAfterGen.variants[pendingAfterGen.variants.length - 1];
        if (latest) tokenUsage.saveVariantGenerationUsage(latest.turn_id);
        await maybeAutoConfirm();
      }
    } catch (error) {
      if (await recoverGenerationAfterDisconnect(error)) return;
      stopStreaming(); showActivePlayerAction("");
      els.playerInput.value = userInput; autoSizeInput();
      showError(error);
      await acknowledgeFailedOperation(error);
    } finally {
      finishGenerationRun();
    }
  }

  async function retryTurn(retryMode) {
    const pending = activePending(); const variant = selectedVariant();
    if (!allowPendingAction() || pending.kind === "opening") return;
    const rephrase = retryMode === "rephrase";
    const endpoint = rephrase ? "rephrase" : "reroll";
    prepareGenerationRun(retryMode, pending.user_input || "");
    setOperationMode("generating");
    startStreaming(rephrase ? "正在重写正文" : "正在重构回合");
    scrollToBottom("smooth");
    let rejection = null;
    try {
      const operationId = await stream(`/api/player/${endpoint}`, {
        turn_id: variant.turn_id,
        request_id: newRequestId(),
      }, (event) => {
        if (event.step === "input_rejected") rejection = event.data;
        else handleGenerationEvent(event, { retryMode });
      });
      if (activeGenerationRun) activeGenerationRun.inFlight = false;
      if (activeGenerationRun?.cancelled) {
        await acknowledgeHandledOperation(operationId);
        settleCancelledGeneration({ retryMode });
        return;
      }
      if (rejection) {
        await handleInputRejection(rejection, operationId, pending.user_input, state.suggestions, retryMode);
        return;
      }
      stopStreaming();
      await loadAll({ scroll: "smooth", resumeOperation: false });
      await acknowledgeHandledOperation(operationId);
      const pendingAfterRetry = activePending();
      if (pendingAfterRetry) {
        const latest = pendingAfterRetry.variants[pendingAfterRetry.variants.length - 1];
        if (latest) tokenUsage.saveVariantGenerationUsage(latest.turn_id);
      }
      showToast("已生成新版本");
    } catch (error) {
      if (await recoverGenerationAfterDisconnect(error)) return;
      stopStreaming(); setOperationMode("pending"); renderAll(); showError(error, undefined, { pendingPreserved: true });
      await acknowledgeFailedOperation(error);
    } finally {
      finishGenerationRun();
    }
  }

  async function retryOpening() {
    const pending = activePending(); const variant = selectedVariant();
    if (!allowPendingAction() || pending.kind !== "opening") return;
    const target = pendingTarget();
    if (
      pending.variants.length >= 5
      && !await showConfirmModal({
        title: "继续生成开场版本？",
        message: "当前已经保留 5 个或更多开场版本。继续会产生一次新的模型调用。",
        confirmText: "继续生成",
      })
    ) return;
    if (!isCurrentPendingTarget(target) || !allowPendingAction()) return;
    prepareGenerationRun("opening_rewrite", "");
    setOperationMode("generating");
    startStreaming("正在重新生成开场");
    scrollToBottom("smooth");
    try {
      const operationId = await stream("/api/player/opening/rewrite", {
        turn_id: variant.turn_id,
        request_id: newRequestId(),
      }, (event) => handleGenerationEvent(event, { retryMode: "opening_rewrite" }));
      if (activeGenerationRun) activeGenerationRun.inFlight = false;
      if (activeGenerationRun?.cancelled) {
        await acknowledgeHandledOperation(operationId);
        settleCancelledGeneration({ retryMode: "opening_rewrite" });
        return;
      }
      stopStreaming();
      await loadAll({ scroll: "smooth", resumeOperation: false });
      await acknowledgeHandledOperation(operationId);
      const pendingAfterRetry = activePending();
      if (pendingAfterRetry) {
        const latest = pendingAfterRetry.variants[pendingAfterRetry.variants.length - 1];
        if (latest) tokenUsage.saveVariantGenerationUsage(latest.turn_id);
      }
      showToast("已生成新序章");
    } catch (error) {
      if (await recoverGenerationAfterDisconnect(error)) return;
      stopStreaming(); setOperationMode("pending"); renderAll(); showError(error, undefined, { pendingPreserved: true });
      await acknowledgeFailedOperation(error);
    } finally {
      finishGenerationRun();
    }
  }

  function openFeedbackRewrite() {
    const pending = activePending();
    if (!allowPendingAction() || pending.kind === "opening") return;
    els.feedbackRewriteDialog.showModal();
    window.setTimeout(() => els.feedbackRewriteInput.focus(), 0);
  }

  function feedbackNoRewriteMessage(reasonCode) {
    if (["changes_player_action", "changes_resolved_outcome"].includes(reasonCode)) {
      return "这会改变你的行动或检定结果，请改用「重构回合」";
    }
    if (reasonCode === "conflicts_with_authority") {
      return "这项意见与当前已经确定的事实冲突，未执行重写";
    }
    if (reasonCode === "no_actionable_request") {
      return "没有识别到明确可执行的修改要求";
    }
    if (reasonCode === "strategy_unavailable") {
      return "暂时无法判断修改方式，原文已保留，可重试";
    }
    return "这项意见不适用于正文重写，原版本保持不变";
  }

  async function maybeAutoConfirm() {
    const preferences = state.readerPreferences || {};
    if (!shouldAutoConfirmTurn({
      enabled: preferences.one_click_confirm,
      pendingKind: activePending()?.kind,
    })) return;
    if (state.confirmationInFlight) return;
    const variant = selectedVariant();
    if (variant && !readDraft(variant).trim()) return;
    await confirmTurn();
  }

  function autoSizeInput() { els.playerInput.style.height = "auto"; els.playerInput.style.height = `${Math.min(210, els.playerInput.scrollHeight)}px`; }

  function renderComposerControls(context, busy) {
    const pending = activePending();
    const opening = pending?.kind === "opening";
    const feedback = pending && !opening;
    els.composerModeBadge.textContent = opening ? "等待确认开场" : feedback ? "正文修改意见" : "下一步行动";
    els.playerInput.disabled = busy || opening || state.playerState?.needs_init;
    els.playerInput.placeholder = opening ? "请先确认或重新生成开场"
      : feedback ? "输入你希望怎样修改这段正文……" : "你打算怎么做？";
    els.composerHelp.textContent = opening ? "确认序章后即可开始行动"
      : feedback ? "当前输入用于修改这段正文" : "";
    setInputHintText(opening ? "等待确认开场" : feedback ? "提交修改意见" : "执行行动");
    els.generateBtn.querySelector("span").textContent = feedback ? "意见重写" : "执行行动";

    els.generateBtn.disabled = !canSubmitPlayerInput(context, els.playerInput.value);
  }
  function getGenerationRun() { return activeGenerationRun; }

  function updateGenerationTurnIndex(saveChanged) {
    if (activeGenerationRun && (saveChanged || activeGenerationRun.turnIndex === null)) {
      activeGenerationRun.turnIndex = selectedVariant()?.turn_index ?? nextGeneratedTurnIndex();
    }
  }

  function bind() {
    els.playerInput.addEventListener("input", () => {
      autoSizeInput();
      renderControls({ updateNavigation: false });
    });
    els.playerInput.addEventListener("focus", autoSizeInput);
    els.playerInput.addEventListener("keydown", (event) => { if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) { event.preventDefault(); generateTurn(); } });
    els.generateBtn.onclick = generateTurn;
    els.stopGenerationBtn.onclick = stopActiveGeneration;
    els.feedbackRewriteCancelBtn.onclick = () => els.feedbackRewriteDialog.close();
    els.feedbackRewriteForm.addEventListener("submit", (event) => {
      event.preventDefault();
      rewriteFromFeedback();
    });
  }

  return {
    bind,
    acknowledgeFailedOperation,
    acknowledgeHandledOperation,
    activeOperation,
    autoExpandTextarea,
    autoSizeInput,
    finishGenerationRun,
    generationRunFromOperation,
    getGenerationRun,
    handleConfirmationEvent,
    initAutoExpandingTextareas,
    maybeAutoConfirm,
    newRequestId,
    openFeedbackRewrite,
    refreshSuggestionControls,
    renderComposerControls,
    renderSuggestions,
    restoreGenerationRunPlaceholder,
    resumeGenerationOperation,
    retryOpening,
    retryTurn,
    setProgress,
    showActivePlayerAction,
    stopStreaming,
    updateGenerationTurnIndex,
  };
}
