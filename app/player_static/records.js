import { createRecordCardBuilder, collectFactValues, splitListValue, snapshotAbilityValues } from "./record_card.js";
import { state, canChangePlayerState } from "./state.js";
import { node, $ } from "./player_dom.js";
import { saveExperienceMode, loadRecords, loadEvents, updateRecord } from "./api.js";
import { isRecordsPollingPaused, shouldSuppressRecordsPollError } from "./records_policy.js";

export function createRecordsDrawer({
  openCodexProfile,
  buildCodexDisclosure,
  showConfirmModal,
  playerActionContext,
  applyUiMode,
  showToast,
  renderExperienceModeToggle,
  showError,
  renderControls,
  isRefreshing,
  buildCodexOverview,
  buildCodexDetails,
  appendCodexField,
  jumpFromCodex,
  autoExpandTextarea,
}) {
  const els = {
    leftDrawer: $("leftDrawer"),
    closeLeftDrawerBtn: $("closeLeftDrawerBtn"),
    codexMetaBar: $("codexMetaBar"),
    recordsDrawer: $("recordsDrawer"),
    recordsRefreshState: $("recordsRefreshState"),
    openLeftDrawerRailBtn: $("openLeftDrawerRailBtn"),
    recordsContinuityList: $("recordsContinuityList"),
    recordsNpcList: $("recordsNpcList"),
    recordsSettingList: $("recordsSettingList"),
    recordsEventList: $("recordsEventList"),
    recordsTabContinuity: $("recordsTabContinuity"),
    recordsTabNpc: $("recordsTabNpc"),
    recordsTabSetting: $("recordsTabSetting"),
    recordsTabEvent: $("recordsTabEvent"),
    playerSummary: $("playerSummary"),
    sceneSummary: $("sceneSummary"),
    resourceSummary: $("resourceSummary"),
  };

  let recordsSaveBusy = false;

  function renderCampaignSummary() {
    const campaign = state.playerState?.campaign || {};
    const player = campaign.player || {};

    if (els.codexMetaBar) {
      els.codexMetaBar.replaceChildren();
      const fields = [];
      if (campaign.turn_index != null) fields.push(["回合", `第 ${campaign.turn_index} 回合`]);
      if (campaign.location) fields.push(["地点", campaign.location]);
      if (campaign.world_time) fields.push(["时间", campaign.world_time]);
      els.codexMetaBar.hidden = !fields.length;
      if (fields.length) {
        const metadata = node("dl", "codex-meta-bar-inner");
        for (const [label, value] of fields) {
          const row = node("div", "codex-scene-field");
          row.append(node("dt", "", label), node("dd", "", value));
          metadata.appendChild(row);
        }
        els.codexMetaBar.appendChild(metadata);
      }
    }

    // 2. 主角档案
    els.playerSummary.replaceChildren();
    const playerCard = node("div", "codex-player-card-inner");
    const playerHead = node("div", "codex-player-head");
    const nameEl = node("span", "codex-player-name", player.name || "尚未命名");
    playerHead.appendChild(nameEl);
    playerCard.appendChild(playerHead);

    if (player.visible_status) {
      const statusRow = node("div", "codex-player-status-row");
      statusRow.append(
        node("span", "codex-player-status-label", "外观状态"),
        node("span", "codex-player-status-text", player.visible_status),
      );
      playerCard.appendChild(statusRow);
    }
    els.playerSummary.appendChild(playerCard);

    // 3. 在场角色 (点击联动 NPC 档案)
    const participants = campaign.participants || [];
    els.sceneSummary.replaceChildren();
    const list = node("div", "scene-summary-items");
    if (participants.length) {
      participants.forEach((name) => {
        const isPlayer = name === player.name;
        const chip = node("span", `codex-participant-chip${isPlayer ? " is-player" : ""}`, name);
        if (isPlayer) {
          chip.title = `${name} (主角)`;
        } else {
          const npcList = state.records?.npc_profiles || [];
          const nameTrimmed = String(name || "").trim().toLowerCase();
          const match = npcList.find((n) => {
            const d = n.public || n.fields?.public || n.fields || n || {};
            const nName = String(d.name || "").trim().toLowerCase();
            if (nName && (nName === nameTrimmed || nameTrimmed.includes(nName) || nName.includes(nameTrimmed))) {
              return true;
            }
            if (Array.isArray(d.aliases)) {
              return d.aliases.some((al) => {
                const alTrim = String(al || "").trim().toLowerCase();
                return alTrim && (alTrim === nameTrimmed || nameTrimmed.includes(alTrim) || alTrim.includes(nameTrimmed));
              });
            }
            return false;
          });
          if (match) {
            const button = node("button", "codex-participant-chip story-highlight story-highlight-npc story-highlight-clickable", name);
            button.type = "button";
            const profileData = {
              ...(match.public || match.fields?.public || match.fields || match),
              id: match.id,
            };
            button.title = `查看 ${name} 的人物档案`;
            button.setAttribute("aria-label", button.title);
            button.onclick = (e) => {
              e.stopPropagation();
              openCodexProfile(profileData, button);
            };
            list.appendChild(button);
            return;
          }
        }
        list.appendChild(chip);
      });
    } else {
      list.appendChild(node("span", "resource-empty", "暂无在场角色记录"));
    }
    els.sceneSummary.appendChild(list);

    // 4. 资产与物品
    const resources = campaign.resources || {};
    const money = resources.money == null ? "未记录" : `${resources.money}${resources.money_unit ? ` ${resources.money_unit}` : ""}`;
    const moneyCard = node("div", "resource-money");
    moneyCard.append(node("span", "resource-label", "可用资金"), node("strong", "", money));

    const previousGroups = new Map([...els.resourceSummary.querySelectorAll("details[data-resource-kind]")]
      .map(group => [group.dataset.resourceKind, group.open]));
    const resourceGroup = (label, items, kind) => {
      const populated = items.length > 0;
      const group = node(populated ? "details" : "section", `resource-group resource-group-${kind}${populated ? "" : " is-empty"}`);
      group.dataset.resourceKind = kind;
      const header = node(populated ? "summary" : "div", "resource-group-header");
      const unit = kind === "inventory" ? "种" : "项";
      header.append(node("span", "resource-label", label), node("span", "resource-count", `${items.length} ${unit}`));
      if (populated) {
        group.open = previousGroups.get(kind) ?? true;
        header.appendChild(buildCodexDisclosure(group.open ? "收起" : "展开"));
        group.ontoggle = () => {
          header.querySelector(".codex-disclosure-label").textContent = group.open ? "收起" : "展开";
        };
      } else {
        header.appendChild(node("span", "resource-empty-inline", "暂无记录"));
      }
      group.appendChild(header);
      if (populated) {
        const groupList = node("div", "resource-items");
        if (kind === "inventory") {
          items.forEach(item => {
            const row = node("div", "inventory-item");
            row.append(node("span", "inventory-name", item.name), node("span", "inventory-quantity", `×${item.quantity ?? 1}`));
            if (item.description) row.appendChild(node("span", "inventory-description", item.description));
            groupList.appendChild(row);
          });
        } else {
          items.forEach(item => groupList.appendChild(node("div", "asset-item", item)));
        }
        group.appendChild(groupList);
      }
      return group;
    };

    els.resourceSummary.replaceChildren(
      moneyCard,
      resourceGroup("物品", resources.inventory || [], "inventory"),
      resourceGroup("固定资产", resources.fixed_assets || [], "fixed"),
    );
  }

  async function openLeftDrawer() {
    if (els.leftDrawer) {
      const closed = await closeRecordsDrawer();
      if (!closed) return;
      renderCampaignSummary();
      els.leftDrawer.classList.add("open");
      els.leftDrawer.setAttribute("aria-hidden", "false");
      renderRecordsRail();
    }
  }

  function closeLeftDrawer() {
    if (els.leftDrawer) {
      els.leftDrawer.classList.remove("open");
      els.leftDrawer.setAttribute("aria-hidden", "true");
      renderRecordsRail();
    }
  }

  const RECORDS_POLL_INTERVAL = 10000;

  let recordsPollTimer = null;

  const CONTINUITY_EDITABLE_FIELDS = [
    ["subject", "主题", false],
    ["entities", "关联实体", true],
    ["location", "地点", false],
  ];

  const CONTINUITY_VIEW_FIELDS = [
    ["premise", "原始事项", false],
    ["current_state_text", "当前状态", false],
    ...CONTINUITY_EDITABLE_FIELDS,
  ];

  const NPC_PUBLIC_FIELDS = [
    ["name", "姓名", false],
    ["aliases", "别名", true],
    ["role", "身份", false],
    ["appearance", "外貌", false],
    ["personality_trait", "性格倾向", false],
    ["known_abilities", "已知能力", true],
    ["faction", "阵营", false],
    ["last_known_location", "最后出场地点", false],
  ];

  const NPC_ADVANCED_DIRECTOR_FIELDS = [
    ["core_motivation", "核心动机", false],
    ["hidden_secret", "隐藏秘密", false],
    ["conflict_style", "冲突风格", false],
    ["social_style", "社交风格", false],
    ["director_notes", "导演备注", false],
  ];

  const NPC_VIEW_FIELDS = [
    ["last_scene_summary", "最近出场", false],
    ["last_scene_turn", "出场回合", false],
  ];

  const NPC_VIEW_FORMATTERS = {
    // 回合数用显式 null 判断：turn=0（开场回合）也必须显示「第 0 回合」。
    last_scene_turn: (raw) => (raw == null ? null : `第 ${raw} 回合`),
  };

  const NPC_EDITABLE_FIELDS = [
    ...NPC_PUBLIC_FIELDS,
    ...NPC_ADVANCED_DIRECTOR_FIELDS,
  ];

  const SETTING_FIELDS = [
    ["name", "名称", false],
    ["aliases", "别名", true],
    ["summary", "摘要", false, "textarea"],
    ["public_facts", "公开事实", true, "textarea"],
    ["hidden_facts", "导演事实", true, "textarea"],
  ];

  const RECORDS_TAB_STORAGE_KEY = "loreloop:records-tab";

  let recordsActiveTab = "continuity";

  function restoreRecordsTabPreference() {
    try {
      const stored = window.localStorage.getItem(RECORDS_TAB_STORAGE_KEY);
      if (["continuity", "npc", "setting", "event"].includes(stored)) recordsActiveTab = stored;
    } catch (_error) {
      // Fall back to the continuity tab.
    }
    renderRecordsRail();
  }

  function openRecordsTab(tab) {
    if (recordsSaveBusy) return;
    if (!els.recordsDrawer) return;
    if (els.recordsDrawer.classList.contains("open") && recordsActiveTab === tab) {
      closeRecordsDrawer();
      return;
    }
    if (recordsDirty || recomputeRecordsDirty()) {
      showConfirmModal({
        title: "切换档案分类",
        message: "当前有未保存的修改，切换分类会丢弃它们。确定继续吗？",
        eyebrow: "RECORDS TAB",
        confirmText: "继续切换",
        cancelText: "取消",
      }).then((proceed) => {
        if (!proceed || recordsSaveBusy) return;
        recordsDirty = false;
        switchRecordsTab(tab);
      });
      return;
    }
    switchRecordsTab(tab);
  }

  function switchRecordsTab(tab) {
    recordsActiveTab = tab;
    try {
      window.localStorage.setItem(RECORDS_TAB_STORAGE_KEY, tab);
    } catch (_error) {
      // Preference is per-session only when storage is unavailable.
    }
    renderRecordsRail();
    openRecordsDrawer();
  }

  function renderRecordsRail() {
    const panes = {
      continuity: els.recordsContinuityList,
      npc: els.recordsNpcList,
      setting: els.recordsSettingList,
      event: els.recordsEventList,
    };
    const counts = {
      continuity: (state.records?.continuity || []).length,
      npc: (state.records?.npc_profiles || []).length,
      setting: (state.records?.world_settings || []).length,
      event: state.events?.length ?? null,
    };
    const tabs = {
      continuity: els.recordsTabContinuity,
      npc: els.recordsTabNpc,
      setting: els.recordsTabSetting,
      event: els.recordsTabEvent,
    };
    const codexOpen = els.leftDrawer.classList.contains("open");
    els.openLeftDrawerRailBtn.classList.toggle("is-active", codexOpen);
    els.openLeftDrawerRailBtn.setAttribute("aria-expanded", String(codexOpen));
    const isOpen = els.recordsDrawer.classList.contains("open");
    for (const key of Object.keys(tabs)) {
      const btn = tabs[key];
      if (!btn) continue;
      const expanded = isOpen && key === recordsActiveTab;
      const count = counts[key];
      const countLabel = count == null ? (state.eventsError ? "读取失败" : "正在读取") : `${count} 个条目`;
      btn.classList.toggle("is-active", expanded);
      btn.setAttribute("aria-expanded", String(expanded));
      btn.setAttribute("aria-label", `${btn.title}，${countLabel}`);
      const countEl = btn.querySelector(".rail-count");
      if (countEl) countEl.textContent = count > 0 ? String(count) : "";
    }
    const browseHeader = $("recordsBrowseHeader");
    browseHeader.hidden = false;
    $("recordsBrowseTitle").textContent = { continuity: "未决事项", npc: "人物档案", setting: "世界设定", event: "导演事件" }[recordsActiveTab];
    const count = counts[recordsActiveTab];
    $("recordsBrowseCount").textContent = count == null ? (state.eventsError ? "读取失败" : "正在读取…") : `${count} 个条目`;
    for (const key of Object.keys(panes)) {
      const pane = panes[key];
      if (pane) pane.classList.toggle("is-active", key === recordsActiveTab);
    }
  }

  async function switchExperienceMode(mode) {
    if (!canChangePlayerState(playerActionContext())) return;
    if (mode === state.experienceMode) return;
    if (!["player", "creator"].includes(mode)) return;
    if (recordsDirty || recomputeRecordsDirty()) {
      const proceed = await showConfirmModal({
        title: "切换体验模式",
        message: "当前档案有未保存的修改，切换模式会丢弃它们。确定继续吗？",
        eyebrow: "EXPERIENCE MODE",
        confirmText: "丢弃修改并切换",
        cancelText: "取消",
        isDanger: true,
      });
      if (!proceed) return;
    }
    if (!canChangePlayerState(playerActionContext())) return;
    setRecordsSaveBusy(true);
    try {
      const result = await saveExperienceMode(mode);
      state.experienceMode = result.experience_mode;
      state.events = null;
      state.eventsError = null;
      state.records = null;
      resetArchive();
      applyUiMode();
      showToast(result.experience_mode === "creator" ? "已切换到创作者模式" : "已切换到玩家模式");
    } catch (error) {
      renderExperienceModeToggle();
      showError(error);
    } finally {
      setRecordsSaveBusy(false);
      refreshRecords();
    }
  }

  function setRecordsRefreshState(text) {
    els.recordsRefreshState.textContent = text || "";
    els.recordsRefreshState.hidden = !text;
  }

  function openRecordsDrawer() {
    if (!els.recordsDrawer) return;
    const wasOpen = els.recordsDrawer.classList.contains("open");
    els.recordsDrawer.classList.add("open");
    els.recordsDrawer.setAttribute("aria-hidden", "false");
    closeLeftDrawer();
    if (!wasOpen) {
      recordsDirty = false;
      renderRecordsRail();
      refreshRecords();
    }
  }

  async function closeRecordsDrawer() {
    if (!els.recordsDrawer || recordsCloseInFlight || recordsSaveBusy) return false;
    recordsCloseInFlight = true;
    try {
      if (els.recordsDrawer.classList.contains("open") && (recordsDirty || recomputeRecordsDirty())) {
        const proceed = await showConfirmModal({
          title: "丢弃未保存的修改？",
          message: "当前档案有未保存的修改，关闭后将丢弃它们。确定继续吗？",
          eyebrow: "RECORDS",
          confirmText: "丢弃修改",
          cancelText: "继续编辑",
          isDanger: true,
        });
        if (!proceed || recordsSaveBusy) return false;
        recordsDirty = false;
      }
      stopRecordsPoll();
      ++recordsRefreshGeneration;
      els.recordsDrawer.classList.remove("open");
      els.recordsDrawer.setAttribute("aria-hidden", "true");
      if (currentRecordEditor()) renderRecords(state.records || {});
      renderRecordsRail();
      return true;
    } finally {
      recordsCloseInFlight = false;
    }
  }

  function stopRecordsPoll() {
    window.clearInterval(recordsPollTimer);
    recordsPollTimer = null;
  }

  function startRecordsPoll() {
    if (!els.recordsDrawer.classList.contains("open") || recordsPollTimer !== null) return;
    recordsPollTimer = window.setInterval(() => {
      if (isRecordsPollingPaused(state.mode) || recordsDirty || recordsSaveBusy || currentRecordEditor()) return;
      refreshRecords();
    }, RECORDS_POLL_INTERVAL);
  }

  let recordsRefreshInFlight = false;

  let recordsRefreshGeneration = 0;

  let recordsRefreshPending = false;

  let recordsDirty = false;

  let recordsLockedControls = [];

  function setRecordsSaveBusy(busy) {
    recordsSaveBusy = busy;
    if (busy) {
      recordsLockedControls = [...els.recordsDrawer.querySelectorAll(
        ".record-edit input, .record-edit textarea, .record-edit select, .record-edit button, .record-edit-button, #closeRecordsBrowseBtn",
      )].map(control => [control, control.disabled]);
      for (const [control] of recordsLockedControls) control.disabled = true;
    } else {
      for (const [control, disabled] of recordsLockedControls) control.disabled = disabled;
      recordsLockedControls = [];
    }
    renderControls();
  }

  let recordsCloseInFlight = false;



  function currentRecordEditor() {
    return els.recordsDrawer.querySelector(".record-edit:not([hidden])");
  }

  function recomputeRecordsDirty() {
    for (const list of els.recordsDrawer.querySelectorAll(".record-edit:not([hidden])")) {
      for (const editor of list.querySelectorAll(".record-fact-editor")) {
        if (JSON.stringify(collectFactValues(editor)) !== String(editor.dataset.originalValue)) {
          return true;
        }
      }
      for (const editor of list.querySelectorAll(".record-ability-editor")) {
        if (snapshotAbilityValues(editor) !== String(editor.dataset.originalValue)) {
          return true;
        }
      }
      for (const control of list.querySelectorAll("input, textarea")) {
        if (control.closest(".record-fact-editor")) continue;
        if (control.closest(".record-ability-editor")) continue;
        const original = control.dataset.originalValue ?? "";
        const current = control.value;
        if (control.dataset.isList === "1") {
          if (JSON.stringify(splitListValue(current)) !== JSON.stringify(splitListValue(original))) {
            return true;
          }
        } else if (current !== original) {
          return true;
        }
      }
    }
    return false;
  }

  async function refreshRecords() {
    if (!state.activeSave || !els.recordsSettingList) return;
    if (isRefreshing()) {
      recordsRefreshPending = true;
      return;
    }
    if (recordsRefreshInFlight) {
      recordsRefreshPending = true;
      return;
    }
    recordsRefreshPending = false;
    const generation = ++recordsRefreshGeneration;
    const startedMode = state.mode;
    const saveId = state.activeSave;
    const experienceMode = state.experienceMode;
    const isCurrent = () => generation === recordsRefreshGeneration
      && saveId === state.activeSave && experienceMode === state.experienceMode;
    recordsRefreshInFlight = true;
    try {
      const records = await loadRecords(experienceMode === "creator" ? "advanced" : "general");
      if (!isCurrent()) return;
      state.records = records;
      if (!recordsSaveBusy && !recordsDirty && !currentRecordEditor()) {
        renderRecords(records);
        recordsDirty = false;
      }
      renderCampaignSummary();
      if (state.experienceMode === "creator") {
        state.eventsError = null;
        if (state.events == null) {
          renderEventRecords(null);
          renderRecordsRail();
        }
        try {
          const events = await loadEvents();
          if (!isCurrent()) return;
          state.events = events.events || [];
          renderEventRecords(state.events);
          renderRecordsRail();
        } catch (error) {
          if (!isCurrent()) return;
          state.events = null;
          state.eventsError = error;
          renderEventRecords(null, error);
          renderRecordsRail();
        }
      }
      setRecordsRefreshState(records.maintenance_running ? "后台维护进行中 · 自动刷新" : "");
      if (records.maintenance_running) {
        startRecordsPoll();
      } else {
        stopRecordsPoll();
      }
    } catch (error) {
      if (!isCurrent()) return;
      if (
        shouldSuppressRecordsPollError({ startedMode, currentMode: state.mode })
      ) {
        return;
      }
      setRecordsRefreshState("读取失败");
    } finally {
      recordsRefreshInFlight = false;
      resumePendingRefresh();
    }
  }

  function resumePendingRefresh() {
    if (recordsRefreshPending && !isRecordsPollingPaused(state.mode)) refreshRecords();
  }





  const recordsGroupExpanded = new Set();

  function buildRecordsGroup({ id, title, count }) {
    const group = node("div", "records-archive-group");
    let expanded = recordsGroupExpanded.has(id);

    const header = node("button", "records-archive-header");
    header.type = "button";
    header.setAttribute("aria-expanded", String(expanded));

    const headerLeft = node("div", "records-archive-header-left");
    const titleEl = node("span", "records-archive-title", title);
    const countBadge = node("span", "records-archive-badge", String(count));
    headerLeft.append(titleEl, countBadge);
    header.append(headerLeft, buildCodexDisclosure(expanded ? "收起" : "展开"));

    const body = node("div", "records-archive-body");
    body.hidden = !expanded;
    if (expanded) {
      group.classList.add("is-expanded");
    }

    const toggle = () => {
      expanded = !expanded;
      if (expanded) recordsGroupExpanded.add(id);
      else recordsGroupExpanded.delete(id);
      header.setAttribute("aria-expanded", String(expanded));
      header.querySelector(".codex-disclosure-label").textContent = expanded ? "收起" : "展开";
      group.classList.toggle("is-expanded", expanded);
      body.hidden = !expanded;
    };

    header.onclick = toggle;


    group.append(header, body);
    return { group, body };
  }


  const buildRecordCard = createRecordCardBuilder({
    buildCodexDisclosure,
    buildCodexOverview,
    buildCodexDetails,
    appendCodexField,
    jumpFromCodex,
    autoExpandTextarea,
    playerActionContext,
    isSaving: () => recordsSaveBusy,
    isClosing: () => recordsCloseInFlight,
    setRecordsSaveBusy,
    updateDirty: () => { recordsDirty = recomputeRecordsDirty(); },
    refreshRecords,
    showToast,
  });

  function renderRecords(records) {
    renderContinuityRecords(records.continuity || []);
    renderNpcRecords(records.npc_profiles || []);
    renderSettingRecords(records.world_settings || []);
    if (state.experienceMode === "creator") renderEventRecords(state.events, state.eventsError);
    renderRecordsRail();
  }

  function emptyState(message, detail) {
    const empty = node("section", "records-empty");
    empty.appendChild(node("p", "records-empty-title", message));
    if (detail) empty.appendChild(node("p", "records-empty-detail", detail));
    return empty;
  }

  function renderContinuityRecords(items) {
    els.recordsContinuityList.replaceChildren();
    if (!items.length) {
      els.recordsContinuityList.appendChild(emptyState("暂无未决事项", "已确认剧情中的承诺、线索与悬念会记录在这里。"));
      return;
    }

    const activeItems = items.filter((i) => i.status === "active");
    const inactiveItems = items.filter((i) => i.status !== "active");

    const renderItem = (item, container) => {
      const active = item.status === "active";
      const kindLabel = item.kind === "commitment" ? "承诺" : "悬念";
      const statusLabel = item.status === "active" ? "进行中" : item.status === "resolved" ? "已解决" : "已取消";

      // 1. 属性网格
      const metaRows = [];
      if (item.location) metaRows.push(["地点", item.location]);
      if (item.deadline) metaRows.push(["期限", item.deadline]);
      if (item.created_turn != null) metaRows.push(["始于", `第 ${item.created_turn} 回合`]);

      // 2. 核心引语区 (优先展示当前进展，若无则回退至原始事项)
      let quote = null;
      if (item.current_state_text) {
        quote = { text: item.current_state_text, subLabel: "当前进展" };
      } else if (item.premise) {
        quote = { text: item.premise, subLabel: "原始事项" };
      }

      // 3. 标签胶囊区 (关联实体)
      const pills = [];
      if (item.entities?.length) {
        item.entities.forEach((entity) => {
          if (entity) pills.push({ text: entity, kind: "alias" });
        });
      }

      // 4. 深度详查区 (原始事项)
      const details = [];
      if (item.premise && item.current_state_text) {
        details.push(["premise", "原始事项", false, item.premise]);
      }

      const builder = buildRecordCard({
        id: item.id,
        title: item.subject || "（无主题）",
        statusText: `${kindLabel} · ${statusLabel}`,
        statusActive: active,
        metaRows,
        quote,
        pills,
        details,
        fields: CONTINUITY_VIEW_FIELDS,
        editableFields: CONTINUITY_EDITABLE_FIELDS,
        onSave: active ? async (values) => {
          await updateRecord("continuity", item.id, values, state.records.view);
          showToast("未决事项已更新");
        } : null,
      });
      builder.populate(item);
      builder.render();
      container.appendChild(builder.card);
    };

    if (!activeItems.length) {
      els.recordsContinuityList.appendChild(emptyState("暂无进行中的事项", "已完结的记录见下方。"));
    }
    for (const item of activeItems) {
      renderItem(item, els.recordsContinuityList);
    }

    // 2. 渲染非活跃项的分组（已解决/已取消，默认折叠）
    if (inactiveItems.length > 0) {
      const { group, body } = buildRecordsGroup({
        id: "continuity_inactive",
        title: "已完结",
        count: inactiveItems.length,
      });
      for (const item of inactiveItems) {
        renderItem(item, body);
      }
      els.recordsContinuityList.appendChild(group);
    }
  }

  function _fieldMetaByKey(lists) {
    const meta = new Map();
    for (const fields of lists) {
      for (const entry of fields) meta.set(entry[0], entry);
    }
    return meta;
  }

  const NPC_FIELD_META = _fieldMetaByKey([NPC_EDITABLE_FIELDS]);

  const SETTING_FIELD_META = _fieldMetaByKey([SETTING_FIELDS]);

  function _editableFieldsFor(data, meta) {
    return Object.keys(data)
      .map((key) => meta.get(key))
      .filter(Boolean);
  }

  function renderNpcRecords(profiles) {
    els.recordsNpcList.replaceChildren();
    if (!profiles.length) {
      els.recordsNpcList.appendChild(emptyState("暂无人物档案", "人物资料会在这里汇总，可查看身份、最近出场和已知能力。"));
      return;
    }
    for (const profile of profiles) {
      const pub = profile.public || {};
      const dir = profile.director_only || {};
      const data = { ...pub, ...dir };

      const details = NPC_ADVANCED_DIRECTOR_FIELDS.filter(([key]) => dir[key]);

      const editableFields = _editableFieldsFor(data, NPC_FIELD_META);

      const builder = buildRecordCard({
        id: profile.id,
        title: pub.name || "（未命名）",
        profile: { ...pub, kind: "npc" },
        details,
        fields: [...editableFields, ...NPC_VIEW_FIELDS],
        editableFields,
        viewFormatters: NPC_VIEW_FORMATTERS,
        onSave: async (values) => {
          await updateRecord("npc", profile.id, values, state.records.view);
          showToast("人物档案已更新");
        },
      });
      builder.populate(data);
      builder.render();
      els.recordsNpcList.appendChild(builder.card);
    }
  }

  function renderSettingRecords(settings) {
    els.recordsSettingList.replaceChildren();
    if (!settings.length) {
      els.recordsSettingList.appendChild(emptyState("暂无世界设定", "世界中的地点、势力、物品与知识会在这里汇总。"));
      return;
    }
    for (const setting of settings) {
      const data = setting.fields || {};
      // 1. 属性网格
      const metaRows = [];
      if (setting.hit_count != null && setting.hit_count > 0) {
        metaRows.push(["登场", `${setting.hit_count} 次`]);
      }
      if (setting.created_turn != null) {
        metaRows.push(["创建", `第 ${setting.created_turn} 回合`]);
      }

      const details = data.hidden_facts?.length ? [["hidden_facts", "导演事实"]] : [];

      const builder = buildRecordCard({
        id: setting.id,
        title: data.name || "（未命名）",
        profile: { ...data, kind: "setting" },
        metaRows,
        details,
        fields: _editableFieldsFor(data, SETTING_FIELD_META),
        editableFields: _editableFieldsFor(data, SETTING_FIELD_META),
        onSave: async (values) => {
          await updateRecord("setting", setting.id, values, state.records.view);
          showToast("世界设定已更新");
        },
      });
      builder.populate(data);
      builder.render();
      els.recordsSettingList.appendChild(builder.card);
    }
  }

  const EVENT_STAGE_LABELS = { staged: "待切入", active: "进行中", resolved: "已解决" };



  function _formatEventClock(clock) {
    if (!clock) return "";
    return `第${clock.day}日${clock.phase || ""}`;
  }

  function renderEventRecords(events, error = null) {
    if (!els.recordsEventList) return;
    els.recordsEventList.replaceChildren();
    if (events == null) {
      const notice = emptyState(error ? "导演事件读取失败" : "正在读取导演事件", error ? "事件列表读取失败，请稍后重试。" : "请稍候，正在读取当前存档的事件记录。");
      if (error) {
        notice.appendChild(node("p", "records-load-error", error.message));
        const retry = node("button", "text-button", "重试读取");
        retry.type = "button";
        retry.onclick = async () => {
          retry.disabled = true;
          try { await refreshRecords(); } finally { retry.disabled = false; }
        };
        notice.appendChild(retry);
      }
      els.recordsEventList.appendChild(notice);
      return;
    }
    if (!events.length) {
      els.recordsEventList.appendChild(emptyState("暂无导演事件", "剧情推进中形成的导演事件会在这里汇总，可查看阶段、地点、现场阻力与结算条件。"));
      return;
    }

    const activeEvents = events.filter((e) => e.stage !== "resolved");
    const resolvedEvents = events.filter((e) => e.stage === "resolved");

    const renderEvent = (event, container) => {
      const stageLabel = EVENT_STAGE_LABELS[event.stage] || event.stage;
      const statusActive = event.stage !== "resolved";

      // 1. 属性网格
      const metaRows = [];
      if (event.deadline_clock) metaRows.push(["期限", _formatEventClock(event.deadline_clock)]);
      if (event.created_turn != null) metaRows.push(["出现", `第 ${event.created_turn} 回合`]);

      // 2. 核心引语区
      const quoteText = event.conflict_core || event.subject;
      const quote = quoteText ? { text: quoteText, subLabel: "核心冲突" } : null;

      // 3. 标签胶囊区 (参演角色)
      const pills = [];
      if (event.actors?.length) {
        event.actors.forEach((actor) => {
          const name = typeof actor === "object" ? actor.name : actor;
          if (name) pills.push({ text: `参演 · ${name}`, kind: "trait" });
        });
      }

      // 4. 深度详查区 (现场阻力、世界影响、解决原因等)
      const details = [];
      if (event.subject && quoteText !== event.subject) details.push(["subject", "主题", false, event.subject]);
      if (event.location) details.push(["location", "发生地点", false, event.location]);
      if (event.active_obstacles?.length) details.push(["active_obstacles", "现场阻力", false, event.active_obstacles.join("\n")]);
      if (event.current_situation?.length) details.push(["current_situation", "当前局势", false, event.current_situation.filter(fact => fact.active).map(fact => fact.fact).join("\n")]);
      const stakes = event.stakes_and_resolution;
      if (stakes) {
        details.push(["resolution_criteria", "收束条件", false, stakes.resolution_criteria]);
        details.push(["player_rewards", "突破收获", false, stakes.player_rewards]);
        details.push(["failure_or_ignore_impact", "未解决后果", false, stakes.failure_or_ignore_impact]);
      }
      if (event.final_world_impact?.description) details.push(["final_world_impact", "最终影响", false, event.final_world_impact.description]);
      if (event.resolved_reason) details.push(["resolved_reason", "解决原因", false, event.resolved_reason]);

      const builder = buildRecordCard({
        id: event.id || event.event_id || event.title,
        title: event.title || event.subject || "（未命名事件）",
        statusText: stageLabel,
        statusActive,
        metaRows,
        quote,
        pills,
        details,
        fields: [],
        editableFields: [],
        onSave: null,
      });
      builder.populate(event);
      builder.render();
      container.appendChild(builder.card);
    };

    if (!activeEvents.length) {
      els.recordsEventList.appendChild(emptyState("暂无进行中的事件", "已完结事件见下方。"));
    }
    for (const event of activeEvents) {
      renderEvent(event, els.recordsEventList);
    }

    // 2. 渲染已完结事件分组（默认折叠）
    if (resolvedEvents.length > 0) {
      const { group, body } = buildRecordsGroup({
        id: "events_resolved",
        title: "已完结事件",
        count: resolvedEvents.length,
      });
      for (const event of resolvedEvents) {
        renderEvent(event, body);
      }
      els.recordsEventList.appendChild(group);
    }
  }

  function resetArchive() {
    ++recordsRefreshGeneration;
    recordsDirty = false;
    renderRecords({});
  }

  function applyArchiveMode(creator) {
    if (els.recordsTabEvent) els.recordsTabEvent.hidden = !creator;
    if (!creator && recordsActiveTab === "event") {
      recordsActiveTab = "continuity";
      try { window.localStorage.setItem(RECORDS_TAB_STORAGE_KEY, "continuity"); } catch (_error) {}
    }
    renderRecordsRail();
  }
  function isSaving() { return recordsSaveBusy; }

  function bind() {
    if (els.closeLeftDrawerBtn) els.closeLeftDrawerBtn.onclick = closeLeftDrawer;
    if (els.openLeftDrawerRailBtn) els.openLeftDrawerRailBtn.onclick = () => { if (els.leftDrawer.classList.contains("open")) closeLeftDrawer(); else openLeftDrawer(); };
    if (els.recordsTabContinuity) els.recordsTabContinuity.onclick = () => openRecordsTab("continuity");
    if (els.recordsTabNpc) els.recordsTabNpc.onclick = () => openRecordsTab("npc");
    if (els.recordsTabSetting) els.recordsTabSetting.onclick = () => openRecordsTab("setting");
    if (els.recordsTabEvent) els.recordsTabEvent.onclick = () => openRecordsTab("event");
    $("closeRecordsBrowseBtn").onclick = async () => {
      if (await closeRecordsDrawer()) {
        const tab = { continuity: els.recordsTabContinuity, npc: els.recordsTabNpc, setting: els.recordsTabSetting, event: els.recordsTabEvent }[recordsActiveTab];
        tab.focus({ preventScroll: true });
      }
    };
  }

  return {
    bind,
    applyArchiveMode,
    closeLeftDrawer,
    closeRecordsDrawer,
    hasOpenEditor: () => Boolean(recordsDirty || currentRecordEditor()),
    isSaving,
    refreshRecords,
    renderCampaignSummary,
    resumePendingRefresh,
    resetArchive,
    restoreRecordsTabPreference,
    switchExperienceMode,
  };
}
