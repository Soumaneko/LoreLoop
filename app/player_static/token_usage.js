const TASK_LABELS = {
  action_extract: "行动解析",
  context_extract: "上下文提取",
  roll_modifier: "判定修正",
  director_agent_decide_generation: "导演决策（生成）",
  director_agent_decide_confirmation: "导演决策（确认）",
  director_npc_plan: "导演角色筹备",
  director_npc_create: "导演角色创建",
  narrative_compose: "正文生成",
  narrative_recompose: "正文重构",
  narrative_rewrite_select: "重写策略",
  narrative_rewrite_from_source: "原文修订",
  narrative_canon_query: "历史事实查询",
  narrative_consistency_check: "叙事一致性检查",
  campaign_setup: "世界惯例",
  opening_foundation: "开局基础",
  opening_setting_requirements: "世界设定推导",
  opening_scene: "序章生成",
  state_update: "世界状态更新",
  continuity_project: "未决事项",
  npc_batch_update: "人物资料批量更新",
  npc_profile_backfill: "人物资料补全",
  action_preview: "行动建议",
  director_event_expire: "导演事件到期结算",
  director_event_update: "事件事实记录",
  director_event_update_staged: "候场事件核查",
  director_event_reward: "事件尾声奖励",
  director_event_plan: "事件规划",
  director_event_design: "事件构想",
  director_event_compose: "事件创作",
  director_setting_create: "世界设定生成",
  director_setting_replenish: "世界设定补充",
};

const PIPELINE_LABELS = {
  generation: "生成管线",
  confirmation: "确认管线",
};
const GENERATION_OPERATIONS = new Set([
  "generation", "rephrase", "reroll", "feedback_rewrite", "initialization_opening", "opening_rewrite",
]);

function tokenCount(value) {
  return Number.isInteger(value) && value >= 0 ? value : null;
}

function formatted(value) {
  return value == null ? "未提供" : value.toLocaleString("zh-CN");
}

const COUNT_FIELDS = ["input_tokens", "output_tokens", "total_tokens", "cached_tokens", "cache_creation_tokens"];
const NO_USAGE = "模型服务未返回用量";

function hasUsage(record) {
  return COUNT_FIELDS.some(key => tokenCount(record[key]) !== null);
}

function totalCount(record) {
  return record.total_tokens ?? (record.input_tokens != null && record.output_tokens != null
    ? record.input_tokens + record.output_tokens
    : null);
}

function renderStageCounts(record) {
  if (!hasUsage(record)) return NO_USAGE;
  const partsTotal = record.input_tokens != null && record.output_tokens != null
    ? record.input_tokens + record.output_tokens
    : null;
  const showTotal = record.total_tokens != null && record.total_tokens !== partsTotal;
  const reportedPrefix = showTotal && partsTotal != null ? "已报" : "";
  const fields = [
    `${reportedPrefix}${_formatInputWithCache(record.input_tokens, record.cached_tokens, record.cache_hit_rate)}`,
    `${reportedPrefix}输出 ${formatted(record.output_tokens)}`,
  ];
  if (record.cache_creation_tokens != null) fields.push(`缓存写入 ${formatted(record.cache_creation_tokens)}`);
  if (showTotal) {
    fields.push(`合计 ${formatted(record.total_tokens)}`);
  }
  return fields.join(" · ");
}

function _formatInputWithCache(inputTokens, cachedTokens, cacheHitRate) {
  const inpStr = formatted(inputTokens);
  if (cachedTokens != null) {
    let rateStr = "";
    if (cacheHitRate != null) {
      rateStr = ` · ${Math.round(cacheHitRate * 100)}%`;
    } else if (inputTokens != null && inputTokens > 0) {
      rateStr = ` · ${Math.round((cachedTokens / inputTokens) * 100)}%`;
    }
    return `输入 ${inpStr} · 缓存命中 ${formatted(cachedTokens)}${rateStr}`;
  }
  return `输入 ${inpStr}`;
}

export function renderCardTokenFooter(usageData, { visible = true, detailButtons = false } = {}) {
  const gen = usageData?.generation;
  const conf = usageData?.confirmation;

  if (!gen && !conf) return null;

  const footer = document.createElement("div");
  footer.className = "information-row turn-token-footer";
  const label = document.createElement("div");
  label.className = "information-label";
  label.textContent = "用量";
  const details = document.createElement("details");
  footer.append(label, details);
  if (!visible) footer.hidden = true;

  const row = document.createElement("div");
  row.className = "turn-token-row";

  if (gen) {
    const item = document.createElement("div");
    item.className = "turn-token-item";
    const tag = document.createElement("span");
    tag.className = "token-tag";
    tag.textContent = "生成";
    const val = document.createElement("span");
    val.className = "token-val";
    val.textContent = renderStageCounts(gen);
    item.append(tag, val);
    row.appendChild(item);

    if (detailButtons && (gen.calls?.length > 0)) {
      const genBtn = document.createElement("button");
      genBtn.className = "turn-token-detail-btn";
      genBtn.type = "button";
      genBtn.textContent = "生成明细";
      genBtn.title = "生成管线模块明细";
      genBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        _openPipelineDialog(usageData, "generation", genBtn);
      });
      item.appendChild(genBtn);
    }
  }

  if (conf) {
    const item = document.createElement("div");
    item.className = "turn-token-item";
    const tag = document.createElement("span");
    tag.className = "token-tag";
    tag.textContent = "确认";
    const val = document.createElement("span");
    val.className = "token-val";
    val.textContent = renderStageCounts(conf);
    item.append(tag, val);
    row.appendChild(item);

    if (detailButtons && (conf.calls?.length > 0)) {
      const confBtn = document.createElement("button");
      confBtn.className = "turn-token-detail-btn";
      confBtn.type = "button";
      confBtn.textContent = "确认明细";
      confBtn.title = "确认管线模块明细";
      confBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        _openPipelineDialog(usageData, "confirmation", confBtn);
      });
      item.appendChild(confBtn);
    }
  }

  const summary = document.createElement("summary");
  const stages = [gen, conf].filter(Boolean);
  const complete = stages.every(stage => totalCount(stage) != null
    && (stage.calls || []).every(call => totalCount(call) != null));
  const count = document.createElement("span");
  count.textContent = !stages.some(hasUsage) ? NO_USAGE
    : complete ? `${formatted(stages.reduce((total, stage) => total + totalCount(stage), 0))} tokens`
      : "记录不完整";
  const toggle = document.createElement("span");
  toggle.className = "token-usage-toggle";
  toggle.textContent = "展开详情";
  details.ontoggle = () => { toggle.textContent = details.open ? "收起详情" : "展开详情"; };
  summary.append(count, toggle);
  details.appendChild(summary);

  details.appendChild(row);
  return footer;
}

const _USAGE_STORAGE_KEY = "loreloop_token_usage_v1";

function _persistUsageStore(store) {
  try {
    const data = {};
    for (const [key, val] of store) {
      data[key] = val;
    }
    sessionStorage.setItem(_USAGE_STORAGE_KEY, JSON.stringify(data));
  } catch {
    // Quota exceeded or storage unavailable — non-critical.
  }
}

function _restoreUsageStore() {
  try {
    const raw = sessionStorage.getItem(_USAGE_STORAGE_KEY);
    if (!raw) return new Map();
    const data = JSON.parse(raw);
    if (!data || typeof data !== "object") return new Map();
    const map = new Map();
    for (const [key, val] of Object.entries(data)) {
      if (val && typeof val === "object") map.set(key, val);
    }
    return map;
  } catch {
    return new Map();
  }
}

export function createTokenUsageController({ node }) {
  let visible = false;
  let operationId = null;
  let operationType = "";
  let records = [];

  let pendingGenerationUsage = null;
  let pendingConfirmationUsage = null;
  const turnUsageStore = _restoreUsageStore();

  const render = () => {
    document.querySelectorAll(".turn-token-footer").forEach((el) => {
      el.hidden = !visible;
    });
  };

  const setVisible = (nextVisible) => {
    visible = nextVisible === true;
    render();
  };

  const calculateCurrentSummary = () => {
    const counts = Object.fromEntries(COUNT_FIELDS.map(key => [key, null]));
    for (const r of records) {
      for (const key of COUNT_FIELDS) {
        const value = key === "total_tokens" ? totalCount(r) : r[key];
        if (value !== null) counts[key] = (counts[key] ?? 0) + value;
      }
    }
    return {
      ...counts,
      cache_hit_rate: (counts.cached_tokens !== null && counts.input_tokens > 0)
        ? Math.min(1, Math.round((counts.cached_tokens / counts.input_tokens) * 10000) / 10000)
        : null,
      calls: [...records],
    };
  };

  const handleEvent = (event) => {
    if (event.step === "operation_started") {
      const nextOperationId = event.data?.operation_id || null;
      operationType = event.data?.operation_type || "";
      if (nextOperationId !== operationId || event.data?.resumed === true) {
        operationId = nextOperationId;
        records = [];
        if (GENERATION_OPERATIONS.has(operationType)) pendingGenerationUsage = null;
        if (operationType === "confirmation") pendingConfirmationUsage = null;
      }
      return;
    }
    if (event.step !== "llm_usage") return;
    const data = event.data || {};
    const task = String(data.task || "").trim();
    if (!task) return;
    records.push({
      task,
      call_index: Math.max(1, Number(data.call_index) || 1),
      attempt: Math.max(1, Number(data.attempt) || 1),
      ...Object.fromEntries(COUNT_FIELDS.map(key => [key, tokenCount(data[key])])),
      cache_hit_rate: data.cache_hit_rate ?? null,
      reported: data.reported === true,
    });

    const summary = calculateCurrentSummary();
    if (GENERATION_OPERATIONS.has(operationType)) {
      pendingGenerationUsage = summary;
    } else if (operationType === "confirmation") {
      pendingConfirmationUsage = summary;
    }
  };

  const getCurrentPendingUsage = () => ({
    generation: pendingGenerationUsage,
    confirmation: pendingConfirmationUsage,
  });

  const clearPendingUsage = () => {
    pendingGenerationUsage = null;
    pendingConfirmationUsage = null;
  };

  const getVariantUsage = (turnId) => {
    if (!turnId) return null;
    return turnUsageStore.get(String(turnId)) || null;
  };

  const saveVariantGenerationUsage = (turnId) => {
    if (!turnId || !pendingGenerationUsage) return;
    const key = String(turnId);
    const existing = turnUsageStore.get(key) || {};
    turnUsageStore.set(key, {
      generation: { ...pendingGenerationUsage },
      confirmation: existing.confirmation || null,
    });
    _persistUsageStore(turnUsageStore);
  };

  const saveVariantConfirmationUsage = (turnId) => {
    if (!turnId) return;
    const key = String(turnId);
    const existing = turnUsageStore.get(key) || {};
    const conf = pendingConfirmationUsage
      ? { ...pendingConfirmationUsage }
      : null;
    if (!existing.generation && !conf) return;
    turnUsageStore.set(key, {
      generation: existing.generation || null,
      confirmation: conf,
    });
    _persistUsageStore(turnUsageStore);
  };

  const saveFullVariantUsage = (turnId, usage) => {
    if (!turnId) return;
    const key = String(turnId);
    const gen = usage?.generation || null;
    const conf = usage?.confirmation || null;
    if (!gen && !conf) return;
    turnUsageStore.set(key, { generation: gen, confirmation: conf });
    _persistUsageStore(turnUsageStore);
  };

  const removeVariantUsage = (turnId) => {
    if (!turnId) return;
    turnUsageStore.delete(String(turnId));
    _persistUsageStore(turnUsageStore);
  };

  const cleanUpUnconfirmedVariants = (keepTurnId, allVariantTurnIds) => {
    const keep = String(keepTurnId);
    let changed = false;
    for (const id of allVariantTurnIds) {
      const key = String(id);
      if (key !== keep && turnUsageStore.has(key)) {
        turnUsageStore.delete(key);
        changed = true;
      }
    }
    if (changed) _persistUsageStore(turnUsageStore);
  };

  const isVisible = () => visible;

  return {
    handleEvent,
    setVisible,
    isVisible,
    getCurrentPendingUsage,
    clearPendingUsage,
    getVariantUsage,
    showVariantUsage: (usage) => {}, // no-op: panel is removed
    saveVariantGenerationUsage,
    saveVariantConfirmationUsage,
    saveFullVariantUsage,
    removeVariantUsage,
    cleanUpUnconfirmedVariants,
    turnUsageStore,
  };
}

function _openPipelineDialog(usageData, pipeline, anchorEl) {
  openTokenUsagePipelineDialog({
    dialog: document.getElementById("tokenUsageDialog"),
    contentEl: document.getElementById("tokenUsageDialogContent"),
    usageData,
    pipeline,
    anchorEl,
  });
}

export function openTokenUsagePipelineDialog({ dialog, contentEl, usageData, pipeline, anchorEl }) {
  if (!dialog || !contentEl) return;

  const calls = usageData?.[pipeline]?.calls || [];
  contentEl.replaceChildren();

  if (calls.length === 0) {
    contentEl.appendChild(
      _el("div", "token-usage-dialog-empty", "当前凭证无记录调用明细"),
    );
  } else {
    for (const call of calls) {
      const task = String(call.task || "").trim();
      const callIndex = Math.max(1, Number(call.call_index) || 1);
      const attempt = Math.max(1, Number(call.attempt) || 1);
      const row = _el("div", "token-usage-dialog-row");
      const name = _el(
        "div",
        "token-usage-dialog-name",
        `${TASK_LABELS[task] || task}${
          callIndex > 1 ? ` #${callIndex}` : ""
        }${attempt > 1 ? ` · 尝试 ${attempt}` : ""}`,
      );
      const counts = _el("div", "token-usage-dialog-counts");
      counts.appendChild(_el("span", "", renderStageCounts(call)));
      row.append(name, counts);
      contentEl.appendChild(row);
    }
  }

  dialog.setAttribute("aria-label", `${PIPELINE_LABELS[pipeline] || pipeline}用量明细`);
  const close = dialog.querySelector("#closeTokenUsageBtn");
  const dismiss = () => {
    if (dialog.hidePopover) dialog.hidePopover();
    else dialog.removeAttribute("open");
    if (anchorEl?.isConnected) anchorEl.focus({ preventScroll: true });
  };
  if (close) close.onclick = dismiss;
  dialog.onkeydown = (event) => {
    if (event.key === "Escape") {
      event.preventDefault();
      dismiss();
    }
  };
  if (dialog.showPopover) dialog.showPopover();
  else dialog.setAttribute("open", "");

  if (anchorEl) {
    const rect = anchorEl.getBoundingClientRect();
    const dialogRect = dialog.getBoundingClientRect();
    let top = rect.bottom + 8;
    let left = rect.left - dialogRect.width / 2 + rect.width / 2;
    if (left < 10) left = 10;
    if (left + dialogRect.width > window.innerWidth - 10) {
      left = window.innerWidth - dialogRect.width - 10;
    }
    if (top + dialogRect.height > window.innerHeight - 10) {
      top = Math.max(10, rect.top - dialogRect.height - 8);
    }
    dialog.style.margin = "0";
    dialog.style.bottom = "auto";
    dialog.style.right = "auto";
    dialog.style.top = `${top}px`;
    dialog.style.left = `${left}px`;
  }
  close?.focus({ preventScroll: true });
}

function _el(tag, className, text) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text !== undefined) el.textContent = text;
  return el;
}
