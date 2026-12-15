/**
 * Pure data model, auto-key generation, reference cleanup, and validation
 * helpers for user-authored custom opening presets.
 *
 * Internal AssetKeys (setting/fact/npc/event keys) are managed silently
 * here and never exposed as editable ID fields in the UI.
 */

export const SETTING_KINDS = [
  { value: "location", label: "地点" },
  { value: "faction", label: "势力" },
  { value: "item", label: "物品" },
  { value: "lore", label: "传说与知识" },
];

export const CLOCK_PHASES = ["凌晨", "清晨", "上午", "下午", "黄昏", "晚上", "深夜"];
export const MAX_OPENING_PARTICIPANTS = 20;
export const MAX_INITIAL_EVENT_FACTS = 10;
export const MAX_PINNED_INITIAL_EVENT_FACTS = 5;
export const MIN_EVENT_OBSTACLES = 2;
export const MAX_EVENT_OBSTACLES = 5;
export const MAX_RESOLUTION_CRITERIA_LENGTH = 80;
export const MAX_PLAYER_REWARDS_LENGTH = 120;
export const MAX_ACTIVATION_HINT_LENGTH = 1200;
export const WORLD_STYLES = ["古典奇幻", "现代都市", "科幻未来", "武侠", "仙侠", "末日废土", "自定义"];

export const SETTING_KIND_LABELS = Object.fromEntries(
  SETTING_KINDS.map((item) => [item.value, item.label]),
);

export function nextUniqueKey(prefix, existingKeys) {
  const used = new Set(existingKeys || []);
  let index = used.size + 1;
  while (used.has(`${prefix}_${index}`)) index += 1;
  return `${prefix}_${index}`;
}

export function createEmptyPreset() {
  return {
    schema_version: 1,
    name: "",
    description: "",
    config: {
      version: 4,
      world_name: "",
      ability_system: "魔法",
      world_style: "古典奇幻",
      custom_ability_system: null,
      custom_world_style: null,
      protagonist_name: "",
      protagonist_gender: "男",
      protagonist_age: null,
      protagonist_introduction: "",
      protagonist_abilities: [],
      story_expectation: "",
      failure_severity: "适中",
    },
    campaign_setup: {
      version: 2,
      currency_unit: "",
      civilization_baseline: "",
      peoples_and_beings: [],
      dominant_powers: [],
      power_source: "",
      power_prevalence: "少数人掌握",
      power_learning_difficulty: "适中",
      power_limitation: "",
      major_world_conflicts: [],
    },
    opening: {
      mode: "auto",
      location: { name: "", description: "" },
      situation: null,
      resources: { money: 0, inventory: [], fixed_assets: [] },
      world_clock: { day: 1, phase: "清晨" },
      participant_keys: [],
      visible_status: null,
      scene_text: null,
      closing_prompt: "",
      action_preview: null,
    },
    settings: [],
    npcs: [],
    events: [],
  };
}

export function clonePreset(preset) {
  return JSON.parse(JSON.stringify(preset));
}

export function campaignSetupForEditor(proposal, defaults = {}) {
  const power = proposal?.public_power_baseline;
  return {
    ...defaults,
    ...(proposal || {}),
    ...(power ? {
      power_source: power.source,
      power_prevalence: power.prevalence,
      power_learning_difficulty: power.learning_difficulty,
      power_limitation: power.limitation,
    } : {}),
    peoples_and_beings: Array.isArray(proposal?.peoples_and_beings)
      ? proposal.peoples_and_beings
      : [],
    dominant_powers: Array.isArray(proposal?.dominant_powers)
      ? proposal.dominant_powers
      : [],
    major_world_conflicts: Array.isArray(proposal?.major_world_conflicts)
      ? proposal.major_world_conflicts
      : [],
  };
}

export function normalizeLoadedPreset(raw) {
  const base = createEmptyPreset();
  if (!raw || typeof raw !== "object") return base;
  const copy = clonePreset(raw);
  if (copy.opening && typeof copy.opening === "object") {
    delete copy.opening.temporary_assets;
  }
  const worldStyle = copy.config?.world_style;
  const customStyle = worldStyle && (worldStyle === "自定义" || !WORLD_STYLES.includes(worldStyle));
  return {
    ...base,
    ...copy,
    schema_version: 1,
    name: copy.name || "",
    description: copy.description || "",
    config: {
      ...base.config,
      ...(copy.config || {}),
      ...(customStyle ? { world_style: "自定义", custom_world_style: worldStyle } : {}),
      protagonist_abilities: Array.isArray(copy.config?.protagonist_abilities)
        ? copy.config.protagonist_abilities
        : [],
    },
    campaign_setup: campaignSetupForEditor(copy.campaign_setup, base.campaign_setup),
    opening: {
      ...base.opening,
      ...(copy.opening || {}),
      location: {
        ...base.opening.location,
        ...(copy.opening?.location || {}),
      },
      resources: {
        money: copy.opening?.resources?.money ?? null,
        inventory: Array.isArray(copy.opening?.resources?.inventory)
          ? copy.opening.resources.inventory
          : [],
        fixed_assets: Array.isArray(copy.opening?.resources?.fixed_assets)
          ? copy.opening.resources.fixed_assets
          : [],
      },
      world_clock: {
        ...base.opening.world_clock,
        ...(copy.opening?.world_clock || {}),
      },
      participant_keys: Array.isArray(copy.opening?.participant_keys)
        ? copy.opening.participant_keys
        : [],
      closing_prompt: copy.opening?.closing_prompt || "",
    },
    settings: Array.isArray(copy.settings) ? copy.settings : [],
    npcs: Array.isArray(copy.npcs) ? copy.npcs : [],
    events: Array.isArray(copy.events)
      ? copy.events.map((event) => {
        if (!event || typeof event !== "object") return event;
        return {
          ...event,
          active_obstacles: Array.isArray(event.active_obstacles)
            ? event.active_obstacles.map((item) => String(item ?? ""))
            : [],
          stakes_and_resolution: event.stakes_and_resolution && typeof event.stakes_and_resolution === "object"
            ? { ...event.stakes_and_resolution }
            : { resolution_criteria: "", player_rewards: "", failure_or_ignore_impact: "" },
          current_situation: normalizeEventFacts(event.current_situation),
        };
      })
      : [],
  };
}

export function createEmptyEventFact() {
  return { fact: "", pinned: false };
}

function normalizeEventFact(item) {
  if (typeof item === "string") return { fact: item, pinned: false };
  if (item && typeof item === "object") {
    return {
      fact: String(item.fact ?? ""),
      pinned: item.pinned === true,
    };
  }
  return createEmptyEventFact();
}

function normalizeEventFacts(value) {
  return Array.isArray(value) ? value.map(normalizeEventFact) : [];
}

export function initialEventFactError(value) {
  const facts = normalizeEventFacts(value).filter((row) => row.fact.trim());
  if (!facts.length) return "请至少填写一条初始局势";
  if (facts.length > MAX_INITIAL_EVENT_FACTS) {
    return `每个事件的初始局势最多 ${MAX_INITIAL_EVENT_FACTS} 条`;
  }
  if (facts.filter((row) => row.pinned).length > MAX_PINNED_INITIAL_EVENT_FACTS) {
    return `每个事件的长期事实最多 ${MAX_PINNED_INITIAL_EVENT_FACTS} 条`;
  }
  return "";
}

export function createEmptyFact(existingFacts) {
  return {
    key: nextUniqueKey("fact", (existingFacts || []).map((f) => f.key)),
    text: "",
  };
}

export function createEmptySetting(existingSettings) {
  return {
    key: nextUniqueKey("setting", (existingSettings || []).map((s) => s.key)),
    kind: "location",
    name: "",
    aliases: [],
    summary: "",
    public_facts: [createEmptyFact([])],
    hidden_facts: [],
    related_setting_keys: [],
  };
}

export function addNpc(draft) {
  const npc = {
    key: nextUniqueKey("npc", draft.npcs.map((npc) => npc.key)),
    name: "",
    status: "active",
    aliases: [],
    role: "",
    faction: null,
    appearance: "",
    personality_trait: "",
    known_abilities: [],
    core_motivation: "",
    hidden_secret: "",
    conflict_style: "",
    social_style: "",
    last_known_location: null,
    director_notes: null,
    disclosure_level: "face_to_face",
    source_setting_keys: [],
  };
  draft.npcs.push(npc);
  addOpeningParticipant(draft, npc.key);
  return npc;
}

function addOpeningParticipant(draft, key) {
  const keys = draft.opening.participant_keys;
  if (keys.length < MAX_OPENING_PARTICIPANTS && !keys.includes(key)) keys.push(key);
}

export function createEmptyEvent(existingEvents) {
  const hasStaged = (existingEvents || []).some((ev) => ev.status === "staged");
  return {
    key: nextUniqueKey("event", (existingEvents || []).map((e) => e.key)),
    status: hasStaged ? "prepared" : "staged",
    title: "",
    subject: "",
    conflict_core: "",
    location: "",
    active_obstacles: ["", ""],
    current_situation: [createEmptyEventFact()],
    stakes_and_resolution: {
      resolution_criteria: "",
      player_rewards: "",
      failure_or_ignore_impact: "",
    },
    duration_phases: 12,
    actors: [],
    source_setting_keys: [],
    source_facts: [],
    activation_hint: null,
  };
}

export function setEventStatus(events, index, status) {
  const target = events[index];
  if (!target) return;
  if (status === "staged") {
    events.forEach((ev, idx) => {
      if (idx === index) {
        ev.status = "staged";
      } else if (ev.status === "staged") {
        ev.status = "prepared";
      }
    });
  } else {
    target.status = "prepared";
  }
}

export function setNpcStatus(draft, index, status) {
  const npc = draft.npcs[index];
  if (!npc) return;
  if (status === "active" && npc.status !== "active") {
    addOpeningParticipant(draft, npc.key);
  }
  npc.status = status;
  if (status !== "active" && Array.isArray(draft.opening?.participant_keys)) {
    draft.opening.participant_keys = draft.opening.participant_keys.filter(
      (key) => key !== npc.key,
    );
  }
}

export function findAssetReferences(draft, kind, key) {
  const refs = [];
  if (kind === "setting") {
    for (const s of draft.settings || []) {
      if (s.key !== key && (s.related_setting_keys || []).includes(key)) {
        refs.push(`世界设定「${s.name || "未命名"}」`);
      }
    }
    for (const n of draft.npcs || []) {
      if ((n.source_setting_keys || []).includes(key)) {
        refs.push(`人物「${n.name || "未命名"}」`);
      }
    }
    for (const e of draft.events || []) {
      if ((e.source_setting_keys || []).includes(key)
        || (e.source_facts || []).some((ref) => ref.setting_key === key)) {
        refs.push(`事件「${e.title || "未命名"}」`);
      }
    }
  } else if (kind === "npc") {
    if ((draft.opening?.participant_keys || []).includes(key)) {
      refs.push("首章在场人物");
    }
    for (const e of draft.events || []) {
      if ((e.actors || []).includes(key)) {
        refs.push(`事件「${e.title || "未命名"}」`);
      }
    }
  }
  return refs;
}

export function removeSetting(draft, index) {
  const [removed] = draft.settings.splice(index, 1);
  if (!removed) return;
  const key = removed.key;
  for (const s of draft.settings) {
    s.related_setting_keys = (s.related_setting_keys || []).filter((k) => k !== key);
  }
  for (const n of draft.npcs) {
    n.source_setting_keys = (n.source_setting_keys || []).filter((k) => k !== key);
  }
  for (const e of draft.events) {
    e.source_setting_keys = (e.source_setting_keys || []).filter((k) => k !== key);
    e.source_facts = (e.source_facts || []).filter((ref) => ref.setting_key !== key);
  }
}

export function removeNpc(draft, index) {
  const [removed] = draft.npcs.splice(index, 1);
  if (!removed) return;
  const key = removed.key;
  if (draft.opening?.participant_keys) {
    draft.opening.participant_keys = draft.opening.participant_keys.filter((k) => k !== key);
  }
  for (const e of draft.events) {
    e.actors = (e.actors || []).filter((k) => k !== key);
  }
}

export function removeEvent(draft, index) {
  draft.events.splice(index, 1);
}

export function ensureImportedKeys(doc) {
  if (!doc || typeof doc !== "object" || Array.isArray(doc)) return doc;
  const copy = clonePreset(doc);
  if (Array.isArray(copy.settings)) {
    const usedSettings = copy.settings.map((s) => s?.key).filter(Boolean);
    for (const setting of copy.settings) {
      if (!setting || typeof setting !== "object") continue;
      if (!setting.key) {
        setting.key = nextUniqueKey("setting", usedSettings);
      }
      usedSettings.push(setting.key);
      const usedFacts = [setting.public_facts, setting.hidden_facts].filter(Array.isArray).flat()
        .map((fact) => fact?.key).filter(Boolean);
      for (const listKey of ["public_facts", "hidden_facts"]) {
        if (!Array.isArray(setting[listKey])) continue;
        setting[listKey] = setting[listKey].map((item) => {
          if (typeof item === "string") {
            const key = nextUniqueKey("fact", usedFacts);
            usedFacts.push(key);
            return { key, text: item };
          }
          if (item && typeof item === "object" && !item.key) {
            const key = nextUniqueKey("fact", usedFacts);
            usedFacts.push(key);
            return { ...item, key };
          }
          return item;
        });
      }
    }
  }
  if (Array.isArray(copy.npcs)) {
    const usedNpcs = copy.npcs.map((n) => n?.key).filter(Boolean);
    for (const npc of copy.npcs) {
      if (!npc || typeof npc !== "object") continue;
      if (!npc.key) npc.key = nextUniqueKey("npc", usedNpcs);
      usedNpcs.push(npc.key);
    }
  }
  if (Array.isArray(copy.events)) {
    const usedEvents = copy.events.map((e) => e?.key).filter(Boolean);
    for (const event of copy.events) {
      if (!event || typeof event !== "object") continue;
      if (!event.key) event.key = nextUniqueKey("event", usedEvents);
      usedEvents.push(event.key);
    }
  }
  return copy;
}

function cleanOptionalText(value) {
  if (value === null || value === undefined) return null;
  const trimmed = String(value).trim();
  return trimmed ? trimmed : null;
}

function cleanLines(value) {
  if (Array.isArray(value)) {
    return value.map((item) => String(item || "").trim()).filter(Boolean);
  }
  return String(value || "")
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
}

export function serializePresetConfig(cfg = {}) {
  const parsedAge = cfg.protagonist_age === "" || cfg.protagonist_age === null || cfg.protagonist_age === undefined
    ? null
    : Number.parseInt(String(cfg.protagonist_age), 10);
  return {
    version: 4,
    world_name: String(cfg.world_name || "").trim(),
    ability_system: cfg.ability_system || "魔法",
    world_style: cfg.world_style === "自定义" ? String(cfg.custom_world_style || "").trim() : cfg.world_style || "古典奇幻",
    custom_ability_system: cfg.ability_system === "自定义" ? cleanOptionalText(cfg.custom_ability_system) : null,
    protagonist_name: String(cfg.protagonist_name || "").trim(),
    protagonist_gender: cfg.protagonist_gender || "男",
    protagonist_age: Number.isNaN(parsedAge) ? null : parsedAge,
    protagonist_introduction: String(cfg.protagonist_introduction || "").trim(),
    protagonist_abilities: (cfg.protagonist_abilities || [])
      .map((a) => ({
        name: String(a?.name || "").trim(),
        description: String(a?.description || "").trim(),
      }))
      .filter((a) => a.name),
    story_expectation: String(cfg.story_expectation || "").trim(),
    failure_severity: cfg.failure_severity || "适中",
  };
}

export function serializePresetForSave(draft) {
  const mode = draft.opening?.mode === "authored" ? "authored" : "auto";
  const setup = draft.campaign_setup || {};
  const opening = draft.opening || {};

  const settings = (draft.settings || []).map((s) => ({
    key: s.key,
    kind: s.kind,
    name: String(s.name || "").trim(),
    aliases: cleanLines(Array.isArray(s.aliases) ? s.aliases : String(s.aliases || "").split(/[，,]/)),
    summary: String(s.summary || "").trim(),
    public_facts: (s.public_facts || [])
      .map((f) => ({ key: f.key, text: String(f.text || "").trim() }))
      .filter((f) => f.text),
    hidden_facts: (s.hidden_facts || [])
      .map((f) => ({ key: f.key, text: String(f.text || "").trim() }))
      .filter((f) => f.text),
    related_setting_keys: [...(s.related_setting_keys || [])],
  }));

  const npcs = (draft.npcs || []).map((n) => ({
    key: n.key,
    name: String(n.name || "").trim(),
    status: n.status === "prepared" ? "prepared" : "active",
    aliases: cleanLines(Array.isArray(n.aliases) ? n.aliases : String(n.aliases || "").split(/[，,]/)),
    role: String(n.role || "").trim(),
    faction: cleanOptionalText(n.faction),
    appearance: String(n.appearance || "").trim(),
    personality_trait: String(n.personality_trait || "").trim(),
    known_abilities: (n.known_abilities || [])
      .map((a) => ({
        name: String(a?.name || "").trim(),
        description: String(a?.description || "").trim(),
      }))
      .filter((a) => a.name || a.description),
    core_motivation: String(n.core_motivation || "").trim(),
    hidden_secret: String(n.hidden_secret || "").trim(),
    conflict_style: String(n.conflict_style || "").trim(),
    social_style: String(n.social_style || "").trim(),
    last_known_location: cleanOptionalText(n.last_known_location),
    director_notes: cleanOptionalText(n.director_notes),
    disclosure_level: n.disclosure_level || "face_to_face",
    source_setting_keys: [...(n.source_setting_keys || [])],
  }));

  const events = (draft.events || []).map((e) => {
    const stakes = e.stakes_and_resolution || {};
    return {
      key: e.key,
      status: e.status,
      title: String(e.title || "").trim(),
      subject: String(e.subject || "").trim(),
      conflict_core: String(e.conflict_core || "").trim(),
      location: String(e.location || "").trim(),
      active_obstacles: (e.active_obstacles || []).map((item) => String(item || "").trim()),
      current_situation: normalizeEventFacts(e.current_situation)
        .map(({ fact, pinned }) => ({ fact: fact.trim(), pinned }))
        .filter((row) => row.fact)
        .map(({ fact, pinned }) => pinned ? { fact, pinned } : fact),
      stakes_and_resolution: {
        resolution_criteria: String(stakes.resolution_criteria || "").trim(),
        player_rewards: String(stakes.player_rewards || "").trim(),
        failure_or_ignore_impact: String(stakes.failure_or_ignore_impact || "").trim(),
      },
      duration_phases: Number(e.duration_phases),
      actors: [...(e.actors || [])],
      source_setting_keys: [...(e.source_setting_keys || [])],
      source_facts: [...(e.source_facts || [])],
      activation_hint: cleanOptionalText(e.activation_hint),
    };
  });

  const activeNpcKeys = new Set(npcs.filter((n) => n.status === "active").map((n) => n.key));
  const money = Number.parseInt(String(opening.resources?.money ?? ""), 10);
  const resources = {
    money: Number.isNaN(money) ? null : Math.max(0, money),
    inventory: (opening.resources?.inventory || [])
      .map((item) => ({
        name: String(item?.name || "").trim(),
        quantity: Math.max(1, Number.parseInt(String(item?.quantity ?? 1), 10) || 1),
      }))
      .filter((item) => item.name),
    fixed_assets: cleanLines(opening.resources?.fixed_assets),
  };

  const openingPayload = {
    mode,
    location: {
      name: String(opening.location?.name || "").trim(),
      description: String(opening.location?.description || "").trim(),
    },
    situation: cleanOptionalText(opening.situation),
    resources: resources.money !== null || resources.inventory.length || resources.fixed_assets.length
      ? resources
      : null,
    world_clock: {
      day: 1,
      phase: opening.world_clock?.phase || "清晨",
    },
    participant_keys: (opening.participant_keys || []).filter((k) => activeNpcKeys.has(k)),
    visible_status: cleanOptionalText(opening.visible_status),
    scene_text: mode === "authored" ? (opening.scene_text ?? "") : null,
    closing_prompt: mode === "authored" ? String(opening.closing_prompt || "").trim() : "",
    action_preview: mode === "authored" ? (opening.action_preview || null) : null,
  };

  return {
    schema_version: 1,
    name: String(draft.name || "").trim(),
    description: String(draft.description || "").trim(),
    config: serializePresetConfig(draft.config),
    campaign_setup: {
      version: 2,
      currency_unit: String(setup.currency_unit || "").trim(),
      civilization_baseline: String(setup.civilization_baseline || "").trim(),
      peoples_and_beings: cleanLines(setup.peoples_and_beings),
      dominant_powers: cleanLines(setup.dominant_powers),
      public_power_baseline: {
        source: String(setup.power_source || "").trim(),
        prevalence: setup.power_prevalence || "少数人掌握",
        learning_difficulty: setup.power_learning_difficulty || "适中",
        limitation: String(setup.power_limitation || "").trim(),
      },
      major_world_conflicts: cleanLines(setup.major_world_conflicts),
    },
    opening: openingPayload,
    ...(mode === "authored" && draft.compiled_opening ? { compiled_opening: draft.compiled_opening } : {}),
    settings,
    npcs,
    events,
  };
}

export function presetSummaryCounts(preset) {
  const settings = preset?.settings || [];
  const npcs = preset?.npcs || [];
  const events = preset?.events || [];
  return {
    settings: settings.length,
    npcs: npcs.length,
    activeNpcs: npcs.filter((n) => n.status === "active").length,
    preparedNpcs: npcs.filter((n) => n.status === "prepared").length,
    events: events.length,
    stagedEvents: events.filter((e) => e.status === "staged").length,
    preparedEvents: events.filter((e) => e.status === "prepared").length,
  };
}

function compactKey(value) {
  return String(value || "").replace(/\s+/g, "").toLowerCase();
}

export function validatePresetDraft(payload, rawDraft = null) {
  const errors = {};
  let first = null;
  const stepErrors = { basic: false, settings: false, npcs: false, events: false };

  const fail = (step, path, message, index = null) => {
    if (errors[path]) return;
    errors[path] = message;
    stepErrors[step] = true;
    if (!first) first = { step, index, path, message };
  };

  const cfg = payload.config || {};
  const setup = payload.campaign_setup || {};
  const power = setup.public_power_baseline || {};
  const opening = payload.opening || {};

  if (!payload.name) fail("basic", "name", "请填写预设名称");
  if (!cfg.world_name) fail("basic", "config.world_name", "请填写世界名称");
  if (!cfg.world_style) {
    fail("basic", rawDraft?.config?.world_style === "自定义" ? "config.custom_world_style" : "config.world_style", "请填写世界风格");
  }
  if (cfg.ability_system === "自定义" && !cfg.custom_ability_system) {
    fail("basic", "config.custom_ability_system", "请填写自定义能力体系");
  }
  if (!cfg.protagonist_name) fail("basic", "config.protagonist_name", "请填写主角姓名");
  if (!cfg.protagonist_introduction) fail("basic", "config.protagonist_introduction", "请填写主角介绍");
  if (!cfg.story_expectation) fail("basic", "config.story_expectation", "请填写故事期待");

  if (!setup.currency_unit) fail("basic", "campaign_setup.currency_unit", "请填写货币单位");
  if (!setup.civilization_baseline) fail("basic", "campaign_setup.civilization_baseline", "请填写时代与技术水平");
  if (!setup.peoples_and_beings?.length) {
    fail("basic", "campaign_setup.peoples_and_beings", "请至少填写 1 项主要种族");
  }
  if (!setup.dominant_powers?.length) {
    fail("basic", "campaign_setup.dominant_powers", "请至少填写 1 项主导势力");
  }
  if (!power.source) fail("basic", "campaign_setup.power_source", "请填写力量来源");
  if (!power.limitation) fail("basic", "campaign_setup.power_limitation", "请填写力量限制");
  if (!setup.major_world_conflicts?.length) {
    fail("basic", "campaign_setup.major_world_conflicts", "请至少填写 1 项世界主要冲突");
  }

  if (!opening.location?.name) fail("opening", "opening.location.name", "请填写起始地点");
  if (!opening.location?.description) fail("opening", "opening.location.description", "请填写地点描述");
  if (opening.mode === "authored" && !String(opening.scene_text || "").trim()) {
    fail("opening", "opening.scene_text", "请填写开场正文");
  }

  (payload.settings || []).forEach((s, i) => {
    if (!s.name) fail("settings", `settings.${i}.name`, "请填写设定名称", i);
    if (!s.summary) fail("settings", `settings.${i}.summary`, "请填写设定概要", i);
    const totalFacts = (s.public_facts?.length || 0) + (s.hidden_facts?.length || 0);
    if (!totalFacts) fail("settings", `settings.${i}.facts`, "请至少填写一条公开事实或隐情", i);
  });

  (payload.npcs || []).forEach((n, i) => {
    if (!n.name) fail("npcs", `npcs.${i}.name`, "请填写人物姓名", i);
    if (!n.role) fail("npcs", `npcs.${i}.role`, "请填写身份", i);
    if (!n.appearance) fail("npcs", `npcs.${i}.appearance`, "请填写外貌特征", i);
    if (!n.personality_trait) fail("npcs", `npcs.${i}.personality_trait`, "请填写性格特质", i);
    if (!n.core_motivation) fail("npcs", `npcs.${i}.core_motivation`, "请填写核心动机", i);
    if (!n.hidden_secret) fail("npcs", `npcs.${i}.hidden_secret`, "请填写隐藏秘密", i);
    if (!n.conflict_style) fail("npcs", `npcs.${i}.conflict_style`, "请填写冲突风格", i);
    if (!n.social_style) fail("npcs", `npcs.${i}.social_style`, "请填写社交风格", i);
    const path = `npcs.${i}.known_abilities`;
    if (n.known_abilities?.length > 5) fail("npcs", path, "已知能力最多填写 5 项", i);
    const rows = rawDraft?.npcs?.[i]?.known_abilities ?? n.known_abilities ?? [];
    rows.forEach((ability, index) => {
      const name = String(ability?.name || "").trim();
      const description = String(ability?.description || "").trim();
      if (!name && !description) return;
      if (!name || [...name].length > 25) {
        fail("npcs", `${path}.${index}.name`, "能力名称须为 1–25 字", i);
      }
      if (!description || [...description].length > 180) {
        fail("npcs", `${path}.${index}.description`, "能力描述须为 1–180 字", i);
      }
    });
  });

  const settingsByKey = new Map((payload.settings || []).map((s) => [s.key, s]));
  let stagedEventIndex = null;
  (payload.events || []).forEach((e, i) => {
    const ep = `events.${i}`;
    if (!e.title) fail("events", `${ep}.title`, "请填写事件标题", i);
    if (!e.subject) fail("events", `${ep}.subject`, "请填写事件主体", i);
    if (!e.conflict_core) fail("events", `${ep}.conflict_core`, "请填写核心冲突", i);
    if (!e.location) fail("events", `${ep}.location`, "请填写发生地点", i);
    if (!Number.isInteger(e.duration_phases) || e.duration_phases < 1 || e.duration_phases > 140) {
      fail("events", `${ep}.duration_phases`, "持续时段须为 1–140 的整数", i);
    }
    if (e.status === "staged") {
      if (stagedEventIndex !== null) {
        fail("events", `${ep}.status`, "开场最多设置 1 件待切入事件", i);
      } else {
        stagedEventIndex = i;
      }
    } else if (e.status !== "prepared") {
      fail("events", `${ep}.status`, "请选择待切入或备用事件", i);
    }
    const obstacles = Array.isArray(e.active_obstacles) ? e.active_obstacles : [];
    if (obstacles.length < MIN_EVENT_OBSTACLES || obstacles.length > MAX_EVENT_OBSTACLES) {
      fail("events", `${ep}.active_obstacles`, `现场阻力须填写 ${MIN_EVENT_OBSTACLES}–${MAX_EVENT_OBSTACLES} 条`, i);
    } else {
      obstacles.forEach((obstacle, oi) => {
        if (!String(obstacle || "").trim()) {
          fail("events", `${ep}.active_obstacles.${oi}`, "请填写现场阻力", i);
        }
      });
    }
    const factError = initialEventFactError(e.current_situation);
    if (factError) {
      fail("events", `${ep}.current_situation`, factError, i);
    }
    const stakes = e.stakes_and_resolution || {};
    const resolution = String(stakes.resolution_criteria || "").trim();
    if (!resolution) {
      fail("events", `${ep}.stakes_and_resolution.resolution_criteria`, "请填写收束条件", i);
    } else if ([...resolution].length > MAX_RESOLUTION_CRITERIA_LENGTH) {
      fail("events", `${ep}.stakes_and_resolution.resolution_criteria`, `收束条件最多 ${MAX_RESOLUTION_CRITERIA_LENGTH} 字`, i);
    }
    const rewards = String(stakes.player_rewards || "").trim();
    if (!rewards) {
      fail("events", `${ep}.stakes_and_resolution.player_rewards`, "请填写突破收获", i);
    } else if ([...rewards].length > MAX_PLAYER_REWARDS_LENGTH) {
      fail("events", `${ep}.stakes_and_resolution.player_rewards`, `突破收获最多 ${MAX_PLAYER_REWARDS_LENGTH} 字`, i);
    }
    if (!String(stakes.failure_or_ignore_impact || "").trim()) {
      fail("events", `${ep}.stakes_and_resolution.failure_or_ignore_impact`, "请填写未解决后果", i);
    }
    if (e.activation_hint && [...String(e.activation_hint)].length > MAX_ACTIVATION_HINT_LENGTH) {
      fail("events", `${ep}.activation_hint`, `事件备注最多 ${MAX_ACTIVATION_HINT_LENGTH} 字`, i);
    }
    const sourceFacts = Array.isArray(e.source_facts) ? e.source_facts : [];
    if (sourceFacts.length) {
      if ((e.source_setting_keys || []).length !== 1) {
        fail("events", `${ep}.source_facts`, "来源事实需要且只能关联一个来源设定", i);
      } else {
        const settingKey = e.source_setting_keys[0];
        const setting = settingsByKey.get(settingKey);
        const hiddenKeys = new Set((setting?.hidden_facts || []).map((fact) => fact.key));
        const publicKeys = new Set((setting?.public_facts || []).map((fact) => fact.key));
        const seen = new Set();
        sourceFacts.forEach((ref, ri) => {
          const path = `${ep}.source_facts.${ri}`;
          if (!ref || ref.setting_key !== settingKey) {
            fail("events", path, "来源事实必须属于关联设定", i);
            return;
          }
          const key = `${ref.setting_key}:${ref.fact_key}`;
          if (seen.has(key)) {
            fail("events", path, "来源事实引用重复", i);
            return;
          }
          seen.add(key);
          if (!hiddenKeys.has(ref.fact_key)) {
            fail("events", path, publicKeys.has(ref.fact_key)
              ? "来源事实只能引用隐情，不能引用公开事实；请移除该引用"
              : "来源事实引用了不存在的隐情；请移除该引用", i);
          }
        });
      }
    }
  });

  return { errors, first, stepErrors, valid: !first };
}
