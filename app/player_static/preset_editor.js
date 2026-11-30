import {
  createUserOpeningPreset,
  downloadUserOpeningPreset,
  getUserOpeningPreset,
  updateUserOpeningPreset,
  validateUserOpeningPresetImport,
} from "./api.js";
import {
  CLOCK_PHASES,
  HOOK_KINDS,
  SETTING_KINDS,
  SETTING_KIND_LABELS,
  WORLD_STYLES,
  createEmptyEvent,
  createEmptyFact,
  createEmptyHook,
  createEmptyNpc,
  createEmptyPreset,
  createEmptySetting,
  ensureImportedKeys,
  findAssetReferences,
  normalizeLoadedPreset,
  presetSummaryCounts,
  removeEvent,
  removeNpc,
  removeSetting,
  serializePresetForSave,
  setEventStatus,
  setNpcStatus,
} from "./preset_draft.js";

const ABILITY_SYSTEMS = ["无超自然", "低超自然", "魔法", "灵能", "科技奇迹", "自定义"];
const GENDERS = ["男", "女", "其他"];
const FAILURE_SEVERITIES = ["宽容", "适中", "真实残酷"];
const POWER_PREVALENCES = ["罕见", "少数人掌握", "较为常见", "社会基础"];
const POWER_DIFFICULTIES = ["困难", "适中", "轻松"];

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

function choiceChip(label, checked, onToggle, { inline = false } = {}) {
  const el = node("button", `choice-chip${inline ? " choice-chip-inline" : ""}`);
  el.type = "button";
  el.setAttribute("role", "checkbox");
  el.setAttribute("aria-checked", String(Boolean(checked)));
  el.append(node("span", "chip-box", "✓"), document.createTextNode(label));
  el.onclick = () => onToggle(!checked);
  return el;
}

function field(labelText, control, { required = false, note = "", wide = false } = {}) {
  const wrap = node("label", wide ? "wide" : "");
  const span = node("span", "", labelText);
  if (required) {
    span.append(node("em", "req", note ? `* ${note}` : "*"));
  } else if (note) {
    span.append(node("em", "", note));
  } else {
    span.append(node("em", "", "可选"));
  }
  wrap.append(span, control);
  return wrap;
}

function textInput(value, onInput, { placeholder = "", maxLength = null, type = "text", min = null, max = null } = {}) {
  const input = node("input");
  input.type = type;
  input.value = value ?? "";
  if (placeholder) input.placeholder = placeholder;
  if (maxLength) input.maxLength = maxLength;
  if (min !== null) input.min = String(min);
  if (max !== null) input.max = String(max);
  input.oninput = () => onInput(input.value);
  return input;
}

function textareaInput(value, onInput, { rows = 2, placeholder = "", maxLength = null } = {}) {
  const area = node("textarea");
  area.rows = rows;
  area.value = value ?? "";
  if (placeholder) area.placeholder = placeholder;
  if (maxLength) area.maxLength = maxLength;
  area.oninput = () => onInput(area.value);
  return area;
}

function selectInput(options, value, onChange) {
  const select = node("select");
  for (const item of options) {
    const opt = document.createElement("option");
    if (typeof item === "string") {
      opt.value = item;
      opt.textContent = item;
    } else {
      opt.value = item.value;
      opt.textContent = item.label;
    }
    opt.selected = opt.value === value;
    select.append(opt);
  }
  select.onchange = () => onChange(select.value);
  return select;
}

export function createPresetEditor({
  canManage,
  onBusyChange,
  onBack,
  onSaved,
  onStartPreset,
  showConfirm,
  showToast,
  reportError,
}) {
  const container = document.getElementById("presetEditorContent");
  const footer = document.getElementById("presetEditorFooter");
  const fileInput = document.getElementById("importPresetJsonInput");

  let presetId = null;
  let draft = createEmptyPreset();
  let baselineJson = "";
  let activeTab = "basic";
  let selectedSettingIdx = 0;
  let selectedNpcIdx = 0;
  let selectedEventIdx = 0;
  let busy = false;
  let editorError = "";

  let importFile = null;
  let importPreview = null;
  let importError = "";

  function setBusy(value) {
    busy = value;
    onBusyChange?.(value);
    renderFooter();
  }

  function snapshot() {
    return JSON.stringify(draft);
  }

  function isDirty() {
    return snapshot() !== baselineJson;
  }

  function markBaseline() {
    baselineJson = snapshot();
  }

  async function canLeave() {
    if (busy) return false;
    if (!isDirty()) return true;
    return Boolean(await showConfirm({
      title: "放弃未保存的修改？",
      message: "当前预设的改动尚未保存，离开后将丢失这些修改。",
      confirmText: "放弃修改",
      cancelText: "继续编辑",
      isDanger: true,
    }));
  }

  async function open({ presetId: id = null, tab = "basic" } = {}) {
    activeTab = tab || "basic";
    editorError = "";
    importFile = null;
    importPreview = null;
    importError = "";
    selectedSettingIdx = 0;
    selectedNpcIdx = 0;
    selectedEventIdx = 0;

    if (!id) {
      presetId = null;
      draft = createEmptyPreset();
      markBaseline();
      render();
      return;
    }

    presetId = id;
    draft = createEmptyPreset();
    markBaseline();
    container.replaceChildren(node("p", "journey-help", "正在读取预设内容……"));
    setBusy(true);
    try {
      const data = await getUserOpeningPreset(id);
      draft = normalizeLoadedPreset(data.preset);
      markBaseline();
    } catch (cause) {
      reportError?.(cause);
      editorError = cause?.message || "暂时无法读取预设内容，请返回重试。";
    } finally {
      setBusy(false);
    }
    render();
  }

  async function savePreset({ startAfter = false } = {}) {
    if (busy || !canManage()) return;
    editorError = "";
    const payload = serializePresetForSave(draft);
    setBusy(true);
    try {
      const saved = presetId
        ? await updateUserOpeningPreset(presetId, payload)
        : await createUserOpeningPreset(payload);
      presetId = saved.id;
      draft = normalizeLoadedPreset(saved.preset);
      markBaseline();
      onSaved?.(presetId);
      showToast(startAfter ? "预设已保存，正在创建旅程……" : "预设已保存");
      render();
      if (startAfter) {
        setBusy(false);
        await onStartPreset({ user_preset_id: presetId });
        return;
      }
    } catch (cause) {
      reportError?.(cause);
      editorError = cause?.message || "保存失败，请检查必填项。";
      render();
      document.getElementById("presetEditorError")?.scrollIntoView({ behavior: "smooth", block: "center" });
    } finally {
      setBusy(false);
    }
  }

  async function handleExportCurrent() {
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
      showToast(cause?.message || "导出失败");
    } finally {
      setBusy(false);
    }
  }

  function selectImportFile(files) {
    if (busy || !files?.length) return;
    importFile = null;
    importPreview = null;
    importError = "";
    if (files.length !== 1) {
      importError = "每次只能导入一个 JSON 文件。";
    } else if (!/\.json$/i.test(files[0].name) && files[0].type !== "application/json") {
      importError = "请选择 JSON 文件。";
    } else {
      importFile = files[0];
    }
    render();
  }

  async function runImportCheck() {
    if (busy || !importFile) return;
    importError = "";
    importPreview = null;
    setBusy(true);
    render();
    try {
      let document;
      try {
        document = JSON.parse(await importFile.text());
      } catch {
        importError = `无法读取“${importFile.name}”，请检查文件是否为有效的 JSON。`;
        return;
      }
      const result = await validateUserOpeningPresetImport(ensureImportedKeys(document));
      importPreview = result.preset;
    } catch (cause) {
      reportError?.(cause);
      importError = cause?.message || "导入内容未通过校验。";
    } finally {
      setBusy(false);
      render();
    }
  }

  function applyImportPreview() {
    if (busy || !importPreview) return;
    draft = normalizeLoadedPreset(importPreview);
    selectedSettingIdx = 0;
    selectedNpcIdx = 0;
    selectedEventIdx = 0;
    importPreview = null;
    importFile = null;
    importError = "";
    activeTab = "basic";
    showToast("预设已导入，请保存");
    render();
  }

  function renderBasicTab() {
    const band = node("section", "creation-band");
    const cfg = draft.config;
    const setup = draft.campaign_setup;
    const opening = draft.opening;

    // Group 1: Preset Name & Description
    const g1 = node("div", "creation-group");
    const g1h = node("div", "creation-group-heading");
    g1h.append(node("h2", "", "预设名称"), node("p", "", "用于在预设库中识别这套开局"));
    const g1f = node("div", "creation-fields");
    g1f.append(
      field("预设名称", textInput(draft.name, (v) => {
        draft.name = v;
        const h1 = document.getElementById("presetEditorTitle");
        if (h1) h1.textContent = v.trim() || (presetId ? "编辑预设" : "新建预设");
      }, { placeholder: "例如：雾港钟楼夜", maxLength: 80 }), { required: true, wide: true }),
      field("简介", textareaInput(draft.description, (v) => { draft.description = v; }, { rows: 2, placeholder: "简短介绍这套开局的氛围与看点", maxLength: 600 }), { wide: true }),
    );
    g1.append(g1h, g1f);

    // Group 2: World & Protagonist
    const g2 = node("div", "creation-group");
    const g2h = node("div", "creation-group-heading");
    g2h.append(node("h2", "", "世界与主角"), node("p", "", "故事发生在哪里，你将扮演谁"));
    const g2f = node("div", "creation-fields");
    g2f.append(
      field("世界名称", textInput(cfg.world_name, (v) => { cfg.world_name = v; }, { placeholder: "例如：雾港旧城" }), { required: true }),
      field("世界风格", selectInput(WORLD_STYLES, cfg.world_style, (v) => { cfg.world_style = v; render(); }), { required: true }),
      field("能力体系", selectInput(ABILITY_SYSTEMS, cfg.ability_system, (v) => { cfg.ability_system = v; render(); }), { required: true }),
      field("失败惩罚", selectInput(FAILURE_SEVERITIES, cfg.failure_severity, (v) => { cfg.failure_severity = v; }), { required: true }),
    );
    if (cfg.world_style === "自定义") {
      g2f.append(field("自定义世界风格", textareaInput(cfg.custom_world_style || "", (v) => { cfg.custom_world_style = v; }, { rows: 2, placeholder: "描述这个世界的美学、氛围与时代特征" }), { required: true, wide: true }));
    }
    if (cfg.ability_system === "自定义") {
      g2f.append(field("自定义能力体系", textareaInput(cfg.custom_ability_system || "", (v) => { cfg.custom_ability_system = v; }, { rows: 2, placeholder: "说明这个世界的能力来源、边界与常见形式" }), { required: true, wide: true }));
    }
    g2f.append(
      field("主角姓名", textInput(cfg.protagonist_name, (v) => { cfg.protagonist_name = v; }, { placeholder: "例如：沈砚" }), { required: true }),
      field("性别", selectInput(GENDERS, cfg.protagonist_gender, (v) => { cfg.protagonist_gender = v; }), { required: true }),
      field("年龄", textInput(cfg.protagonist_age ?? "", (v) => { cfg.protagonist_age = v; }, { type: "number", min: 0, placeholder: "留空不限" })),
      node("div"),
      field("主角介绍", textareaInput(cfg.protagonist_introduction, (v) => { cfg.protagonist_introduction = v; }, { rows: 2, placeholder: "介绍主角的身份、过往与处境" }), { required: true, wide: true }),
      field("故事期待", textareaInput(cfg.story_expectation, (v) => { cfg.story_expectation = v; }, { rows: 2, placeholder: "希望这段旅程侧重怎样的体验与走向", maxLength: 1200 }), { required: true, wide: true }),
    );
    g2.append(g2h, g2f);

    // Group 3: World Conventions (CampaignSetupProposal — required in both modes)
    const g3 = node("div", "creation-group");
    const g3h = node("div", "creation-group-heading");
    g3h.append(node("h2", "", "世界惯例"), node("p", "", "这个世界的日常秩序与力量边界"));
    const g3f = node("div", "creation-fields");
    g3f.append(
      field("货币单位", textInput(setup.currency_unit, (v) => { setup.currency_unit = v; }, { placeholder: "例如：银币", maxLength: 40 }), { required: true }),
      field("力量普及率", selectInput(POWER_PREVALENCES, setup.power_prevalence, (v) => { setup.power_prevalence = v; }), { required: true }),
      field("文明与技术基准", textareaInput(setup.civilization_baseline, (v) => { setup.civilization_baseline = v; }, { rows: 2, placeholder: "概括普通人日常可用的技术与生产水平", maxLength: 200 }), { required: true, wide: true }),
      field("主要存在主体", textareaInput((setup.peoples_and_beings || []).join("\n"), (v) => { setup.peoples_and_beings = v.split(/\r?\n/); }, { rows: 2, placeholder: "每行一项，每项不超过 10 字" }), { required: true, note: "每行一项" }),
      field("主导势力", textareaInput((setup.dominant_powers || []).join("\n"), (v) => { setup.dominant_powers = v.split(/\r?\n/); }, { rows: 2, placeholder: "每行一项，1 至 3 项，每项不超过 10 字" }), { required: true, note: "1–3 项" }),
      field("力量来源", textInput(setup.power_source, (v) => { setup.power_source = v; }, { placeholder: "例如：魔法", maxLength: 120 }), { required: true }),
      field("力量习得难度", selectInput(POWER_DIFFICULTIES, setup.power_learning_difficulty, (v) => { setup.power_learning_difficulty = v; }), { required: true }),
      field("力量限制", textareaInput(setup.power_limitation, (v) => { setup.power_limitation = v; }, { rows: 2, placeholder: "概括这套力量不能突破的边界", maxLength: 80 }), { required: true, wide: true }),
      field("世界主要冲突", textareaInput((setup.major_world_conflicts || []).join("\n"), (v) => { setup.major_world_conflicts = v.split(/\r?\n/); }, { rows: 2, placeholder: "每行一项，1 至 2 项，每项不超过 50 字" }), { required: true, wide: true, note: "1–2 项" }),
    );
    g3.append(g3h, g3f);

    // Group 4: Opening Scene State
    const g4 = node("div", "creation-group");
    const g4h = node("div", "creation-group-heading");
    g4h.append(node("h2", "", "开场局面"), node("p", "", "故事拉开帷幕时的地点、时间与在场人物"));
    const g4f = node("div", "creation-fields");
    const clockWrap = node("div", "preset-clock-row");
    clockWrap.append(
      textInput(opening.world_clock?.day ?? 1, (v) => { opening.world_clock.day = v; }, { type: "number", min: 1, placeholder: "第几日" }),
      selectInput(CLOCK_PHASES, opening.world_clock?.phase || "清晨", (v) => { opening.world_clock.phase = v; }),
    );
    g4f.append(
      field("起始地点", textInput(opening.location?.name || "", (v) => { opening.location.name = v; }, { placeholder: "例如：钟楼典当行" }), { required: true }),
      field("起始时间", clockWrap, { note: "默认第 1 日清晨" }),
      field("地点描述", textareaInput(opening.location?.description || "", (v) => { opening.location.description = v; }, { rows: 2, placeholder: "描绘开场所在地的环境与氛围" }), { required: true, wide: true }),
      field("初始金钱", textInput(opening.resources?.money ?? "", (v) => { opening.resources.money = v; }, { type: "number", min: 0 })),
      field("主角初始状态", textInput(opening.visible_status || "", (v) => { opening.visible_status = v; }, { placeholder: "例如：旅途疲惫、大衣微湿" })),
    );

    const activeNpcs = draft.npcs.filter((n) => n.status === "active");
    const partWrap = node("div", "wide");
    const partLabel = node("span", "preset-field-title", "首章在场人物 ");
    partLabel.append(node("em", "", activeNpcs.length ? "从开局登场的人物中点选" : "先在「人物」页添加开局登场的人物"));
    partWrap.append(partLabel);
    if (activeNpcs.length) {
      const group = node("div", "choice-group");
      for (const npc of activeNpcs) {
        const checked = (opening.participant_keys || []).includes(npc.key);
        group.append(choiceChip(npc.name || "未命名人物", checked, (next) => {
          const list = new Set(opening.participant_keys || []);
          if (next) list.add(npc.key); else list.delete(npc.key);
          opening.participant_keys = [...list];
          render();
        }));
      }
      partWrap.append(group);
    }
    g4f.append(partWrap);
    g4.append(g4h, g4f);

    // Group 5: Opening Prose Mode
    const g5 = node("div", "creation-group");
    const g5h = node("div", "creation-group-heading");
    g5h.append(node("h2", "", "首章开场"), node("p", "", "选择由系统续写首章，或直接填入你写好的开场正文"));
    const g5f = node("div", "creation-fields");
    const modeSwitch = node("div", "wide mode-switch");
    const autoBtn = button("", "mode-card", () => { opening.mode = "auto"; render(); });
    autoBtn.setAttribute("aria-pressed", String(opening.mode !== "authored"));
    autoBtn.append(
      node("strong", "", "自动生成开场"),
      node("small", "", "创建旅程后由系统根据你的设定撰写首章，生成后可自由审阅与修改。"),
    );
    const authoredBtn = button("", "mode-card", () => { opening.mode = "authored"; render(); });
    authoredBtn.setAttribute("aria-pressed", String(opening.mode === "authored"));
    authoredBtn.append(
      node("strong", "", "自行撰写开场"),
      node("small", "", "直接写好首章正文，创建旅程后立刻从这里开始冒险。"),
    );
    modeSwitch.append(autoBtn, authoredBtn);
    g5f.append(modeSwitch);

    if (opening.mode === "authored") {
      g5f.append(
        field("开场正文", textareaInput(opening.scene_text || "", (v) => { opening.scene_text = v; }, { rows: 7, placeholder: "写下故事的第一章正文……" }), { required: true, wide: true }),
        field("结尾引导语", textInput(opening.closing_prompt || "", (v) => { opening.closing_prompt = v; }, { placeholder: "例如：眼前的局面已然展开，你打算怎么做？", maxLength: 1200 }), { wide: true }),
      );
    }
    g5.append(g5h, g5f);

    band.append(g1, g2, g3, g4, g5);
    return band;
  }

  function renderSettingsTab() {
    const wb = node("section", "asset-workbench");
    const sidebar = node("aside", "asset-sidebar");
    const head = node("div", "asset-sidebar-head");
    head.append(
      node("strong", "", `世界设定 (${draft.settings.length})`),
      button("＋ 新增", "text-button", () => {
        draft.settings.push(createEmptySetting(draft.settings));
        selectedSettingIdx = draft.settings.length - 1;
        render();
      }),
    );
    sidebar.append(head);

    draft.settings.forEach((item, index) => {
      const btn = button("", "asset-item", () => { selectedSettingIdx = index; render(); });
      btn.setAttribute("aria-selected", String(index === selectedSettingIdx));
      const rowHead = node("div", "asset-item-head");
      rowHead.append(node("span", "asset-item-name", item.name || "未命名设定"));
      const kindLabel = SETTING_KIND_LABELS[item.kind] || item.kind;
      const pubCount = (item.public_facts || []).filter((f) => String(f.text || "").trim()).length;
      const hidCount = (item.hidden_facts || []).filter((f) => String(f.text || "").trim()).length;
      btn.append(rowHead, node("span", "asset-item-sub", `${kindLabel} · 公开 ${pubCount} / 隐情 ${hidCount}`));
      sidebar.append(btn);
    });

    const editor = node("div", "asset-editor");
    if (!draft.settings.length) {
      editor.append(node("p", "journey-help", "还没有世界设定。点击左侧「＋ 新增」添加地点、势力、物品或传说。"));
      wb.append(sidebar, editor);
      return wb;
    }

    selectedSettingIdx = Math.max(0, Math.min(selectedSettingIdx, draft.settings.length - 1));
    const current = draft.settings[selectedSettingIdx];
    const edHead = node("div", "asset-editor-head");
    edHead.append(
      node("h3", "", current.name || "未命名设定"),
      button("删除", "journey-quiet journey-danger", async () => {
        const refs = findAssetReferences(draft, "setting", current.key);
        if (refs.length) {
          const ok = await showConfirm({
            title: "删除被关联的设定？",
            message: `“${current.name || "未命名设定"}”正被以下内容引用：${refs.join("、")}。删除后将同步移除这些关联。`,
            confirmText: "确认删除",
            isDanger: true,
          });
          if (!ok) return;
        }
        removeSetting(draft, selectedSettingIdx);
        selectedSettingIdx = Math.max(0, selectedSettingIdx - 1);
        render();
      }),
    );
    editor.append(edHead);

    const fields = node("div", "creation-fields");
    fields.append(
      field("名称", textInput(current.name, (v) => {
        current.name = v;
        edHead.querySelector("h3").textContent = v.trim() || "未命名设定";
        const activeBtn = sidebar.querySelector('[aria-selected="true"] .asset-item-name');
        if (activeBtn) activeBtn.textContent = v.trim() || "未命名设定";
      }, { maxLength: 10, placeholder: "最多 10 字" }), { required: true, note: "最多 10 字" }),
      field("类型", selectInput(SETTING_KINDS, current.kind, (v) => { current.kind = v; render(); }), { required: true }),
      field("概要", textareaInput(current.summary, (v) => { current.summary = v; }, { rows: 2, maxLength: 100, placeholder: "用一两句话概括这项设定（最多 100 字）" }), { required: true, wide: true, note: "最多 100 字" }),
    );

    const renderFactList = (title, listKey, max) => {
      const wrap = node("div", "wide");
      const bar = node("div", "preset-sub-head");
      bar.append(node("span", "", `${title}（最多 ${max} 条）`));
      if ((current[listKey] || []).length < max) {
        bar.append(button("＋ 添加一条", "text-button", () => {
          const allFacts = [...(current.public_facts || []), ...(current.hidden_facts || [])];
          current[listKey].push(createEmptyFact(allFacts));
          render();
        }));
      }
      wrap.append(bar);
      const list = node("div", "sub-list");
      (current[listKey] || []).forEach((fact, fIdx) => {
        const row = node("div", "sub-row");
        row.append(
          textInput(fact.text, (v) => { fact.text = v; }, { maxLength: 120, placeholder: "填写一条具体事实" }),
          button("×", "journey-quiet journey-danger", () => {
            current[listKey].splice(fIdx, 1);
            render();
          }),
        );
        list.append(row);
      });
      wrap.append(list);
      return wrap;
    };

    fields.append(
      renderFactList("公开事实", "public_facts", 5),
      renderFactList("不为人知的隐情", "hidden_facts", 3),
    );

    const others = draft.settings.filter((s) => s.key !== current.key);
    if (others.length) {
      const relWrap = node("div", "wide");
      relWrap.append(node("span", "preset-field-title", "关联设定"));
      const group = node("div", "choice-group");
      for (const other of others) {
        const checked = (current.related_setting_keys || []).includes(other.key);
        group.append(choiceChip(other.name || "未命名设定", checked, (next) => {
          const set = new Set(current.related_setting_keys || []);
          if (next && set.size < 6) set.add(other.key); else set.delete(other.key);
          current.related_setting_keys = [...set];
          render();
        }));
      }
      relWrap.append(group);
      fields.append(relWrap);
    }

    editor.append(fields);
    wb.append(sidebar, editor);
    return wb;
  }

  function renderNpcsTab() {
    const wb = node("section", "asset-workbench");
    const sidebar = node("aside", "asset-sidebar");
    const head = node("div", "asset-sidebar-head");
    head.append(
      node("strong", "", `人物 (${draft.npcs.length})`),
      button("＋ 新增", "text-button", () => {
        draft.npcs.push(createEmptyNpc(draft.npcs));
        selectedNpcIdx = draft.npcs.length - 1;
        render();
      }),
    );
    sidebar.append(head);

    draft.npcs.forEach((npc, index) => {
      const btn = button("", "asset-item", () => { selectedNpcIdx = index; render(); });
      btn.setAttribute("aria-selected", String(index === selectedNpcIdx));
      const rowHead = node("div", "asset-item-head");
      rowHead.append(
        node("span", "asset-item-name", npc.name || "未命名人物"),
        npc.status === "active"
          ? node("span", "live-dot", "开局登场")
          : node("span", "dormant-label", "留作伏笔"),
      );
      btn.append(rowHead, node("span", "asset-item-sub", npc.role || "尚未填写身份"));
      sidebar.append(btn);
    });

    const editor = node("div", "asset-editor");
    if (!draft.npcs.length) {
      editor.append(node("p", "journey-help", "还没有预设人物。点击左侧「＋ 新增」创建开局登场或留作伏笔的人物。"));
      wb.append(sidebar, editor);
      return wb;
    }

    selectedNpcIdx = Math.max(0, Math.min(selectedNpcIdx, draft.npcs.length - 1));
    const current = draft.npcs[selectedNpcIdx];
    const edHead = node("div", "asset-editor-head");
    edHead.append(
      node("h3", "", current.name || "未命名人物"),
      button("删除", "journey-quiet journey-danger", async () => {
        const refs = findAssetReferences(draft, "npc", current.key);
        if (refs.length) {
          const ok = await showConfirm({
            title: "删除被关联的人物？",
            message: `“${current.name || "未命名人物"}”正被以下内容引用：${refs.join("、")}。删除后将同步移除这些关联。`,
            confirmText: "确认删除",
            isDanger: true,
          });
          if (!ok) return;
        }
        removeNpc(draft, selectedNpcIdx);
        selectedNpcIdx = Math.max(0, selectedNpcIdx - 1);
        render();
      }),
    );
    editor.append(edHead);

    const fields = node("div", "creation-fields");
    const statusSwitch = node("div", "wide mode-switch");
    const activeBtn = button("", "mode-card", () => { setNpcStatus(draft, selectedNpcIdx, "active"); render(); });
    activeBtn.setAttribute("aria-pressed", String(current.status === "active"));
    activeBtn.append(
      node("strong", "", "开局即登场"),
      node("small", "", "故事开始时便已在场或为已知人物，可安排出现在首章中。"),
    );
    const prepBtn = button("", "mode-card", () => { setNpcStatus(draft, selectedNpcIdx, "prepared"); render(); });
    prepBtn.setAttribute("aria-pressed", String(current.status === "prepared"));
    prepBtn.append(
      node("strong", "", "留作伏笔"),
      node("small", "", "暂不露面，留待剧情推进到合适时机再顺势引出。"),
    );
    statusSwitch.append(activeBtn, prepBtn);
    fields.append(statusSwitch);

    fields.append(
      field("姓名", textInput(current.name, (v) => {
        current.name = v;
        edHead.querySelector("h3").textContent = v.trim() || "未命名人物";
        const activeName = sidebar.querySelector('[aria-selected="true"] .asset-item-name');
        if (activeName) activeName.textContent = v.trim() || "未命名人物";
      }, { maxLength: 120 }), { required: true }),
      field("身份", textInput(current.role, (v) => { current.role = v; }, { placeholder: "例如：典当行东家" }), { required: true }),
      field("外貌特征", textInput(current.appearance, (v) => { current.appearance = v; }, { placeholder: "衣着、神态与醒目特征" }), { required: true }),
      field("性格特质", textInput(current.personality_trait, (v) => { current.personality_trait = v; }, { maxLength: 60, placeholder: "例如：精明克制、话留三分" }), { required: true }),
      field("核心动机", textInput(current.core_motivation, (v) => { current.core_motivation = v; }, { placeholder: "这个人物最想达成或守住什么" }), { required: true, wide: true }),
      field("隐藏秘密", textInput(current.hidden_secret, (v) => { current.hidden_secret = v; }, { placeholder: "外人不知晓的过往、弱点或算计" }), { required: true, wide: true }),
      field("冲突风格", textInput(current.conflict_style, (v) => { current.conflict_style = v; }, { placeholder: "面对威胁或分歧时的行事方式" }), { required: true }),
      field("社交风格", textInput(current.social_style, (v) => { current.social_style = v; }, { placeholder: "待人接物与说话方式" }), { required: true }),
      field("所属势力", textInput(current.faction || "", (v) => { current.faction = v; })),
      field("别名", textInput((current.aliases || []).join("，"), (v) => { current.aliases = v.split(/[，,]/); }, { placeholder: "多个别名用逗号分隔" })),
    );

    if (draft.settings.length) {
      const setWrap = node("div", "wide");
      setWrap.append(node("span", "preset-field-title", "关联设定"));
      const group = node("div", "choice-group");
      for (const setting of draft.settings) {
        const checked = (current.source_setting_keys || []).includes(setting.key);
        group.append(choiceChip(setting.name || "未命名设定", checked, (next) => {
          const set = new Set(current.source_setting_keys || []);
          if (next && set.size < 4) set.add(setting.key); else set.delete(setting.key);
          current.source_setting_keys = [...set];
          render();
        }));
      }
      setWrap.append(group);
      fields.append(setWrap);
    }

    editor.append(fields);
    wb.append(sidebar, editor);
    return wb;
  }

  function renderEventsTab() {
    const wb = node("section", "asset-workbench");
    const sidebar = node("aside", "asset-sidebar");
    const head = node("div", "asset-sidebar-head");
    head.append(
      node("strong", "", `事件 (${draft.events.length})`),
      button("＋ 新增", "text-button", () => {
        draft.events.push(createEmptyEvent(draft.events));
        selectedEventIdx = draft.events.length - 1;
        render();
      }),
    );
    sidebar.append(head);

    draft.events.forEach((ev, index) => {
      const btn = button("", "asset-item", () => { selectedEventIdx = index; render(); });
      btn.setAttribute("aria-selected", String(index === selectedEventIdx));
      const rowHead = node("div", "asset-item-head");
      rowHead.append(
        node("span", "asset-item-name", ev.title || "未命名事件"),
        ev.status === "hidden"
          ? node("span", "live-dot", "开局触发")
          : node("span", "dormant-label", "备用事件"),
      );
      btn.append(rowHead, node("span", "asset-item-sub", `预计持续 ${ev.duration_phases || 12} 个时段`));
      sidebar.append(btn);
    });

    const editor = node("div", "asset-editor");
    if (!draft.events.length) {
      editor.append(node("p", "journey-help", "还没有预设事件。点击左侧「＋ 新增」添加开局触发或备用事件。"));
      wb.append(sidebar, editor);
      return wb;
    }

    selectedEventIdx = Math.max(0, Math.min(selectedEventIdx, draft.events.length - 1));
    const current = draft.events[selectedEventIdx];
    const edHead = node("div", "asset-editor-head");
    edHead.append(
      node("h3", "", current.title || "未命名事件"),
      button("删除", "journey-quiet journey-danger", () => {
        removeEvent(draft, selectedEventIdx);
        selectedEventIdx = Math.max(0, selectedEventIdx - 1);
        render();
      }),
    );
    editor.append(edHead);

    const fields = node("div", "creation-fields");
    const statusSwitch = node("div", "wide mode-switch");
    const activeBtn = button("", "mode-card", () => { setEventStatus(draft.events, selectedEventIdx, "hidden"); render(); });
    activeBtn.setAttribute("aria-pressed", String(current.status === "hidden"));
    activeBtn.append(
      node("strong", "", "开局触发"),
      node("small", "", "故事开始时便已在暗中酝酿，随时间推移逐步浮现。最多同时设置 1 件。"),
    );
    const prepBtn = button("", "mode-card", () => { setEventStatus(draft.events, selectedEventIdx, "prepared"); render(); });
    prepBtn.setAttribute("aria-pressed", String(current.status === "prepared"));
    prepBtn.append(
      node("strong", "", "备用事件"),
      node("small", "", "开局暂不触发，待当前风波平息后择机引出。"),
    );
    statusSwitch.append(activeBtn, prepBtn);
    fields.append(statusSwitch);

    fields.append(
      field("事件标题", textInput(current.title, (v) => {
        current.title = v;
        edHead.querySelector("h3").textContent = v.trim() || "未命名事件";
        const activeName = sidebar.querySelector('[aria-selected="true"] .asset-item-name');
        if (activeName) activeName.textContent = v.trim() || "未命名事件";
      }), { required: true }),
      field("持续时段", textInput(current.duration_phases ?? 12, (v) => { current.duration_phases = v; }, { type: "number", min: 1, max: 140 }), { required: true, note: "1–140" }),
      field("事件主旨", textInput(current.subject, (v) => { current.subject = v; }, { placeholder: "一句话概括正在发生什么事" }), { required: true, wide: true }),
      field("幕后脉络", textareaInput(current.conception, (v) => { current.conception = v; }, { rows: 2, maxLength: 800, placeholder: "说明事件的起因、矛盾与推演方向" }), { required: true, wide: true }),
      field("推进目标", textInput(current.intent, (v) => { current.intent = v; }, { placeholder: "事件主导方想达成什么" }), { required: true }),
      field("执行手段", textInput(current.plan, (v) => { current.plan = v; }, { placeholder: "准备通过什么方式推进" }), { required: true }),
      field("深层意图", textInput(current.macro_intent, (v) => { current.macro_intent = v; }, { placeholder: "这件事在更大局势中的意义" }), { required: true, wide: true }),
      field("初始局势", textareaInput((current.current_situation || []).join("\n"), (v) => { current.current_situation = v.split(/\r?\n/); }, { rows: 2, placeholder: "每行一条当前已发生的背景事实" }), { required: true, wide: true, note: "每行一条" }),
      field("若无人干预的后果", textareaInput(current.world_impact?.description || "", (v) => { current.world_impact = { description: v }; }, { rows: 2, placeholder: "事件到期仍未解决时，会对世界造成什么变化" }), { required: true, wide: true }),
    );

    if (current.status === "prepared") {
      fields.append(
        field("触发时机提示", textareaInput(current.activation_hint || "", (v) => { current.activation_hint = v; }, { rows: 2, placeholder: "例如：当主角开始追查账簿或接触港口卫队后适合引出" }), { wide: true }),
      );
    }

    if (draft.npcs.length) {
      const actorWrap = node("div", "wide");
      actorWrap.append(node("span", "preset-field-title", "牵涉人物"));
      const group = node("div", "choice-group");
      for (const npc of draft.npcs) {
        const checked = (current.actors || []).includes(npc.key);
        group.append(choiceChip(npc.name || "未命名人物", checked, (next) => {
          const set = new Set(current.actors || []);
          if (next) set.add(npc.key); else set.delete(npc.key);
          current.actors = [...set];
          render();
        }));
      }
      actorWrap.append(group);
      fields.append(actorWrap);
    }

    if (draft.settings.length) {
      const setWrap = node("div", "wide");
      setWrap.append(node("span", "preset-field-title", "关联设定"));
      const group = node("div", "choice-group");
      for (const setting of draft.settings) {
        const checked = (current.source_setting_keys || []).includes(setting.key);
        group.append(choiceChip(setting.name || "未命名设定", checked, (next) => {
          const set = new Set(current.source_setting_keys || []);
          if (next && set.size < 4) set.add(setting.key); else set.delete(setting.key);
          current.source_setting_keys = [...set];
          if (current.source_setting_keys.length !== 1) current.source_facts = [];
          else {
            const onlyKey = current.source_setting_keys[0];
            current.source_facts = (current.source_facts || []).filter((ref) => ref.setting_key === onlyKey);
          }
          render();
        }));
      }
      setWrap.append(group);
      fields.append(setWrap);

      if ((current.source_setting_keys || []).length === 1) {
        const setting = draft.settings.find((s) => s.key === current.source_setting_keys[0]);
        const allFacts = setting ? [...(setting.public_facts || []), ...(setting.hidden_facts || [])].filter((f) => String(f.text || "").trim()) : [];
        if (allFacts.length) {
          const factWrap = node("div", "wide");
          factWrap.append(node("span", "preset-field-title", `引用「${setting.name}」中的具体事实`));
          const fGroup = node("div", "choice-group");
          for (const fact of allFacts) {
            const checked = (current.source_facts || []).some((ref) => ref.setting_key === setting.key && ref.fact_key === fact.key);
            const label = fact.text.length > 28 ? `${fact.text.slice(0, 28)}…` : fact.text;
            fGroup.append(choiceChip(label, checked, (next) => {
              const list = (current.source_facts || []).filter((ref) => !(ref.setting_key === setting.key && ref.fact_key === fact.key));
              if (next && list.length < 8) list.push({ setting_key: setting.key, fact_key: fact.key });
              current.source_facts = list;
              render();
            }));
          }
          factWrap.append(fGroup);
          fields.append(factWrap);
        }
      }
    }

    // Hook pool
    const hookWrap = node("div", "wide");
    const hookBar = node("div", "preset-sub-head");
    hookBar.append(
      node("span", "", "事件线索（至少 1 条）"),
      button("＋ 添加线索", "text-button", () => {
        current.hook_pool.push(createEmptyHook(current.hook_pool));
        render();
      }),
    );
    hookWrap.append(hookBar);
    const hookList = node("div", "sub-list");
    (current.hook_pool || []).forEach((hook, hIdx) => {
      const card = node("div", "sub-card");
      const top = node("div", "preset-hook-head");
      const kindSelect = selectInput(HOOK_KINDS, hook.kind, (v) => { hook.kind = v; });
      kindSelect.className = "preset-hook-kind";
      top.append(kindSelect);
      const topRight = node("div", "preset-hook-actions");
      if (current.status === "hidden") {
        const isOpening = (current.opening_hook_ids || []).includes(hook.hook_id);
        topRight.append(choiceChip("首章即可察觉", isOpening, (next) => {
          const set = new Set(current.opening_hook_ids || []);
          if (next) set.add(hook.hook_id); else set.delete(hook.hook_id);
          current.opening_hook_ids = [...set];
          render();
        }, { inline: true }));
      }
      if (current.hook_pool.length > 1) {
        topRight.append(button("删除", "journey-quiet journey-danger", () => {
          current.hook_pool.splice(hIdx, 1);
          current.opening_hook_ids = (current.opening_hook_ids || []).filter((id) => id !== hook.hook_id);
          render();
        }));
      }
      top.append(topRight);
      card.append(
        top,
        textInput(hook.content, (v) => { hook.content = v; }, { placeholder: "玩家能够察觉到的具体线索描述" }),
        textInput((hook.trigger_anchors || []).join("，"), (v) => { hook.trigger_anchors = v.split(/[，,]/); }, { placeholder: "触发关键词（至少 1 个，逗号分隔，例如：码头，雾钟）" }),
      );
      hookList.append(card);
    });
    hookWrap.append(hookList);
    fields.append(hookWrap);

    editor.append(fields);
    wb.append(sidebar, editor);
    return wb;
  }

  function renderImportTab() {
    const band = node("section", "creation-band");
    const group = node("div", "creation-group");
    const head = node("div", "creation-group-heading");
    head.append(
      node("h2", "", "导入预设"),
      node("p", "", "每个 JSON 文件须包含一套完整预设。"),
    );
    const fields = node("div", "creation-fields");

    const drop = node("div", "wide import-drop");
    drop.append(node("p", "", importFile ? importFile.name : "选择或拖放一个 JSON 文件"));
    const choose = button("选择文件", "journey-secondary", () => fileInput?.click());
    choose.disabled = busy;
    const actions = node("div", "preset-drop-actions");
    actions.append(choose);
    if (importFile) {
      const check = button("检查并预览", "journey-secondary", runImportCheck);
      check.disabled = busy;
      actions.append(check);
    }
    drop.append(actions);
    drop.ondragover = (e) => { e.preventDefault(); drop.classList.add("is-dragover"); };
    drop.ondragleave = () => drop.classList.remove("is-dragover");
    drop.ondrop = (e) => {
      e.preventDefault();
      drop.classList.remove("is-dragover");
      selectImportFile(e.dataTransfer?.files);
    };
    fields.append(drop);

    if (importError) {
      const errBox = node("div", "wide journey-notice preset-notice-error");
      errBox.setAttribute("role", "alert");
      errBox.textContent = importError;
      fields.append(errBox);
    }

    if (importPreview) {
      const okBox = node("div", "wide journey-notice preset-notice-ok");
      const counts = presetSummaryCounts(importPreview);
      const msg = `“${importPreview.name}”（设定 ${counts.settings} · 人物 ${counts.npcs} · 事件 ${counts.events}）。确认后将替换编辑器中的内容，保存后才会写入预设库。`;
      okBox.append(node("span", "", msg), button("确认导入", "primary-action", applyImportPreview));
      fields.append(okBox);
    }

    group.append(head, fields);
    band.append(group);
    return band;
  }

  function renderFooter() {
    if (!footer) return;
    footer.replaceChildren();
    const counts = presetSummaryCounts(draft);
    const summary = node("div", "draft-summary");
    summary.append(
      document.createTextNode("世界设定 "), node("strong", "", String(counts.settings)),
      document.createTextNode(" · 人物 "), node("strong", "", String(counts.npcs)),
      document.createTextNode(" · 事件 "), node("strong", "", String(counts.events)),
    );
    const actions = node("div", "journey-heading-actions");
    const saveBtn = button("保存预设", "journey-secondary", () => savePreset({ startAfter: false }));
    const startBtn = button("保存并开始旅程", "primary-action", () => savePreset({ startAfter: true }));
    saveBtn.disabled = busy || !canManage();
    startBtn.disabled = busy || !canManage();
    actions.append(saveBtn, startBtn);
    footer.append(summary, actions);
  }

  function render() {
    if (!container) return;
    container.replaceChildren();

    const backWrap = node("div", "preset-back-row");
    backWrap.append(button("‹ 返回预设库", "journey-quiet", () => onBack?.()));
    container.append(backWrap);

    const heading = node("div", "journey-heading");
    const title = node("h1", "", draft.name.trim() || (presetId ? "编辑预设" : "新建预设"));
    title.id = "presetEditorTitle";
    title.tabIndex = -1;
    const headActions = node("div", "journey-heading-actions");
    headActions.append(button("导入 JSON", "journey-secondary", () => { activeTab = "import"; render(); }));
    if (presetId) {
      headActions.append(button("导出 JSON", "journey-quiet", handleExportCurrent));
    }
    heading.append(title, headActions);
    container.append(heading);

    if (editorError) {
      const alert = node("div", "journey-notice preset-notice-error");
      alert.id = "presetEditorError";
      alert.setAttribute("role", "alert");
      alert.textContent = editorError;
      container.append(alert);
    }

    const tabs = node("div", "creation-stages preset-editor-tabs");
    tabs.setAttribute("role", "tablist");
    tabs.setAttribute("aria-label", "预设分区");
    const tabDefs = [
      ["basic", "1 基础设定", null],
      ["settings", "2 世界设定", draft.settings.length],
      ["npcs", "3 人物", draft.npcs.length],
      ["events", "4 事件", draft.events.length],
      ["import", "5 导入预设", null],
    ];
    for (const [key, label, count] of tabDefs) {
      const btn = button("", "", () => { activeTab = key; render(); });
      btn.setAttribute("role", "tab");
      btn.setAttribute("aria-selected", String(activeTab === key));
      btn.append(document.createTextNode(label));
      if (count !== null) btn.append(node("span", "tab-count", String(count)));
      tabs.append(btn);
    }
    bindTablistArrows(tabs);
    container.append(tabs);

    if (activeTab === "basic") container.append(renderBasicTab());
    else if (activeTab === "settings") container.append(renderSettingsTab());
    else if (activeTab === "npcs") container.append(renderNpcsTab());
    else if (activeTab === "events") container.append(renderEventsTab());
    else container.append(renderImportTab());

    renderFooter();
  }

  function bind() {
    if (fileInput) {
      fileInput.onchange = () => {
        selectImportFile(fileInput.files);
        fileInput.value = "";
      };
    }
  }

  return {
    open,
    bind,
    canLeave,
    isDirty,
    isBusy: () => busy,
    refreshControls: renderFooter,
  };
}
