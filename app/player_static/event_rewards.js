import { request } from "./api.js";
import { $, node } from "./player_dom.js";
import { state } from "./state.js";

function rewardLabel(option) {
  return option.kind === "item" && option.quantity > 1
    ? `${option.item_name} ×${option.quantity}` : option.title;
}

export function createEventRewards({
  setPlayerWriteBusy, renderControls, showConfirmModal, showToast, refreshResources, isReading,
}) {
  const panel = $("rewardPanel");
  const launch = $("openRewardBtn");
  const dialog = $("rewardDialog");
  const title = $("rewardTitle");
  const hint = $("rewardHint");
  const body = $("rewardBody");
  const error = $("rewardError");
  const close = $("rewardClose");
  const review = $("rewardReview");
  const skip = $("rewardSkip");
  const accept = $("rewardAccept");
  let offer = null;
  let saveId = null;
  let saving = false;
  let received = false;

  function selected() {
    return body.querySelector("input:checked")?.value;
  }

  function updateButtons() {
    close.disabled = review.disabled = skip.disabled = saving;
    accept.disabled = saving || (!received && !selected());
    accept.textContent = saving ? "正在保存…" : received ? "继续冒险" : "确认领取";
    body.inert = saving;
  }

  function prepare(next) {
    offer = next;
    saveId = state.activeSave;
    received = false;
    error.hidden = true;
    skip.hidden = review.hidden = false;
    $("rewardEvent").textContent = `${offer.event_title} · 尾声`;
    hint.textContent = "任选一份带走。关闭后，可从页面底部回来继续挑选。";
    const choices = node("div", "reward-choices");
    choices.setAttribute("role", "radiogroup");
    choices.setAttribute("aria-label", "选择一份奖励");
    for (const option of offer.options) {
      const row = node("label", "reward-choice");
      const radio = node("input");
      radio.type = "radio";
      radio.name = "eventReward";
      radio.value = option.option_id;
      const copy = node("span", "reward-copy");
      copy.append(node("strong", "", rewardLabel(option)));
      if (option.description) copy.append(node("span", "reward-description", option.description));
      copy.append(node("span", "reward-origin", option.provenance));
      row.append(radio, copy);
      choices.append(row);
    }
    body.replaceChildren(choices);
    body.scrollTop = 0;
    updateButtons();
  }

  launch.onclick = () => {
    if (!offer || dialog.open || saving || !isReading()) return;
    dialog.showModal();
    body.querySelector("input:checked")?.focus();
  };

  function sync(context) {
    if (saving || (received && dialog.open)) return;
    const next = context.reward;
    panel.hidden = !next;
    $("actionComposer").hidden = Boolean(next);
    launch.disabled = context.busy || context.confirmationUncertain || !["idle", "error", "needs_model"].includes(context.mode);
    if (!next) {
      offer = null;
      if (dialog.open) dialog.close();
      return;
    }
    if (saveId === state.activeSave && offer?.offer_id === next.offer_id) return;
    if (dialog.open) dialog.close();
    $("rewardPanelTitle").textContent = next.event_title;
    prepare(next);
  }

  async function settle(optionId) {
    if (saving || !offer || launch.disabled) return;
    saving = true;
    setPlayerWriteBusy(true);
    error.hidden = true;
    updateButtons();
    renderControls();
    try {
      const result = await request("/api/player/event-rewards/choose", {
        method: "POST",
        body: JSON.stringify({ offer_id: offer.offer_id, option_id: optionId }),
      });
      const player = state.playerState;
      player.event_reward_offers = player.event_reward_offers.filter(o => o.offer_id !== result.offer_id);
      player.campaign.resources = result.resources;
      refreshResources();
      if (result.status === "skipped") {
        dialog.close();
        showToast("已放弃本次奖励");
        return;
      }
      received = true;
      skip.hidden = review.hidden = true;
      hint.textContent = `已获得 ${rewardLabel(result.chosen_option)}`;
      body.replaceChildren(node("p", "reward-epilogue scene-text", result.epilogue_text));
      body.scrollTop = 0;
      title.focus();
    } catch (err) {
      error.textContent = `${err.message} 可关闭窗口，刷新状态后再查看。`;
      error.hidden = false;
    } finally {
      saving = false;
      setPlayerWriteBusy(false);
      updateButtons();
      renderControls();
    }
  }

  body.onchange = updateButtons;
  close.onclick = review.onclick = () => dialog.close();
  dialog.oncancel = event => { if (saving) event.preventDefault(); };
  dialog.onclick = event => {
    if (event.target === dialog && !saving) dialog.close();
  };
  dialog.onclose = () => {
    if (received || !state.playerState?.event_reward_offers?.length) {
      received = false;
      offer = null;
      renderControls();
    }
  };
  accept.onclick = () => {
    if (received) dialog.close();
    else if (selected()) return settle(selected());
  };
  skip.onclick = async () => {
    const current = offer;
    const confirmed = await showConfirmModal({
      eyebrow: "事件尾声", title: "放弃这次奖励？",
      message: "放弃后将无法再领取这三份奖励。", confirmText: "确认放弃",
      cancelText: "返回选择", isDanger: true,
    });
    if (confirmed && current === offer && dialog.open) settle(null);
  };

  return { sync };
}
