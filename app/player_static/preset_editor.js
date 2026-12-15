import {
  compileUserOpeningPreset,
  createUserOpeningPreset,
  discardUserOpeningPresetDraft,
  importUserOpeningPreset,
  generatePresetCampaignSetup,
  getUserOpeningPreset,
  updateUserOpeningPreset,
  validateUserOpeningPresetImport,
} from "./api.js";
import {
  CLOCK_PHASES,
  MAX_ACTIVATION_HINT_LENGTH,
  MAX_EVENT_OBSTACLES,
  MAX_INITIAL_EVENT_FACTS,
  MAX_PINNED_INITIAL_EVENT_FACTS,
  MAX_OPENING_PARTICIPANTS,
  MAX_PLAYER_REWARDS_LENGTH,
  MAX_RESOLUTION_CRITERIA_LENGTH,
  MIN_EVENT_OBSTACLES,
  SETTING_KINDS,
  SETTING_KIND_LABELS,
  WORLD_STYLES,
  addNpc,
  campaignSetupForEditor,
  createEmptyEvent,
  createEmptyEventFact,
  createEmptyFact,
  createEmptyPreset,
  createEmptySetting,
  ensureImportedKeys,
  findAssetReferences,
  initialEventFactError,
  normalizeLoadedPreset,
  presetSummaryCounts,
  removeEvent,
  removeNpc,
  removeSetting,
  serializePresetConfig,
  serializePresetForSave,
  setEventStatus,
  setNpcStatus,
  validatePresetDraft,
} from "./preset_draft.js";

const STEPS = [
  ["basic", "基础设定"],
  ["settings", "世界设定"],
  ["npcs", "人物"],
  ["events", "事件"],
  ["opening", "开场"],
];

const COMPILE_STEPS = {
  scene_facts: "提取场景事实",
  scene_summary: "生成开场摘要",
  continuity: "分析未决事项",
  action_preview: "生成行动建议",
  npc_profile: "分析人物动态",
};

const ABILITY_SYSTEMS = ["无超自然", "低超自然", "魔法", "灵能", "科技奇迹", "自定义"];
const GENDERS = ["男", "女", "其他"];
const FAILURE_SEVERITIES = ["宽容", "适中", "真实残酷"];
const POWER_PREVALENCES = ["罕见", "少数人掌握", "较为常见", "社会基础"];
const POWER_DIFFICULTIES = ["困难", "适中", "轻松"];
const MAX_INITIAL_ITEMS = 6;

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

function textInput(value, onInput, { placeholder = "", type = "text", min = null, max = null } = {}) {
  const input = node("input");
  input.type = type;
  input.value = value ?? "";
  if (placeholder) input.placeholder = placeholder;
  if (min !== null) input.min = String(min);
  if (max !== null) input.max = String(max);
  input.oninput = () => onInput(input.value);
  return input;
}

function textareaInput(value, onInput, { rows = 2, placeholder = "" } = {}) {
  const area = node("textarea");
  area.rows = rows;
  area.value = value ?? "";
  if (placeholder) area.placeholder = placeholder;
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
}) {
  const container = document.getElementById("presetEditorContent");
  const footer = document.getElementById("presetEditorFooter");
  const fileInput = document.getElementById("importPresetJsonInput");

  let presetId = null;
  let published = null;
  let hasDraft = false;
  let compileAbort = null;
  let compileStatus = "";
  let publishing = false;
  let draft = createEmptyPreset();
  let baselineJson = "";
  let activeTab = "basic";
  let selectedSettingIdx = 0;
  let selectedNpcIdx = 0;
  let selectedEventIdx = 0;
  let busy = false;
  let editorError = "";
  let fieldErrors = {};
  let generatingSetup = false;
  let setupError = "";

  let importFile = null;
  let importPreview = null;
  let importError = "";

  function setBusy(value) {
    busy = value;
    onBusyChange?.(value);
    renderFooter();
  }

  function clearEditorError() {
    editorError = "";
    container.querySelector("#presetEditorError")?.remove();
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

  function clearFieldError(path, wrap, control) {
    if (!path || !fieldErrors[path]) return;
    delete fieldErrors[path];
    wrap?.classList.remove("is-invalid");
    control?.removeAttribute("aria-invalid");
    wrap?.querySelector(".preset-field-error")?.remove();
  }

  function hasPrefixError(prefix) {
    return Object.keys(fieldErrors).some((key) => key === prefix || key.startsWith(`${prefix}.`));
  }

  function hasStepError(step) {
    if (step === "basic") {
      return Object.keys(fieldErrors).some(
        (key) => !key.startsWith("settings.") && !key.startsWith("npcs.") && !key.startsWith("events.") && !key.startsWith("opening."),
      );
    }
    return hasPrefixError(step);
  }

  function boundField(labelText, control, { required = false, note = "", wide = false, errorPath = null } = {}) {
    const wrap = field(labelText, control, { required, note, wide });
    if (errorPath) {
      control.dataset.errorPath = errorPath;
      const err = fieldErrors[errorPath];
      if (err) {
        wrap.classList.add("is-invalid");
        control.setAttribute("aria-invalid", "true");
        const msg = node("small", "preset-field-error", err);
        msg.setAttribute("role", "alert");
        wrap.append(msg);
      }
      const clear = () => clearFieldError(errorPath, wrap, control);
      control.addEventListener("input", clear);
      control.addEventListener("change", clear);
    }
    return wrap;
  }

  function focusField(path) {
    const target = container?.querySelector(`[data-error-path="${CSS.escape(path)}"]`);
    if (!target) return;
    target.scrollIntoView({ behavior: "smooth", block: "center" });
    if (typeof target.focus === "function") target.focus({ preventScroll: true });
  }

  async function open({ presetId: id = null, tab = "basic", focusCompile = false } = {}) {
    published = null;
    hasDraft = false;
    compileStatus = "";
    activeTab = id && tab === "import" ? "basic" : tab || "basic";
    editorError = "";
    fieldErrors = {};
    setupError = "";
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
      adoptSaved(data);
    } catch (cause) {
      editorError = cause?.message || "暂时无法读取预设内容，请返回重试。";
    } finally {
      setBusy(false);
    }
    render();
    if (focusCompile) document.getElementById("compilePresetBtn")?.focus();
  }

  function adoptSaved(data) {
    presetId = data.id;
    published = data.published;
    hasDraft = data.has_draft;
    draft = normalizeLoadedPreset(data.preset);
    markBaseline();
  }

  function sameContent(left, right) {
    if (!right) return false;
    const content = preset => {
      const { name, description, compiled_opening, ...rest } = preset;
      return JSON.stringify(rest);
    };
    return content(left) === content(serializePresetForSave(normalizeLoadedPreset(right)));
  }

  async function savePreset({ startAfter = false, compile = false } = {}) {
    if (busy || !canManage()) return;
    let payload = serializePresetForSave(draft);
    const check = validatePresetDraft(payload, draft);
    if (!check.valid) {
      editorError = "";
      fieldErrors = check.errors;
      activeTab = check.first.step;
      if (check.first.step === "settings" && check.first.index !== null) selectedSettingIdx = check.first.index;
      if (check.first.step === "npcs" && check.first.index !== null) selectedNpcIdx = check.first.index;
      if (check.first.step === "events" && check.first.index !== null) selectedEventIdx = check.first.index;
      render();
      focusField(check.first.path);
      showToast("请补充标红的必填项");
      return;
    }
    fieldErrors = {};
    if (compile && !await showConfirm({
      title: "解析并发布预设",
      message: "将调用一次模型整理序章内容；完成后每次开档都会直接复用，无需重复调用。",
      confirmText: "开始解析",
    })) return;
    if (busy || !canManage()) return;
    if (!compile && !hasDraft && sameContent(payload, published)) {
      payload = { ...published, name: payload.name, description: payload.description };
    }
    clearEditorError();
    setBusy(true);
    let savedId = null;
    try {
      if (compile) {
        if (!presetId) {
          const created = await createUserOpeningPreset(payload);
          adoptSaved(created);
          onSaved?.(presetId);
        }
        compileAbort = new AbortController();
        compileStatus = "正在准备解析……";
        publishing = false;
        container.inert = true;
        renderFooter();
        let result;
        await compileUserOpeningPreset(presetId, payload, event => {
          if (event.step === "preset_compiled") result = event.data;
          else if (event.step === "draft_saved") {
            hasDraft = true;
            markBaseline();
          } else if (event.step === "publishing") {
            publishing = true;
            compileStatus = "正在发布正式版……";
          } else if (COMPILE_STEPS[event.step]) {
            compileStatus = `解析中 · ${COMPILE_STEPS[event.step]}`;
          }
          renderFooter();
        }, compileAbort.signal);
        if (!result) throw new Error("解析未返回发布结果，请返回预设库核实或重试。");
        adoptSaved(result);
        showToast("预设已解析并发布");
      } else {
        const saved = presetId
          ? await updateUserOpeningPreset(presetId, payload)
          : await createUserOpeningPreset(payload);
        adoptSaved(saved);
        savedId = saved.has_published && !saved.has_draft ? saved.id : null;
        showToast(saved.has_draft ? "草稿已保存" : "预设已保存");
      }
      onSaved?.(presetId);
    } catch (cause) {
      if (compile) {
        if (presetId) onSaved?.(presetId);
        editorError = compileAbort?.signal.aborted ? "解析已取消，草稿已保留。" : cause?.message || "解析失败，请重试。";
      } else {
        editorError = cause?.message || "保存失败，请检查填写内容。";
      }
    } finally {
      compileAbort = null;
      compileStatus = "";
      publishing = false;
      container.inert = false;
      setBusy(false);
    }
    render();
    if (editorError) {
      document.getElementById("presetEditorError")?.scrollIntoView({ behavior: "smooth", block: "center" });
      return;
    }
    if (compile) {
      await onBack?.();
      return;
    }
    if (startAfter && savedId) await onStartPreset({ user_preset_id: savedId });
  }

  async function discardDraft() {
    if (busy || !canManage()) return;
    if (!await showConfirm({
      title: "放弃草稿？", message: "将恢复为已发布的正式版。",
      confirmText: "放弃草稿", isDanger: true,
    })) return;
    if (busy || !canManage()) return;
    clearEditorError();
    setBusy(true);
    try {
      adoptSaved(await discardUserOpeningPresetDraft(presetId));
      onSaved?.(presetId);
      showToast("草稿已放弃");
    } catch (cause) {
      editorError = cause?.message || "放弃草稿失败，请重试。";
    } finally {
      setBusy(false);
      render();
    }
  }

  function goToStep(step, focusId = "presetEditorTitle") {
    if (busy) return;
    activeTab = step;
    render();
    window.scrollTo({ top: 0, behavior: "instant" });
    document.getElementById(focusId)?.focus({ preventScroll: true });
  }

  async function generateCampaignSetup() {
    if (busy || !canManage()) return;
    const config = serializePresetConfig(draft.config);
    generatingSetup = true;
    setupError = "";
    setBusy(true);
    render();
    try {
      const result = await generatePresetCampaignSetup(config);
      draft.campaign_setup = campaignSetupForEditor(result.campaign_setup);
      showToast("世界惯例已生成");
    } catch (cause) {
      setupError = cause?.message || "世界惯例生成失败，请重试。";
    } finally {
      generatingSetup = false;
      setBusy(false);
      render();
      document.getElementById("generatePresetCampaignSetupBtn")?.focus({ preventScroll: true });
    }
  }

  function selectImportFile(files) {
    if (busy || activeTab !== "import" || !files?.length) return;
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
      importError = cause?.message || "导入内容未通过校验。";
    } finally {
      setBusy(false);
      render();
    }
  }

  function isPublishedImport(preset) {
    return preset.opening.mode !== "authored" || Boolean(preset.compiled_opening);
  }

  async function applyImportPreview() {
    if (busy || !importPreview || !canManage()) return;
    const payload = importPreview;
    importError = "";
    setBusy(true);
    render();
    let saved;
    try {
      saved = await (isPublishedImport(payload)
        ? importUserOpeningPreset(payload)
        : createUserOpeningPreset(payload));
    } catch (cause) {
      importError = cause?.message || "无法保存导入的预设，请重试。";
    } finally {
      setBusy(false);
    }
    if (!saved) {
      render();
      return;
    }
    adoptSaved(saved);
    onSaved?.(saved.id);
    importPreview = null;
    importFile = null;
    selectedSettingIdx = 0;
    selectedNpcIdx = 0;
    selectedEventIdx = 0;
    if (!saved.has_published) {
      goToStep("opening");
      showToast("预设已导入为草稿");
      return;
    }
    goToStep("basic");
    showToast("预设已导入");
    try {
      await onBack?.();
    } catch (cause) {
      editorError = cause?.message || "预设已保存，暂时无法打开预览。";
      render();
    }
  }

  function renderBasicTab() {
    const band = node("section", "creation-band");
    const cfg = draft.config;
    const setup = draft.campaign_setup;
    const opening = draft.opening;

    // Group 1: Preset Name & Description
    const g1 = node("div", "creation-group");
    const g1h = node("div", "creation-group-heading");
    g1h.append(node("h2", "", "预设名称"), node("p", "", "用于在预设列表中识别这套开局"));
    const g1f = node("div", "creation-fields");
    g1f.append(
      boundField("预设名称", textInput(draft.name, (v) => {
        draft.name = v;
        const h1 = document.getElementById("presetEditorTitle");
        if (h1) h1.textContent = v.trim() || (presetId ? "编辑预设" : "新建预设");
      }, { placeholder: "例如：雾港钟楼夜" }), { required: true, wide: true, errorPath: "name" }),
      boundField("简介", textareaInput(draft.description, (v) => { draft.description = v; }, { rows: 2, placeholder: "简短介绍这套开局的氛围与看点" }), { wide: true }),
    );
    g1.append(g1h, g1f);

    // Group 2: World & Protagonist
    const g2 = node("div", "creation-group");
    const g2h = node("div", "creation-group-heading");
    g2h.append(node("h2", "", "世界与主角"), node("p", "", "故事发生在哪里，你将扮演谁"));
    const g2f = node("fieldset", "creation-fields preset-fields-group");
    g2f.disabled = generatingSetup;
    g2f.append(
      boundField("世界名称", textInput(cfg.world_name, (v) => { cfg.world_name = v; }, { placeholder: "例如：雾港旧城" }), { required: true, errorPath: "config.world_name" }),
      boundField("世界风格", selectInput(WORLD_STYLES, cfg.world_style, (v) => { cfg.world_style = v; render(); }), { required: true, errorPath: "config.world_style" }),
      boundField("能力体系", selectInput(ABILITY_SYSTEMS, cfg.ability_system, (v) => { cfg.ability_system = v; render(); }), { required: true }),
      boundField("失败惩罚", selectInput(FAILURE_SEVERITIES, cfg.failure_severity, (v) => { cfg.failure_severity = v; }), { required: true }),
    );
    if (cfg.world_style === "自定义") {
      g2f.append(boundField("自定义世界风格", textareaInput(cfg.custom_world_style || "", (v) => { cfg.custom_world_style = v; }, { rows: 2, placeholder: "描述这个世界的美学、氛围与时代特征" }), { required: true, wide: true, errorPath: "config.custom_world_style" }));
    }
    if (cfg.ability_system === "自定义") {
      g2f.append(boundField("自定义能力体系", textareaInput(cfg.custom_ability_system || "", (v) => { cfg.custom_ability_system = v; }, { rows: 2, placeholder: "说明这个世界的能力来源、边界与常见形式" }), { required: true, wide: true, errorPath: "config.custom_ability_system" }));
    }
    g2f.append(
      boundField("主角姓名", textInput(cfg.protagonist_name, (v) => { cfg.protagonist_name = v; }, { placeholder: "例如：沈砚" }), { required: true, errorPath: "config.protagonist_name" }),
      boundField("性别", selectInput(GENDERS, cfg.protagonist_gender, (v) => { cfg.protagonist_gender = v; }), { required: true }),
      boundField("年龄", textInput(cfg.protagonist_age ?? "", (v) => { cfg.protagonist_age = v; }, { type: "number", min: 0, placeholder: "留空不限" })),
      node("div"),
      boundField("主角介绍", textareaInput(cfg.protagonist_introduction, (v) => { cfg.protagonist_introduction = v; }, { rows: 2, placeholder: "介绍主角的身份、过往与处境" }), { required: true, wide: true, errorPath: "config.protagonist_introduction" }),
      boundField("故事期待", textareaInput(cfg.story_expectation, (v) => { cfg.story_expectation = v; }, { rows: 2, placeholder: "希望这段故事侧重怎样的体验与走向" }), { required: true, wide: true, errorPath: "config.story_expectation" }),
    );
    g2.append(g2h, g2f);

    // Group 3: World Conventions (CampaignSetupProposal — required in both modes)
    const g3 = node("div", "creation-group");
    const g3h = node("div", "creation-group-heading preset-campaign-heading");
    g3h.append(node("h2", "", "世界惯例"), node("p", "", "这个世界的日常秩序与力量边界"));
    const generate = button(generatingSetup ? "正在生成……" : "生成世界惯例", "journey-secondary", generateCampaignSetup);
    generate.id = "generatePresetCampaignSetupBtn";
    generate.disabled = busy || !canManage();
    g3h.append(generate);
    const g3f = node("fieldset", "creation-fields preset-fields-group");
    g3f.disabled = generatingSetup;
    if (generatingSetup || setupError) {
      const status = node("div", `wide preset-inline-status${setupError ? " is-error" : ""}`, setupError || "正在根据基础设定生成世界惯例，请稍候……");
      status.setAttribute("role", setupError ? "alert" : "status");
      g3f.append(status);
    }
    g3f.append(
      boundField("货币单位", textInput(setup.currency_unit, (v) => { setup.currency_unit = v; }, { placeholder: "例如：银币" }), { required: true, errorPath: "campaign_setup.currency_unit" }),
      boundField("力量普及率", selectInput(POWER_PREVALENCES, setup.power_prevalence, (v) => { setup.power_prevalence = v; }), { required: true }),
      boundField("时代与技术水平", textareaInput(setup.civilization_baseline, (v) => { setup.civilization_baseline = v; }, { rows: 2, placeholder: "概括普通人日常可用的技术与生产水平" }), { required: true, wide: true, errorPath: "campaign_setup.civilization_baseline" }),
      boundField("主要种族", textareaInput((setup.peoples_and_beings || []).join("\n"), (v) => { setup.peoples_and_beings = v.split(/\r?\n/); }, { rows: 2, placeholder: "每行一项，每项不超过 10 字" }), { required: true, note: "每行一项", errorPath: "campaign_setup.peoples_and_beings" }),
      boundField("主导势力", textareaInput((setup.dominant_powers || []).join("\n"), (v) => { setup.dominant_powers = v.split(/\r?\n/); }, { rows: 2, placeholder: "每行一项，1 至 3 项，每项不超过 10 字" }), { required: true, note: "1–3 项", errorPath: "campaign_setup.dominant_powers" }),
      boundField("力量来源", textInput(setup.power_source, (v) => { setup.power_source = v; }, { placeholder: "例如：魔法" }), { required: true, errorPath: "campaign_setup.power_source" }),
      boundField("力量习得难度", selectInput(POWER_DIFFICULTIES, setup.power_learning_difficulty, (v) => { setup.power_learning_difficulty = v; }), { required: true }),
      boundField("力量限制", textareaInput(setup.power_limitation, (v) => { setup.power_limitation = v; }, { rows: 2, placeholder: "概括这套力量不能突破的边界" }), { required: true, wide: true, errorPath: "campaign_setup.power_limitation" }),
      boundField("世界主要冲突", textareaInput((setup.major_world_conflicts || []).join("\n"), (v) => { setup.major_world_conflicts = v.split(/\r?\n/); }, { rows: 2, placeholder: "每行一项，1 至 2 项，每项不超过 50 字" }), { required: true, wide: true, note: "1–2 项", errorPath: "campaign_setup.major_world_conflicts" }),
    );
    g3.append(g3h, g3f);

    band.append(g1, g2, g3);
    return band;
  }

  function renderOpeningTab() {
    const band = node("section", "creation-band");
    const opening = draft.opening;

    // Group 1: Opening Scene State
    const g4 = node("div", "creation-group");
    const g4h = node("div", "creation-group-heading");
    g4h.append(node("h2", "", "开场局面"), node("p", "", "故事拉开帷幕时的地点、时间与在场人物"));
    const g4f = node("div", "creation-fields");
    g4f.append(
      boundField("起始地点", textInput(opening.location?.name || "", (v) => { opening.location.name = v; }, { placeholder: "例如：钟楼典当行" }), { required: true, errorPath: "opening.location.name" }),
      boundField("起始时间", selectInput(CLOCK_PHASES, opening.world_clock?.phase || "清晨", (v) => { opening.world_clock.phase = v; })),
      boundField("地点描述", textareaInput(opening.location?.description || "", (v) => { opening.location.description = v; }, { rows: 2, placeholder: "描绘开场所在地的环境与氛围" }), { required: true, wide: true, errorPath: "opening.location.description" }),
      boundField("初始金钱", textInput(opening.resources?.money ?? "", (v) => { opening.resources.money = v; }, { type: "number", min: 0 })),
      boundField("主角初始状态", textInput(opening.visible_status || "", (v) => { opening.visible_status = v; }, { placeholder: "例如：旅途疲惫、大衣微湿" })),
    );

    const inventory = opening.resources.inventory;
    const inventoryPath = "opening.resources.inventory";
    const inventorySection = node("div", "wide");
    const inventoryHeading = node("div", "preset-sub-head");
    const addItem = button("＋ 添加物品", "text-button", () => {
      inventory.push({ name: "", quantity: 1 });
      render();
      focusField(`${inventoryPath}.${inventory.length - 1}.name`);
    });
    addItem.id = "addPresetInventoryItem";
    addItem.disabled = inventory.length >= MAX_INITIAL_ITEMS;
    inventoryHeading.append(node("span", "", `初始物品（最多 ${MAX_INITIAL_ITEMS} 项）`), addItem);
    inventorySection.append(inventoryHeading);
    const inventoryList = node("div", "sub-list");
    inventory.forEach((item, index) => {
      const path = `${inventoryPath}.${index}`;
      const row = node("div", "sub-row");
      const inputs = node("div", "creation-fields");
      inputs.append(
        boundField("物品名称", textInput(item.name, (value) => { item.name = value; }),
          { errorPath: `${path}.name` }),
        boundField("数量", textInput(item.quantity, (value) => { item.quantity = value; },
          { type: "number", min: 1 }), { errorPath: `${path}.quantity` }),
      );
      const removeItem = button("删除", "journey-quiet journey-danger", () => {
        inventory.splice(index, 1);
        render();
        if (inventory.length) {
          focusField(`${inventoryPath}.${Math.min(index, inventory.length - 1)}.name`);
        } else {
          container.querySelector("#addPresetInventoryItem")?.focus();
        }
      });
      removeItem.setAttribute("aria-label", `删除第 ${index + 1} 项初始物品`);
      row.append(inputs, removeItem);
      inventoryList.append(row);
    });
    inventorySection.append(inventoryList);
    g4f.append(inventorySection);

    const activeNpcs = draft.npcs.filter((n) => n.status === "active");
    const partWrap = node("div", "wide");
    const partLabel = node("span", "preset-field-title", "首章在场人物 ");
    partLabel.append(node("em", "", activeNpcs.length
      ? `可取消默认勾选，最多 ${MAX_OPENING_PARTICIPANTS} 人`
      : "先在「人物」页添加开局登场的人物"));
    partWrap.append(partLabel);
    if (activeNpcs.length) {
      const group = node("div", "choice-group");
      for (const npc of activeNpcs) {
        const checked = (opening.participant_keys || []).includes(npc.key);
        const chip = choiceChip(npc.name || "未命名人物", checked, (next) => {
          const list = new Set(opening.participant_keys || []);
          if (next) list.add(npc.key); else list.delete(npc.key);
          opening.participant_keys = [...list];
          render();
        });
        chip.disabled = !checked && opening.participant_keys.length >= MAX_OPENING_PARTICIPANTS;
        group.append(chip);
      }
      partWrap.append(group);
    }
    g4f.append(partWrap);
    g4.append(g4h, g4f);

    // Group 2: Opening Prose Mode
    const g5 = node("div", "creation-group");
    const g5h = node("div", "creation-group-heading");
    g5h.append(node("h2", "", "首章开场"), node("p", "", "选择由系统续写首章，或直接填入你写好的开场正文"));
    const g5f = node("div", "creation-fields");
    const modeSwitch = node("div", "wide mode-switch");
    const autoBtn = button("", "mode-card", () => { opening.mode = "auto"; render(); });
    autoBtn.setAttribute("aria-pressed", String(opening.mode !== "authored"));
    autoBtn.append(
      node("strong", "", "动态序章"),
      node("small", "", "创建存档后由系统根据你的设定即时撰写首章，生成后可自由审阅与修改。"),
    );
    const authoredBtn = button("", "mode-card", () => { opening.mode = "authored"; render(); });
    authoredBtn.setAttribute("aria-pressed", String(opening.mode === "authored"));
    authoredBtn.append(
      node("strong", "", "固定序章"),
      node("small", "", "提前写好首章正文，创建存档后直接从这里开始游玩。"),
    );
    modeSwitch.append(autoBtn, authoredBtn);
    g5f.append(modeSwitch);

    if (opening.mode === "authored") {
      const sceneText = textareaInput(opening.scene_text || "", (value) => {
        opening.scene_text = value.replace(/(?:\r\n?|\n)(?:[ \t]*(?:\r\n?|\n))*/g, "\n\n");
      }, { rows: 9, placeholder: "写下故事的第一章正文……" });
      g5f.append(
        boundField("开场正文", sceneText, {
          required: true, wide: true, errorPath: "opening.scene_text",
        }),
        boundField("结尾引导语", textInput(opening.closing_prompt || "", (v) => { opening.closing_prompt = v; }, { placeholder: "例如：眼前的局面已然展开，你打算怎么做？" }), { wide: true }),
      );
    }
    g5.append(g5h, g5f);

    band.append(g4, g5);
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
      if (hasPrefixError(`settings.${index}`)) rowHead.append(node("span", "error-dot"));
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
    const sp = `settings.${selectedSettingIdx}`;
    fields.append(
      boundField("名称", textInput(current.name, (v) => {
        current.name = v;
        edHead.querySelector("h3").textContent = v.trim() || "未命名设定";
        const activeBtn = sidebar.querySelector('[aria-selected="true"] .asset-item-name');
        if (activeBtn) activeBtn.textContent = v.trim() || "未命名设定";
      }, { placeholder: "最多 10 字" }), { required: true, note: "最多 10 字", errorPath: `${sp}.name` }),
      boundField("类型", selectInput(SETTING_KINDS, current.kind, (v) => { current.kind = v; render(); }), { required: true }),
      boundField("概要", textareaInput(current.summary, (v) => { current.summary = v; }, { rows: 2, placeholder: "用一两句话概括这项设定（最多 100 字）" }), { required: true, wide: true, note: "最多 100 字", errorPath: `${sp}.summary` }),
      boundField("别名", textInput((current.aliases || []).join("，"), (v) => { current.aliases = v.split(/[，,]/); }, { placeholder: "正文中可能出现的别称，用逗号分隔" }), { wide: true, note: "用于别名曝光与正文高亮" }),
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
          document.getElementById(`preset-fact-${listKey}-${current[listKey].length - 1}`)?.focus();
        }));
      }
      wrap.append(bar);
      const list = node("div", "sub-list");
      const factsErr = listKey === "public_facts" ? fieldErrors[`${sp}.facts`] : null;
      (current[listKey] || []).forEach((fact, fIdx) => {
        const row = node("div", "sub-row");
        const input = textInput(fact.text, (v) => {
          fact.text = v;
          if (v.trim() && fieldErrors[`${sp}.facts`]) {
            delete fieldErrors[`${sp}.facts`];
            input.removeAttribute("aria-invalid");
            wrap.querySelector(".preset-field-error")?.remove();
          }
        }, { placeholder: "填写一条具体事实" });
        input.id = `preset-fact-${listKey}-${fIdx}`;
        if (factsErr && fIdx === 0) {
          input.setAttribute("aria-invalid", "true");
          input.dataset.errorPath = `${sp}.facts`;
        }
        row.append(
          input,
          button("×", "journey-quiet journey-danger", () => {
            current[listKey].splice(fIdx, 1);
            render();
          }),
        );
        list.append(row);
      });
      wrap.append(list);
      if (factsErr) {
        const msg = node("small", "preset-field-error", factsErr);
        msg.setAttribute("role", "alert");
        if (!wrap.querySelector("[data-error-path]")) msg.dataset.errorPath = `${sp}.facts`;
        wrap.append(msg);
      }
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
        addNpc(draft);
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
        hasPrefixError(`npcs.${index}`)
          ? node("span", "error-dot")
          : npc.status === "active"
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

    const np = `npcs.${selectedNpcIdx}`;
    fields.append(
      boundField("姓名", textInput(current.name, (v) => {
        current.name = v;
        edHead.querySelector("h3").textContent = v.trim() || "未命名人物";
        const activeName = sidebar.querySelector('[aria-selected="true"] .asset-item-name');
        if (activeName) activeName.textContent = v.trim() || "未命名人物";
      }), { required: true, errorPath: `${np}.name` }),
      boundField("身份", textInput(current.role, (v) => { current.role = v; }, { placeholder: "例如：典当行东家" }), { required: true, errorPath: `${np}.role` }),
      boundField("外貌特征", textInput(current.appearance, (v) => { current.appearance = v; }, { placeholder: "衣着、神态与醒目特征" }), { required: true, errorPath: `${np}.appearance` }),
      boundField("性格特质", textInput(current.personality_trait, (v) => { current.personality_trait = v; }, { placeholder: "例如：精明克制、话留三分" }), { required: true, errorPath: `${np}.personality_trait` }),
      boundField("核心动机", textInput(current.core_motivation, (v) => { current.core_motivation = v; }, { placeholder: "这个人物最想达成或守住什么" }), { required: true, wide: true, errorPath: `${np}.core_motivation` }),
      boundField("隐藏秘密", textInput(current.hidden_secret, (v) => { current.hidden_secret = v; }, { placeholder: "外人不知晓的过往、弱点或算计" }), { required: true, wide: true, errorPath: `${np}.hidden_secret` }),
      boundField("冲突风格", textInput(current.conflict_style, (v) => { current.conflict_style = v; }, { placeholder: "面对威胁或分歧时的行事方式" }), { required: true, errorPath: `${np}.conflict_style` }),
      boundField("社交风格", textInput(current.social_style, (v) => { current.social_style = v; }, { placeholder: "待人接物与说话方式" }), { required: true, errorPath: `${np}.social_style` }),
      boundField("所属势力", textInput(current.faction || "", (v) => { current.faction = v; })),
      boundField("别名", textInput((current.aliases || []).join("，"), (v) => { current.aliases = v.split(/[，,]/); }, { placeholder: "多个别名用逗号分隔" })),
    );

    const abilitiesPath = `${np}.known_abilities`;
    const abilities = current.known_abilities || [];
    const abilitySection = node("div", "wide");
    const abilityHeading = node("div", "preset-sub-head");
    const addAbility = button("＋ 添加能力", "text-button", () => {
      current.known_abilities = abilities;
      abilities.push({ name: "", description: "" });
      render();
      focusField(`${abilitiesPath}.${abilities.length - 1}.name`);
    });
    addAbility.id = "addPresetNpcAbility";
    addAbility.disabled = abilities.length >= 5;
    abilityHeading.append(node("span", "", "已知能力（最多 5 项）"), addAbility);
    abilitySection.append(abilityHeading);
    if (fieldErrors[abilitiesPath]) {
      const error = node("p", "preset-field-error", fieldErrors[abilitiesPath]);
      error.dataset.errorPath = abilitiesPath;
      error.tabIndex = -1;
      error.setAttribute("role", "alert");
      abilitySection.append(error);
    }
    const abilityList = node("div", "sub-list");
    abilities.forEach((ability, index) => {
      const path = `${abilitiesPath}.${index}`;
      const row = node("div", "sub-row");
      const inputs = node("div", "creation-fields");
      inputs.append(
        boundField("能力名称", textInput(ability.name, (v) => { ability.name = v; }),
          { required: true, note: "最多 25 字", errorPath: `${path}.name` }),
        boundField("能力描述", textareaInput(ability.description, (v) => { ability.description = v; }),
          { required: true, note: "最多 180 字", errorPath: `${path}.description` }),
      );
      const removeAbility = button("删除", "journey-quiet journey-danger", () => {
        abilities.splice(index, 1);
        for (const key of Object.keys(fieldErrors)) {
          if (key === abilitiesPath || key.startsWith(`${abilitiesPath}.`)) delete fieldErrors[key];
        }
        render();
        if (abilities.length) {
          focusField(`${abilitiesPath}.${Math.min(index, abilities.length - 1)}.name`);
        } else {
          container.querySelector("#addPresetNpcAbility")?.focus();
        }
      });
      removeAbility.setAttribute("aria-label", `删除第 ${index + 1} 项能力`);
      row.append(inputs, removeAbility);
      abilityList.append(row);
    });
    abilitySection.append(abilityList);
    fields.append(abilitySection);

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
        hasPrefixError(`events.${index}`)
          ? node("span", "error-dot")
          : ev.status === "staged"
            ? node("span", "live-dot", "待切入")
            : node("span", "dormant-label", "备用事件"),
      );
      btn.append(rowHead, node("span", "asset-item-sub", `预计持续 ${ev.duration_phases || 12} 个时段`));
      sidebar.append(btn);
    });

    const editor = node("div", "asset-editor");
    if (!draft.events.length) {
      editor.append(node("p", "journey-help", "还没有预设事件。点击左侧「＋ 新增」添加待切入或备用事件。"));
      wb.append(sidebar, editor);
      return wb;
    }

    selectedEventIdx = Math.max(0, Math.min(selectedEventIdx, draft.events.length - 1));
    const current = draft.events[selectedEventIdx];
    if (!Array.isArray(current.active_obstacles)) current.active_obstacles = [];
    if (!Array.isArray(current.current_situation)) current.current_situation = [createEmptyEventFact()];
    if (!current.stakes_and_resolution || typeof current.stakes_and_resolution !== "object") {
      current.stakes_and_resolution = {
        resolution_criteria: "",
        player_rewards: "",
        failure_or_ignore_impact: "",
      };
    }
    const stakes = current.stakes_and_resolution;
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
    const stagedBtn = button("", "mode-card", () => { setEventStatus(draft.events, selectedEventIdx, "staged"); render(); });
    stagedBtn.setAttribute("aria-pressed", String(current.status === "staged"));
    stagedBtn.append(
      node("strong", "", "待切入"),
      node("small", "", "故事开始时待切入当前局面，尚未触发。最多同时设置 1 件。"),
    );
    const prepBtn = button("", "mode-card", () => { setEventStatus(draft.events, selectedEventIdx, "prepared"); render(); });
    prepBtn.setAttribute("aria-pressed", String(current.status === "prepared"));
    prepBtn.append(
      node("strong", "", "备用事件"),
      node("small", "", "没有未完结事件且冷却结束后，按列表顺序依次启用，每次一件。"),
    );
    statusSwitch.append(stagedBtn, prepBtn);
    fields.append(statusSwitch);

    const ep = `events.${selectedEventIdx}`;
    fields.append(
      boundField("事件标题", textInput(current.title, (v) => {
        current.title = v;
        edHead.querySelector("h3").textContent = v.trim() || "未命名事件";
        const activeName = sidebar.querySelector('[aria-selected="true"] .asset-item-name');
        if (activeName) activeName.textContent = v.trim() || "未命名事件";
      }), { required: true, errorPath: `${ep}.title` }),
      boundField("持续时段", textInput(current.duration_phases ?? 12, (v) => { current.duration_phases = v; }, { type: "number", min: 1, max: 140 }), { required: true, note: "1–140", errorPath: `${ep}.duration_phases` }),
      boundField("事件主体", textInput(current.subject || "", (v) => { current.subject = v; }, { placeholder: "事件的核心行动方或因果主体，如某位人物、组织、群体或自然现象" }), { required: true, wide: true, errorPath: `${ep}.subject` }),
      boundField("核心冲突", textareaInput(current.conflict_core || "", (v) => { current.conflict_core = v; }, { rows: 2, placeholder: "概括事件的核心冲突与当前僵局" }), { required: true, wide: true, errorPath: `${ep}.conflict_core` }),
      boundField("发生地点", textInput(current.location || "", (v) => { current.location = v; }, { placeholder: "事件发生的具体地点或场景" }), { required: true, wide: true, errorPath: `${ep}.location` }),
    );

    const obstaclesPath = `${ep}.active_obstacles`;
    const obstaclesWrap = node("div", "wide");
    const obstacleBar = node("div", "preset-sub-head");
    const addObstacle = button("＋ 添加一条", "text-button", () => {
      if (current.active_obstacles.length >= MAX_EVENT_OBSTACLES) return;
      current.active_obstacles.push("");
      render();
      focusField(`${ep}.active_obstacles.${current.active_obstacles.length - 1}`);
    });
    addObstacle.disabled = current.active_obstacles.length >= MAX_EVENT_OBSTACLES;
    obstacleBar.append(
      node("span", "", `现场阻力（${MIN_EVENT_OBSTACLES}–${MAX_EVENT_OBSTACLES} 条）`),
      addObstacle,
    );
    obstaclesWrap.append(obstacleBar);
    if (fieldErrors[obstaclesPath]) {
      const msg = node("small", "preset-field-error", fieldErrors[obstaclesPath]);
      msg.setAttribute("role", "alert");
      msg.dataset.errorPath = obstaclesPath;
      obstaclesWrap.append(msg);
    }
    const obstacleList = node("div", "sub-list");
    current.active_obstacles.forEach((obstacle, oIdx) => {
      const path = `${ep}.active_obstacles.${oIdx}`;
      const row = node("div", "sub-row");
      const input = textareaInput(obstacle || "", (v) => {
        current.active_obstacles[oIdx] = v;
        if (v.trim() && fieldErrors[path]) {
          delete fieldErrors[path];
          input.removeAttribute("aria-invalid");
          row.querySelector(`[data-err-for="${CSS.escape(path)}"]`)?.remove();
        }
      }, { rows: 2, placeholder: "阻碍事件推进或玩家介入的具体阻力" });
      input.dataset.errorPath = path;
      if (fieldErrors[path]) input.setAttribute("aria-invalid", "true");
      const actions = node("div", "preset-row-actions");
      if (current.active_obstacles.length > MIN_EVENT_OBSTACLES) {
        actions.append(button("删除", "journey-quiet journey-danger", () => {
          current.active_obstacles.splice(oIdx, 1);
          render();
        }));
      }
      row.append(input, actions);
      if (fieldErrors[path]) {
        const msg = node("small", "preset-field-error", fieldErrors[path]);
        msg.dataset.errFor = path;
        msg.setAttribute("role", "alert");
        row.append(msg);
      }
      obstacleList.append(row);
    });
    obstaclesWrap.append(obstacleList);
    fields.append(obstaclesWrap);

    const situationPath = `${ep}.current_situation`;
    const situationWrap = node("div", "wide");
    const refreshSituationError = () => {
      if (!fieldErrors[situationPath]) return;
      const message = initialEventFactError(current.current_situation);
      const error = situationWrap.querySelector(".preset-field-error");
      if (message) {
        fieldErrors[situationPath] = message;
        if (error) error.textContent = message;
      } else {
        delete fieldErrors[situationPath];
        situationWrap.querySelector('[aria-invalid="true"]')?.removeAttribute("aria-invalid");
        error?.remove();
      }
    };
    const situationBar = node("div", "preset-sub-head");
    const addSituation = button("＋ 添加一条", "text-button", () => {
      current.current_situation.push(createEmptyEventFact());
      render();
      document.getElementById(`preset-event-fact-${selectedEventIdx}-${current.current_situation.length - 1}`)?.focus();
    });
    addSituation.disabled = current.current_situation.length >= MAX_INITIAL_EVENT_FACTS;
    situationBar.append(
      node("span", "", `当前局势（最多 ${MAX_INITIAL_EVENT_FACTS} 条，其中长期事实最多 ${MAX_PINNED_INITIAL_EVENT_FACTS} 条）`),
      addSituation,
    );
    situationWrap.append(situationBar);
    const situationList = node("div", "sub-list");
    current.current_situation.forEach((row, fIdx) => {
      const factRow = node("div", "sub-row");
      const input = textInput(row.fact || "", (v) => {
        row.fact = v;
        refreshSituationError();
      }, { placeholder: "填写一条当前已发生的背景事实" });
      input.id = `preset-event-fact-${selectedEventIdx}-${fIdx}`;
      input.setAttribute("aria-label", `当前局势 ${fIdx + 1}`);
      input.dataset.errorPath = situationPath;
      if (fieldErrors[situationPath] && fIdx === 0) {
        input.setAttribute("aria-invalid", "true");
      }
      const actions = node("div", "preset-row-actions");
      actions.append(choiceChip("长期事实", Boolean(row.pinned), (next) => {
        row.pinned = next;
        refreshSituationError();
        render();
      }, { inline: true }));
      if (current.current_situation.length > 1) {
        actions.append(button("×", "journey-quiet journey-danger", () => {
          current.current_situation.splice(fIdx, 1);
          refreshSituationError();
          render();
        }));
      }
      factRow.append(input, actions);
      situationList.append(factRow);
    });
    if (fieldErrors[situationPath]) {
      const msg = node("small", "preset-field-error", fieldErrors[situationPath]);
      msg.setAttribute("role", "alert");
      msg.dataset.errorPath = situationPath;
      situationWrap.append(msg);
    }
    situationWrap.append(situationList);
    fields.append(situationWrap);

    const stakesPath = `${ep}.stakes_and_resolution`;
    fields.append(
      boundField("收束条件", textInput(stakes.resolution_criteria || "", (v) => { stakes.resolution_criteria = v; }, { placeholder: "满足什么条件事件即告结束" }), { required: true, note: `最多 ${MAX_RESOLUTION_CRITERIA_LENGTH} 字`, errorPath: `${stakesPath}.resolution_criteria` }),
      boundField("突破收获", textInput(stakes.player_rewards || "", (v) => { stakes.player_rewards = v; }, { placeholder: "玩家解决事件后可获得的回报" }), { required: true, note: `最多 ${MAX_PLAYER_REWARDS_LENGTH} 字`, errorPath: `${stakesPath}.player_rewards` }),
      boundField("未解决后果", textareaInput(stakes.failure_or_ignore_impact || "", (v) => { stakes.failure_or_ignore_impact = v; }, { rows: 2, placeholder: "事件到期未解决或被忽略时造成的后果" }), { required: true, wide: true, errorPath: `${stakesPath}.failure_or_ignore_impact` }),
    );

    fields.append(
      boundField("事件备注", textareaInput(current.activation_hint || "", (v) => { current.activation_hint = v; }, { rows: 2, placeholder: "仅供创作参考，不影响启用顺序" }), { wide: true, note: `最多 ${MAX_ACTIVATION_HINT_LENGTH} 字`, errorPath: `${ep}.activation_hint` }),
    );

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

      const sourceSettingKeys = current.source_setting_keys || [];
      const sourceSetting = sourceSettingKeys.length === 1
        ? draft.settings.find((s) => s.key === sourceSettingKeys[0])
        : null;
      const hiddenFacts = sourceSetting
        ? (sourceSetting.hidden_facts || []).filter((f) => String(f.text || "").trim())
        : [];
      const hiddenKeys = new Set((sourceSetting?.hidden_facts || []).map((f) => f.key));
      const sourceFacts = current.source_facts || [];
      const hasInvalidRefs = sourceFacts.some(
        (ref) => !(sourceSetting && ref.setting_key === sourceSetting.key && hiddenKeys.has(ref.fact_key)),
      );
      if (hiddenFacts.length || hasInvalidRefs) {
        const factWrap = node("div", "wide");
        const title = node(
          "span",
          "preset-field-title",
          sourceSetting ? `引用「${sourceSetting.name || "未命名设定"}」中的隐情事实` : "来源事件事实",
        );
        title.append(node("em", "", " 选填，仅可引用隐情"));
        factWrap.append(title);
        const fGroup = node("div", "choice-group choice-group-stacked");
        for (const fact of hiddenFacts) {
          const checked = sourceFacts.some((ref) => ref.setting_key === sourceSetting.key && ref.fact_key === fact.key);
          fGroup.append(choiceChip(fact.text, checked, (next) => {
            const list = (current.source_facts || []).filter(
              (ref) => !(ref.setting_key === sourceSetting.key && ref.fact_key === fact.key),
            );
            if (next && list.length < 8) list.push({ setting_key: sourceSetting.key, fact_key: fact.key });
            current.source_facts = list;
            render();
          }));
        }
        sourceFacts.forEach((ref, refIndex) => {
          if (sourceSetting && ref.setting_key === sourceSetting.key && hiddenKeys.has(ref.fact_key)) return;
          const refSetting = draft.settings.find((s) => s.key === ref.setting_key);
          const publicFact = refSetting?.public_facts?.find((f) => f.key === ref.fact_key);
          const hiddenFact = refSetting?.hidden_facts?.find((f) => f.key === ref.fact_key);
          const detail = publicFact
            ? `公开事实「${publicFact.text || ref.fact_key}」不可作为事件来源`
            : hiddenFact
              ? `隐情「${hiddenFact.text || ref.fact_key}」不属于当前关联设定`
              : `失效引用「${ref.fact_key}」`;
          fGroup.append(button(`${detail} · 移除`, "text-button journey-danger", () => {
            current.source_facts = (current.source_facts || []).filter((_item, index) => index !== refIndex);
            render();
          }));
        });
        factWrap.append(fGroup);
        for (const [path, message] of Object.entries(fieldErrors)) {
          if (path === `${ep}.source_facts` || path.startsWith(`${ep}.source_facts.`)) {
            const msg = node("small", "preset-field-error", message);
            msg.setAttribute("role", "alert");
            msg.dataset.errorPath = path;
            factWrap.append(msg);
          }
        }
        fields.append(factWrap);
      }
    }

    editor.append(fields);
    wb.append(sidebar, editor);
    return wb;
  }

  function renderImportTab() {
    const band = node("section", "creation-band");
    const group = node("div", "creation-group");
    const head = node("div", "creation-group-heading");
    head.append(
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
      const importHint = isPublishedImport(importPreview)
        ? "确认后将保存为正式版，并在我的预设中打开预览。"
        : "确认后将保存为草稿，可在编辑页继续解析发布。";
      const msg = `“${importPreview.name}”（设定 ${counts.settings} · 人物 ${counts.npcs} · 事件 ${counts.events}）。${importHint}`;
      const confirm = button(busy ? "正在导入…" : "确认导入", "primary-action", applyImportPreview);
      confirm.disabled = busy;
      okBox.append(node("span", "", msg), confirm);
      fields.append(okBox);
    }

    group.append(head, fields);
    band.append(group);
    return band;
  }

  function refreshSaveActions() {
    const save = footer?.querySelector("[data-authored-preset-save]");
    if (!save) return;
    const metadataOnly = !hasDraft && published && sameContent(serializePresetForSave(draft), published);
    save.textContent = metadataOnly ? "保存预设" : "保存草稿";
    const compile = footer.querySelector("#compilePresetBtn");
    if (compile) compile.disabled = save.disabled || Boolean(metadataOnly);
  }

  function renderFooter() {
    if (!footer) return;
    footer.replaceChildren();
    footer.hidden = activeTab === "import";
    if (footer.hidden) return;
    const counts = presetSummaryCounts(draft);
    const summary = node("div", "draft-summary");
    summary.append(
      document.createTextNode("世界设定 "), node("strong", "", String(counts.settings)),
      document.createTextNode(" · 人物 "), node("strong", "", String(counts.npcs)),
      document.createTextNode(" · 事件 "), node("strong", "", String(counts.events)),
    );
    const actions = node("div", "journey-heading-actions");
    if (compileAbort) {
      const status = node("p", "preset-compile-status", compileStatus);
      status.setAttribute("role", "status");
      const cancel = button("取消解析", "journey-secondary", () => compileAbort?.abort());
      cancel.disabled = publishing;
      actions.append(status, cancel);
      footer.append(summary, actions);
      return;
    }
    const authored = draft.opening.mode === "authored";
    const index = STEPS.findIndex(([key]) => key === activeTab);
    const previous = STEPS[index - 1];
    const next = STEPS[index + 1];
    if (previous) {
      const back = button("上一步", "journey-secondary", () => goToStep(previous[0]));
      back.disabled = busy;
      actions.append(back);
    }
    if (next) {
      if (presetId) {
        const quickSave = button("保存修改", "journey-quiet", () => savePreset());
        if (authored) quickSave.dataset.authoredPresetSave = "";
        quickSave.disabled = busy || !canManage();
        actions.append(quickSave);
      }
      const forward = button(`下一步：${next[1]}`, "primary-action", () => goToStep(next[0]));
      forward.disabled = busy;
      actions.append(forward);
    } else {
      const saveBtn = button("保存预设", authored ? "journey-secondary" : "primary-action", () => savePreset());
      saveBtn.disabled = busy || !canManage();
      if (authored) {
        saveBtn.dataset.authoredPresetSave = "";
        if (published && hasDraft) {
          const discard = button("放弃草稿", "journey-quiet", discardDraft);
          discard.disabled = saveBtn.disabled;
          actions.append(discard);
        }
        const compile = button("解析并发布预设", "primary-action", () => savePreset({ compile: true }));
        compile.id = "compilePresetBtn";
        actions.append(saveBtn, compile);
      } else {
        const startBtn = button("保存并开始游玩", "journey-secondary", () => savePreset({ startAfter: true }));
        startBtn.disabled = saveBtn.disabled;
        actions.append(startBtn, saveBtn);
      }
    }
    footer.append(summary, actions);
    refreshSaveActions();
  }

  function render() {
    if (!container) return;
    container.replaceChildren();

    const backWrap = node("div", "preset-back-row");
    backWrap.append(button("‹ 返回预设", "journey-quiet", () => onBack?.()));
    container.append(backWrap);

    const heading = node("div", "journey-heading");
    const importing = activeTab === "import";
    const title = node("h1", "", importing ? "导入预设" : draft.name.trim() || (presetId ? "编辑预设" : "新建预设"));
    title.id = "presetEditorTitle";
    title.tabIndex = -1;
    heading.append(title);
    if (!importing && draft.opening.mode === "authored") {
      const headingActions = node("div", "journey-heading-actions");
      const badge = node(
        "span",
        `preset-editor-status ${published && !hasDraft ? "is-compiled" : "is-draft"}`,
        published && !hasDraft
          ? "已发布正式版"
          : published && hasDraft
            ? "编辑草稿中 · 正式版已保留"
            : "待解析草稿",
      );
      headingActions.append(badge);
      if (published && hasDraft && !compileAbort) {
        const discardTop = button("放弃草稿", "journey-quiet", discardDraft);
        discardTop.disabled = busy || !canManage();
        headingActions.append(discardTop);
      }
      heading.append(headingActions);
    }
    container.append(heading);
    if (importing) {
      container.append(renderImportTab());
      renderFooter();
      return;
    }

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
    for (const [index, [key, label]] of STEPS.entries()) {
      const count = draft[key]?.length;
      const id = `presetStep-${key}`;
      const btn = button("", "", () => goToStep(key, id));
      btn.id = id;
      btn.disabled = busy;
      btn.setAttribute("role", "tab");
      btn.setAttribute("aria-selected", String(activeTab === key));
      btn.append(document.createTextNode(`${index + 1} ${label}`));
      if (count !== undefined) btn.append(node("span", "tab-count", String(count)));
      if (hasStepError(key)) btn.append(node("span", "error-dot"));
      tabs.append(btn);
    }
    bindTablistArrows(tabs);
    container.append(tabs);

    if (activeTab === "basic") container.append(renderBasicTab());
    else if (activeTab === "settings") container.append(renderSettingsTab());
    else if (activeTab === "npcs") container.append(renderNpcsTab());
    else if (activeTab === "events") container.append(renderEventsTab());
    else container.append(renderOpeningTab());

    renderFooter();
  }

  function bind() {
    container.addEventListener("input", refreshSaveActions);
    container.addEventListener("change", refreshSaveActions);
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
