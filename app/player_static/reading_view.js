import { closingPrompt, node, $ } from "./player_dom.js";
import { outcomeLabels } from "./roll_labels.js";
import { renderCardTokenFooter } from "./token_usage.js";
import { state, activePending, selectedVariant } from "./state.js";
import { request } from "./api.js";

export function createReadingView({
  appendHighlightedText,
  tokenUsage,
  getGenerationRun,
  getNavigation,
  showToast,
  isRefreshing,
  renderControls,
}) {
  const els = {
    story: $("story"),
    welcome: $("welcome"),
    history: $("history"),
    activePlayerAction: $("activePlayerAction"),
    streamingCard: $("streamingCard"),
    pendingCard: $("pendingCard"),
    turnNavigator: $("turnNavigator"),
    turnNavigatorList: $("turnNavigatorList"),
    turnNavigatorLatest: $("turnNavigatorLatest"),
  };

  let historyLoadPromise = null;

  let historyLoadSaveName = null;

  let navigationRenderSignature = "";

  let navigationObserver = null;

  let navigationObservedAnchors = [];
  let navigationObservedKey = null;

  let navigationActiveKey = null;

  let navigationButtons = new Map();

  let navigationJumpSequence = 0;

  let pinnedNavigationKey = null;

  let navigationSettleTimer = 0;

  let navigationScrollEndHandler = null;

  const HISTORY_PAGE_SIZE = 5;

  const HISTORY_NAVIGATION_LOAD_SIZE = 20;

  const sceneResolutions = new WeakMap();

  function renderTurn(turn, { showClosing = false } = {}) {
    const wrap = node("section", "turn");
    wrap.dataset.turnIndex = String(turn.turn_index);
    const defaultActionText = Number(turn.turn_index) === 0 ? "故事从这里开始" : "继续故事";
    wrap.appendChild(buildPlayerAction(turn.user_input || defaultActionText, turn.turn_index));
    const card = node("article", "narrative-card");
    card.appendChild(appendHighlightedText(node("div", "scene-text"), turn.scene_text));
    const question = showClosing && closingPrompt(turn);
    if (question) {
      card.appendChild(node("div", "closing-prompt", question));
    }
    const usageData = turn.token_usage || tokenUsage.turnUsageStore.get(String(turn.turn_index)) || tokenUsage.turnUsageStore.get(String(turn.turn_id));
    card.appendChild(buildSceneInformation(turn.player_resolution, usageData));
    wrap.appendChild(card);
    return wrap;
  }

  function buildSceneInformation(resolution, usageData) {
    const information = node("section", "scene-information");
    information.setAttribute("aria-label", "回合信息");
    sceneResolutions.set(information, resolution);
    const panel = renderPlayerResolution(resolution);
    if (panel) information.appendChild(panel);
    const usage = renderCardTokenFooter(usageData, { visible: tokenUsage.isVisible(), detailButtons: true });
    if (usage) information.appendChild(usage);
    return information;
  }

  function refreshPlayerResolutions() {
    const anchor = [...els.story.querySelectorAll(".scene-text, .scene-editor")].find((element) => {
      const rect = element.getBoundingClientRect();
      return rect.bottom > 64 && rect.top < window.innerHeight;
    });
    const top = anchor?.getBoundingClientRect().top;
    for (const information of els.story.querySelectorAll(".scene-information")) {
      const previous = information.querySelector(".resolution-panel");
      const next = renderPlayerResolution(sceneResolutions.get(information));
      if (previous) {
        if (next) previous.replaceWith(next);
        else previous.remove();
      } else if (next) information.prepend(next);
    }
    if (anchor) window.scrollBy({ top: anchor.getBoundingClientRect().top - top, behavior: "instant" });
  }

  function renderPlayerResolution(resolution) {
    const mode = state.playerState?.dice_display || "outcome";
    const actions = (resolution?.actions || []).filter(hasVisibleRoll);
    if (mode === "hidden" || !actions.length) return null;
    const panel = node("div", "information-row resolution-panel");
    const list = node("div", "resolution-list");
    panel.append(node("div", "information-label", "行动判定"), list);
    actions.forEach((action) => {
      const row = node("div", `resolution-row resolution-${action.outcome_band || "success"}`);
      const heading = node("div", "resolution-heading");
      heading.append(
        node("strong", "resolution-outcome resolution-seal-badge", outcomeLabels[action.outcome_band] || "已判定"),
        node("span", "resolution-action", action.action_text || "本次行动"),
      );
      row.appendChild(heading);
      if (mode === "full") row.appendChild(renderRollDetail(action));
      list.appendChild(row);
    });
    return panel;
  }

  function hasVisibleRoll(action) {
    return action?.resolution_source === "roll"
      && Array.isArray(action.raw_values)
      && action.raw_values.length > 0;
  }

  function renderRollDetail(action) {
    const values = action.raw_values || [];
    const keptValue = values.length ? Math.max(...values.map(Number)) : null;
    const modifier = Number(action.modifier_total || 0);
    const finalValue = action.final_value == null ? "未记录" : action.final_value;
    const sides = action.dice_sides == null ? "未记录" : action.dice_sides;
    const detail = node("div", "resolution-detail");
    const diceRow = node("div", "resolution-detail-row");
    const diceLabel = values.length === 1 ? "单骰判定" : values.length === 2 ? "双骰取高"
      : values.length === 3 ? "三骰取高" : values.length ? `${values.length}骰取高` : "骰点";
    const diceValues = node("div", "resolution-detail-values");
    values.forEach((value) => {
      const kept = Number(value) === keptValue;
      const chip = node("span", `dice-chip${kept ? " dice-kept" : ""}`, String(value));
      chip.setAttribute("aria-label", `${kept ? "采用骰点" : "原始骰点"} ${value}`);
      diceValues.appendChild(chip);
    });
    diceValues.appendChild(node("span", "dice-adopted", keptValue == null ? "未记录" : `采用 ${keptValue}`));
    diceRow.append(node("span", "resolution-detail-label", diceLabel), diceValues);

    const modifierRow = node("div", "resolution-detail-row");
    const modifierValues = node("div", "resolution-detail-values resolution-modifiers");
    const modifiers = action.modifiers || [];
    modifiers.forEach((item) => {
      const value = Number(item.value || 0);
      const tone = value > 0 ? "positive" : value < 0 ? "negative" : "neutral";
      modifierValues.appendChild(node("span", `resolution-modifier resolution-modifier-${tone}`, `${item.label} ${value > 0 ? "+" : ""}${value}`));
    });
    if (!modifiers.length) modifierValues.textContent = modifier === 0 ? "无额外修正" : "本次记录未包含修正明细";
    modifierRow.append(node("span", "resolution-detail-label", "修正"), modifierValues);

    const finalRow = node("div", "resolution-detail-row");
    const calculation = node("div", "resolution-calculation");
    const modText = modifier >= 0 ? `+ ${modifier}` : `− ${Math.abs(modifier)}`;
    if (keptValue != null) calculation.appendChild(document.createTextNode(`${keptValue} ${modText} = `));
    calculation.appendChild(node("strong", "resolution-final-value", `${finalValue} / ${sides}`));
    finalRow.append(node("span", "resolution-detail-label", "最终值"), calculation);
    detail.append(diceRow, modifierRow, finalRow);
    return detail;
  }

  function renderHistory() {
    els.history.replaceChildren();
    const history = state.playerState?.history || [];
    els.welcome.hidden = history.length > 0 || Boolean(activePending());
    const needsInit = Boolean(state.playerState?.needs_init);
    const welcomeTitle = els.welcome.querySelector("h1");
    const welcomeText = els.welcome.querySelector("h1 + p");
    if (welcomeTitle) welcomeTitle.textContent = needsInit ? "故事尚未启程" : "故事等待你的选择";
    if (welcomeText) {
      welcomeText.textContent = needsInit
        ? "初始化草稿会按当前存档保留，你可以随时返回继续。"
        : "这里没有预设答案。描述你想做的事，世界会记住已经发生的一切。";
    }
    const fragment = document.createDocumentFragment();
    history.forEach((turn, index) => fragment.appendChild(renderTurn(turn, {
      showClosing: index === history.length - 1 && !activePending(),
    })));
    els.history.appendChild(fragment);
  }

  function navigationEntries() {
    const confirmed = (state.playerState?.history_navigation || []).map((item) => ({
      key: `turn:${item.turn_index}`,
      turnIndex: Number(item.turn_index),
      label: Number(item.turn_index) === 0 ? "开场" : `回合${item.turn_index}`,
      excerpt: item.user_input_excerpt || "",
      status: "confirmed",
    }));
    const pending = activePending();
    const generationRun = getGenerationRun();
    if (pending) {
      const variant = selectedVariant() || pending.variants?.[0];
      const turnIndex = Number(variant?.turn_index ?? 0);
      const regenerating = state.mode === "generating" && Boolean(generationRun);
      confirmed.push({
        key: regenerating ? "streaming" : "pending",
        turnIndex,
        label: pending.kind === "opening" ? "开场" : `回合${turnIndex}`,
        excerpt: pending.user_input || "",
        status: state.mode === "confirming"
          ? "confirming"
          : regenerating
            ? "regenerating"
            : "pending",
      });
    } else if (state.mode === "generating" && generationRun) {
      const turnIndex = generationRun.turnIndex ?? nextGeneratedTurnIndex();
      confirmed.push({
        key: "streaming",
        turnIndex,
        label: turnIndex === null ? "正在生成" : `回合${turnIndex}`,
        excerpt: generationRun.userInput || "",
        status: "generating",
      });
    }
    return confirmed;
  }

  function navigationItemText(entry) {
    if (entry.status === "pending") return `${entry.label} · 待确认`;
    if (entry.status === "confirming") return `${entry.label} · 正在确认`;
    if (entry.status === "regenerating") return `${entry.label} · 正在生成新版本`;
    if (entry.status === "generating") return `${entry.label} · 正在生成`;
    return entry.label;
  }

  function renderTurnNavigator() {
    if (!els.turnNavigator || !els.turnNavigatorList) return;
    const entries = navigationEntries();
    const signature = JSON.stringify(entries);
    els.turnNavigator.hidden = entries.length === 0;
    if (signature === navigationRenderSignature) {
      refreshNavigationObserver();
      return;
    }
    const previousActiveKey = navigationActiveKey;
    navigationRenderSignature = signature;
    navigationButtons = new Map();
    navigationActiveKey = null;
    els.turnNavigatorList.replaceChildren();
    const fragment = document.createDocumentFragment();
    const totalEntries = entries.length;
    for (let i = 0; i < totalEntries; i++) {
      const entry = entries[i];
      const isOpening = entry.turnIndex === 0 || entry.label === "开场";
      const isLatest = i === totalEntries - 1;
      const isMultipleOfFive = entry.turnIndex !== null && entry.turnIndex > 0 && (entry.turnIndex % 5 === 0);
      const showLabel = isOpening || isLatest || isMultipleOfFive;

      const isMilestone = isOpening || isMultipleOfFive;
      const button = node("button", `turn-nav-item turn-nav-${entry.status}${showLabel ? " show-label" : ""}${isMilestone ? " turn-nav-milestone" : ""}`);
      button.type = "button";
      button.dataset.navKey = entry.key;
      if (entry.turnIndex !== null) button.dataset.turnIndex = String(entry.turnIndex);
      const text = navigationItemText(entry);
      button.setAttribute(
        "aria-label",
        entry.excerpt ? `${text}：${entry.excerpt}` : text,
      );
      button.title = entry.excerpt ? `${text}\n${entry.excerpt}` : text;
      button.append(
        node("span", "turn-nav-label", text),
        node("span", "turn-nav-dot"),
      );
      button.onclick = () => {
        if (entry.status === "confirmed") jumpToHistoryTurn(entry.turnIndex);
        else jumpToCurrentTurn(entry.key);
      };
      navigationButtons.set(entry.key, button);
      fragment.appendChild(button);
    }
    els.turnNavigatorList.appendChild(fragment);
    const targetActiveKey = (previousActiveKey && navigationButtons.has(previousActiveKey))
      ? previousActiveKey
      : (entries.length > 0 ? entries[entries.length - 1].key : null);
    if (targetActiveKey) {
      setNavigationActive(targetActiveKey);
    }
    refreshNavigationObserver({ force: true });
  }

  function visibleNavigationAnchors() {
    const anchors = [...els.history.querySelectorAll(".turn[data-turn-index]")].map(
      (element) => ({
        key: `turn:${element.dataset.turnIndex}`,
        element,
      }),
    );
    if (!els.streamingCard.hidden) {
      anchors.push({ key: "streaming", element: els.activePlayerAction.hidden ? els.streamingCard : els.activePlayerAction });
    } else if (!els.pendingCard.hidden) {
      anchors.push({ key: "pending", element: els.activePlayerAction.hidden ? els.pendingCard : els.activePlayerAction });
    }
    return anchors;
  }

  function setNavigationActive(key) {
    const nextKey = pinnedNavigationKey || key;
    if (!nextKey || navigationActiveKey === nextKey) return;
    const previous = navigationButtons.get(navigationActiveKey);
    if (previous) {
      previous.classList.remove("active");
      previous.removeAttribute("aria-current");
    }
    const next = navigationButtons.get(nextKey);
    navigationActiveKey = nextKey;
    if (!next) return;
    next.classList.add("active");
    next.setAttribute("aria-current", "step");
    if (getNavigation().isReading()) next.scrollIntoView({ block: "nearest", behavior: "auto" });
  }

  function navigationKeyAtReadingLine(anchors) {
    if (!anchors.length) return null;
    const readingLine = Math.min(
      Math.max(0, window.innerHeight - 1),
      Math.max(82, window.innerHeight * 0.3),
    );
    let active = anchors[0];
    for (const candidate of anchors) {
      if (candidate.element.getBoundingClientRect().top <= readingLine) {
        active = candidate;
      } else {
        break;
      }
    }
    return active.key;
  }

  function sameNavigationAnchors(left, right) {
    return left.length === right.length && left.every(
      (anchor, index) => (
        anchor.key === right[index].key
        && anchor.element === right[index].element
      ),
    );
  }

  function refreshNavigationObserver({ force = false } = {}) {
    if (!getNavigation().isReading() || !els.turnNavigator || els.turnNavigator.hidden) {
      navigationObserver?.disconnect();
      navigationObserver = null;
      navigationObservedAnchors = [];
      return;
    }
    const anchors = visibleNavigationAnchors();
    if (!force && sameNavigationAnchors(anchors, navigationObservedAnchors)) {
      setNavigationActive(navigationObservedKey);
      return;
    }
    navigationObserver?.disconnect();
    navigationObserver = null;
    navigationObservedAnchors = anchors;
    navigationObservedKey = navigationKeyAtReadingLine(anchors);
    setNavigationActive(navigationObservedKey);
    if (!anchors.length) return;

    const readingLine = Math.min(
      Math.max(0, window.innerHeight - 1),
      Math.max(82, Math.round(window.innerHeight * 0.3)),
    );
    const lowerMargin = Math.max(0, window.innerHeight - readingLine - 1);
    const intersecting = new Set();
    const observer = new IntersectionObserver((entries) => {
      if (navigationObserver !== observer) return;
      for (const entry of entries) {
        const key = entry.target.dataset.navigationAnchorKey;
        if (entry.isIntersecting) intersecting.add(key);
        else intersecting.delete(key);
      }
      const active = navigationObservedAnchors.find(
        (anchor) => intersecting.has(anchor.key),
      );
      if (!active) return;
      navigationObservedKey = active.key;
      setNavigationActive(active.key);
    }, {
      root: null,
      rootMargin: `-${readingLine}px 0px -${lowerMargin}px 0px`,
      threshold: 0,
    });
    navigationObserver = observer;
    for (const anchor of anchors) {
      anchor.element.dataset.navigationAnchorKey = anchor.key;
      navigationObserver.observe(anchor.element);
    }
  }

  function cancelNavigationSettlement() {
    window.clearTimeout(navigationSettleTimer);
    navigationSettleTimer = 0;
    if (navigationScrollEndHandler) {
      window.removeEventListener("scrollend", navigationScrollEndHandler);
      navigationScrollEndHandler = null;
    }
  }

  function settleNavigationTarget(key) {
    if (pinnedNavigationKey !== key) return;
    cancelNavigationSettlement();
    pinnedNavigationKey = null;
    setNavigationActive(navigationObservedKey);
  }

  function scrollToNavigationTarget(element, key) {
    if (!getNavigation().isReading()) return;
    cancelNavigationSettlement();
    pinnedNavigationKey = key;
    if ("onscrollend" in window) {
      navigationScrollEndHandler = () => settleNavigationTarget(key);
      window.addEventListener("scrollend", navigationScrollEndHandler, { once: true });
    }
    navigationSettleTimer = window.setTimeout(
      () => settleNavigationTarget(key),
      2000,
    );
    element.scrollIntoView({ block: "start", behavior: "smooth" });
    setNavigationActive(key);
  }

  async function jumpToHistoryTurn(turnIndex) {
    if (!getNavigation().isReading()) return;
    const jumpSequence = ++navigationJumpSequence;
    let target = els.history.querySelector(`[data-turn-index="${turnIndex}"]`);
    while (!target) {
      const history = state.playerState?.history || [];
      const pagination = state.playerState?.history_pagination || {};
      const oldestTurn = Number(history[0]?.turn_index);
      if (
        !pagination.has_more
        || !Number.isFinite(oldestTurn)
        || oldestTurn <= turnIndex
      ) {
        break;
      }
      const limit = Math.min(
        HISTORY_NAVIGATION_LOAD_SIZE,
        Math.max(1, oldestTurn - turnIndex),
      );
      const loaded = await loadEarlierHistory({ force: true, limit });
      if (jumpSequence !== navigationJumpSequence) return;
      if (!loaded) break;
      target = els.history.querySelector(`[data-turn-index="${turnIndex}"]`);
    }
    if (jumpSequence !== navigationJumpSequence) return;
    if (!target) {
      showToast(`第 ${turnIndex} 回合暂时无法载入`);
      return;
    }
    scrollToNavigationTarget(target, `turn:${turnIndex}`);
  }

  function jumpToCurrentTurn(key) {
    ++navigationJumpSequence;
    const target = key === "streaming" ? els.streamingCard : els.pendingCard;
    if (!target.hidden) scrollToNavigationTarget(els.activePlayerAction.hidden ? target : els.activePlayerAction, key);
  }

  function jumpToLatestTurn() {
    ++navigationJumpSequence;
    const pending = activePending();
    if (state.mode === "generating" && !els.streamingCard.hidden) {
      jumpToCurrentTurn("streaming");
      return;
    }
    if (pending && !els.pendingCard.hidden) {
      jumpToCurrentTurn("pending");
      return;
    }
    const turns = els.history.querySelectorAll(".turn[data-turn-index]");
    const latest = turns[turns.length - 1];
    if (latest) scrollToNavigationTarget(latest, `turn:${latest.dataset.turnIndex}`);
  }

  function buildPlayerAction(text, turnIndex) {
    const group = node("div", "turn-action");
    const label = turnIndex === 0 ? "开场"
      : Number.isInteger(turnIndex) && turnIndex > 0 ? `第 ${turnIndex} 回合` : "正在生成";
    group.append(node("div", "turn-label", label), node("div", "player-action", text));
    return group;
  }

  async function loadEarlierHistory({
    force = false,
    limit = HISTORY_PAGE_SIZE,
  } = {}) {
    if (isRefreshing() || !getNavigation().isReading()) return 0;
    if (historyLoadPromise && historyLoadSaveName === state.activeSave) {
      return historyLoadPromise;
    }
    const pagination = state.playerState?.history_pagination || {};
    const history = state.playerState?.history || [];
    if (
      (!force && !state.historyPagingEnabled)
      || !pagination.has_more
      || !history.length
    ) {
      return 0;
    }

    const loadPromise = (async () => {
      state.historyLoading = true;
      const saveName = state.activeSave;
      try {
        const page = await request(
          `/api/player/history?before_turn=${encodeURIComponent(history[0].turn_index)}&limit=${encodeURIComponent(limit)}`,
        );
        if (saveName !== state.activeSave) return 0;
        const knownHighlights = state.playerState.highlights || [];
        const seenHighlights = new Set(knownHighlights.map((item) => item.surface.toLocaleLowerCase()));
        for (const item of page.highlights || []) {
          const key = item.surface.toLocaleLowerCase();
          if (!seenHighlights.has(key)) {
            knownHighlights.push(item);
            seenHighlights.add(key);
          }
        }
        state.playerState.highlights = knownHighlights;
        const earlier = page.history || [];
        let insertedCount = 0;
        if (earlier.length) {
          const knownTurnIndexes = new Set(
            state.playerState.history.map((turn) => Number(turn.turn_index)),
          );
          const uniqueEarlier = earlier.filter(
            (turn) => !knownTurnIndexes.has(Number(turn.turn_index)),
          );
          insertedCount = uniqueEarlier.length;
          state.playerState.history = [...uniqueEarlier, ...state.playerState.history];
          const fragment = document.createDocumentFragment();
          uniqueEarlier.forEach((turn) => fragment.appendChild(renderTurn(turn)));
          const anchor = els.history.firstElementChild;
          const previousTop = anchor?.getBoundingClientRect().top;
          els.history.prepend(fragment);
          if (getNavigation().isReading() && anchor) window.scrollBy({ top: anchor.getBoundingClientRect().top - previousTop, behavior: "instant" });
        }
        state.playerState.history_pagination = page.pagination || { has_more: false };
        refreshNavigationObserver({ force: true });
        return insertedCount;
      } catch (error) {
        showToast(error.message || "更早的故事暂时无法载入");
        return 0;
      }
    })();
    historyLoadPromise = loadPromise;
    historyLoadSaveName = state.activeSave;
    try {
      return await loadPromise;
    } finally {
      if (historyLoadPromise === loadPromise) {
        historyLoadPromise = null;
        historyLoadSaveName = null;
        state.historyLoading = false;
        renderControls({ updateNavigation: false });
      }
    }
  }

  function nextGeneratedTurnIndex() {
    const entries = state.playerState?.history_navigation || [];
    const maxTurn = entries.reduce(
      (current, entry) => Math.max(current, Number(entry.turn_index ?? -1)),
      -1,
    );
    return maxTurn >= 0 ? maxTurn + 1 : null;
  }

  function scrollToBottom(mode = "smooth", onSettled = null) {
    const visit = getNavigation().revision;
    const canScroll = () => getNavigation().isReading() && visit === getNavigation().revision;
    const behavior = mode === "smooth" ? "smooth" : "auto";
    const move = () => {
      if (!canScroll()) return;
      window.scrollTo({ top: document.documentElement.scrollHeight, behavior });
    };
    window.requestAnimationFrame(() => {
      move();
      if (mode === "instant") {
        window.requestAnimationFrame(() => { move(); onSettled?.(); });
      } else {
        window.setTimeout(() => onSettled?.(), 450);
      }
    });
  }

  function resetNavigation() {
    ++navigationJumpSequence;
    cancelNavigationSettlement();
    pinnedNavigationKey = null;
  }

  function bind() {
    els.turnNavigatorLatest.onclick = jumpToLatestTurn;
    window.addEventListener("scroll", () => {
      if (window.scrollY <= 220) loadEarlierHistory();
    }, { passive: true });
    window.addEventListener("resize", () => {
      refreshNavigationObserver({ force: true });
    }, { passive: true });
  }

  return {
    bind,
    buildPlayerAction,
    buildSceneInformation,
    jumpToHistoryTurn,
    nextGeneratedTurnIndex,
    refreshNavigationObserver,
    refreshPlayerResolutions,
    renderHistory,
    renderTurnNavigator,
    resetNavigation,
    scrollToBottom,
  };
}
