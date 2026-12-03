import {
  deleteUserOpeningPreset,
  downloadUserOpeningPreset,
  getUserOpeningPreset,
  listOpeningPresets,
  listUserOpeningPresets,
} from "./api.js";
import { presetSummaryCounts } from "./preset_draft.js";

function node(tag, className = "", text) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text !== undefined) el.textContent = text;
  return el;
}

function button(text, className, onClick) {
  const el = node("button", className, text);
  el.type = "button";
  el.onclick = onClick;
  return el;
}

function bindTablistArrows(tablist) {
  tablist.addEventListener("keydown", (event) => {
    if (event.key !== "ArrowRight" && event.key !== "ArrowLeft") return;
    const tabs = [...tablist.querySelectorAll('[role="tab"]')];
    const index = tabs.indexOf(document.activeElement);
    if (index === -1) return;
    event.preventDefault();
    const next = tabs[(index + (event.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length];
    next.focus();
    next.click();
  });
}

export function createPresetHub({
  canManage,
  onBusyChange,
  onStartPreset,
  onOpenEditor,
  showConfirm,
  showToast,
  reportError,
}) {
  const content = document.getElementById("presetHubContent");
  let activeSource = "builtin";
  let builtinPresets = null;
  let userPresets = null;
  let selectedBuiltinId = null;
  let selectedUserId = null;
  const userDetailCache = new Map();
  let detailLoadingId = null;
  let busy = false;
  let loadError = "";

  function setBusy(value) {
    busy = value;
    onBusyChange?.(value);
    refreshControls();
  }

  function invalidateUserPresets(selectId = null) {
    userPresets = null;
    userDetailCache.clear();
    if (selectId) {
      selectedUserId = selectId;
      activeSource = "user";
    }
  }

  async function ensureLoaded({ forceUser = false } = {}) {
    loadError = "";
    const tasks = [];
    if (builtinPresets === null) {
      tasks.push(
        listOpeningPresets().then((data) => {
          builtinPresets = data.presets || [];
          if (!selectedBuiltinId || !builtinPresets.some((p) => p.id === selectedBuiltinId)) {
            selectedBuiltinId = builtinPresets[0]?.id || null;
          }
        }),
      );
    }
    if (userPresets === null || forceUser) {
      tasks.push(
        listUserOpeningPresets().then((data) => {
          userPresets = data.presets || [];
          if (!selectedUserId || !userPresets.some((p) => p.id === selectedUserId)) {
            selectedUserId = userPresets[0]?.id || null;
          }
        }),
      );
    }
    if (!tasks.length) {
      render();
      if (activeSource === "user" && selectedUserId) void ensureUserDetail(selectedUserId);
      return;
    }
    render(true);
    try {
      await Promise.all(tasks);
    } catch (cause) {
      reportError?.(cause);
      loadError = cause?.message || "暂时无法读取预设，请稍后重试。";
    }
    render();
    if (activeSource === "user" && selectedUserId) {
      void ensureUserDetail(selectedUserId);
    }
  }

  async function ensureUserDetail(presetId) {
    if (!presetId || userDetailCache.has(presetId) || detailLoadingId === presetId) return;
    detailLoadingId = presetId;
    render();
    try {
      const data = await getUserOpeningPreset(presetId);
      userDetailCache.set(presetId, data.published || data.preset);
    } catch (cause) {
      reportError?.(cause);
      userDetailCache.set(presetId, { _error: cause?.message || "读取预设详情失败。" });
    } finally {
      if (detailLoadingId === presetId) detailLoadingId = null;
      render();
    }
  }

  async function handleExport(presetId) {
    if (busy || !presetId) return;
    setBusy(true);
    try {
      const file = await downloadUserOpeningPreset(presetId);
      const url = URL.createObjectURL(file.blob);
      const link = node("a");
      link.href = url;
      link.download = file.filename;
      document.body.append(link);
      link.click();
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 0);
      showToast("预设 JSON 已导出");
    } catch (cause) {
      reportError?.(cause);
      showToast(cause?.message || "导出预设失败");
    } finally {
      setBusy(false);
    }
  }

  async function handleDelete(item) {
    if (busy || !canManage()) return;
    const confirmed = await showConfirm({
      title: "删除这套预设？",
      message: `将永久删除“${item.name}”。基于这套预设已创建的存档不会受影响。`,
      confirmText: "永久删除",
      isDanger: true,
    });
    if (!confirmed || busy || !canManage()) return;
    setBusy(true);
    try {
      await deleteUserOpeningPreset(item.id);
      userDetailCache.delete(item.id);
      userPresets = (userPresets || []).filter((p) => p.id !== item.id);
      selectedUserId = userPresets[0]?.id || null;
      showToast("预设已删除");
      render();
      if (selectedUserId) void ensureUserDetail(selectedUserId);
    } catch (cause) {
      reportError?.(cause);
      showToast(cause?.message || "删除预设失败");
    } finally {
      setBusy(false);
    }
  }

  function renderBuiltinPanel() {
    const panel = node("div", "journey-preset-layout preset-hub-layout");
    panel.setAttribute("role", "tabpanel");
    if (!builtinPresets?.length) {
      panel.append(node("p", "journey-help", "目前没有可用的内置开局。"));
      return panel;
    }
    const selected = builtinPresets.find((p) => p.id === selectedBuiltinId) || builtinPresets[0];
    selectedBuiltinId = selected.id;

    const list = node("div", "journey-preset-list");
    list.setAttribute("role", "listbox");
    list.setAttribute("aria-label", "内置开局列表");
    for (const preset of builtinPresets) {
      const option = button("", "journey-preset-option", () => {
        selectedBuiltinId = preset.id;
        render();
      });
      option.setAttribute("aria-selected", String(preset.id === selected.id));
      option.append(node("span", "", preset.genre), node("strong", "", preset.name));
      list.append(option);
    }

    const detail = node("article", "journey-preset-detail preset-hub-detail");
    const head = node("div", "preset-detail-head");
    head.append(node("div", "preset-kicker", presetGenreLine(selected)));
    detail.append(
      head,
      node("h2", "", selected.name),
      node("p", "preset-lead", selected.world),
    );
    const roleBlock = node("div", "preset-role-block");
    roleBlock.append(
      node("span", "preset-section-label", "你的角色"),
      node("p", "", selected.character),
    );
    detail.append(roleBlock, node("p", "journey-preset-experience", selected.experience));

    const opening = node("details", "journey-preset-opening");
    opening.append(node("summary", "", "开场试读"));
    for (const paragraph of String(selected.opening || "").split(/\n\s*\n/)) {
      if (paragraph.trim()) opening.append(node("p", "", paragraph));
    }
    detail.append(opening);

    const footer = node("div", "journey-preset-footer");
    const start = button("开始游玩", "primary-action", () => {
      if (busy || !canManage()) return;
      onStartPreset({ preset_id: selected.id });
    });
    start.dataset.presetWrite = "";
    footer.append(start);
    detail.append(footer);

    panel.append(list, detail);
    return panel;
  }

  function presetGenreLine(preset) {
    return preset.genre || "内置开局";
  }

  function renderUserPanel() {
    const panel = node("div", "journey-preset-layout preset-hub-layout");
    panel.setAttribute("role", "tabpanel");
    if (!userPresets?.length) {
      const empty = node("div", "preset-empty");
      empty.append(
        node("h2", "", "还没有自定义预设"),
        node("p", "", "你可以自由编排世界设定、人物与事件，保存后随时创建新存档。"),
      );
      const actions = node("div", "journey-heading-actions");
      const createBtn = button("＋ 新建预设", "primary-action", () => onOpenEditor({ presetId: null, tab: "basic" }));
      const importBtn = button("导入 JSON", "journey-secondary", () => onOpenEditor({ presetId: null, tab: "import" }));
      actions.append(createBtn, importBtn);
      empty.append(actions);
      panel.className = "preset-hub-empty-wrap";
      panel.append(empty);
      return panel;
    }

    const selected = userPresets.find((p) => p.id === selectedUserId) || userPresets[0];
    selectedUserId = selected.id;

    const list = node("div", "journey-preset-list");
    list.setAttribute("role", "listbox");
    list.setAttribute("aria-label", "我的预设列表");
    for (const item of userPresets) {
      const modeLabel = item.opening_mode === "authored" ? "固定序章" : "动态序章";
      const option = button("", "journey-preset-option", () => {
        selectedUserId = item.id;
        render();
        void ensureUserDetail(item.id);
      });
      option.setAttribute("aria-selected", String(item.id === selected.id));
      const meta = node("div", "preset-option-meta");
      meta.append(node("span", "preset-option-mode", modeLabel));
      if (item.has_draft) {
        meta.append(node("span", "preset-draft-badge", item.has_published ? "有草稿" : "草稿"));
      }
      option.append(meta, node("strong", "", item.name));
      list.append(option);
    }

    const detail = node("article", "journey-preset-detail preset-hub-detail");
    const full = userDetailCache.get(selected.id);
    const modeLabel = selected.opening_mode === "authored" ? "固定序章" : "动态序章";

    const buildHead = (kickerText) => {
      const head = node("div", "preset-detail-head");
      head.append(node("div", "preset-kicker", kickerText));
      if (selected.has_draft) {
        head.append(node(
          "span",
          "preset-editor-status is-draft",
          selected.has_published ? "有待解析草稿 · 当前展示正式版" : "待解析草稿",
        ));
      }
      return head;
    };

    if (full && !full._error) {
      const style = full.config?.world_style || "";
      const worldName = full.config?.world_name || "";
      const kickerText = [style, worldName].filter(Boolean).join(" · ") || modeLabel;
      detail.append(
        buildHead(kickerText),
        node("h2", "", full.name || selected.name),
      );
      if (full.description) detail.append(node("p", "preset-lead", full.description));

      const clock = full.opening?.world_clock;
      const clockText = clock?.phase || "清晨";
      const metaStrip = node("dl", "preset-meta-strip");
      const metaItems = [
        ["起始地点", full.opening?.location?.name || "未指定"],
        ["初始时间", clockText],
        ["开场方式", modeLabel],
      ];
      for (const [label, value] of metaItems) {
        const cell = node("div");
        cell.append(node("dt", "", label), node("dd", "", value));
        metaStrip.append(cell);
      }
      detail.append(metaStrip);

      const roleBlock = node("div", "preset-role-block");
      roleBlock.append(node("span", "preset-section-label", "你的角色"));
      const roleText = node("p", "");
      roleText.append(node("strong", "", full.config?.protagonist_name || "未命名"));
      if (full.config?.protagonist_introduction) {
        roleText.append(document.createTextNode(` · ${full.config.protagonist_introduction}`));
      }
      roleBlock.append(roleText);
      detail.append(roleBlock);

      const counts = presetSummaryCounts(full);
      const stats = node("div", "preset-stats-grid");
      const statItems = [
        ["世界设定", counts.settings, counts.settings ? "条世界观条目" : "尚未添加"],
        ["人物", counts.npcs, counts.npcs ? `${counts.activeNpcs} 登场 · ${counts.preparedNpcs} 伏笔` : "尚未添加"],
        ["事件", counts.events, counts.events ? `${counts.activeEvents} 触发 · ${counts.preparedEvents} 备用` : "尚未添加"],
      ];
      for (const [label, count, sub] of statItems) {
        const tile = node("div", "preset-stat-tile");
        const top = node("div", "preset-stat-top");
        top.append(node("span", "preset-stat-label", label), node("strong", "preset-stat-num", String(count)));
        tile.append(top, node("span", "preset-stat-sub", sub));
        stats.append(tile);
      }
      detail.append(stats);

      if (full.opening?.mode === "authored" && full.opening?.scene_text) {
        const opening = node("details", "journey-preset-opening");
        opening.append(node("summary", "", "开场试读"));
        for (const paragraph of String(full.opening.scene_text).split(/\n\s*\n/)) {
          if (paragraph.trim()) opening.append(node("p", "", paragraph));
        }
        detail.append(opening);
      }
    } else if (full?._error) {
      detail.append(
        buildHead(modeLabel),
        node("h2", "", selected.name),
        node("p", "journey-form-error", full._error),
      );
    } else {
      detail.append(
        buildHead(modeLabel),
        node("h2", "", selected.name),
      );
      if (selected.description) detail.append(node("p", "preset-lead", selected.description));
      detail.append(node("p", "journey-help", "正在读取预设详情……"));
    }

    const footer = node("div", "journey-preset-footer");
    const leftActions = node("div", "preset-hub-row-actions");
    const editBtn = button("编辑", "journey-quiet", () => onOpenEditor({ presetId: selected.id, tab: "basic" }));
    const exportBtn = button("导出 JSON", "journey-quiet", () => handleExport(selected.id));
    const deleteBtn = button("删除", "journey-quiet journey-danger", () => handleDelete(selected));
    deleteBtn.dataset.presetWrite = "";
    leftActions.append(editBtn, exportBtn, deleteBtn);

    const startBtn = button(selected.has_published ? "开始新存档" : "去解析", "primary-action", async () => {
      if (busy || !canManage()) return;
      const openCompiler = () => onOpenEditor({ presetId: selected.id, tab: "opening", focusCompile: true });
      if (!selected.has_published) {
        showToast("该预设尚未完成序章解析，请先解析。");
        await openCompiler();
        return;
      }
      if (selected.has_draft) {
        const choice = await showConfirm({
          title: "预设有未发布的草稿",
          message: "可直接用原正式版开始新存档，或先去解析草稿。",
          confirmText: "按原正式版开始存档",
          cancelText: "先去解析草稿",
          cancelResult: "compile",
        });
        if (choice === "compile") return openCompiler();
        if (!choice || busy || !canManage()) return;
      }
      await onStartPreset({ user_preset_id: selected.id });
    });
    startBtn.dataset.presetWrite = "";
    footer.append(leftActions, startBtn);
    detail.append(footer);

    panel.append(list, detail);
    return panel;
  }

  function render(loading = false) {
    if (!content) return;
    content.replaceChildren();

    const heading = node("div", "journey-heading");
    const headLeft = node("div");
    const title = node("h1", "", "预设");
    title.id = "presetHubTitle";
    title.tabIndex = -1;
    headLeft.append(title);
    heading.append(headLeft);
    content.append(heading);

    if (loadError) {
      const err = node("div", "journey-notice preset-notice-error");
      err.setAttribute("role", "alert");
      err.append(
        node("span", "", loadError),
        button("重新读取", "journey-secondary", () => ensureLoaded({ forceUser: true })),
      );
      content.append(err);
    }

    if (loading && builtinPresets === null && userPresets === null) {
      content.append(node("p", "journey-help", "正在读取预设……"));
      return;
    }

    const panel = node("section", "preset-panel");
    const bar = node("div", "preset-source-bar");
    const tabs = node("div", "preset-source-tabs");
    tabs.setAttribute("role", "tablist");
    tabs.setAttribute("aria-label", "预设来源");

    const builtinTab = button("", "", () => {
      activeSource = "builtin";
      render();
    });
    builtinTab.setAttribute("role", "tab");
    builtinTab.setAttribute("aria-selected", String(activeSource === "builtin"));
    builtinTab.append(
      document.createTextNode("内置开局"),
      node("span", "count", String((builtinPresets || []).length)),
    );

    const userTab = button("", "", () => {
      activeSource = "user";
      render();
      if (selectedUserId) void ensureUserDetail(selectedUserId);
    });
    userTab.setAttribute("role", "tab");
    userTab.setAttribute("aria-selected", String(activeSource === "user"));
    userTab.append(
      document.createTextNode("我的预设"),
      node("span", "count", String((userPresets || []).length)),
    );
    tabs.append(builtinTab, userTab);
    bindTablistArrows(tabs);

    const actions = node("div", "preset-source-actions");
    actions.hidden = activeSource !== "user" || !(userPresets?.length);
    actions.append(
      button("导入 JSON", "journey-quiet", () => onOpenEditor({ presetId: null, tab: "import" })),
      button("＋ 新建预设", "journey-secondary", () => onOpenEditor({ presetId: null, tab: "basic" })),
    );

    bar.append(tabs, actions);
    panel.append(bar);
    panel.append(activeSource === "builtin" ? renderBuiltinPanel() : renderUserPanel());
    content.append(panel);
    refreshControls();
  }

  function refreshControls() {
    if (!content) return;
    for (const el of content.querySelectorAll("[data-preset-write]")) {
      el.disabled = busy || !canManage();
    }
  }

  return {
    open(source = null) {
      if (source === "builtin" || source === "user") activeSource = source;
      return ensureLoaded({ forceUser: true });
    },
    invalidateUserPresets,
    refreshControls,
    isBusy: () => busy,
  };
}
