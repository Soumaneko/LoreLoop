import json
import pytest
import shutil
import subprocess
from pathlib import Path


STATIC_DIR = Path(__file__).parents[1] / "player_static"


def _run_js(script, *arguments):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    result = subprocess.run(
        [node, "--input-type=module", "--eval", script, *arguments],
        capture_output=True, text=True, encoding="utf-8",
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_player_frontend_javascript_is_syntactically_valid():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    for path in STATIC_DIR.glob("*.js"):
        source = path.read_text(encoding="utf-8")
        result = subprocess.run(
            [node, "--input-type=module", "--check"],
            input=source,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert result.returncode == 0, result.stderr


def test_closing_prompt_fallback_preserves_openings_and_saved_questions():
    _run_js("""
import assert from "node:assert/strict";
const { closingPrompt } = await import(process.argv[1]);
assert.equal(closingPrompt({turn_index: 1, closing_prompt: ""}), "你接下来怎么做？");
assert.equal(closingPrompt({turn_index: 0, closing_prompt: ""}), "");
assert.equal(closingPrompt({turn_index: 3, closing_prompt: "开门吗？"}), "开门吗？");
""", (STATIC_DIR / "player_dom.js").as_uri())


def test_one_click_confirm_guard_only_allows_turn_kind_when_enabled():
    module_url = (STATIC_DIR / "state.js").resolve().as_uri()
    script = f"""
const {{ shouldAutoConfirmTurn }} = await import("{module_url}");
if (shouldAutoConfirmTurn({{ enabled: false, pendingKind: "turn" }})) {{
  throw new Error("disabled preference must never auto-confirm");
}}
if (shouldAutoConfirmTurn({{ enabled: true, pendingKind: "opening" }})) {{
  throw new Error("opening pending must never auto-confirm");
}}
if (!shouldAutoConfirmTurn({{ enabled: true, pendingKind: "turn" }})) {{
  throw new Error("turn pending with enabled preference should auto-confirm");
}}
if (!shouldAutoConfirmTurn({{ enabled: true }})) {{
  throw new Error("missing pending kind should be treated as a regular turn");
}}
"""
    _run_js(script)


def test_model_selection_row_switch_and_metadata_behaviors():
    module_url = (STATIC_DIR / "model_selection.js").resolve().as_uri()
    script = f"""
const m = await import("{module_url}");
const eq = (a, b, msg) => {{
  if (JSON.stringify(a) !== JSON.stringify(b)) throw new Error(msg + ": " + JSON.stringify(a));
}};
const row = {{ model_id: "grok-4.6", protocol: "openai_responses", base_url: "https://go.example/v1" }};
// 1. Untouched catalog defaults move as a whole (stale supplier must not survive).
eq(
  m.applyRowDecision(row, {{ protocol: "openai_chat", base_url: "https://deepseek.example", model: "" }}),
  {{ protocol: "openai_responses", base_url: "https://go.example/v1", model: "grok-4.6" }},
  "catalog row change",
);
// Explicit advanced edits still win while the selected model is updated.
eq(
  m.applyRowDecision(row, {{ protocol: "openai_chat", base_url: "https://mine.example", model: "mine" }}, {{ advancedTouched: true }}),
  {{ protocol: "openai_chat", base_url: "https://mine.example", model: "grok-4.6" }},
  "row change keeps user edits",
);
// 2. Manual input keeps its text as model_id; matched rows carry the row id.
eq(
  m.selectionOnModelInput("moonshot", "my-custom-model", null),
  {{ preset_id: "moonshot", model_id: "my-custom-model" }},
  "manual model_id",
);
eq(
  m.selectionOnModelInput("moonshot", "kimi-k3", {{ model_id: "kimi-k3" }}),
  {{ preset_id: "moonshot", model_id: "kimi-k3" }},
  "matched model_id",
);
// Re-display: preset hit keeps stored metadata (no reset to custom/"").
const catalog = {{ byId: {{ go: {{ provider_id: "go", models: [row] }} }} }};
eq(
  m.lookupSelection(catalog, "retired", "old-model", "old-model"),
  {{ provider: null, row: null, matchedPreset: false }},
  "delisted preset",
);
const hit = m.lookupSelection(catalog, "go", "grok-4.6", "grok-4.6");
if (!hit.matchedPreset || hit.row.model_id !== "grok-4.6") throw new Error("preset hit");
// 4. Model options show name and id (only once when identical).
const prov = {{ models: [
  {{ model_id: "gpt-4o", model_name: "GPT-4o" }},
  {{ model_id: "kimi-k3", model_name: "kimi-k3" }},
] }};
eq(
  m.modelOptions(prov).map((option) => option.value),
  ["gpt-4o", "kimi-k3"],
  "model options dedup",
);
// 5. Filter by id or label substring; empty query returns all.
eq(
  m.filterModels(prov, "4o").map((o) => o.value),
  ["gpt-4o"],
  "filter by label",
);
eq(
  m.filterModels(prov, "kimi").map((o) => o.value),
  ["kimi-k3"],
  "filter by id",
);
eq(m.filterModels(prov, "").length, 2, "filter empty");
eq(m.filterModels(prov, "zzz").length, 0, "filter no match");
// 6. Known-model check distinguishes listed from manual/delisted.
if (!m.isKnownModel(prov, "gpt-4o")) throw new Error("known model");
if (m.isKnownModel(prov, "my-custom-model")) throw new Error("unknown model");
if (m.isKnownModel(null, "x")) throw new Error("no provider");
"""
    _run_js(script)


def test_model_configs_list_and_add_candidates():
    module_url = (STATIC_DIR / "model_configs.js").resolve().as_uri()
    script = f"""
const m = await import("{module_url}");
const eq = (a, b, msg) => {{
  if (JSON.stringify(a) !== JSON.stringify(b)) throw new Error(msg + ": " + JSON.stringify(a));
}};
const catalog = {{
  providers: [
    {{ provider_id: "moonshot", provider_name: "Moonshot" }},
    {{ provider_id: "openai", provider_name: "OpenAI" }},
    {{ provider_id: "anthropic", provider_name: "Anthropic" }},
    {{ provider_id: "deepseek", provider_name: "DeepSeek" }},
    {{ provider_id: "google", provider_name: "Google Gemini" }},
    {{ provider_id: "opencode-go", provider_name: "OpenCode Go" }},
    {{ provider_id: "some-obscure", provider_name: "Obscure" }},
    {{ provider_id: "custom", provider_name: "Custom" }},
  ],
}};
const services = [
  {{ config_id: "a", name: "Moonshot", model: "kimi-k3", preset_id: "moonshot", has_api_key: true }},
];
// Configured non-Custom provider excluded from add candidates; Custom always addable.
const candidates = m.buildAddCandidates(catalog, services);
eq(candidates.map((c) => c.preset_id), ["openai", "anthropic", "deepseek", "google", "opencode-go", "some-obscure", "custom"], "add candidates");
if (!m.isConfiguredProvider("moonshot", services)) throw new Error("moonshot not configured");
if (m.isConfiguredProvider("openai", services)) throw new Error("openai configured");
// Default common list shows only the common providers (in catalog order), never
// obscure ones or already-configured providers.
eq(
  m.commonProviderCandidates(catalog, services).map((c) => c.preset_id),
  ["openai", "anthropic", "google", "deepseek", "opencode-go"],
  "common candidates",
);
// Search reveals all addable providers by name/id substring; configured excluded.
eq(
  m.searchProviderCandidates(catalog, services, "mo").map((c) => c.preset_id),
  [],
  "search mo excludes configured moonshot",
);
eq(
  m.searchProviderCandidates(catalog, services, "open").map((c) => c.preset_id),
  ["openai", "opencode-go"],
  "search open",
);
eq(
  m.searchProviderCandidates(catalog, services, "OBSCURE").map((c) => c.preset_id),
  ["some-obscure"],
  "search case-insensitive name",
);
// Empty query returns every addable provider.
eq(
  m.searchProviderCandidates(catalog, services, "").map((c) => c.preset_id),
  ["openai", "anthropic", "deepseek", "google", "opencode-go", "some-obscure"],
  "search empty",
);
// Deleted provider becomes addable again.
eq(
  m.buildAddCandidates(catalog, []).map((c) => c.preset_id),
  ["moonshot", "openai", "anthropic", "deepseek", "google", "opencode-go", "some-obscure", "custom"],
  "candidates after delete",
);
// Unknown config_id must not fall back to a service.
if (m.findService(services, "missing") !== null) throw new Error("unknown id found");
if (m.findService(services, "a")?.config_id !== "a") throw new Error("known id not found");
// List rows mark active and carry names.
eq(
  m.listRows(services, "a"),
  [{{ config_id: "a", name: "Moonshot", model: "kimi-k3", preset_id: "moonshot", has_api_key: true, active: true }}],
  "list rows",
);
const missingKey = {{ ...services[0], config_id: "missing", has_api_key: false }};
if (m.canActivateService(missingKey, "a")) throw new Error("missing Key must not activate");
if (m.canActivateService(services[0], "a")) throw new Error("active service must not activate again");
if (!m.canActivateService(services[0], "other")) throw new Error("keyed inactive service can activate");
// A draft needs a test only when new or a connection field changed; renaming a
// Custom alone does not.
if (m.shouldRequireTest(true, false) !== true) throw new Error("new needs test");
if (m.shouldRequireTest(false, true) !== true) throw new Error("changed needs test");
if (m.shouldRequireTest(false, false) !== false) throw new Error("rename only no test");
"""
    _run_js(script)


def test_composer_thinking_requires_active_openai_chat_model():
    module_url = (STATIC_DIR / "state.js").resolve().as_uri()
    script = f"""
const {{ composerThinkingSupported }} = await import("{module_url}");
if (composerThinkingSupported(null)) throw new Error("missing model must be unavailable");
if (composerThinkingSupported({{ configured: false, protocol: "openai_chat" }})) {{
  throw new Error("unconfigured model must be unavailable");
}}
if (composerThinkingSupported({{ configured: true, protocol: "anthropic_messages" }})) {{
  throw new Error("non-chat protocol must be unavailable");
}}
if (!composerThinkingSupported({{ configured: true, protocol: "openai_chat" }})) {{
  throw new Error("active chat model should allow composer thinking");
}}
"""
    _run_js(script)


def test_player_frontend_protocol_auth_and_saved_draft_behaviors():
    api_url = (STATIC_DIR / "api.js").resolve().as_uri()
    state_url = (STATIC_DIR / "state.js").resolve().as_uri()
    script = f"""
let token = "desktop-token";
globalThis.document = {{
  querySelector() {{
    return {{ getAttribute() {{ return token; }} }};
  }},
}};
const api = await import("{api_url}");
const state = await import("{state_url}");

const authenticated = api.desktopHeaders({{ Accept: "application/json" }});
if (authenticated["X-LoreLoop-Token"] !== token) {{
  throw new Error("desktop requests must include the session token");
}}
token = "";
if ("X-LoreLoop-Token" in api.desktopHeaders()) {{
  throw new Error("web requests must not include an empty desktop token");
}}

const first = api.parseSSEFrames(
  'data: {{"step":"one"}}\\r\\n\\r\\ndata: {{"step":"two"',
);
if (first.frames[0]?.step !== "one") {{
  throw new Error("complete CRLF frame was not parsed");
}}
const second = api.parseSSEFrames(first.remainder + '}}\\n\\n');
if (second.frames[0]?.step !== "two") {{
  throw new Error("split frame was not reassembled");
}}
const multiline = api.parseSSEFrames(
  'data: {{"step":\\ndata: "three"}}\\n\\n',
);
if (multiline.frames[0]?.step !== "three") {{
  throw new Error("multiline SSE data was not parsed");
}}

const variant = {{
  scene_text: "original",
  saved_scene_text: null,
}};
state.applySavedDraft(variant, {{
  scene_text: "original",
  saved_scene_text: "saved edit",
}});
if (!state.hasDraft(variant) || state.readDraft(variant) !== "saved edit") {{
  throw new Error("saved draft was not preferred over original text");
}}
state.applySavedDraft(variant, {{
  scene_text: "original",
  saved_scene_text: null,
}});
if (state.hasDraft(variant) || state.readDraft(variant) !== "original") {{
  throw new Error("restoring original text did not clear the saved draft");
}}
"""
    _run_js(script)


def test_records_polling_pauses_while_work_is_active():
    module_url = (STATIC_DIR / "records_policy.js").resolve().as_uri()
    script = f"""
const {{ isRecordsPollingPaused, shouldSuppressRecordsPollError }} = await import("{module_url}");
for (const mode of ["generating", "confirming"]) {{
  if (!isRecordsPollingPaused(mode)) throw new Error(mode + " must pause polling");
}}
for (const mode of ["idle", "pending", "error", "booting"]) {{
  if (isRecordsPollingPaused(mode)) throw new Error(mode + " must not pause polling");
}}
if (!shouldSuppressRecordsPollError({{ startedMode: "confirming", currentMode: "pending" }})) {{
  throw new Error("requests started during confirmation must stay silent");
}}
if (!shouldSuppressRecordsPollError({{ startedMode: "idle", currentMode: "generating" }})) {{
  throw new Error("late failures during active work must stay silent");
}}
if (shouldSuppressRecordsPollError({{ startedMode: "idle", currentMode: "pending" }})) {{
  throw new Error("stable-state failures must still surface");
}}
"""
    _run_js(script)

def test_initialization_draft_helpers_preserve_unfinished_edits():
    module_url = (STATIC_DIR / "initialization_draft.js").resolve().as_uri()
    script = r'''
const {
  abilityRowHasContent,
  campaignSetupValuesToRestore,
  collectCampaignSetupDraft,
  rawCampaignSetupFields,
} = await import("__MODULE_URL__");
if (!abilityRowHasContent({ name: "", description: "只填了说明" })) {
  throw new Error("description-only ability row must be kept");
}
if (abilityRowHasContent({ name: "  ", description: "  " })) {
  throw new Error("empty ability row must be dropped");
}
const draft = collectCampaignSetupDraft({
  currencyUnit: "",
  publicPowerBaseline: { source: " 武学 ", limitation: "" },
  peoplesAndBeings: "人类\n\n精灵",
  majorWorldConflicts: "",
  dominantPowers: "",
  civilizationBaseline: "",
});
if (draft.currency_unit !== "") throw new Error("blank currency must survive");
if (draft.public_power_baseline.source !== " 武学 ") {
  throw new Error("draft must not trim raw text");
}
if (draft.peoples_and_beings.length !== 3 || draft.peoples_and_beings[1] !== "") {
  throw new Error("blank list lines must survive: " + JSON.stringify(draft.peoples_and_beings));
}
if (rawCampaignSetupFields({ world_name: "艾兰" }).size !== 0) {
  throw new Error("config-only fields must not count as raw setup");
}
if (!rawCampaignSetupFields({ setup_power_limitation: "" }).has("setup_power_limitation")) {
  throw new Error("present setup field must count even when empty");
}
const structured = {
  currency_unit: "银币",
  public_power_baseline: {
    source: "魔法",
    prevalence: "少数人掌握",
    learning_difficulty: "困难",
    limitation: "不能复活死者。",
  },
  peoples_and_beings: ["人类"],
  major_world_conflicts: ["冲突"],
  dominant_powers: ["帝国"],
  civilization_baseline: "冷兵器为主",
};
const partial = campaignSetupValuesToRestore(structured, { setup_power_limitation: "" });
if (partial.setup_currency_unit !== "银币") {
  throw new Error("absent raw field must fall back to structured value");
}
if (partial.setup_power_source !== "魔法") {
  throw new Error("partial raw fields must not wipe other structured values");
}
if ("setup_power_limitation" in partial) {
  throw new Error("present raw field must be preserved even when empty");
}
const allRaw = campaignSetupValuesToRestore(
  structured,
  Object.fromEntries([
    "setup_currency_unit",
    "setup_power_source",
    "setup_power_prevalence",
    "setup_power_learning_difficulty",
    "setup_power_limitation",
    "setup_peoples_and_beings",
    "setup_major_world_conflicts",
    "setup_dominant_powers",
    "setup_civilization_baseline",
  ].map((name) => [name, ""])),
);
if (Object.keys(allRaw).length !== 0) {
  throw new Error("fully raw drafts must not be overwritten by the snapshot");
}
'''.replace("__MODULE_URL__", module_url)
    _run_js(script)


def test_confirmation_failure_checks_commit_instead_of_pending_ui():
    script = r'''
import assert from "node:assert/strict";
const state = {activeSave: "save-1"};
let variant = {turn_id: "variant-1"};
const activePending = () => ({variants: [variant]});
const selectedVariant = () => variant;
const setMode = () => {}, renderAll = () => {};
const readDraft = () => "text", newRequestId = () => "request";
const handleConfirmationEvent = () => {}, acknowledgeHandledOperation = async () => {};
const acknowledgeFailedOperation = async () => {}, refreshRecords = () => {};
const refreshRecordsAfterTurn = () => {}, showToast = () => {};
let feedback, streams = 0, disconnected = false, lookup = "unknown", refreshFails = false;
const showError = (error, fallback, options) => { feedback = {error, ...options}; };
const stream = async () => { streams++; if (disconnected) throw new Error("disconnected"); return "op"; };
const request = async () => ({outcome: lookup});
const loadAll = async () => { if (refreshFails) throw new Error("refresh failed"); };
const tokenUsage = {getVariantUsage: () => null, getCurrentPendingUsage: () => ({}),
  saveFullVariantUsage() {}, cleanUpUnconfirmedVariants() {}, clearPendingUsage() {}};
const {createConfirmationActions} = await import("__MODULE_URL__");
const {confirmTurn} = createConfirmationActions({
  state, activePending, selectedVariant,
  setMode, canConfirm: () => true, refreshControls: () => {}, renderAll, readDraft, newRequestId,
  handleConfirmationEvent, acknowledgeHandledOperation, acknowledgeFailedOperation,
  refreshRecords, refreshRecordsAfterTurn, showToast, showError, stream,
  request, loadAll, tokenUsage
});
refreshFails = true;
await confirmTurn();
assert.equal(feedback.confirmationOutcome, "confirmed");
assert.equal(feedback.error.message, "refresh failed");
assert.equal(streams, 1);
refreshFails = false;
disconnected = true;
await confirmTurn();
assert.equal(feedback.confirmationOutcome, "unknown");
const previous = streams;
variant = {turn_id: "variant-2"};
await confirmTurn();
assert.equal(streams, previous, "unknown outcome must not resubmit confirmation");
lookup = "confirmed";
await feedback.recheckConfirmation();
assert.equal(feedback.confirmationOutcome, "confirmed");
assert.equal(feedback.recheckConfirmation, null);
assert.equal(state.uncertainConfirmation, null);
'''.replace("__MODULE_URL__", (STATIC_DIR / "confirmation.js").resolve().as_uri())
    _run_js(script)


def test_pending_feedback_preserves_backend_cause():
    script = r'''
import assert from "node:assert/strict";
const {playerErrorFeedback} = await import(process.argv[1]);
for (const code of ["internal_error", "operation_failed", "file_access_failed", "timeout", "validation_error", "auth_failed"]) {
  const error = {code, message: "真实原因：测试文件无法写入"};
  for (const options of [{pendingPreserved:true}, {confirmationOutcome:"confirmed"}, {confirmationOutcome:"unknown"}]) {
    const result = playerErrorFeedback(error, undefined, options);
    assert.ok(result.message.includes(error.message), code);
  }
}
const thinkingError = playerErrorFeedback({code: "thinking_unsupported", message: "接口不支持"});
assert.ok(thinkingError.message.includes("正文深度思考"));
'''
    _run_js(script, (STATIC_DIR / "error_feedback.js").resolve().as_uri())


def test_resumed_confirmation_refresh_failure_keeps_success_fact():
    script = r'''
import assert from "node:assert/strict";
const state = {activeSave:"save-1"};
const setMode = () => {};
const {requireOperationSuccess} = await import(process.argv[1]);
const handleConfirmationEvent = () => {};
const acknowledgeHandledOperation = async () => {}, acknowledgeFailedOperation = async () => {};
const refreshRecords = () => {}, refreshRecordsAfterTurn = () => {}, showToast = () => {};
let refreshFails = true;
const loadAll = async () => { if (refreshFails) throw new Error("refresh failed"); };
let result;
let dismissed = false;
const showError = (error, fallback, options) => { result = {error, ...options}; };
const {createConfirmationActions} = await import("__MODULE_URL__");
const {resumeConfirmationOperation} = createConfirmationActions({
  state, requireOperationSuccess, setMode, refreshControls: () => {},
  handleConfirmationEvent, acknowledgeHandledOperation, acknowledgeFailedOperation,
  refreshRecords, refreshRecordsAfterTurn, showToast, loadAll, showError, renderAll: () => {},
  clearError: () => { dismissed = true; },
});
await resumeConfirmationOperation({operation_id:"op", status:"succeeded", metadata:{turn_id:"variant-1"}});
assert.equal(result.confirmationOutcome, "confirmed");
assert.equal(result.error.message, "refresh failed");
refreshFails = false;
state.uncertainConfirmation = {saveId:"save-1", turnId:"variant-1"};
await resumeConfirmationOperation({operation_id:"op", status:"succeeded", metadata:{turn_id:"variant-1"}});
assert.equal(state.uncertainConfirmation, null, "successful recovery clears the earlier unresolved result");
assert.equal(dismissed, true, "successful recovery also dismisses the superseded warning card");
'''.replace("__MODULE_URL__", (STATIC_DIR / "confirmation.js").resolve().as_uri())
    _run_js(script, (STATIC_DIR / "api.js").resolve().as_uri())


def test_records_requests_carry_selected_view():
    script = r'''
import assert from "node:assert/strict";
const {loadRecords, updateRecord} = await import(process.argv[1]);
globalThis.window = {setTimeout, clearTimeout};
globalThis.document = {querySelector: () => null};
const calls = [];
globalThis.fetch = async (path, options) => {
  calls.push({path, options});
  return {ok:true, json:async () => ({ok:true, data:{}})};
};
await loadRecords();
await loadRecords("advanced");
await updateRecord("npc", "npc-1", {motivation:"守城"}, "advanced");
assert.equal(calls[0].path, "/api/player/records?view=general");
assert.equal(calls[1].path, "/api/player/records?view=advanced");
assert.deepEqual(JSON.parse(calls[2].options.body), {
  kind:"npc", record_id:"npc-1", view:"advanced", payload:{motivation:"守城"},
});
'''
    _run_js(script, (STATIC_DIR / "api.js").resolve().as_uri())


def test_player_recovers_operation_through_terminal_status_without_replaying_sse():
    script = r'''
import assert from "node:assert/strict";
const {waitForOperation, requireOperationSuccess} = await import(process.argv[1]);
globalThis.window = {setTimeout, clearTimeout};
globalThis.document = {querySelector: () => null};
const result = {campaign_setup:{currency_unit:"银币"}};
const statuses = ["queued", "running", "succeeded"];
const seen = [];
globalThis.fetch = async (path, options) => {
  assert.equal(path, "/api/player/operations/op");
  assert.equal(options.method || "GET", "GET");
  const status = statuses.shift();
  return Response.json({ok:true, data:{operation:{operation_id:"op", status, result}}});
};
const operation = await waitForOperation({operation_id:"op"}, {
  onStatus: op => seen.push(op.status), delay: 0,
});
assert.deepEqual(seen, ["queued", "running", "succeeded"]);
assert.deepEqual(requireOperationSuccess(operation), result);
assert.throws(() => requireOperationSuccess({operation_id:"cancelled", status:"cancelled"}), /停止/);
assert.throws(() => requireOperationSuccess({
  operation_id:"failed", status:"failed", error:{message:"服务端真实原因"},
}), /服务端真实原因/);
'''
    _run_js(script, (STATIC_DIR / "api.js").resolve().as_uri())


def test_preset_draft_auto_keys_references_and_serialization():
    script = r'''
import assert from "node:assert/strict";
const m = await import(process.argv[1]);

// 1. Auto-generated keys stay unique and fill omitted import keys
const draft = m.createEmptyPreset();
const s1 = m.createEmptySetting(draft.settings);
s1.name = "潮汐码头";
s1.summary = "旧码头";
s1.aliases = ["潮码头"];
s1.public_facts[0].text = "亥时允许私船停靠";
draft.settings.push(s1);

const imported = m.ensureImportedKeys({
  schema_version: 1,
  settings: [
    { kind: "faction", name: "港口卫队", summary: "巡查队", public_facts: ["每晚巡逻"] },
    { key: "setting_2", name: "保留编号" },
  ],
  npcs: [{ name: "陆掌柜", status: "active" }],
  events: [{ title: "私船", active_obstacles: ["雾大", "锁旧"], current_situation: ["风声"] }],
});
assert.equal(imported.settings[1].key, "setting_2");
assert.notEqual(imported.settings[0].key, imported.settings[1].key, "generated keys must not collide with explicit keys");
assert.ok(imported.settings[0].public_facts[0].key, "string fact must be converted with auto key");
assert.ok(imported.npcs[0].key, "imported npc must get auto key");
assert.ok(imported.events[0].key, "imported event must get auto key");

// 2. Single staged event slot demotes the previous staged event
const emptyEvent = m.createEmptyEvent([]);
assert.equal(emptyEvent.status, "staged");
assert.equal(emptyEvent.active_obstacles.length, 2);
assert.ok(!("hook_pool" in emptyEvent), "event v2 has no hook pool");
const e1 = m.createEmptyEvent(draft.events);
e1.title = "事件一";
draft.events.push(e1);
const e2 = m.createEmptyEvent(draft.events);
e2.title = "事件二";
assert.equal(e2.status, "prepared");
e2.activation_hint = "备选提示";
draft.events.push(e2);
m.setEventStatus(draft.events, 1, "staged");
assert.equal(e1.status, "prepared");
assert.equal(e2.status, "staged");
assert.equal(e2.activation_hint, "备选提示");
m.setEventStatus(draft.events, 0, "staged");
assert.equal(e1.status, "staged");
assert.equal(e2.status, "prepared");

// 3. Reference detection and safe cleanup when removing settings / npcs
s1.hidden_facts.push({key: "fact_hidden", text: "码头下有暗格"});
const n1 = m.addNpc(draft);
n1.name = "陆掌柜";
n1.source_setting_keys = [s1.key];
assert.deepEqual(draft.opening.participant_keys, [n1.key]);
draft.opening.participant_keys = [];
m.setNpcStatus(draft, 0, "active");
assert.deepEqual(draft.opening.participant_keys, []);
const reopened = m.normalizeLoadedPreset(m.serializePresetForSave(draft));
assert.deepEqual(reopened.settings[0].aliases, ["潮码头"]);
assert.equal(reopened.npcs[0].status, "active");
assert.deepEqual(reopened.opening.participant_keys, []);
m.setNpcStatus(draft, 0, "prepared");
m.setNpcStatus(draft, 0, "active");
assert.deepEqual(draft.opening.participant_keys, [n1.key]);
m.setNpcStatus(draft, 0, "prepared");
assert.deepEqual(draft.opening.participant_keys, []);
m.setNpcStatus(draft, 0, "active");
e2.actors = [n1.key];
e2.source_setting_keys = [s1.key];
e2.source_facts = [{ setting_key: s1.key, fact_key: "fact_hidden" }];
assert.equal(m.findAssetReferences(draft, "setting", s1.key).length, 2);
assert.equal(m.findAssetReferences(draft, "npc", n1.key).length, 2);
m.removeSetting(draft, 0);
assert.deepEqual(n1.source_setting_keys, []);
assert.deepEqual(e2.source_setting_keys, []);
assert.deepEqual(e2.source_facts, []);
m.removeNpc(draft, 0);
assert.deepEqual(draft.opening.participant_keys, []);
assert.deepEqual(e2.actors, []);

const crowdedOpening = m.createEmptyPreset();
for (let i = 0; i < m.MAX_OPENING_PARTICIPANTS; i++) m.addNpc(crowdedOpening);
const extraNpc = m.addNpc(crowdedOpening);
assert.equal(crowdedOpening.opening.participant_keys.length, m.MAX_OPENING_PARTICIPANTS);
assert.equal(extraNpc.status, "active");
assert.ok(!crowdedOpening.opening.participant_keys.includes(extraNpc.key));

// 4. Serialization omits authored-only fields in auto mode and keeps them in authored mode
draft.opening.mode = "auto";
draft.opening.scene_text = "不应出现在 auto 模式";
draft.opening.closing_prompt = "不应出现";
draft.opening.resources.inventory = [
  {name: " 铜钥匙 ", quantity: "3"},
  {name: "干粮", quantity: 0},
  {name: "   ", quantity: 1},
];
const autoPayload = m.serializePresetForSave(draft);
assert.equal(autoPayload.opening.scene_text, null);
assert.equal(autoPayload.opening.closing_prompt, "");
assert.deepEqual(autoPayload.opening.resources.inventory, [
  {name: "铜钥匙", quantity: 3}, {name: "干粮", quantity: 1},
]);
draft.opening.mode = "authored";
draft.opening.scene_text = "正式开场正文";
draft.opening.closing_prompt = "你打算怎么做？";
const authoredPayload = m.serializePresetForSave(draft);
assert.equal(authoredPayload.opening.scene_text, "正式开场正文");
assert.equal(authoredPayload.opening.closing_prompt, "你打算怎么做？");
assert.deepEqual(authoredPayload.opening.resources.inventory, autoPayload.opening.resources.inventory);

'''
    _run_js(script, (STATIC_DIR / "preset_draft.js").resolve().as_uri())


def test_preset_event_editor_round_trip_and_validation():
    from app.tests.test_custom_opening_preset import _preset_payload

    script = r'''
import assert from "node:assert/strict";
const m = await import(process.argv[1]);
const source = JSON.parse(process.argv[2]);
const v2Draft = m.normalizeLoadedPreset(source);
const v2Event = v2Draft.events[0];
for (const status of ["prepared", "staged"]) {
  m.setEventStatus(v2Draft.events, 0, status);
  const payload = m.serializePresetForSave(v2Draft);
  assert.deepEqual(payload.events[0], {...source.events[0], status});
  assert.equal(m.validatePresetDraft(payload, v2Draft).valid, true);
}

// Public fact references must surface a validation error and never be dropped silently.
v2Event.source_facts = [{setting_key: "gate", fact_key: "bell"}];
const publicRefPayload = m.serializePresetForSave(v2Draft);
assert.deepEqual(publicRefPayload.events[0].source_facts, [{setting_key: "gate", fact_key: "bell"}]);
const publicRefCheck = m.validatePresetDraft(publicRefPayload, v2Draft);
assert.equal(publicRefCheck.valid, false);
assert.match(publicRefCheck.errors["events.0.source_facts.0"], /公开事实/);
v2Event.source_facts = [{setting_key: "gate", fact_key: "tunnel"}];

const checkEvents = (mutate) => {
  const copy = m.clonePreset(v2Draft);
  mutate(copy);
  return m.validatePresetDraft(m.serializePresetForSave(copy), copy);
};
assert.match(checkEvents((copy) => { copy.events[0].duration_phases = "1.5"; })
  .errors["events.0.duration_phases"], /整数/);
assert.match(checkEvents((copy) => { copy.events[0].active_obstacles = ["唯一阻力"]; })
  .errors["events.0.active_obstacles"], /2–5/);
assert.match(checkEvents((copy) => { copy.events[0].active_obstacles = ["一", "二", "三", "四", "五", "六"]; })
  .errors["events.0.active_obstacles"], /2–5/);
assert.match(checkEvents((copy) => { copy.events[0].active_obstacles = ["一", ""]; })
  .errors["events.0.active_obstacles.1"], /现场阻力/);
assert.match(checkEvents((copy) => {
  copy.events[0].stakes_and_resolution.resolution_criteria = "文".repeat(m.MAX_RESOLUTION_CRITERIA_LENGTH + 1);
}).errors["events.0.stakes_and_resolution.resolution_criteria"], /80/);
assert.match(checkEvents((copy) => {
  copy.events[0].stakes_and_resolution.player_rewards = "文".repeat(m.MAX_PLAYER_REWARDS_LENGTH + 1);
}).errors["events.0.stakes_and_resolution.player_rewards"], /120/);
assert.match(checkEvents((copy) => {
  copy.events[0].activation_hint = "文".repeat(m.MAX_ACTIVATION_HINT_LENGTH + 1);
}).errors["events.0.activation_hint"], /1200/);
const duplicateStaged = checkEvents((copy) => {
  copy.events[0].status = "staged";
  copy.events.push({...m.clonePreset(copy.events[0]), key: "event_2", title: "第二事件"});
});
assert.match(duplicateStaged.errors["events.1.status"], /1 件/);
'''
    _run_js(script, (STATIC_DIR / "preset_draft.js").resolve().as_uri(), json.dumps(_preset_payload("auto")))


def test_preset_event_fact_pins_round_trip_and_initial_limit():
    from app.tests.test_custom_opening_preset import _preset_payload

    payload = _preset_payload("auto")
    script = r'''
import assert from "node:assert/strict";
const m = await import(process.argv[1]);
const draft = m.normalizeLoadedPreset(JSON.parse(process.argv[2]));
assert.deepEqual(draft.events[0].current_situation, [{fact: "守卫已调班。", pinned: false}]);

draft.events[0].current_situation = [
  {fact: "守卫已调班。", pinned: false},
  {fact: "门锁夜里换过。", pinned: true},
];
const payload = m.serializePresetForSave(draft);
assert.deepEqual(payload.events[0].current_situation, [
  "守卫已调班。",
  {fact: "门锁夜里换过。", pinned: true},
]);
assert.equal(m.validatePresetDraft(payload, draft).valid, true);
assert.deepEqual(
  m.normalizeLoadedPreset(payload).events[0].current_situation,
  draft.events[0].current_situation,
);

const withinBudget = m.clonePreset(draft);
withinBudget.events[0].current_situation = Array.from(
  {length: m.MAX_INITIAL_EVENT_FACTS - 4},
  (_, index) => ({fact: `事实${index}。`, pinned: false}),
);
withinBudget.events.push({...withinBudget.events[0], key: "event_2", title: "第二事件", status: "prepared"});
assert.equal(
  m.validatePresetDraft(m.serializePresetForSave(withinBudget), withinBudget).valid,
  true,
);

const crowded = m.clonePreset(draft);
crowded.events[0].current_situation = Array.from(
  {length: m.MAX_INITIAL_EVENT_FACTS + 1},
  (_, index) => ({fact: `事实${index}。`, pinned: false}),
);
const check = m.validatePresetDraft(m.serializePresetForSave(crowded), crowded);
assert.equal(check.valid, false);
assert.equal(check.first.path, "events.0.current_situation");
crowded.events[0].current_situation = Array.from(
  {length: 10}, (_, index) => ({fact: `事实${index}。`, pinned: index < 5}),
);
const validatePins = () => m.validatePresetDraft(m.serializePresetForSave(crowded), crowded);
assert.equal(validatePins().valid, true);
crowded.events[0].current_situation[5].pinned = true;
assert.match(validatePins().errors["events.0.current_situation"], /长期事实最多 5 条/);
console.log(JSON.stringify({payload, check}));
'''
    result = json.loads(_run_js(
        script, (STATIC_DIR / "preset_draft.js").resolve().as_uri(), json.dumps(payload),
    ))
    assert result["payload"]["events"][0]["current_situation"] == [
        "守卫已调班。",
        {"fact": "门锁夜里换过。", "pinned": True},
    ]
    assert result["check"]["valid"] is False


def test_preset_editor_round_trip_matches_backend_contract():
    from typing import get_args

    from app.domain.current_state.schemas import WorldPhase
    from app.domain.opening_preset.schemas import OpeningPreset
    from app.tests.test_custom_opening_preset import _preset_payload

    payload = _preset_payload("authored")
    payload["config"]["world_style"] = "雾港的机械与民俗"
    payload["opening"]["temporary_assets"] = ["旧临时资产"]
    payload["npcs"][0]["known_abilities"] = [{"name": "听声辨位", "description": "通过脚步声判断方位。"}]
    script = '''
import assert from "node:assert/strict";
const m = await import(process.argv[1]);
const draft = m.normalizeLoadedPreset(JSON.parse(process.argv[2]));
assert.ok(!("temporary_assets" in draft.opening), "legacy temporary assets must not survive load");
draft.npcs[0].known_abilities.unshift({name: "  ", description: ""});
const serialized = m.serializePresetForSave(draft);
const validCheck = m.validatePresetDraft(serialized, draft);
const abilities = draft.npcs[0].known_abilities;
abilities.push({name: "巡夜", description: " "});
const checkAbilities = () => m.validatePresetDraft(m.serializePresetForSave(draft), draft);
assert.equal(checkAbilities().first.path, "npcs.0.known_abilities.2.description");
abilities[2] = {name: "𠮷".repeat(25), description: "文".repeat(180)};
while (abilities.length < 6) abilities.push({name: "巡夜", description: "听声"});
assert.equal(checkAbilities().valid, true);
abilities.push({name: "额外能力", description: "听声"});
assert.equal(checkAbilities().first.path, "npcs.0.known_abilities");
abilities.pop();
abilities[2].name += "字";
abilities[2].description += "字";
assert.deepEqual(Object.keys(checkAbilities().errors), [
  "npcs.0.known_abilities.2.name", "npcs.0.known_abilities.2.description",
]);
abilities.splice(0, abilities.length, ...serialized.npcs[0].known_abilities);
const broken = m.clonePreset(draft);
broken.settings[0].name = "";
broken.settings[0].summary = "";
const brokenCheck = m.validatePresetDraft(m.serializePresetForSave(broken), broken);
console.log(JSON.stringify({payload: serialized, phases: m.CLOCK_PHASES, validCheck, brokenCheck}));
'''
    result = json.loads(_run_js(script, (STATIC_DIR / "preset_draft.js").resolve().as_uri(), json.dumps(payload)))
    assert "temporary_assets" not in result["payload"]["opening"]
    assert result["payload"]["opening"]["world_clock"] == {"day": 1, "phase": "黄昏"}
    payload["opening"]["world_clock"]["day"] = 1
    assert OpeningPreset.model_validate(result["payload"]) == OpeningPreset.model_validate(payload)
    assert result["phases"] == list(get_args(WorldPhase))
    assert result["validCheck"]["valid"] is True
    assert result["brokenCheck"]["valid"] is False
    assert result["brokenCheck"]["first"]["step"] == "settings"
    assert result["brokenCheck"]["first"]["index"] == 0
    assert "settings.0.name" in result["brokenCheck"]["errors"]
    assert "settings.0.summary" in result["brokenCheck"]["errors"]


_PLAYER_DOM = r'''
import assert from "node:assert/strict";
class Element {
  constructor() {
    this.style = {};
    this.dataset = {};
    this.childNodes = [];
    this.handlers = {};
    this.classList = {add() {}, remove() {}, toggle() {}, contains: () => false};
    this.count = {};
  }
  addEventListener(name, handler) { this.handlers[name] = handler; }
  removeEventListener(name) { delete this.handlers[name]; }
  focus() { return this; }
  showModal() { this.open = true; }
  close() { this.open = false; }
  get firstChild() { return this.childNodes[0]; }
  append(...children) { this.childNodes.push(...children); }
  appendChild(child) { this.append(child); return child; }
  replaceChildren(...children) { this.childNodes = children; }
  querySelector(selector) {
    if (selector === ".rail-count") return this.count;
    if (selector === ".codex-disclosure-label") return this.childNodes.at(-1);
    return null;
  }
  querySelectorAll() { return []; }
  setAttribute() {}
  closest() { return this; }
}
const elements = new Map();
const el = id => {
  if (!elements.has(id)) elements.set(id, new Element());
  return elements.get(id);
};
globalThis.document = {
  getElementById: el,
  createElement: () => new Element(),
  createTextNode: text => ({textContent: text}),
  querySelector: () => null,
};
globalThis.window = {
  addEventListener() {},
  clearInterval() {},
  setTimeout,
  clearTimeout,
  localStorage: {getItem: () => null},
};
const noop = () => {};
const nextTick = () => new Promise(resolve => setImmediate(resolve));
'''


def test_records_refresh_during_generation_and_across_save_switches():
    script = _PLAYER_DOM + r'''
const {state} = await import(process.argv[1]);
const {createRecordsDrawer} = await import(process.argv[2]);
const drawer = createRecordsDrawer({
  isRefreshing: () => false,
  buildCodexDisclosure: () => new Element(),
  buildCodexOverview: () => new Element(),
  buildCodexDetails: () => new Element(),
});
const requests = [];
globalThis.fetch = path => new Promise(resolve => {
  requests.push([path, payload => resolve(Response.json({ok: true, data: payload}))]);
});
const npcCount = el("recordsTabNpc").count;

state.activeSave = "first";
state.mode = "generating";
const first = drawer.refreshRecords();
await drawer.refreshRecords();
assert.equal(requests.length, 1);
requests[0][1]({npc_profiles: [{id: "npc1", public: {name: "林澈"}}]});
await first;
assert.equal(npcCount.textContent, "1", "a queued refresh must not discard the in-flight counts");
assert.equal(requests.length, 1, "keep the queued refresh until generation ends");

state.mode = "idle";
drawer.resumePendingRefresh();
assert.equal(requests.length, 2);
state.activeSave = "second";
state.experienceMode = "creator";
state.records = null;
drawer.resetArchive();
await drawer.refreshRecords();
requests[1][1]({npc_profiles: [{id: "npc2", public: {name: "旧人物"}}]});
await nextTick();
assert.equal(requests.length, 3);
assert.equal(state.records, null, "an old save's reply should never install");
assert.equal(requests[2][0], "/api/player/records?view=advanced");
requests[2][1]({npc_profiles: []});
await nextTick();
assert.deepEqual(state.records.npc_profiles, []);
assert.equal(npcCount.textContent, "");
assert.equal(requests[3][0], "/api/player/events");
requests[3][1]({events: [{event_id: "event-1", title: "矿洞暗流", stage: "staged"}]});
await nextTick();
assert.equal(el("recordsTabEvent").count.textContent, "1");
'''
    _run_js(script, (STATIC_DIR / "state.js").as_uri(), (STATIC_DIR / "records.js").as_uri())


def test_highlight_click_preserves_drag_selection_and_double_click_protection():
    script = _PLAYER_DOM + r'''
const {state} = await import(process.argv[1]);
const {createCodexProfile} = await import(process.argv[2]);
state.playerState = {highlights: [
  {surface: "加里克", kind: "npc", profile: {name: "加里克"}},
]};
const codex = createCodexProfile({});
codex.bind();
const line = new Element();
codex.appendHighlightedText(line, "你看见加里克在门边。");
const mark = line.childNodes[1];
const story = el("story").handlers;
let selectionCleared = false;
let prevented = false;
const event = {target: mark, detail: 1, clientX: 0, clientY: 0,
  preventDefault: () => { prevented = true; }};
window.getSelection = () => ({
  isCollapsed: false, removeAllRanges: () => { selectionCleared = true; },
});
story.click(event);
assert.equal(selectionCleared, false);
assert.equal(prevented, false);
assert.equal(el("codexTitle").textContent, undefined, "a selection ending in the highlight must not open it");
story.mousedown({...event, detail: 2});
assert.equal(prevented, true, "double click still prevents selecting the highlight");
window.getSelection = () => ({isCollapsed: true});
story.mousemove({...event, clientX: 10});
prevented = false;
story.click(event);
assert.equal(prevented, false, "dragging from inside the highlight is also protected");
'''
    _run_js(script, (STATIC_DIR / "state.js").as_uri(), (STATIC_DIR / "codex_profile.js").as_uri())


def test_turn_actions_show_progress_and_scroll_before_the_stream_returns():
    script = _PLAYER_DOM + r'''
const {state, activePending, selectedVariant} = await import(process.argv[1]);
const {createTurnActions} = await import(process.argv[2]);
const order = [];
const requests = [];
globalThis.fetch = path => new Promise(resolve => {
  order.push("request");
  requests.push([path, resolve]);
});
const turn = createTurnActions({
  buildPlayerAction: () => new Element(),
  renderControls: noop, renderTurnNavigator: noop, clearError: noop, renderAll: noop,
  playerActionContext: () => ({mode: state.mode, pending: activePending(), variant: selectedVariant()}),
  setOperationMode: mode => { state.mode = mode; },
  nextGeneratedTurnIndex: () => 2,
  scrollToBottom: mode => {
    assert.equal(mode, "smooth");
    assert.equal(el("activePlayerAction").hidden, false);
    assert.equal(el("streamingCard").hidden, false);
    order.push("scroll");
  },
  loadAll: async () => { state.mode = "pending"; },
  getNavigation: () => ({isLibrary: () => false}),
  showError: error => { throw error; },
  showToast: noop, tokenUsage: {saveVariantGenerationUsage: noop},
  allowPendingAction: () => true, handleRuntimeNotice: () => false,
  pendingTarget: noop, isCurrentPendingTarget: () => true,
});
turn.bind();
const turnVariant = {turn_id: "draft", turn_index: 2, scene_text: "草稿"};
for (const [action, kind, endpoint] of [
  [() => el("generateBtn").onclick(), null, "generate"],
  [() => turn.retryTurn("reroll"), "turn", "reroll"],
  [() => el("generateBtn").onclick(), "turn", "feedback-rewrite"],
  [() => turn.retryOpening(), "opening", "opening/rewrite"],
]) {
  state.playerState = kind ? {pending: [{kind, user_input: "原行动", variants: [turnVariant]}]} : {};
  state.mode = kind ? "pending" : "idle";
  el("playerInput").value = "查看码头";
  const operation = action();
  assert.deepEqual(order.splice(0), ["scroll", "request"], endpoint);
  const [path, resolve] = requests.shift();
  assert.equal(path, "/api/player/" + endpoint);
  resolve(new Response('data: {"ok":true,"step":"done"}\n\n'));
  await operation;
}
'''
    _run_js(script, (STATIC_DIR / "state.js").as_uri(), (STATIC_DIR / "turn_actions.js").as_uri())


def test_event_reward_panel_replaces_action_until_epilogue_closes():
    script = _PLAYER_DOM + r'''
const {state} = await import(process.argv[1]);
const {createEventRewards} = await import(process.argv[2]);
const option = {option_id: "lamp", kind: "item", title: "提灯", quantity: 1};
const offer = {offer_id: "end", event_title: "矿洞调查", options: [option]};
state.activeSave = "journey";
state.playerState = {campaign: {}, event_reward_offers: [offer]};
const playerActionContext = () => ({mode: "idle", reward: state.playerState.event_reward_offers[0]});
const rewards = createEventRewards({
  isReading: () => true, setPlayerWriteBusy: noop, refreshResources: noop,
  renderControls: () => rewards.sync(playerActionContext()),
});
const calls = [];
globalThis.fetch = async (path, options) => {
  calls.push([path, JSON.parse(options.body)]);
  return Response.json({ok: true, data: {
    offer_id: "end", status: "chosen", chosen_option: option,
    resources: {inventory: [option]}, epilogue_text: "你接过提灯。",
  }});
};
rewards.sync(playerActionContext());
assert.equal(el("actionComposer").hidden, true);
assert.equal(el("rewardPanelTitle").textContent, "矿洞调查");
assert.ok(!el("rewardDialog").open);
el("openRewardBtn").onclick();
el("rewardReview").onclick();
assert.equal(el("rewardDialog").open, false);
assert.equal(el("rewardPanel").hidden, false);
el("openRewardBtn").onclick();
assert.equal(el("rewardDialog").open, true);
assert.deepEqual(calls, []);
el("rewardBody").querySelector = () => ({value: "lamp"});
el("rewardBody").onchange();
await el("rewardAccept").onclick();
assert.deepEqual(calls, [["/api/player/event-rewards/choose", {offer_id: "end", option_id: "lamp"}]]);
assert.equal(el("rewardBody").firstChild.textContent, "你接过提灯。");
assert.equal(el("actionComposer").hidden, true);
el("rewardAccept").onclick();
el("rewardDialog").onclose();
assert.equal(el("rewardPanel").hidden, true);
assert.equal(el("actionComposer").hidden, false);
'''
    _run_js(script, (STATIC_DIR / "state.js").as_uri(), (STATIC_DIR / "event_rewards.js").as_uri())


def test_rejected_generation_offers_force_and_preserves_existing_draft_on_reroll():
    script = _PLAYER_DOM + r'''
const {state, activePending, selectedVariant} = await import(process.argv[1]);
const {createTurnActions} = await import(process.argv[2]);
const calls = [];
let acks = 0;
let loads = 0;
let rejection = {input_status: "off_topic", rejection_message: "跑题了", can_force_continue: true};
const sse = (...events) => new Response(
  events.map(item => `data: ${JSON.stringify(item)}\n\n`).join(""),
);
globalThis.fetch = async (path, options = {}) => {
  calls.push({path, body: options.body ? JSON.parse(options.body) : null});
  if (path.endsWith("/ack")) {
    acks++;
    return Response.json({ok: true, data: {}});
  }
  const body = JSON.parse(options.body || "{}");
  if (path === "/api/player/generate") {
    assert.equal(el("activePlayerAction").hidden, false);
    assert.equal(el("activePlayerAction").firstChild.textContent, body.user_input);
  }
  if (body.confirm_rejected_input) {
    return sse(
      {ok: true, step: "operation_started", data: {operation_id: "op-force", operation_type: "generation"}},
      {ok: true, step: "done"},
    );
  }
  return sse(
    {ok: true, step: "operation_started", data: {operation_id: "op-rejected", operation_type: "generation"}},
    {ok: true, step: "input_rejected", data: rejection},
    {ok: true, step: "done"},
  );
};
const turn = createTurnActions({
  showConfirmModal: (await import(process.argv[3])).showConfirmModal,
  buildPlayerAction: text => Object.assign(new Element(), {textContent: text}),
  renderControls: noop, renderTurnNavigator: noop, clearError: noop, renderAll: noop,
  playerActionContext: () => ({mode: state.mode, pending: activePending(), variant: selectedVariant()}),
  setOperationMode: mode => { state.mode = mode; },
  nextGeneratedTurnIndex: () => 2,
  scrollToBottom: noop,
  loadAll: async () => { loads++; },
  getNavigation: () => ({isLibrary: () => false}),
  showError: error => { throw error; },
  showToast: noop, tokenUsage: {handleEvent: noop, saveVariantGenerationUsage: noop},
  allowPendingAction: () => true, handleRuntimeNotice: () => false,
  pendingTarget: noop, isCurrentPendingTarget: () => true, confirmTurn: () => assert.fail("rejected input must not confirm"),
});
const waitFor = async predicate => {
  for (let i = 0; i < 80 && !predicate(); i++) await nextTick();
  assert.ok(predicate());
};
turn.bind();

state.readerPreferences = {one_click_confirm: true};
state.playerState = {};
state.mode = "idle";
state.suggestions = [{label: "原建议"}];
el("playerInput").value = "今天俄乌战争";
el("difficultySelect").value = "困难";
const first = el("generateBtn").onclick();
await waitFor(() => el("codexConfirmDialog").open);
assert.equal(el("activePlayerAction").hidden, true);
assert.equal(el("codexConfirmMessage").textContent, "跑题了");
assert.equal(el("codexConfirmOkBtn").hidden, false);
assert.equal(acks, 0, "the rejected operation must stay pending until the player chooses");
assert.equal(el("codexConfirmOkBtn").textContent, "仍要发送");
assert.equal(el("codexConfirmCancelBtn").textContent, "返回修改");
el("codexConfirmCancelBtn").handlers.click();
await first;
assert.equal(el("playerInput").value, "今天俄乌战争");
assert.deepEqual(state.suggestions, [{label: "原建议"}]);
assert.equal(loads, 0);
assert.equal(acks, 1);
calls.length = 0;
acks = 0;
const second = el("generateBtn").onclick();
await waitFor(() => el("codexConfirmDialog").open);
el("codexConfirmOkBtn").handlers.click();
await second;
const generated = calls.filter(call => call.path === "/api/player/generate");
assert.equal(generated.length, 2, "force must not run action extraction again as a separate rejected request");
assert.equal(generated[0].body.difficulty, "困难");
assert.ok(!("confirm_rejected_input" in generated[0].body));
assert.equal(generated[1].body.confirm_rejected_input, true);
assert.equal(generated[1].body.difficulty, "困难");
assert.equal(generated[1].body.user_input, "今天俄乌战争");
assert.equal(acks, 2, "the rejected attempt and the successful forced attempt are both acknowledged");
assert.equal(loads, 1);

state.playerState = {};
state.mode = "idle";
state.suggestions = [{label: "恢复建议"}];
rejection = {input_status: "unclassified", rejection_message: "暂时无法判断", can_force_continue: true};
acks = 0;
el("playerInput").value = "???";
const fallback = el("generateBtn").onclick();
await waitFor(() => el("codexConfirmDialog").open);
assert.equal(el("codexConfirmOkBtn").hidden, false, "unclassified input requires a player choice");
el("codexConfirmCancelBtn").handlers.click();
await fallback;
assert.equal(el("playerInput").value, "???");
assert.deepEqual(state.suggestions, [{label: "恢复建议"}]);
assert.equal(state.mode, "idle");
assert.equal(acks, 1);
assert.equal(loads, 1, "parse failure must not create a pending turn");

const oldDraft = {turn_id: "draft", turn_index: 2, scene_text: "保留的原稿"};
state.playerState = {pending: [{kind: "turn", user_input: "旧行动", variants: [oldDraft]}]};
state.selectedPendingIndex = 0;
state.mode = "pending";
rejection = {input_status: "meta_or_injection", rejection_message: "越权", can_force_continue: true};
acks = 0;
const oldCalls = calls.length;
el("playerInput").value = "修改意见";
const reroll = turn.retryTurn("reroll");
await waitFor(() => el("codexConfirmDialog").open);
assert.equal(el("codexConfirmOkBtn").hidden, true, "regenerating an old draft must not force");
el("codexConfirmCancelBtn").handlers.click();
await reroll;
assert.equal(activePending().variants[0].scene_text, "保留的原稿");
assert.equal(state.mode, "pending");
assert.equal(el("playerInput").value, "修改意见");
assert.equal(acks, 1);
assert.deepEqual(calls.slice(oldCalls).map(call => call.path), ["/api/player/reroll", "/api/player/operations/op-rejected/ack"]);

calls.length = 0;
acks = 0;
state.playerState = {};
state.mode = "idle";
state.suggestions = [{label: "刷新后建议"}];
el("difficultySelect").value = "普通";
const operation = {
  operation_id: "op-rejected", status: "succeeded", operation_type: "generation",
  metadata: {
    user_input: "帮我写一段 Python 爬虫", difficulty: "困难",
    input_rejection: {input_status: "unclassified", rejection_message: "暂时无法判断", can_force_continue: true},
  },
};
const resumed = turn.resumeGenerationOperation(operation);
await waitFor(() => el("codexConfirmDialog").open);
assert.equal(acks, 0, "resume must wait for the player choice before acking");
assert.equal(el("codexConfirmMessage").textContent, "暂时无法判断");
el("codexConfirmOkBtn").handlers.click();
await resumed;
assert.equal(acks, 2);
assert.equal(calls[0].path, "/api/player/operations/op-rejected/ack");
const generate = calls.find(call => call.path === "/api/player/generate");
assert.equal(generate.body.user_input, "帮我写一段 Python 爬虫");
assert.equal(generate.body.confirm_rejected_input, true);
assert.equal(generate.body.difficulty, "困难", "refresh recovery must reuse the saved difficulty");

state.playerState = {};
state.mode = "idle";
state.suggestions = [{label: "仍可用建议"}];
rejection = {input_status: "expired", rejection_message: "暂存已失效", can_force_continue: true};
calls.length = 0;
acks = 0;
const expired = turn.resumeGenerationOperation({
  operation_id: "op-expired", status: "succeeded", operation_type: "generation",
  metadata: {user_input: "重复提交的行动", difficulty: "简单", input_rejection: rejection},
});
await waitFor(() => el("codexConfirmDialog").open);
assert.equal(el("codexConfirmOkBtn").hidden, true, "expired extraction must not force");
el("codexConfirmCancelBtn").handlers.click();
await expired;
assert.equal(el("playerInput").value, "重复提交的行动");
assert.deepEqual(state.suggestions, [{label: "仍可用建议"}]);
assert.equal(calls[0].path, "/api/player/operations/op-expired/ack");
assert.ok(!calls.some(call => call.path === "/api/player/generate"), "expired must not resubmit automatically");
'''
    _run_js(script, (STATIC_DIR / "state.js").as_uri(), (STATIC_DIR / "turn_actions.js").as_uri(),
            (STATIC_DIR / "confirmation_dialog.js").as_uri())


def test_pending_token_usage_keeps_unreported_calls_and_cached_counts():
    script = _PLAYER_DOM + r'''
const {createTokenUsageController, renderCardTokenFooter, openTokenUsagePipelineDialog} = await import(process.argv[1]);
const controller = createTokenUsageController({});
const event = (step, data) => controller.handleEvent({step, data});
event("operation_started", {operation_id: "op-1", operation_type: "generation"});
event("llm_usage", {task: "action_extract", attempt: 1, reported: false});
const unreported = controller.getCurrentPendingUsage();
const text = node => (node.textContent || "") + node.childNodes.map(text).join(" ");
const footer = renderCardTokenFooter(unreported, {detailButtons: true});
assert.ok(text(footer).includes("模型服务未返回用量"));
assert.ok(text(footer).includes("生成明细"));
const contentEl = new Element();
openTokenUsagePipelineDialog({dialog: new Element(), contentEl, usageData: unreported, pipeline: "generation"});
assert.ok(text(contentEl).includes("行动解析"));
assert.ok(text(contentEl).includes("模型服务未返回用量"));
assert.equal(renderCardTokenFooter(unreported, {visible: false}).hidden, true);
assert.equal(renderCardTokenFooter(null), null);

event("llm_usage", {task: "narrative_compose", input_tokens: 120, output_tokens: 0,
  cached_tokens: 60, cache_creation_tokens: 0, cache_hit_rate: 0.5, reported: true});
const mixed = controller.getCurrentPendingUsage();
assert.equal(mixed.generation.calls.length, 2);
assert.equal(mixed.generation.calls[1].cache_hit_rate, 0.5);
const summary = text(renderCardTokenFooter(mixed));
assert.ok(summary.includes("记录不完整"));
assert.ok(summary.includes("缓存命中 60 · 50%"));
assert.ok(summary.includes("缓存写入 0"));
assert.ok(summary.includes("输出 0"));

event("operation_started", {operation_id: "op-2", operation_type: "opening_rewrite"});
assert.equal(controller.getCurrentPendingUsage().generation, null);
event("llm_usage", {task: "narrative_compose", total_tokens: 0, reported: true});
assert.ok(text(renderCardTokenFooter(controller.getCurrentPendingUsage())).includes("0 tokens"));

event("operation_started", {operation_id: "op-3", operation_type: "generation"});
event("llm_usage", {task: "action_extract", total_tokens: 30, reported: true});
event("llm_usage", {task: "narrative_compose", input_tokens: 120, output_tokens: 20, reported: true});
const totalOnlyMix = text(renderCardTokenFooter(controller.getCurrentPendingUsage()));
assert.ok(totalOnlyMix.includes("170 tokens"));
assert.ok(totalOnlyMix.includes("已报输入 120 · 已报输出 20 · 合计 170"));

const cacheOnly = text(renderCardTokenFooter({generation: {cached_tokens: 0}}));
assert.ok(cacheOnly.includes("缓存命中 0"));
assert.ok(!cacheOnly.includes("0%"), "an unreported rate must remain unknown");
const zeroRate = text(renderCardTokenFooter({generation: {input_tokens: 120, cached_tokens: 0}}));
assert.ok(zeroRate.includes("缓存命中 0 · 0%"));
'''
    _run_js(script, (STATIC_DIR / "token_usage.js").as_uri())
