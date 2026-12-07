export function createConfirmationActions({
  state, activePending, selectedVariant, requireOperationSuccess, waitForOperation,
  setMode, canConfirm, refreshControls, renderAll, readDraft, newRequestId,
  handleConfirmationEvent, acknowledgeHandledOperation, acknowledgeFailedOperation,
  refreshRecords, refreshRecordsAfterTurn, showToast, showError, clearError, stream,
  request, loadAll, tokenUsage
}) {
  async function showConfirmationFailure(error, confirmation, completed = false) {
    let outcome = completed ? "confirmed" : "unknown";
    if (!completed) {
      try {
        const result = await request(`/api/player/confirmation?save_id=${encodeURIComponent(confirmation.saveId)}&turn_id=${encodeURIComponent(confirmation.turnId)}`);
        outcome = result.outcome;
      } catch (_lookupError) { /* A lost connection cannot prove a failed commit. */ }
    }
    state.uncertainConfirmation = ["unknown", "in_progress"].includes(outcome) ? confirmation : null;
    setMode(outcome === "not_confirmed" ? "pending" : "idle");
    renderAll();
    showError(error, undefined, {
      confirmationOutcome: outcome,
      recheckConfirmation: state.uncertainConfirmation
        ? () => showConfirmationFailure(error, confirmation)
        : null,
    });
    if (outcome === "confirmed") {
      try { await loadAll({ resumeOperation: false }); } catch (_refreshError) { /* Keep the confirmed result visible. */ }
    }
  }

  async function confirmTurn() {
    const pending = activePending(); const variant = selectedVariant();
    if (!pending || !variant) return;
    if (state.uncertainConfirmation?.saveId === state.activeSave) {
      await showConfirmationFailure(new Error("需要先核实上一次确认的结果。"), state.uncertainConfirmation);
      return;
    }
    if (!canConfirm()) return;
    const confirmation = { turnId: variant.turn_id, saveId: state.activeSave };
    let completed = false;
    state.confirmationInFlight = true;
    setMode("confirming");
    try {
      const operationId = await stream("/api/player/confirm", {
        turn_id: variant.turn_id,
        scene_text: readDraft(variant),
        request_id: newRequestId(),
      }, handleConfirmationEvent);
      completed = true;
      state.uncertainConfirmation = null;
      const storedUsage = tokenUsage.getVariantUsage(variant.turn_id);
      const genUsage = storedUsage?.generation || tokenUsage.getCurrentPendingUsage().generation;
      const confUsage = tokenUsage.getCurrentPendingUsage().confirmation;
      tokenUsage.saveFullVariantUsage(variant.turn_id, {
        generation: genUsage,
        confirmation: confUsage,
      });
      tokenUsage.cleanUpUnconfirmedVariants(
        variant.turn_id,
        pending.variants.map((v) => v.turn_id),
      );
      await loadAll({ scroll: "smooth", resumeOperation: false });
      await acknowledgeHandledOperation(operationId);
      tokenUsage.clearPendingUsage();
      showToast("本回合已保存");
      refreshRecordsAfterTurn();
    } catch (error) {
      if (!completed && error.operationId && !error.operationTerminal && waitForOperation) {
        try {
          const operation = await waitForOperation({ operation_id: error.operationId });
          await resumeConfirmationOperation(operation);
          return;
        } catch (_lookupError) { /* Check the durable confirmation fact below. */ }
      }
      await showConfirmationFailure(error, confirmation, completed);
      refreshRecords();
      await acknowledgeFailedOperation(error);
    }
    finally {
      state.confirmationInFlight = false;
      refreshControls();
    }
  }

  async function resumeConfirmationOperation(operation) {
    const confirmation = { turnId: operation.metadata?.turn_id, saveId: state.activeSave };
    let completed = false;
    state.confirmationInFlight = true;
    setMode("confirming");
    try {
      requireOperationSuccess(operation);
      completed = true;
      const resolvedUncertainty = state.uncertainConfirmation?.saveId === state.activeSave;
      state.uncertainConfirmation = null;
      if (resolvedUncertainty) clearError();
      await loadAll({ resumeOperation: false });
      await acknowledgeHandledOperation(operation.operation_id);
      showToast("本回合已保存");
      refreshRecordsAfterTurn();
      return true;
    } catch (error) {
      await showConfirmationFailure(error, confirmation, completed);
      refreshRecords();
      await acknowledgeFailedOperation(error, operation.operation_id);
      return false;
    } finally {
      state.confirmationInFlight = false;
      refreshControls();
    }
  }
  return { confirmTurn, resumeConfirmationOperation };
}
