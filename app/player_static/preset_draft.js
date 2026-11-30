/**
 * Pure data model, auto-key generation, reference cleanup, and validation
 * helpers for user-authored custom opening presets.
 *
 * Internal AssetKeys (setting/fact/npc/event/hook keys) are managed silently
 * here and never exposed as editable ID fields in the UI.
 */

export const SETTING_KINDS = [
  { value: "location", label: "地点" },
  { value: "faction", label: "势力" },
  { value: "item", label: "物品" },
  { value: "lore", label: "传说与知识" },
];

export const HOOK_KINDS = [
  { value: "auditory", label: "听觉线索" },
  { value: "visual", label: "视觉线索" },
  { value: "rumor", label: "传闻" },
  { value: "item", label: "物品" },
  { value: "environment", label: "环境" },
];

export const CLOCK_PHASES = ["凌晨", "清晨", "上午", "下午", "黄昏", "晚上", "深夜"];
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
      temporary_assets: [],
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

export function normalizeLoadedPreset(raw) {
  const base = createEmptyPreset();
  if (!raw || typeof raw !== "object") return base;
  const copy = clonePreset(raw);
  const worldStyle = copy.config?.world_style;
  const customStyle = worldStyle && (worldStyle === "自定义" || !WORLD_STYLES.includes(worldStyle));
  const power = copy.campaign_setup?.public_power_baseline;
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
    campaign_setup: {
      ...base.campaign_setup,
      ...(copy.campaign_setup || {}),
      ...(power ? {
        power_source: power.source,
        power_prevalence: power.prevalence,
        power_learning_difficulty: power.learning_difficulty,
        power_limitation: power.limitation,
      } : {}),
      peoples_and_beings: Array.isArray(copy.campaign_setup?.peoples_and_beings)
        ? copy.campaign_setup.peoples_and_beings
        : [],
      dominant_powers: Array.isArray(copy.campaign_setup?.dominant_powers)
        ? copy.campaign_setup.dominant_powers
        : [],
      major_world_conflicts: Array.isArray(copy.campaign_setup?.major_world_conflicts)
        ? copy.campaign_setup.major_world_conflicts
        : [],
    },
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
      temporary_assets: Array.isArray(copy.opening?.temporary_assets)
        ? copy.opening.temporary_assets
        : [],
      closing_prompt: copy.opening?.closing_prompt || "",
    },
    settings: Array.isArray(copy.settings) ? copy.settings : [],
    npcs: Array.isArray(copy.npcs) ? copy.npcs : [],
    events: Array.isArray(copy.events) ? copy.events : [],
  };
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
    summary: "",
    public_facts: [createEmptyFact([])],
    hidden_facts: [],
    related_setting_keys: [],
  };
}

export function createEmptyNpc(existingNpcs) {
  return {
    key: nextUniqueKey("npc", (existingNpcs || []).map((n) => n.key)),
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
    attitude_to_player: null,
    director_notes: null,
    disclosure_level: "face_to_face",
    source_setting_keys: [],
  };
}

export function createEmptyHook(existingHooks) {
  return {
    hook_id: nextUniqueKey("hook", (existingHooks || []).map((h) => h.hook_id)),
    kind: "rumor",
    content: "",
    trigger_anchors: [],
  };
}

export function createEmptyEvent(existingEvents) {
  const hasActive = (existingEvents || []).some((ev) => ev.status === "hidden");
  return {
    key: nextUniqueKey("event", (existingEvents || []).map((e) => e.key)),
    status: hasActive ? "prepared" : "hidden",
    title: "",
    subject: "",
    conception: "",
    intent: "",
    plan: "",
    macro_intent: "",
    current_situation: [""],
    world_impact: { description: "" },
    duration_phases: 12,
    hook_pool: [createEmptyHook([])],
    actors: [],
    source_setting_keys: [],
    source_facts: [],
    activation_hint: null,
    opening_hook_ids: [],
  };
}

export function setEventStatus(events, index, status) {
  const target = events[index];
  if (!target) return;
  if (status === "hidden") {
    events.forEach((ev, idx) => {
      if (idx === index) {
        ev.status = "hidden";
        ev.activation_hint = null;
      } else if (ev.status !== "prepared") {
        ev.status = "prepared";
        ev.opening_hook_ids = [];
      }
    });
  } else {
    target.status = "prepared";
    target.opening_hook_ids = [];
  }
}

export function setNpcStatus(draft, index, status) {
  const npc = draft.npcs[index];
  if (!npc) return;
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
      if (Array.isArray(event.hook_pool)) {
        const usedHooks = event.hook_pool.map((hook) => hook?.hook_id).filter(Boolean);
        for (const hook of event.hook_pool) {
          if (!hook || typeof hook !== "object") continue;
          if (!hook.hook_id) hook.hook_id = nextUniqueKey("hook", usedHooks);
          usedHooks.push(hook.hook_id);
        }
      }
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

export function serializePresetForSave(draft) {
  const mode = draft.opening?.mode === "authored" ? "authored" : "auto";
  const cfg = draft.config || {};
  const setup = draft.campaign_setup || {};
  const opening = draft.opening || {};
  const parsedAge = cfg.protagonist_age === "" || cfg.protagonist_age === null || cfg.protagonist_age === undefined
    ? null
    : Number.parseInt(String(cfg.protagonist_age), 10);

  const settings = (draft.settings || []).map((s) => ({
    key: s.key,
    kind: s.kind,
    name: String(s.name || "").trim(),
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
    attitude_to_player: cleanOptionalText(n.attitude_to_player),
    director_notes: cleanOptionalText(n.director_notes),
    disclosure_level: n.disclosure_level || "face_to_face",
    source_setting_keys: [...(n.source_setting_keys || [])],
  }));

  const events = (draft.events || []).map((e) => {
    const isPrepared = e.status === "prepared";
    const hooks = (e.hook_pool || []).map((h) => ({
      hook_id: h.hook_id,
      kind: h.kind || "rumor",
      content: String(h.content || "").trim(),
      trigger_anchors: cleanLines(
        Array.isArray(h.trigger_anchors) ? h.trigger_anchors : String(h.trigger_anchors || "").split(/[，,]/),
      ),
    }));
    const validHookIds = new Set(hooks.map((h) => h.hook_id));
    const parsedDuration = Number.parseInt(String(e.duration_phases ?? 12), 10);
    return {
      key: e.key,
      status: isPrepared ? "prepared" : "hidden",
      title: String(e.title || "").trim(),
      subject: String(e.subject || "").trim(),
      conception: String(e.conception || "").trim(),
      intent: String(e.intent || "").trim(),
      plan: String(e.plan || "").trim(),
      macro_intent: String(e.macro_intent || "").trim(),
      current_situation: cleanLines(e.current_situation),
      world_impact: { description: String(e.world_impact?.description || "").trim() },
      duration_phases: Number.isNaN(parsedDuration) ? 12 : parsedDuration,
      hook_pool: hooks,
      actors: [...(e.actors || [])],
      source_setting_keys: [...(e.source_setting_keys || [])],
      source_facts: [...(e.source_facts || [])],
      activation_hint: isPrepared ? cleanOptionalText(e.activation_hint) : null,
      opening_hook_ids: isPrepared
        ? []
        : (e.opening_hook_ids || []).filter((id) => validHookIds.has(id)),
    };
  });

  const activeNpcKeys = new Set(npcs.filter((n) => n.status === "active").map((n) => n.key));
  const day = Number.parseInt(String(opening.world_clock?.day ?? 1), 10);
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
    temporary_assets: cleanLines(opening.temporary_assets),
    world_clock: {
      day: Number.isNaN(day) || day < 1 ? 1 : day,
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
    config: {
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
    },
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
    activeEvents: events.filter((e) => e.status === "hidden").length,
    preparedEvents: events.filter((e) => e.status === "prepared").length,
  };
}
