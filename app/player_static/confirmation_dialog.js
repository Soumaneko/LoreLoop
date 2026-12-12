import { $ } from "./player_dom.js";

export function showConfirmModal({
  title = "请确认操作",
  message = "是否确定继续执行此操作？",
  eyebrow = "CONFIRMATION",
  confirmText = "确定",
  cancelText = "取消",
  isDanger = false,
  cancelResult = false,
} = {}) {
  const els = {
    codexConfirmDialog: $("codexConfirmDialog"),
    codexConfirmEyebrow: $("codexConfirmEyebrow"),
    codexConfirmTitle: $("codexConfirmTitle"),
    codexConfirmMessage: $("codexConfirmMessage"),
    codexConfirmCancelBtn: $("codexConfirmCancelBtn"),
    codexConfirmOkBtn: $("codexConfirmOkBtn"),
  };
  if (els.codexConfirmDialog?.open) return Promise.resolve(false);
  return new Promise((resolve) => {
    if (!els.codexConfirmDialog) {
      resolve(window.confirm(message));
      return;
    }
    if (els.codexConfirmEyebrow) els.codexConfirmEyebrow.textContent = eyebrow;
    if (els.codexConfirmTitle) els.codexConfirmTitle.textContent = title;
    if (els.codexConfirmMessage) els.codexConfirmMessage.textContent = message;
    if (els.codexConfirmCancelBtn) els.codexConfirmCancelBtn.textContent = cancelText;

    const okBtn = els.codexConfirmOkBtn;
    if (okBtn) {
      okBtn.hidden = confirmText === null;
      okBtn.textContent = confirmText ?? "";
      okBtn.classList.toggle("danger-confirm", isDanger);
      okBtn.classList.toggle("primary-action", !isDanger);
    }

    function cleanup() {
      els.codexConfirmDialog.close();
      els.codexConfirmCancelBtn.removeEventListener("click", onCancel);
      els.codexConfirmOkBtn.removeEventListener("click", onConfirm);
      els.codexConfirmDialog.removeEventListener("cancel", onCancel);
      els.codexConfirmDialog.removeEventListener("click", onBackdrop);
    }

    function onConfirm(e) {
      if (e) e.preventDefault();
      cleanup();
      resolve(true);
    }

    function onCancel(e) {
      if (e) e.preventDefault();
      cleanup();
      resolve(e?.currentTarget === els.codexConfirmCancelBtn ? cancelResult : false);
    }

    function onBackdrop(e) {
      if (e.target === els.codexConfirmDialog) {
        onCancel(e);
      }
    }

    els.codexConfirmCancelBtn.addEventListener("click", onCancel);
    els.codexConfirmOkBtn.addEventListener("click", onConfirm);
    els.codexConfirmDialog.addEventListener("cancel", onCancel);
    els.codexConfirmDialog.addEventListener("click", onBackdrop);

    els.codexConfirmDialog.showModal();
  });
}
