import { state } from "./state.js";
import { node, $ } from "./player_dom.js";

export function createCodexProfile({
  closeRecordsDrawer,
  closeLeftDrawer,
  jumpToHistoryTurn,
}) {
  const els = {
    story: $("story"),
    codexDialog: $("codexDialog"),
    codexTitle: $("codexTitle"),
    codexContent: $("codexContent"),
    codexFooter: $("codexFooter"),
    closeCodexBtn: $("closeCodexBtn"),
  };

  let highlightCacheSignature = "";

  let highlightCache = null;

  let highlightCacheSource = null;

  const highlightProfiles = new WeakMap();

  let highlightPointerState = null;

  function escapeRegExp(value) {
    return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  }

  function currentHighlightMatcher() {
    const highlights = state.playerState?.highlights || [];
    const signature = highlights
      .map((item) => `${item.kind || ""}\0${item.surface || ""}`)
      .join("\u0001");
    if (
      highlightCache
      && highlights === highlightCacheSource
      && signature === highlightCacheSignature
    ) {
      return highlightCache;
    }
    const terms = [...highlights].sort((a, b) => b.surface.length - a.surface.length);
    const lookup = new Map(terms.map((item) => [item.surface.toLocaleLowerCase(), item]));
    const pattern = terms.map((item) => escapeRegExp(item.surface)).join("|");
    highlightCacheSignature = signature;
    highlightCacheSource = highlights;
    highlightCache = {
      lookup,
      pattern,
    };
    return highlightCache;
  }

  function appendHighlightedText(element, text) {
    const { lookup, pattern } = currentHighlightMatcher();
    if (!text || !pattern) {
      element.textContent = text || "";
      return element;
    }
    const matcher = new RegExp(pattern, "giu");
    let cursor = 0;
    for (const match of text.matchAll(matcher)) {
      const start = match.index ?? 0;
      if (start > cursor) element.appendChild(document.createTextNode(text.slice(cursor, start)));
      const value = match[0];
      const highlight = lookup.get(value.toLocaleLowerCase());
      const mark = node("mark", `story-highlight story-highlight-${highlight?.kind || "npc"}`, value);
      if (highlight?.profile) {
        mark.classList.add("story-highlight-clickable");
        mark.tabIndex = 0;
        mark.setAttribute("role", "button");
        mark.setAttribute("aria-label", `查看${value}的典籍条目`);
        highlightProfiles.set(mark, highlight.profile);
      }
      element.appendChild(mark);
      cursor = start + value.length;
    }
    if (cursor < text.length) element.appendChild(document.createTextNode(text.slice(cursor)));
    return element;
  }

  function highlightedTarget(event) {
    return event.target.closest?.(".story-highlight-clickable") || null;
  }

  function handleHighlightPointerDown(event) {
    const target = highlightedTarget(event);
    if (!target) return;
    highlightPointerState = {
      target,
      startX: event.clientX,
      startY: event.clientY,
      dragging: false,
    };
    if (event.detail > 1) event.preventDefault();
  }

  function handleHighlightPointerMove(event) {
    const pointer = highlightPointerState;
    if (!pointer || pointer.target !== highlightedTarget(event)) return;
    if (Math.hypot(
      event.clientX - pointer.startX,
      event.clientY - pointer.startY,
    ) > 4) {
      pointer.dragging = true;
    }
  }

  function handleHighlightClick(event) {
    const target = highlightedTarget(event);
    const profile = target && highlightProfiles.get(target);
    if (!target || !profile) return;
    const dragged = highlightPointerState?.target === target
      && highlightPointerState.dragging;
    highlightPointerState = null;
    if (dragged) return;
    event.preventDefault();
    window.getSelection()?.removeAllRanges();
    openCodexProfile(profile, target);
  }

  function handleHighlightKeydown(event) {
    if (!["Enter", " "].includes(event.key)) return;
    const target = highlightedTarget(event);
    const profile = target && highlightProfiles.get(target);
    if (!target || !profile) return;
    event.preventDefault();
    openCodexProfile(profile, target);
  }

  let activeCodexProfile = null;

  let activeCodexTrigger = null;

  function closeCodexProfile({ restoreFocus = true } = {}) {
    const trigger = activeCodexTrigger;
    if (els.codexDialog && els.codexDialog.open) {
      els.codexDialog.close();
      els.codexDialog.classList.remove("is-floating");
      els.codexDialog.style.top = "";
      els.codexDialog.style.left = "";
      if (els.codexFooter) {
        els.codexFooter.hidden = true;
        els.codexFooter.replaceChildren();
      }
      activeCodexProfile = null;
      activeCodexTrigger = null;
      document.removeEventListener("pointerdown", handleCodexOutsideClick);
      document.removeEventListener("keydown", handleCodexKeydown);
      if (restoreFocus && trigger?.isConnected) trigger.focus({ preventScroll: true });
    }
  }

  function handleCodexOutsideClick(event) {
    if (isDraggingCodex) return;
    if (els.codexDialog && els.codexDialog.open) {
      if (event.target === els.codexDialog) {
        const rect = els.codexDialog.getBoundingClientRect();
        const isInContent = (
          rect.top <= event.clientY && event.clientY <= rect.top + rect.height &&
          rect.left <= event.clientX && event.clientX <= rect.left + rect.width
        );
        if (!isInContent) {
          closeCodexProfile({ restoreFocus: false });
          return;
        }
      }
      if (!els.codexDialog.contains(event.target) && !event.target.closest(".story-highlight") && !event.target.closest(".codex-participant-chip")) {
        closeCodexProfile({ restoreFocus: false });
      }
    }
  }

  function handleCodexKeydown(event) {
    if (event.key === "Escape") {
      event.preventDefault();
      closeCodexProfile();
    }
  }

  function positionCodexPopover(triggerElement, keepCurrentPosition = false) {
    if (!els.codexDialog || !els.codexDialog.open) return;

    if (window.innerWidth < 640) {
      if (els.codexDialog.classList.contains("is-floating")) {
        els.codexDialog.close();
        els.codexDialog.classList.remove("is-floating");
        els.codexDialog.showModal();
      }
      els.codexDialog.style.position = "";
      els.codexDialog.style.top = "";
      els.codexDialog.style.left = "";
      els.codexDialog.style.margin = "";
      els.codexDialog.style.width = "";
      return;
    }

    if (!els.codexDialog.classList.contains("is-floating")) {
      els.codexDialog.close();
      els.codexDialog.classList.add("is-floating");
      els.codexDialog.show();
    }

    const dialogWidth = Math.min(470, window.innerWidth - 24);
    els.codexDialog.style.width = `${dialogWidth}px`;
    const popoverHeight = els.codexDialog.offsetHeight || 220;

    const triggerRect = triggerElement ? triggerElement.getBoundingClientRect() : null;
    const isTriggerVisible = triggerRect && triggerRect.bottom > 0 && triggerRect.top < window.innerHeight;

    let left = 16;
    let top = 80;

    if (keepCurrentPosition || !isTriggerVisible) {
      const curTop = parseFloat(els.codexDialog.style.top) || (window.innerHeight / 2 - popoverHeight / 2);
      const curLeft = parseFloat(els.codexDialog.style.left) || 16;

      top = Math.max(16, Math.min(curTop, window.innerHeight - popoverHeight - 16));
      left = Math.max(12, Math.min(curLeft, window.innerWidth - dialogWidth - 12));
    } else {
      left = triggerRect.left + triggerRect.width / 2 - dialogWidth / 2;
      left = Math.max(12, Math.min(left, window.innerWidth - dialogWidth - 12));

      top = triggerRect.bottom + 10;
      if (top + popoverHeight > window.innerHeight - 16) {
        top = Math.max(16, triggerRect.top - popoverHeight - 10);
        if (top < 16 || top + popoverHeight > window.innerHeight - 16) {
          top = Math.max(16, window.innerHeight - popoverHeight - 16);
        }
      }
      top = Math.max(16, Math.min(top, window.innerHeight - popoverHeight - 16));
    }

    els.codexDialog.style.position = "fixed";
    els.codexDialog.style.top = `${top}px`;
    els.codexDialog.style.left = `${left}px`;
    els.codexDialog.style.margin = "0";
    els.codexDialog.style.width = `${dialogWidth}px`;
  }

  function presentCodexDialog(triggerElement) {
    if (triggerElement && window.innerWidth >= 640) {
      els.codexDialog.classList.add("is-floating");
      if (!els.codexDialog.open) els.codexDialog.show();
      positionCodexPopover(triggerElement);
    } else {
      els.codexDialog.classList.remove("is-floating");
      els.codexDialog.style.position = "";
      els.codexDialog.style.top = "";
      els.codexDialog.style.left = "";
      els.codexDialog.style.margin = "";
      els.codexDialog.style.width = "";
      if (!els.codexDialog.open) els.codexDialog.showModal();
    }

    document.addEventListener("pointerdown", handleCodexOutsideClick);
    document.addEventListener("keydown", handleCodexKeydown);
  }

  const SETTING_KIND_LABELS = {
    faction: "势力",
    location: "地点",
    item: "物品",
    lore: "知识",
  };

  function buildCodexDisclosure(label) {
    const disclosure = node("span", "codex-disclosure");
    disclosure.appendChild(node("span", "codex-disclosure-label", label));
    const arrow = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    arrow.setAttribute("viewBox", "0 0 24 24");
    arrow.setAttribute("aria-hidden", "true");
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", "m6 9 6 6 6-6");
    arrow.appendChild(path);
    disclosure.appendChild(arrow);
    return disclosure;
  }

  function appendCodexField(parent, label, value) {
    if (value == null || value === "" || (Array.isArray(value) && !value.length)) return;
    const field = node("section", "codex-field");
    field.appendChild(node("span", "resource-label", label));
    if (Array.isArray(value)) {
      const list = node("ul", "codex-fact-list");
      value.forEach(item => list.appendChild(node("li", "", String(item))));
      field.appendChild(list);
    } else {
      field.appendChild(node("p", "", value));
    }
    parent.appendChild(field);
  }

  async function jumpFromCodex(turnIndex) {
    if (!await closeRecordsDrawer()) return;
    closeCodexProfile({ restoreFocus: false });
    closeLeftDrawer();
    await jumpToHistoryTurn(turnIndex);
  }

  function buildCodexOverview(profile) {
    const overview = node("div", "codex-overview");
    const setting = profile.kind === "setting";
    if (!setting) {
      appendCodexField(overview, "身份", profile.role);
      appendCodexField(overview, "所属", profile.faction);
    }
    if (!setting && profile.attitude_to_player) {
      const attitude = node("div", "codex-attitude");
      attitude.append(node("span", "resource-label", "对你的态度"), node("span", "", profile.attitude_to_player));
      overview.appendChild(attitude);
    }
    const recent = !setting && (profile.last_scene_summary || profile.last_scene_turn != null);
    const text = setting ? profile.summary : recent ? profile.last_scene_summary : profile.appearance;
    if (text || recent) {
      const summary = node("section", "codex-summary");
      const head = node("div", "codex-summary-head");
      head.appendChild(node("span", "resource-label", setting ? "概述" : recent ? "最近出场" : "外貌"));
      if (recent && profile.last_scene_turn != null) {
        const jump = node("button", "codex-turn-jump-btn", `第 ${profile.last_scene_turn} 回合`);
        jump.type = "button";
        jump.title = "当前档案中的最近出场，点击跳转";
        jump.onclick = () => jumpFromCodex(profile.last_scene_turn);
        head.appendChild(jump);
      }
      summary.appendChild(head);
      if (text) summary.appendChild(node("p", "codex-summary-text", text));
      overview.appendChild(summary);
    }
    return overview;
  }

  function buildCodexDetails(profile) {
    const details = node("div", "codex-details-panel");
    if (profile.kind === "setting") {
      details.classList.add("codex-setting-details");
      appendCodexField(details, "公开记载", profile.public_facts);
      return details;
    }
    appendCodexField(details, "最后出场地点", profile.last_known_location);
    appendCodexField(details, "特质", profile.personality_trait);
    appendCodexField(details, "别名", profile.aliases?.join("、"));
    if (profile.known_abilities?.length) {
      const abilities = node("section", "codex-detail-section");
      abilities.appendChild(node("h3", "", "已知能力"));
      const list = node("div", "codex-ability-list");
      profile.known_abilities.forEach(ability => {
        const item = node("div", "codex-ability-item");
        item.appendChild(node("span", "codex-ability-name", typeof ability === "string" ? ability : ability.name));
        if (ability.description) item.appendChild(node("span", "codex-ability-desc", ability.description));
        list.appendChild(item);
      });
      abilities.appendChild(list);
      details.appendChild(abilities);
    }
    if ((profile.last_scene_summary || profile.last_scene_turn != null) && profile.appearance) {
      const appearance = node("section", "codex-detail-section");
      appearance.append(node("h3", "", "外貌"), node("p", "", profile.appearance));
      details.appendChild(appearance);
    }
    return details;
  }

  function openCodexProfile(profile, triggerElement) {
    if (!profile) return;
    if (els.codexDialog.open && (activeCodexProfile === profile || (triggerElement && activeCodexTrigger === triggerElement))) {
      closeCodexProfile();
      return;
    }
    activeCodexProfile = profile;
    activeCodexTrigger = triggerElement || null;
    els.codexDialog.classList.remove("is-expanded");
    els.codexTitle.textContent = profile.name || "典籍条目";
    if (profile.kind === "setting") {
      const kindLabel = SETTING_KIND_LABELS[profile.setting_kind] || profile.setting_kind;
      if (kindLabel) els.codexTitle.appendChild(node("span", "codex-kind-label", kindLabel));
    }
    const overview = buildCodexOverview(profile);
    const details = buildCodexDetails(profile);
    details.id = "codexDetails";
    const canCollapse = overview.querySelector(".codex-summary") != null;
    details.hidden = canCollapse;
    els.codexContent.replaceChildren(overview);
    els.codexFooter.replaceChildren();
    els.codexFooter.hidden = true;
    if (details.childNodes.length) {
      els.codexContent.appendChild(details);
      if (canCollapse) {
        if (profile.kind === "setting") details.querySelector(".resource-label").remove();
        const toggle = node("button", "codex-toggle-more");
        toggle.append(
          node("span", "", profile.kind === "setting" ? `公开记载 · ${profile.public_facts.length} 条` : "人物详情"),
          buildCodexDisclosure("展开"),
        );
        toggle.type = "button";
        toggle.setAttribute("aria-expanded", "false");
        toggle.setAttribute("aria-controls", details.id);
        toggle.onclick = () => {
          details.hidden = !details.hidden;
          toggle.setAttribute("aria-expanded", String(!details.hidden));
          toggle.querySelector(".codex-disclosure-label").textContent = details.hidden ? "展开" : "收起";
          els.codexDialog.classList.toggle("is-expanded", !details.hidden);
          window.requestAnimationFrame(() => positionCodexPopover(triggerElement, true));
        };
        details.before(toggle);
      }
    } else if (!overview.childNodes.length) {
      els.codexContent.appendChild(node("p", "codex-empty", "暂无更多公开资料。"));
    }
    presentCodexDialog(triggerElement);
  }

  let isDraggingCodex = false;

  let codexDragStartX = 0;

  let codexDragStartY = 0;

  let codexDragInitialLeft = 0;

  let codexDragInitialTop = 0;

  function initCodexDrag() {
    const header = $("codexHeader") || els.codexDialog?.querySelector(".codex-modal-header");
    if (!header || !els.codexDialog) return;

    header.addEventListener("pointerdown", (e) => {
      if (e.target.closest("button, a, input, select, textarea")) return;
      if (e.button !== 0 || window.innerWidth < 640) return;

      isDraggingCodex = true;
      codexDragStartX = e.clientX;
      codexDragStartY = e.clientY;

      const rect = els.codexDialog.getBoundingClientRect();
      codexDragInitialLeft = rect.left;
      codexDragInitialTop = rect.top;

      header.setPointerCapture(e.pointerId);
      els.codexDialog.classList.add("is-dragging");
    });

    header.addEventListener("pointermove", (e) => {
      if (!isDraggingCodex) return;

      const deltaX = e.clientX - codexDragStartX;
      const deltaY = e.clientY - codexDragStartY;

      const dialogWidth = els.codexDialog.offsetWidth || 500;
      const dialogHeight = els.codexDialog.offsetHeight || 300;

      const rawLeft = codexDragInitialLeft + deltaX;
      const rawTop = codexDragInitialTop + deltaY;

      const clampedLeft = Math.max(8, Math.min(rawLeft, window.innerWidth - dialogWidth - 8));
      const clampedTop = Math.max(8, Math.min(rawTop, window.innerHeight - dialogHeight - 8));

      els.codexDialog.style.position = "fixed";
      els.codexDialog.style.left = `${clampedLeft}px`;
      els.codexDialog.style.top = `${clampedTop}px`;
      els.codexDialog.style.margin = "0";
    });

    const stopDrag = (e) => {
      if (!isDraggingCodex) return;
      isDraggingCodex = false;
      els.codexDialog.classList.remove("is-dragging");
      try {
        if (header.hasPointerCapture(e.pointerId)) {
          header.releasePointerCapture(e.pointerId);
        }
      } catch {}
    };

    header.addEventListener("pointerup", stopDrag);
    header.addEventListener("pointercancel", stopDrag);
  }



  function bind() {
    window.addEventListener("resize", () => {
      if (els.codexDialog && els.codexDialog.open && activeCodexTrigger) {
        positionCodexPopover(activeCodexTrigger);
      }
    });
    els.story.addEventListener("mousedown", handleHighlightPointerDown);
    els.story.addEventListener("mousemove", handleHighlightPointerMove);
    els.story.addEventListener("click", handleHighlightClick);
    els.story.addEventListener("keydown", handleHighlightKeydown);
    els.closeCodexBtn.onclick = closeCodexProfile;
    initCodexDrag();
  }

  return {
    bind,
    appendCodexField,
    appendHighlightedText,
    buildCodexDetails,
    buildCodexDisclosure,
    buildCodexOverview,
    closeCodexProfile,
    jumpFromCodex,
    openCodexProfile,
  };
}
