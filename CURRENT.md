# LoreLoop（续章）— Current Implementation

This document describes the implementation that exists in the same repository
revision. Verify it against code and tests when making claims about runtime
behavior; a mismatch is documentation drift.

Product behavior that must survive implementation changes is defined separately
in `INVARIANTS.md`. Engineering choices are assessed against that product scope
and their maintenance cost. This document records current mechanisms and the
reasons for important choices. Issues track proposals; Git history preserves
earlier implementations and decisions.

## 1. Active Product Shape

Project-owned code and documentation are licensed under the root `LICENSE`
(MIT, Copyright 2026 Soumaneko). Third-party components retain their own
licenses. Windows packages include the project `LICENSE` beside `LoreLoop.exe`,
plus `THIRD_PARTY_NOTICES.txt` and a `licenses/` directory. After PyInstaller's
collection, the build matches analyzed module, binary, data and runtime-hook
source paths to installed distribution records and preserves their license
texts. Small per-package supplemental directories supply missing upstream texts
and identified native-component notices, without version or checksum gates.
Unmatched files and missing dependency license texts produce build warnings;
file copy failures remain errors. The actual Windows interpreter's `LICENSE.txt`
and the models.dev license are also copied. The index links each distribution's
installed version to its upstream source downloads. Collection is offline and
does not change runtime application behavior.
The Windows bundle also carries the distribution metadata used at import time
by `pydantic-ai-slim` and `genai-prices`. Before archiving, the build runs
`--check-model-runtime` on the frozen executable to construct all four model
adapters with dummy credentials and no network requests.

`.github/workflows/build-windows.yml` runs the existing Windows test-package
pipeline on pushes to `main`, pull requests targeting `main`, and manual dispatch.
Runs share a concurrency group per Git ref; a newer run cancels an older run on
that ref, including manual runs. Separate PR refs and `main` build independently.
This supports direct main development and pre-merge checks using the same build
script. Test artifacts are retained for seven days; formal Releases are published
manually. Push checks run after the code enters `main`.

The active application is a local, save-scoped interactive narrative engine.
It turns a player action into an editable pending scene and routes the selected
scene through confirmation before writing canonical campaign state.

The current implementation maps the invariant domains as follows:

- `CoreMemory` stores stable world, protagonist, and narrative constraints;
- `CurrentState` stores the present scene, clock, player state, and resources;
- confirmed scene prose is persisted as the historical evidence source;
- generation writes pending, staged, diagnostic, and operation data, while the
  confirmation flow owns canonical business mutations;
- LangGraph orders domain-service execution;
- Pydantic schemas, prompts, stores, and public projections define the active
  runtime interfaces.

## 2. Save Runtime and Storage

Each save is an isolated UUID directory with a `save_manifest.json`. Its current
root data files are:

- `core_memory.json`
- `initialization.json`
- `campaign.db`

`campaign.db` holds every canonical domain table (`current_state`, `short_term`,
`scene_summaries`, `confirmed_history`, `continuity`, `npc_profiles`,
`director_events`, `director_log`, `director_npcs`, `world_settings`) plus a
`schema_versions` row per component. `turn_confirmations` (schema component
`confirmation`, version 1) records the selected version ID, group, turn, final
text, state-change audit and opening fingerprint in the same database. Detailed
audit payloads follow the bounded undo window; saved version IDs remain queryable. `initialization_draft.json` is an editable
setup draft, not canonical campaign state. It stores the raw setup form values
(including empty fields, blank list lines, temporarily over-limit text, and
ability rows that only carry a description) so unfinished edits survive leaving
the creation page and reloading; restore picks the stage from the draft envelope and prefers those
raw values, using the structured snapshot for generated values awaiting edits. Draft
saving never runs the submit contract - completeness is checked only at
`initialization_opening` - and a failed save keeps the creation page and input available to retry.
`.runtime/control.db` stores pending scenes and the bounded Undo/Redo snapshot
list (`.snapshots/`).

Opening a campaign prepares the schema. Each unit of work binds stores on demand
to its own connection. Optional gameplay data belongs in separate tables in
`campaign.db` and participates in the same confirmation transaction. SQLite
backups carry extra tables and their contents through copy, import and Undo/Redo.
Opening checks registered versions and SQLite integrity. Import and snapshot
installation also check foreign keys. Prepared event payloads are decoded when read.

Keeping domain writes and the saved confirmation fact in one database lets
SQLite provide turn-level atomicity. The separate control store retains drafts
and undo positions while story progress is restored. Application preferences
keep their own lifecycle so narrative Undo preserves the player's settings.

New saves initialize the current schemas.
Startup validates existing databases and initializes missing ones. Current
schema versions identify the supported storage layout; unreadable or incompatible
files retain their original contents. Unrelated files beside save files remain
in place.

Current-format support keeps startup and file operations focused on the layout
the player can use and the application can maintain.

A real confirmation runs its domain writes, state-change audit and
`turn_confirmations` insert inside one `BEGIN IMMEDIATE ... COMMIT` transaction
on `campaign.db`. The unique version ID and group identify the selected result.
SQLite rolls back an unsuccessful transaction; the pending draft remains
available for retry. Once the transaction commits, that record is the authority
for result lookup and repeated submission, including after UI or maintenance
failure. Publishing undo availability and retiring the pending group follow the
campaign commit. Text-derived calculations can survive a failed attempt;
transaction-dependent results are recomputed on retry. Saved turns invalidate
generation caches even when draft-control cleanup reports an error.

Snapshot boundaries: `.snapshots/<id>/` contains `campaign.db`, optional
`core_memory.json` and `initialization.json`, and `manifest.json`. Restoring
operates on these files. Application preferences and editable setup drafts keep
their own lifecycles. Every snapshot manifest includes `campaign.db`.

A snapshot row is `provisional` while its confirmation is prepared, `applied`
while the turn is in the saved progress, or `undone` while redo is available.
Undo captures the current state for redo and installs the pre-turn snapshot;
Redo installs that captured state. A successful new confirmation after Undo
starts the new branch and retires the redo snapshots. The bounded list retains
up to ten confirmed turns. Snapshot files are retired after the control update
commits; draft groups referenced by retained snapshots stay available.
Reopening and Undo/Redo settle saved confirmations and retire their old branches
before reading the remaining snapshot positions. Undo/Redo select a target after
this bookkeeping succeeds; an interrupted uncommitted confirmation leaves a
retryable draft.
When retrying an Undo/Redo with a pending file-installation target, recovery
completes that target and returns its operation result without advancing to
another turn.

The runtime reserves lifecycle work against new task submissions, lets accepted
operations and maintenance finish, and excludes synchronous campaign requests
while replacing files. Operation workers close their own units of work before
returning. Undo/Redo close the session connection, stage and validate
snapshot files, replace them, and reopen the session through the existing
offline entry. SQLite files use the shared schema/foreign-key/quick-check
validation; JSON files are parsed before installation. A rejected snapshot
leaves the current save open for continued play. File replacement uses
same-directory temporaries, `os.replace`, and filesystem synchronization where
supported. During file installation, `control_state.restore_target` names
the snapshot being installed. Successful installation clears the target;
reopening completes an interrupted installation before opening domain stores.
An unfinished installation keeps new connections paused until recovery succeeds.
Saved confirmation results remain queryable after bookkeeping-only failures.
Their short campaign connections share the history restore lock, so result
polling finishes before file replacement or reads after it completes.

Switching saves prepares the target before releasing the previous session.
Target activation and reopening the original save after a late failure use the
same resource setup. Closing the runtime waits for accepted work and owned
connections, then closes the task executors and session stores. The existing
shutdown entry requests cancellation before desktop cleanup waits for completion.
The generation-prefix cache uses the runtime-local epoch, user input, and campaign rules.

Save copy and export pause new work and connections while producing a staging
copy through SQLite backup and ordinary file copying. The supported file set
includes saved progress, pending scene/opening variants, editable initialization
forms, preferences, and the retained Undo/Redo snapshots. The source drafts remain
usable; copies and imports receive a new save ID and display name. Model keys
stay in application configuration.

ZIP export packages these files under `save/`. ZIP sizes and CRC provide archive
integrity checks. Import checks supported paths, duplicate and special entries,
and a 512 MiB per-member size limit, then extracts once into an isolated staging directory.
Before installation it checks current database formats through the opening
validators, JSON contracts, the presence of each snapshot manifest and database,
and all relative history references
including an unfinished restore target. Restoring a snapshot validates its
manifest and staged contents before installation. Existing saves and export destinations
remain intact on failure. Local copies use the known file set directly, keeping
external input validation at the import boundary. Unrelated source files remain
in their original locations.

## 3. Initialization

Initialization uses `InitConfig` version 4 and proceeds in two operations:

1. validate the player configuration, generate `CampaignSetupProposal` version
   2, and commit the proposal-derived `CoreMemory`;
2. generate a private Opening Foundation, create the initial World Settings,
   compose the Opening scene, and leave it pending for player confirmation.

Campaign setup contributes these public world baselines:

- `currency_unit`;
- `public_power_baseline`;
- `peoples_and_beings`: 1-6 entries, at most 10 characters each;
- `major_world_conflicts`: 1-2 entries, at most 50 characters each;
- `dominant_powers`: 1-3 entries, at most 10 characters each;
- `civilization_baseline`.

The stored `CampaignSetupProposal` is also the player-editable submission
contract. A player may edit the generated proposal, so the domain model keeps
only required/type/enum/count/length bounds and allows internal newlines or
semicolon-joined text in `source`, `limitation`, and `civilization_baseline`;
list items still stay one per line. The generation-shaping rules (single line,
single sentence, no semicolons) live only in `CampaignSetupProposalWire` and the
prompt schema, so relaxing player input never relaxes model output. A rejected
player submission is reported as a labelled field message and is validated
before `commit_campaign_setup`, so no record or `CoreMemory` is written.

The initialization record advances through recoverable phases:

```text
proposal_committing
-> core_memory_committed
-> foundation_ready
-> opening_pending
-> completed
```

The Opening graph is strictly ordered:

```text
OpeningFoundation
-> OpeningSettingAgent (2-4 high-level requirements)
-> WorldSettingCreator calls (bounded parallelism, at most 3 workers)
-> Opening composition
```

The Foundation establishes the starting location, opening situation, and initial
inventory/money/fixed assets; CurrentState is persisted before Setting creation.
The Setting Agent supplies only kind and a compact requirement. The specialist
Setting Creator produces the names and facts. Initial Settings are saved as one
batch and reused if initialization resumes after they have already been created.

New campaign setup commits and authored openings generate a UUID once and
store it in `initialization.json` as `fingerprint`. Pending openings and saved
confirmations use this opaque ID unchanged, including legacy SHA-256 values.
Loading validates the record and requires a nonblank ID without rehashing
preset data whose defaults may change between versions. Setup retries compare
the parsed config, proposal and frozen preset excluding `compiled_opening`,
then reuse the original ID after checking CoreMemory.

Opening confirmation runs the normal pipeline at turn `0`, clearing and
replacing short-term history, Confirmed History and Continuity in that
transaction. `initialization.json` retains the prepared opening information;
`InitializationStore.load()` reports `completed` when its fingerprint has a
saved opening confirmation in `campaign.db`. Undo and Redo restore the database
and prepared opening together. The
Director base flow always runs for both opening confirmation and both Director
stages of later turns, regardless of the player/creator experience mode.

Three bundled story starts (traditional fantasy, wuxia and xianxia) use the same
initialization and save format. Reviewed authoring JSON lives under
`scripts/opening_presets`; `scripts/build_opening_presets.py` supplies the authored
agent outputs to the normal initialization graph in a temporary application
directory, without model calls. It exports complete Turn 0 confirmed saves,
including CoreMemory, public campaign conventions, Opening Foundation, initial
state and world settings, the Turn 0 confirmation, short-term scene, confirmed
history, scene summary, and any authored NPC Profiles, prepared Director NPC
drafts and Director Events. No opening or player turn is left pending. The export
contains no Turn 0 undo snapshot, so the confirmed opening cannot be undone; after
the player confirms Turn 1, Undo returns to that opening and still cannot undo
it. Authoring separates world style and protagonist
background from temporary opening circumstances. Objective world descriptions
are retained as world-setting facts; `opening_state` supplies the reviewed clock
and current player status to CurrentState before export. The public catalog and
read-only ZIPs live under `app/opening_presets` and are collected by the desktop
bundle. The archives are maintained against the current save format and checked
through real imports.

User opening presets live as editable, versioned JSON in the application's
`config/opening_presets/` directory. Authoring keys address Settings, their
facts, NPCs, and Events within a preset. Every new save resolves those keys to
its own campaign IDs. Import validates one JSON file containing one complete
preset without writing it. User presets can have a published version in
`<uuid>.json` and an editable draft in `<uuid>.draft.json`. An old authored
JSON without compilation results is read as draft-only. Auto presets are
published on save. An authored content edit saves a draft, while a metadata-only
edit to a published preset without a draft preserves its compiled results.
The list reports the two version states and the editor loads the draft first.
Export and new saves prefer the published version. Only export falls back to
a draft when there is no published version.

The authenticated `/api/player/opening-presets/user` route lists and creates
presets. `GET`, `POST` and `DELETE` on its `/<uuid>` path read, update or
delete. `GET /<uuid>/export` returns the plain importable JSON document.
`POST /import` takes the complete versioned preset document as its JSON body
and returns the validated `preset`. `POST /import/save` saves that document
and publishes it when it carries valid compilation results. These results use
portable paragraph indices and NPC authoring keys and have no UGC fingerprint.
`POST /<uuid>/compile` saves the submitted draft, streams the model stages
through SSE, and publishes the complete result only if that draft is still
current. `DELETE /<uuid>/draft` discards a draft when a published version exists.
`POST /campaign-setup` validates an `InitConfig` with a protagonist introduction
and returns a generated `campaign_setup` proposal using the effective model
configuration. It operates independently of active save state, including error
handling. The editor fills the proposal into the draft for manual review.
Import and export are reached from My Presets. Import preview validates a
single complete JSON document. Confirming an auto or compiled authored preset
saves it as published and selects it in My Presets. Confirming an uncompiled
authored preset saves a draft and opens the opening tab for editing or compilation. A failed
write leaves the preview available for retry. The editor has four authoring
steps and writes day 1 with the selected opening phase when saving.
The NPC step lets authors edit up to five known abilities per character,
each with a name and description.
The Opening step edits initial inventory with up to six named items.
New active NPCs and NPCs switched to active are selected for the first scene
while participant slots remain. Authors can uncheck them. Reopening a preset
uses its saved participant selection.
`POST /api/player/saves/create` accepts `user_preset_id` and returns the new
`save_id` through the normal save response. The first save enters the empty
session. For subsequent saves, the caller switches to the returned ID.

Both user opening modes require a protagonist introduction, a starting location,
and an authored campaign setup. Active and prepared NPCs require the same core
profile fields and a description for each supplied ability. Opening Event assets
are hidden or prepared. Only selected hidden Event hooks reach the opening writer.
`authored` installs the exact submitted prose and a confirmed Turn 0 baseline
in a staged save, using the same writer as the bundled preset compiler. It
uses the author's prepared setup and scene state without a model call in save
creation. Compilation derives and stores the L1 summary, continuity, NPC
projections, and an action preview when the author did not supply one. The
confirmed opening transaction resolves evidence against that save's Turn 0
paragraphs and installs the derived data alongside the author's text.
Opening hooks selected by the author are consumed on Turn 0 in both modes.
`auto` installs a frozen initialization draft, then starts through the ordinary
opening operation after the save is entered. The client can submit an empty
body to that operation for a preset save. The draft starts at `campaign_setup`
and the preset supplies the foundation and Settings. Only the opening prose
uses a model during initialization. The draft and initialization record keep
the preset bound to the save. Automatic opening and
rewrite share the opening projection of visible author assets. Authored
Settings, NPCs and Events are installed in the Turn 0 confirmation transaction.

## 4. Generation Pipeline

The normal turn graph is:

```text
START
-> ActionExtractor
   ├─ input_rejected -> END (no pending turn)
   └─ accepted or explicitly confirmed -> deterministic ActionSelfCheck
   ├─ ContextFactsService
   └─ optional RollModifierEvaluator -> deterministic RollResolver
join -> deterministic ActionJudgments
      + Director Agent generation stage (always runs for real generation)
     -> NarrativeComposerAgent (outcome realization + prose)
     -> optional Canon Query -> Confirmed History evidence retrieval
        -> Narrative Consistency Check -> at most one source rewrite
     -> durable pending turn
```

The first extraction classifies the input and extracts any usable actions in
one request. For dialogue context it sees the last 200 characters of the most
recent scene in the existing verbatim window. Only the prompt copy neutralizes
angle brackets. The original player input is retained for generation and editing.
Preparation loads CurrentState without inserting a default row.

A warning ends the graph before self-check, retrieval, rolls, Director, Composer
and pending finalization. The operation succeeds with an `input_rejected` event.
The player projection and recovery metadata include only the status, fixed
message and override availability for this decision. Cancelling restores the
input and suggestions. An interrupted operation can restore the same choice
while the runtime still owns the result.

If neither attempt classified the input, the runtime marks it `unclassified`
and asks for confirmation. This status is internal to the application. The
model still has three allowed classifications. Explicitly continuing uses the
original input with `action_extract_fallback`, skips another extraction and
does not cache the prefix. An explicit `valid` decision still allows automatic
degradation when extraction fails.

For ordinary generation the runtime keeps one overridable result and its token
counts in memory. An explicit
`confirm_rejected_input: true` consumes it once for the same epoch, original
input and rules. An expired confirmation returns a resubmit prompt. A match
enters self-check without another model extraction and continues through the
normal pipeline. The pending turn includes usage from both requests. Rephrase
and feedback rewrite do not classify editing instructions as actions.

After acceptance, deterministic context retrieval and roll evaluation
then run in parallel. Retrieval uses the Action Extractor’s normalized topics.
Roll modifiers are evaluated for actions selected for a roll.
Python derives one `ActionJudgment` per parsed atomic action as soon as rolls are
available; actions without a roll are automatic successes. These judgments
contain the immutable outcome bands shown immediately to the player. The single
Composer call then decides how those outcomes become concrete facts and prose;
there is no independent LLM Turn Resolution stage.

Before the graph starts, deterministic NPC selection admits at most 20 profiles
whose canonical name or alias appears in the player input or CurrentState
participants. Those profiles provide the action/Composer context and the
matched entity anchors used by context retrieval. The Action Extractor produces
atomic actions, at most eight compact retrieval topics, and any hidden Event IDs
directly touched by the player input. Retrieval topics are compact semantic
hints and represent one search dimension each. They are emitted immediately
after analysis and input classification and deliberately do not reference atomic action IDs, so a
retrieval-relevant topic does not require a corresponding action. They may use
stable canonical names grounded by CurrentState or Core Memory, including
person, item, or location names. The deterministic self-check repairs action
structure and trims and de-duplicates topics; semantic topic quality remains the
Action Extractor's responsibility rather than being filtered by surface-text
comparison.

After context retrieval, profile selection is expanded without loading
the full profile store:

- Composer receives the round-robin, deduplicated union of initial action
  profiles, profiles matched against retrieved text and matched entities, and this turn's Director-arranged
  participant profiles, at most 20;
- Director receives those sources plus profiles linked to active Director
  Events, at most 20.

The Director-arranged participant list is folded by one programmatic helper
(`collect_scheduled_npcs`) from admitted `DirectorStageResult.material` entries.
`intrude_engaged_event` and `present_event` contribute their selected actors,
and `introduce_npc` contributes its draft or spontaneous card. Legacy
disclosure upgrades still contribute their profiles. `reveal_npc_secret`
supplies secret material without arranging an appearance. Event actors
resolve to their formal profiles first, including links from old Director draft
IDs. An actor with only a prepared draft receives a read-only profile projection
at face-to-face disclosure; an explicit draft reference takes precedence over
an unrelated same-name profile. Introduced or retired drafts are not used as
unpromoted fallbacks. Composer consumes these profiles directly, and the same
fold supplies confirmation identity clues. Reading a draft does not promote it
or add a CurrentState participant.

Action Extractor and RollModifierEvaluator are backstage adjudicators. Both
receive full internal NPC views to judge concrete resistance from abilities,
personality, motives and secrets without artificial wording censorship that
could distort risk or modifier scoring. Players who want to avoid spoiler clues
use the default `outcome` or `hidden` dice display mode, and the settings UI
notes that `full` mode (showing modifiers) may reveal undisclosed character or
situation details. The modifier stage also matches actors and targets of actual
rolls. Composer and retrieval continue to receive disclosure-limited views.

The generation graph always includes the Director generation stage. Experience
mode never removes or downgrades Director execution: `player` and `creator` are
surface and projection modes, not narrative-quality modes. The only optional
generation branch is Canon validation; when it is disabled, composition ends
directly at pending-turn creation.

Deterministic retrieval, bridging, and NPC profile selection failures propagate.
Generation can write its pending journal and diagnostics. Director NPC
introductions and disclosure upgrades remain staged inside that pending variant.
Only confirmation can update canonical world, profile, history, Continuity,
Director, or Setting stores.

When a player triggers a **Reroll** (重新判定) on a pending turn, the pipeline
reuses the verified upstream prefix via `GenerationPrefixSnapshot` (Action
Extractor, retrieved context, and RollModifierEvaluator if non-fallback) and resumes
generation directly from the deterministic `RollResolver` node, saving upstream
LLM calls. Prefix version 3 requires a fresh action parse and modifier calculation
for older pending snapshots on reroll. A rejected reroll leaves its original
draft available. Forced variants retain their own reroll snapshot but never
seed the cache for ordinary submissions. If a pending turn is discarded and the identical player input is
resubmitted within the same canonical epoch, runtime `GenerationPrefixCache`
allows prefix reuse when the campaign rules match. Saving a campaign setting
invalidates the prefix cache. Any canonical mutation (confirming a turn/opening,
undo/redo/rollback, save switch/reload, or editing CoreMemory/NPC/Setting/
Continuity records) increments `generation_cache_epoch` and clears the prefix
cache.

## 5. Confirmation Pipeline

Confirmation always projects the final accepted scene text, including any player
edit. If prepared Director NPCs or disclosure upgrades were staged by the
confirmed variant, they are promoted/applied and projected into the confirmation
context before Scene Facts are extracted. They are protected by the confirmation
snapshot and retry cache. The same `collect_scheduled_npcs` fold over the
confirmed variant's materials supplies Scene Facts with the turn's arranged
participants as identity clues: a prose-only description (e.g. "灰衣人") can
bind to the true NPC on the confirmation side while the name never has to
appear in the player-facing prose.

The confirmation retry cache (`ConfirmationCache`) isolates data into two
distinct invalidation domains:
- `preload`: read-only preloaded profiles and staged Director NPC drafts
  (`existing_npc_profiles`, `director_npc_profile_ids`,
  `confirmed_director_npc_drafts`), retained across scene text edits;
- `result`: text-derived outputs (`scene_facts`, `updated_state`,
  `turn_summary`, etc.), invalidated
  whenever the effective scene text changes.

```text
prepare and validate pending scene
-> first wave, serialized
   Scene Facts -> CurrentState update -> per-turn Scene Summary
-> second wave
   ├─ Action Preview
   ├─ Continuity lifecycle projection (active items preloaded)
   └─ NPC extraction/Profile update and transient-alias pruning
   join -> exact-name World Setting appearance count
-> Director subsystem
   Director Event review -> Director Agent confirmation stage
-> domain writes and saved confirmation in one transaction
-> pending cleanup and undo publication
-> background summary condensation
```

The Director subsystem runs for every real confirmation (`write_db=true`); a
dry-run (`write_db=false`) skips it. All pre-existing active Events are reviewed
first, followed by the confirmation Agent. The Agent observes updated CurrentState, Scene Facts, compact
resource catalogs, selected detailed NPCs, and the current turn's newly detected
NPCs.

Finalization persists CurrentState, the turn summary, short-term scene data,
Confirmed History documents, Continuity operations, NPC field-change logs and
the saved confirmation fact. Earlier NPC, Setting, Event and staged Director
writes share that same campaign transaction. NPC field-change evidence comes
from the persisted scene-paragraph documents, with the existing per-batch hash
and provenance validation described in §10.

Confirmation feedback looks up the exact save and selected variant through
`/api/player/confirmation`. A saved `turn_confirmations` record means confirmed;
an unfinished live operation means in progress; a retryable pending record means
not confirmed. Missing or mismatched records remain unknown. The UI checks an
unknown result before resubmitting. Saved records stay authoritative through
refresh failures and draft-control bookkeeping errors.

Known player-input and business refusals use `ClientValidationError` at their
owning boundaries (save names/lifecycle, record edits, and busy operations).
`InvalidSaveArchive` distinguishes rejected archive payloads from staging/source
failures; file-access failures remain runtime errors and receive actionable file
feedback. HTTP and Operation failures preserve these public reasons.

## 6. Core Memory

`CoreMemory` version 2 is a compact list of typed items:

- `world_invariant`
- `protagonist_invariant`
- `narrative_preference`
- `system_convention`
- `ability_rule`

Each item has an ID, `hard_constraint | strong_preference` strength, and
`player | campaign_setup` source. It stores stable constraints, not scene
history, active objectives, or evolving plot state.

The `source` label is advisory provenance, not a security boundary. The editor
server preserves the source of existing items by matching their ID and marks
only newly added items as `player`, but nothing meaningfully prevents a client
from achieving the same outcome another way (for example deleting a
`campaign_setup` item and adding an equivalent `player` one, or editing the
store file directly). There is no low-cost hardening that would make the label
tamper-proof without an immutable, server-issued identity registry, which this
local, creator-only surface does not warrant.

Initialization creates identity, world style, ability system, protagonist,
story-expectation, failure-severity, currency, public power, peoples, conflict,
power-group, and civilization items from the validated setup contracts.

World-setting creation receives only the `world_premise` projection:
`world_invariant` and `system_convention` items plus the `campaign_setup`
public ability baseline. A player-authored `ability_rule` is protagonist-private
and is excluded, so neither `OpeningSettingAgent` nor `WorldSettingCreator`
(opening and director-side) can build a setting from the player's protagonist
identity, personal abilities, or protagonist-facing narrative preferences. This
is a deterministic input boundary, not a prompt instruction.

## 7. Current State and Scene Facts

`CurrentState` represents only the present:

- scene ID, location, and unique participants;
- world day and phase;
- protagonist name and visible status;
- inventory (including borrowed items), money and unit, and fixed assets.

Old states and opening presets may contain a retired `temporary_assets` field.
Resource and opening models discard it on load. Saving a frozen opening
therefore drops the field while retaining the original opening ID.

`SceneFactExtractor` converts confirmed prose into one structured fact set.
Profiles, Continuity, and Director confirmation consume that shared projection
instead of independently reinterpreting the prose. The StateUpdater instead
reads the confirmed prose paragraphs directly and freezes a `FinalSceneFrame`
scene-ending snapshot (final location, day offset, final phase, present and
departed NPCs) that the deterministic diff engine compiles into
location/participant/clock operations; Scene Facts remain only an auxiliary
reference for it. Raw accepted prose remains available where exact text is
required, including Confirmed History, short-term history, per-turn summary,
and the StateUpdater paragraph evidence.

The full prose preserves the spatial and temporal context needed to identify
the ending scene. The model supplies that semantic frame; Python computes
participant differences and clock arithmetic. The shared Scene Facts projection
serves the other consumers, accepting additional prose input for the StateUpdater
to keep these responsibilities separate.

## 8. Confirmed History, Context Retrieval, and Canon Validation

`ConfirmedHistoryStore` persists each confirmed player input and each confirmed
scene paragraph as a stable `HistoryDocument`. Its trigram FTS5 index is the raw
evidence foundation shared by retrieved context and Canon validation; Continuity
stores references to its scene-paragraph document IDs.

`ContextFactsService` owns one generation graph node and internally performs:

```text
deterministic ContextSearchPlan
-> ContinuityHistoryBridge (structured forward links only)
-> NPCProfileHistoryBridge (accepted field-change nodes only)
-> high-recall ContextHistoryRetriever
-> targeted ContinuityRetriever
-> update-bound Continuity input projection
-> deterministic SettingRetriever (at most 4 public World Setting views)
-> compact RetrievedContext with history excerpts, active Continuity and public Settings
```

Generation selects one verbatim recent scene by default, bounded by short-term
memory capacity. The same ordered window goes to Composer and determines which
turns are excluded from context retrieval. A zero-width window leaves those
turns eligible for retrieval. Excluded turns cannot enter through direct hits,
relation links, adjacent prose, supporting evidence, or update-bound Continuity
prose. Continuity metadata and public Setting matches remain eligible.

`ContextFactsService` keeps `ContinuityRetriever`'s item selection unchanged,
then for each selected item fetches its most recent `update` lifecycle node
(`ContinuityStore.latest_update_logs`, which never falls back to `create`,
`resolve`, or `cancel`) and resolves those evidence IDs back to raw Confirmed
History paragraphs (`ConfirmedHistoryStore.documents_by_ids`). The payload
carries the resolved paragraphs alongside history excerpts. Each item’s
`source_evidence_ids` point into that shared excerpt list. An item with no
`update` contributes its premise and metadata without an update transcript.
A reference is only admitted when the
document is scene prose, belongs to the update's own turn, and its current text
still matches the hash recorded with the lifecycle log; an existing-but-rewritten
paragraph is therefore rejected rather than silently re-read. Missing references
emit a `continuity_source_missing` diagnostic and stale ones (wrong source type,
wrong turn, or hash mismatch) emit `continuity_source_stale`; the stale
transcript is never used as a fallback. The resolved paragraphs are included even when direct retrieval and the
Continuity bridge did not select them. They do not consume the history budget.

Search intents use player input, trimmed and de-duplicated Action Parser
retrieval topics, current location and participants, deterministic
matched-profile anchors, selected NPC disclosure views, and aliases. Parser topics become
`explicit_input` topic intents; this origin records that they derive from the
player turn even when the parser uses a canonical name or compact semantic
rewrite grounded by CurrentState or Core Memory. Deterministic phrase extraction
from the raw player input is used only when the parser yields no topics after
structural cleanup. A parser topic that exactly matches a known entity name or
alias promotes that entity intent to
`explicit_input` and is not duplicated as a topic; an unresolved parser term
remains an `explicit_input` topic. History retrieval
accepts single-entity matches, FTS matches, and topic similarity, then ranks by
entity/topic fit, recency, source type, and intent diversity. The number of
retrieved history hits is not tied to the 12-fact output limit; it is bounded
independently by the history diversity policy (currently 10 hits and a 12,000
character serialized history payload).

Every search intent carries an independent `origin`: `explicit_input`,
`matched_anchor`, `current_context`, or `relationship`. NPC names/aliases
directly present in player input and all structurally accepted parser topics use
`explicit_input`; deterministic fallback topics come directly from the player
text. Anchors reported as explicit do likewise, while scene-derived anchors use
`matched_anchor`. If a current participant or location intent already exists and
is later recognized as explicit input, the existing intent is promoted instead
of being discarded by entity de-duplication.
Explicit Chinese event topics may be two characters long; generic question
wrappers such as “关于/有关/针对……的事” are removed before the topic is stored, so
the player phrase “问艾琳关于黑塔的事” produces `黑塔`, not `关于黑塔`.
Anchor kinds route semantically: `character`, `location`, and named
`item`/`organization` anchors become entity/location intents, while `concept`,
`action_keyword`, and `unknown` become topic intents. Only character anchors
may extend the player relationship intent. Direct surface promotion is
conservative for ambiguous one-character Chinese names and aliases: those
require a quoted occurrence or an explicit character anchor instead of an
arbitrary substring match.

History diversity uses one deterministic final selector over a shared pool of
document-level route proposals. Direct retrieval, the Continuity bridge, and the
NPC field-history bridge each rank their own candidates; their raw scores are
never compared. Each proposal
records one selection owner, its `direct` or `relation` route, a categorical
match-signal tier, and its ordinal rank inside that route and intent. A document
found through both routes remains one merged candidate and can consume only one
main-hit seat. Relation channel order within an intent is set by that intent's
`(document, intent)`-scoped support quality. The categorical relation signal
tier for a proposal is derived from the document's merged match-reason set (the
union across the items it is linked to). Consequently, a strong reason
contributed by one linked item can raise the categorical tier of another
proposal for the same document; this tier is distinct from the per-intent
support quality used to order candidates within a relation channel. Per-intent
match reasons (`intent_match_reasons`) are attached to every relation link and
validated so a partially structured mapping can never silently fall back to the
global reason union and inflate another intent's tier; a legacy flat link with
no per-intent mapping simply applies the global reasons to every triggering
intent.

The greedy selector recomputes utility after every accepted document. Its
lexicographic order is intent origin (`explicit_input`, `matched_anchor`,
`current_context`, then `relationship`), remaining owner-intent coverage,
semantic focus, newly covered intents, categorical match specificity, route
novelty, 128-character serialized marginal-cost band, channel-local rank,
stable intent order, recency, exact marginal characters, route, then evidence
ID. Exact direct topic and genuine two-entity matches form the strongest direct
tier; exact entity matches form the next tier; FTS/fuzzy-only matches remain a
lower tier. Continuity subject/premise/current-state topic and two-entity
signals form its strongest tier, followed by exact entity/alias and then
location. Confirmed scene paragraphs are preferred to otherwise equivalent
player-input candidates. This is a deterministic final-selection order, not a
universal retrieval score.

The shared currency of this selector is the public, route-independent layers
that come before any quality dimension: intent origin, remaining coverage,
semantic focus, and newly covered intents. Direct and relation proposals are
never compared by a unified cross-route score, and no direct/relation quota or
round-robin is used: the leading layers decide "which document is most worth
serving" (which intent it serves, how under-covered that intent is, and how
prioritized its origin is), while the categorical match tier and channel-local
rank only order candidates *inside* a route once the public layers tie. The
route itself (`direct` before `relation`) sits near the end of the key purely as
a deterministic tie-break, so it rarely decides the first pick. The quality
dimension therefore stays route-local; cross-route competition happens only on
the shared public layers.

Both direct and relation selections update the selector's independent intent
coverage counters, so a relation route can add useful marginal coverage after a
direct mention. Provenance remains separate: relation-only candidates populate
only `relation_intent_ids`, never direct `matched_intent_ids`. Route novelty is
therefore a selection feature rather than a claim that relation evidence
matched the History text directly. Origin remains the leading key, so lower
origin candidates cannot pre-empt eligible explicit-input evidence.

Selection admits at most two main hits from one turn. The entity cap (currently
three) applies only when a direct entity proposal owns the seat; a document may
still be selected for a genuine topic, location, relationship, or relation
reason. Relation-owned documents instead use a per-relation-owner cap
(`relation_owner_cap`, currently three) that counts against every linked
relation owner — a Continuity item or an NPC profile — without any channel-wide
relation cap. The cap applies only when a relation proposal admits a new main
document; augmentations on already selected documents never consume it. A shared
relation document occupies one global seat but counts against every linked
owner; direct-owned documents are never blocked by this owner cap. Within a
relation channel, proposals rank by a bounded blend of node-evidence support
quality and turn distance:
`quality + TIME_BONUS_EPSILON * recency(age)`, where
`age = max(0, current_turn - document.turn_index)` and
`recency(age) = 1 / (1 + age / 8)` is monotonic and bounded in `(0, 1]`.
`TIME_BONUS_EPSILON` (currently 0.10) is the largest support-quality gap turn
distance may overcome: a near-equal newer node can win, while a clearly stronger
older node still does. Older prose is never penalized (the bonus is
non-negative), and the bonus is an in-retrieval candidate term, never a
post-selection reordering, budget change, or re-retrieval. Pure-NPC nodes keep
the additional cross-intent `recency_rank` tie-break; direct candidates add the
same bounded bonus to their relevance score.
Relationship ownership and coverage require at least two entities from that
relationship intent to match the document directly; a document mentioning only
one NPC cannot use the automatically generated player/NPC relationship intent
to bypass that NPC's entity-owner cap.

The history character budget uses its existing deterministic projection after
global evidence deduplication. That projection also supplies the retrieval
benchmark. The separate model payload flattens the admitted paragraphs, omits
the ranking and match fields, and deduplicates by evidence ID against
update-bound Continuity source paragraphs. Final assembly leaves the selection
and score unchanged and does not refill any freed budget.
For each eligible candidate the selector previews the exact payload that would
result from admitting it. When a candidate does not fit, optional adjacent and
supporting evidence are removed first. If the main evidence still does not fit
or exceeds the per-evidence text bound
(currently 2,400 characters), the retriever emits a deterministic head/tail
bounded excerpt with `text_truncated=true` and `original_text_chars`; it never
silently passes partial text as complete evidence. If even the minimum marked
excerpt (currently 160 characters) cannot fit, that candidate is skipped and
selection continues with later candidates. A budget rejection is not permanent:
if admitting another main evidence removes a larger duplicate adjacent context
and shrinks the serialized payload, every still-unselected candidate is
reevaluated against the new payload state on the next greedy iteration.

### 8.1 Relation log-bridge design contract

Ordinary admission into the candidate set remains direct-match only: an entity,
FTS, or topic signal must land on the document's own text. Two trusted relation
channels provide the additional entry: the `ContinuityHistoryBridge` and the
`NPCProfileHistoryBridge`. Together they are the **relation log bridges**:
Continuity projects lifecycle-log nodes, while NPC Profile projects accepted
field-change-log nodes. Both normalize into the same internal relation link and
are judged by the same node-evidence quality layer, so their evidence competes
for one shared payload budget while keeping per-source provenance.

The log bridges exist to cross a boundary that text retrieval cannot cross.
Direct retrieval owns all query-to-History lexical competition: if a name,
entity, or topic from the player turn occurs in a History document, the direct
entity/FTS/topic routes are responsible for finding it. A log bridge adds recall
when the relevant History prose uses a pronoun, an indirect reference, a
paraphrase, reported speech, or another expression that cannot be reached by
repeating the query terms. A bridge may still attach structural provenance to a
document already found directly, but that duplicate attribution is not its
reason for adding another copy of the prose.

Bridge retrieval therefore has three deliberately separate stages:

```text
query/SearchPlan intent
  -> trigger the relevant structural unit and log node
     (Continuity matter/lifecycle node or NPC/field-change occurrence)
  -> validate and rank that node's persisted evidence pointers by
     node-to-evidence support
  -> let the validated History documents enter the shared final selector
```

The first arrow is **triggering**. Query text may match the unit's structured
identity, entities, subject, premise, current state, field-change basis, or
other declared trigger surfaces. This match only answers “which matter,
character, field change, or occurrence is relevant?” It is neither evidence nor
a claim that any attached History paragraph contains the query terms.

The second arrow is **association**. Once a node is triggered, its evidence is
judged only against that node's own immutable change/event basis. The relation
route must not compare the player query or retrieval topic with the evidence
text: if such a lexical comparison succeeds, direct retrieval already owns that
signal; if it fails, that failure is precisely why the structural bridge is
needed. Trigger type and recency may break ties between equally supported
candidates, but must not outrank node-to-evidence support. An aggregate current
snapshot must never be used as a historical node basis when it contains facts
retained from other changes.

Node-to-evidence support is a pure function of two immutable inputs — the node's
persisted change/event basis and the confirmed History window text — and is
independent of the query, intent, turn, and payload budget. The same
`(log node, evidence document)` pair therefore always yields the same
strong/weak/zero verdict, so the result is in principle precomputable and
lazily cacheable keyed on the evidence hash. This is a deliberate non-goal for
now: link counts are already bounded by the bridges, per-turn re-evaluation is
negligible, and an undo/redo re-confirmation rewrites a turn's documents (and
thus its evidence hash), so any cache would need that same hash in its key. If
link volume ever grows enough to matter, revisit lazy caching before widening
the bridges.

The third arrow is **selection**, not retroactive validity. Missing/stale
pointers and complete-basis zero-support links are removed before selection.
Every remaining structurally triggered link is eligible to compete; final hit,
turn, owner-diversity, de-duplication, and serialized-payload budgets may still
decide that a valid candidate is not returned. Resource bounds must not silently
delete already-triggered nodes before node-evidence support is evaluated. Direct
and relation eligibility is scoped per `(document or cluster, intent, route)`:
a direct match on one intent is not proof that another intent's structural
relation is redundant, and direct coverage is not a proxy for whether a
non-zero relation evidence deserves to compete.

The bridge transports relationships and trusted pointers, not prose or truth.
Structural fields select a route to Confirmed History; only the resolved
`HistoryDocument` is sent downstream. When direct and relation
routes resolve to the same document, it is serialized once and retains both
provenance sets. No relation metadata, internal owner, field name, node ID,
match reason, or support score enters the model payload.

Eligibility is scoped per `(document or cluster, intent, route)`: a direct
match on one intent is not proof that another intent's structural relation is
redundant, and direct coverage is not a proxy for whether a non-zero relation
evidence deserves to compete. Relation proposals are generated per source
evidence document and intent (source-scoped, pre-cluster) and point their
payload at the cluster representative; every semantic verdict (quality,
class, degraded, match reasons, owner keys, attribution) travels on the
proposal itself, never read from the merged representative admission. The
selector's bookkeeping is proposal-scoped: a direct entry credits all its
directly matched intents, a relation entry or augmentation credits only its
own intent, so one winning proposal never marks another intent as covered.
Relation provenance is materialized only from accepted proposals whose source
evidence survives the final payload (main plus supporting evidence) — a ghost
slice whose evidence was stripped by budget compression never owns a seat,
spends owner budget, advances coverage, or appears in the output.

The precise current mechanics of relation admission: a document found
directly is admitted through its direct proposal and, once selected, accepts
zero-cost relation augmentations for other intents (deduplicated per
`(document, intent, source evidence)`, accounted once per
`(document, intent, route)`). A purely relation-backed document without any
direct match competes normally through its own relation proposal. Weak
(degraded) relation evidence competes like any other proposal — there is no
direct-coverage veto and no per-intent rescue quota; it is bounded only by
owner/turn/hit/payload budgets and final ranking.

An augmentation adds attribution to an already selected document; it never
adds another main-hit seat or another copy of the payload.
`relation_owner_cap` is checked and counted only when a relation proposal
admits a new main document. Once a document is selected, valid augmentations
are free: they do not check, consume, or evict owner budget, regardless of
whether the document entered directly or through a relation proposal.
Augmentations still require their source evidence to survive the final payload,
are suppressed for zero-support links, deduplicate per
`(document, intent, source evidence)`, and credit coverage at most once per
`(document, intent, route)`.

The following paragraphs describe the source-specific trigger structures and,
where explicitly stated, the current implementation mechanics.

The Continuity bridge structurally
matches SearchPlan intents against the complete current Continuity structure:
entity/alias, subject, premise, the compact current-state snapshot, and location. These
fields only find a route to History; they are not evidence or historical truth.
Archived eligibility is evaluated separately from ranking. Active items may be
recalled by contextual structure; resolved/cancelled items require an explicit
or matched strong entity/event-topic signal, or at least two matched entities.
Location may improve ranking but cannot establish archived eligibility, even
when the same location string is repeated in subject, premise, or current state.
For active items the lifecycle skeleton is the latest update plus create; for
archived items it is terminal plus create. The database selects those nodes
directly and batch-loads their evidence, so 100 lifecycle updates do not cause
100 log reads or 100 evidence queries. Every evidence pointer on a selected node
is proposed in its persisted position order; the unified History selector and
per-owner cap decide which documents survive. Missing documents and non-null hash
mismatches are skipped and counted diagnostically; legacy null hashes remain
usable. Bridge candidates enter the same final proposal pool as direct
candidates while retaining their own route-local order.

The NPC bridge matches SearchPlan intents against accepted field-change nodes:
identity through canonical names and aliases, and semantics through the node's
field basis topic. Only bridgeable stable fields (`last_scene_summary`, `role`,
`appearance`, `faction`) are eligible; CurrentState-synced fields and frozen
personality/ability fields never enter retrieval. Each intent matches a fixed subset of NPC identities, so topic matching is scoped
("AND"): an entity-bearing intent only scans nodes of its identity set, a pure
topic intent scans all active profiles, and an entity intent whose identity did
not resolve is not allowed to scan other profiles. Transient aliases are
excluded from the identity surface and identity conflicts emit all candidate
profiles. Inactive profiles reactivate only through an explicit exact name/alias
match. The current implementation uses the latest node of each open field as the
identity skeleton (the current-state default) and emits **every** deterministically
topic-matched node per `(intent, npc, field)` — there is no pre-support add-back
or link cap, so no legitimately triggered node is deleted before node-evidence
support. `matched_profile_ids` is recomputed from surviving links. Every link
carries its `intent_match_reasons`; the node basis is the change's
**this-change basis**: the batch field updater persists a short free-text
`change_basis` (written by the same LLM call that produced the change) that
describes only what this change actually added / removed / rewrote — never
retained facts. That persisted basis is the node's primary basis, so retained
old facts neither trigger nor support a later node; `last_scene_summary`, which
is replaced once per appeared scene, keeps its whole new value as a
`basis_complete=True` basis. Logs with a missing `change_basis` use the complete
`new_value` with `basis_complete=False`, preserving the distinction between
incomplete attribution and a trusted change basis. Stored `public_summary`
logs are read-only audit rows and are never bridged.

Retrieval diagnostics expose the relation funnel separately: matched active and
archived Continuity counts, valid relation links, deduplicated relation
candidates considered, and final relation hits added, plus two node-evidence
quality counts — `invalid_relation_links` (complete-basis zero-support links
whose attribution was suppressed) and `degraded_relation_links` (links that did
not reach `strong` but remain selectable without a direct-coverage veto or
rescue quota). The NPC channel reports the same shape on its own counts: matched
NPC profiles, and valid/stale/invalid/degraded NPC links plus NPC candidates
considered and hits added. A proposal-level funnel additionally records
`direct_proposals_considered`, source/intent-scoped
`relation_proposals_considered`, `relation_zero_stripped`, eligible strong and
degraded relation proposal counts, documents selected by each entry route, and
accepted relation augmentations on already selected documents. These counters
separate trigger/support eligibility from final seat ownership and
augmentation; none changes selection behavior. The
active/archived limits (`6/4`) therefore apply to Continuity candidates; final
relation-only History output has no channel-wide limit and is constrained by the
shared hit/payload bounds, turn diversity, and the three-document
per-relation-owner cap.

Every Continuity relation link carries a node-specific semantic basis used to
judge node-to-evidence support before any selection. `ContinuityHistoryBridge`
derives it per lifecycle node: `create` uses the immutable `premise` as primary
with no contextual basis; `update` uses `state_delta` plus `reason` as primary
and `subject` + `premise` as context; `resolve`/`cancel` use `reason`. The
aggregated `current_state` is deliberately excluded from these bases so later
item-level information can never broadcast onto an earlier node's evidence, and
the mutable `subject` never back-fills a create node. `basis_complete` is false
only for migration/replay logs, whose generic reasons fail open.

`ContextHistoryRetriever` scores each link over the main evidence plus the
same-turn adjacency window, excluding the node's own sibling evidence (one
adjacency rule, shared with the rest of retrieval). Support keeps a
primary/context split:

```text
combined = max(primary_support, 0.4 * context_support)
quality  = primary_support if primary_support > weak else min(combined, weak)
```

Only the primary basis (premise / state delta / closing reason) can reach
`strong`; contextual background lifts an evidence at most to `weak`, so
item-level semantics never broadcast a node the evidence does not change.
Support class is `strong | weak | zero | incomplete`. A complete-basis link
whose evidence scores zero support has an invalid relation attribution; that
attribution is stripped unconditionally, even when it is the node's only
evidence. This never deletes a HistoryDocument; it only prevents a false link
from claiming that matter.
Incomplete bases fail open. Every non-strong link is degraded. Degraded
(weak) relation evidence competes like any other proposal: there is no
direct-hit eligibility veto and no per-intent rescue quota — non-zero
node-supported evidence expresses its lower quality through ranking rather
than a route hard gate. `entity_cap` only constrains the direct route; the
ordinary turn/owner/hit/payload budgets bound selection for every route.
Quality class is tracked per `(document, intent)` at the source proposal
level, so a strong link on intent A never promotes a weak link on intent B of
the same document.

The bridge stores and transports relationships, not prose. It never copies raw
History text or turns relation metadata into a fact. The active projection does
not expose its match explanation to the model. The compact
payload still contains only the resolved HistoryDocument. A document with both
direct and relation signals is merged once by document ID and retains both
provenance sets regardless of which proposal wins its seat. There is no active
`direct History -> Continuity -> sibling History` path.

Adjacent paragraphs only contribute
structured `context_before`/`context_after` records (each carrying its own
`evidence_id` and text, so every visible neighbor fact is also a citeable
evidence ID) and a context-aware score boost — a neighbor hit never independently
creates a candidate. Candidates are still aggregated by `document_id` across
intents. Near-duplicate merging is deliberately the most conservative possible to
maximize recall: `scene_paragraph` candidates merge only when they share the same
turn and scene, are directly adjacent paragraphs, have exactly identical
normalized text (only whitespace, punctuation, and case may differ), match
exactly the same non-empty entity set, overlap on topics, and show no semantic
conflict; `player_input` documents are never merged, and repeated events across
turns always stay separate. This neutralizes sub-word semantic drift (time words,
materials, or Chinese numerals such as "十二"/"二十"), and a shared location
cannot mask different subjects because entity sets must be identical. Merging is
additionally refused on any divergence in negation content, numeric quantity
(Arabic and Chinese numerals), time, state-predicate, or ownership signals
(fail-safe). A representative carries the union of its members' matched
intents/entities/topics and the highest member score, plus
`supporting_evidence_ids` and `supporting_evidence` with the members' full text.
Cluster members are excluded from the representative's adjacent context, and a
final global pass keeps every HistoryDocument at most once across all hits (main
hits and supporting evidence take priority; adjacent context is kept only when
its document has not appeared anywhere yet, assigned in hit order), so the same
document never appears twice in the LLM input — enforced by the evidence-set
schema. The final payload also deduplicates continuity source paragraphs against all
history excerpts by evidence ID. The full excerpt takes precedence over a
truncated copy. Entries are sorted by their own turn index and evidence ID,
with truncation flags and original lengths retained. Director, Composer and
rewrites share that structure. Player inputs record attempts or claims, while
confirmed scene prose carries their outcomes and the characters’ knowledge
boundaries. Only public World Setting fields are projected.

Canon validation has a narrower purpose. It extracts checkable assertions from
new scene text, retrieves Confirmed History evidence for each assertion, and asks
the consistency agent whether the scene passes or needs one complete source
rewrite. The current draft cannot serve as evidence for itself.

## 9. Continuity Ledger

Continuity stores only:

- `commitment`: an explicit promise, debt, agreement, or obligation;
- `open_thread`: an unfinished goal, threat, mystery, or pending event.

An item contains a compact subject, immutable creation-time `premise`, one
compact mutable `current_state` text snapshot (nullable before the first
update), entities, optional location and deadline, lifecycle status, and turn
metadata. Status is `active | resolved | cancelled`. An `update` supplies both
a concise `state_delta` for the append-only lifecycle log and a
`new_current_state` that completely replaces the previous snapshot. The
replacement preserves still-valid facts and removes or rewrites superseded
claims. Operation-specific schemas expose only the fields valid for that
operation: creation owns `kind/premise`, update owns mutable metadata plus the
delta/snapshot pair, and terminal operations only identify the item. Entity
metadata is monotonic for lifecycle updates: update-provided entities are
additions merged in first-seen order, and an update can never remove an
existing entity. This model-operation rule does not apply to an authorized
manual archive edit, which replaces the entity list and may remove entries.
Creation and each individual lifecycle update accept at most 12 entities, but
the persisted aggregate has no 12-entity ceiling: a long-lived item may continue
accumulating new entities across valid updates. A null update location or
deadline means unchanged; only a non-null value replaces the stored value. The
Projector sees the complete active snapshot
including premise and current state; it does not receive old lifecycle logs or
old raw evidence. Each turn, the Projector checks the active ledger for items
whose tracking purpose has ended, including items superseded by later events.
Creation and updates require a substantive change in the confirmed scene. If
no operation is warranted, it returns an empty array.

Creation remains evidence-gated and additionally requires bounded scope: an
item tracks one concrete matter with an observable completion, release, or
failure condition. Open-ended aspirations, abstract development directions,
and indefinitely recurring duties are not Continuity. The Projector must not
invent smaller phase items by decomposing such a goal; a phase item is created
only when the confirmed turn itself explicitly establishes it and it
independently meets the normal creation threshold.
Routine transitions and temporary tactics stay in scene history. New leads,
targets, and steps in the same causal thread update the active item and add any
new entities to it.

On confirmation, one `ContinuityProjector` call receives the current turn's
deterministically prepared history documents and the complete active ledger,
then outputs a top-level JSON array of `create`, `update`, or `resolve`
operations. The Projector validates each operation before passing it to
confirmation. Internal projections still support legacy `cancel` operations,
and old `cancelled` items and their closing evidence remain accessible in
records and history retrieval. Finalization writes the documents to Confirmed
History, then `ContinuityService`
validates every referenced evidence ID against that turn's persisted
scene-paragraph documents before applying the operations. Each applied
create/update/resolve/cancel operation writes one lifecycle log containing the
item ID, operation, turn, optional update delta, and reason. A separate relation
table stores each reference's stable position, `evidence_id`, and the SHA-256
hash of the trusted HistoryDocument text; Continuity never duplicates the raw
prose. Hashing uses exact `HistoryDocument.text` encoded as UTF-8, without trim
or punctuation/whitespace normalization. The Store initializes and reads schema
version 3 directly, with the current premise and state-snapshot representation.
The relation is indexed and readable in both directions (`item -> lifecycle
logs -> evidence` and `evidence -> lifecycle logs -> item`). Generation retrieval
consumes only the forward direction through `ContinuityHistoryBridge`; the
indexed reverse direction has no active consumer.

Runtime invariants: a Continuity item may be changed at most once per confirmed
turn, and applying the same confirmed turn twice is idempotent (the second
apply is a no-op). Every evidence reference on an operation must name a
`scene_paragraph` document from exactly that turn whose `document_id` matches
the reference; unknown IDs, wrong-turn paragraphs, wrong source types, or
mismatched document IDs reject the whole batch and atomically roll back every
operation of that turn. Evidence order within one lifecycle log is preserved by
a `(log_id, position)` primary key, and a `(log_id, evidence_id)` unique
constraint prevents duplicate references; together with the
`continuity_processed_turns` marker these constraints make re-application and
interrupted retries deterministic.

During generation, `ContinuityRetriever` selects at most eight relevant active
items using action anchors, participants, location, deadline, lexical terms, and
the ledger's FTS index. The ledger stores structured state and references; it
does not duplicate long scene passages.

## 10. NPC Profiles

NPC Profiles separate:

- public identity and continuity fields used by player-facing narrative;
- Director-only motivation, secret, behavior, provenance, and note fields.

Ordinary public extraction and updates are grounded in Scene Facts. Composer's
`npc_usages` supplies the complete used-person roster, archive names, in-prose
surfaces and `appeared`/`mentioned_only` presence. Confirmation preparation first
promotes used prepared drafts and backfills used spontaneous cards. Existing
profiles are read without rebuilding them.

Scene Facts receives these used people projected to name, role, appearance,
personality, surfaces and presence. Its model emits `npc_mentions` containing only
`primary_surface` (the supplied archive name), `evidence_fact_ids` and
`evidence_paragraph_ids`. The program restores presence and surfaces from the
receipt, including people whose evidence entry was omitted or invalid; Scene Facts
no longer discovers people, classifies aliases, or decides participation.

`resolve_npc_identities` associates archive names directly with formal profiles
and attaches the extracted evidence. It does not match surfaces to other profiles,
scan prose for additional people, or create unmatched candidates. The NPC updater
archives reported surfaces found in accepted prose for both presence types.
Confirmed fragments of the formal name, at least two characters within a name
segment, may become permanent aliases. Authored and player-edited aliases remain
permanent. Other surfaces, excluding common pronouns, may be retained only while
the character has no confirmed formal-name or permanent-alias hit.
The batch model's existing npc_id/name/current/facts/evidence projection is retained,
with `surfaces` added to make the identity mapping explicit. Only appeared people
enter the existing field-update call; its output and paragraph evidence rules are
unchanged. StateUpdater retains its name-to-alias input, augmented from the same
usage records; scene-summary identity notes also use these records instead of
Director scheduling candidates. Neither participation nor archive creation implies
that the person remains present at the scene's ending.

The batch updater splits existing-profile changes into two channels:

- CurrentState sync updates `last_known_location` deterministically for
  participants. StateUpdater previously wrote a free-text attitude and synced
  it into NPC profiles despite lacking the NPC evidence needed to assess a
  relationship. This let a momentary exchange become a durable label. Recent
  scenes, confirmed history and stable NPC traits now carry that context.
  Loading old saves and presets discards the retired attitude field.
- `stable_changes`: stable identity fields (`role`, `appearance`, `faction`).
  Each change is atomic and must carry structurally valid evidence referencing
  this turn's confirmed scene paragraphs (the same `build_turn_documents`
  documents that back Continuity, referenced by `document_id`, matching the
  current `turn_index`) and/or Scene Fact ids. `None` means unchanged and
  whitespace-only strings are normalized to `None`, so fields cannot be cleared;
  explicit clearing is not supported.

`last_scene_summary` is a dedicated program + evidence record written for each
appeared NPC on every confirmed turn (see Ticket 12). The updater emits an
independent per-turn summary string in `scene_summary`, with sibling
`evidence_ids` supporting only that summary. Each stable change retains its own
evidence ids. Parsing assembles the internal summary draft, and admission
writes `last_scene_summary` together with the program-derived `last_scene_turn`
in one atomic step; mentioned-only NPCs never receive the pair. The updater
never projects the previous summary back into the LLM input, and it never
fabricates a summary for `mentioned_only` NPCs. The pair is projected
read-only to the player surfaces (records drawer and clickable NPC highlight
card); it is never editable through record updates or any other player surface.

Admission is per-entry / per-field fault tolerant (宁漏勿错): an unknown or
unresolved `npc_id`, an invalid change, or a bad evidence reference drops only
that entry or field and is recorded as a diagnostic plus a confirmation event;
CurrentState synchronization runs independently; only program errors (scene
mismatch, unknown profiles, blank aliases, cross-profile alias collisions) fail
the whole batch. Accepted stable fields carry their evidence
(fact ids and paragraph ids) and are persisted as a field-change log during
confirmation finalization (below).

`scene_summary` evidence pointers are bounded at six **valid** ids. Duplicates
are de-duplicated in order before counting, and invalid pointers (not a confirmed
scene paragraph of this turn in this scene) are removed first and reported via
`scene_summary_evidence_dropped`; only then does the six-id budget apply,
keeping the first six valid pointers in order and reporting
`scene_summary_evidence_truncated`. The summary is dropped only when every
pointer is invalid, so a valid pointer beyond position six is never lost to an
earlier invalid one. The soft parse model tolerates up to twelve unique wire
pointers so this ordering is possible; the prompt/display model still advertises
six.

`personality_trait` remains a curated characterization field consumed by the
player record and face-to-face narrative disclosure, but ordinary per-turn NPC
updates cannot overwrite it. It is written only during NPC creation, Director
enrichment/backfill, or explicit player editing; a single scene's behavior is
not treated as a stable personality change.

`known_abilities` remains part of the NPC profile and is written by Director NPC
creation/enrichment, backfill, and explicit player editing. Ordinary per-turn
`npc_batch_update` cannot mutate it because single-scene behavior and uncertain
expertise are not accepted as permanent append-only abilities.

Deliberate trade-off: the generation Director curates the roster. NPCs are introduced
by the generation Director through `introduce_npc` (prepared drafts or spontaneous
cards) or event actor scheduling; Composer records which supplied people it uses. Background extras and unnamed characters in prose
that are not introduced by the Director are not persisted as permanent NPC profiles,
preventing unbounded roster bloat. Spontaneous NPCs introduced by the Director are
automatically backfilled and persisted during confirmation. Staged Director draft NPCs
are promoted into `NPCProfile` with `source_director_npc_id` provenance.

Known limitation: the evidence gate is structural only. It verifies that each
cited `document_id` is a confirmed scene paragraph of the current turn (with a
matching `turn_index`) and that fact ids reference the current Scene Facts, but
it does not judge whether the evidence semantically supports the field or the
proposed value (nor whether it mentions the NPC), so a real but irrelevant
paragraph about the same NPC can still back a change. Program-level semantic
support judgment is intentionally absent at admission: paragraph-to-field
correctness relies on LLM instruction. Hash integrity and per-field provenance
are enforced when the field-change log is persisted; a dropped or applied
field is diagnosable per-turn via the pipeline diagnostics log and confirmation
events. Diagnostics and dropped-field confirmation events are emitted exactly
once per computed update, even when the confirmation retry cache later serves
the same result.

### 10.1 Field-change log (schema v9)

Accepted stable changes are written into the NPC profile database during
confirmation finalization, in the same commit step as Confirmed History and
Continuity, using the confirmed scene paragraphs as evidence. Schema v9 stores
these records in three tables:

```text
npc_field_change_logs
  log_id PK, npc_id FK ON DELETE CASCADE, field_name, turn_index,
  old_value, new_value, summary_delta nullable,
  change_basis nullable (this-change basis; v9),
  source (only "proposal"), UNIQUE(npc_id, field_name, turn_index)

npc_field_change_evidence
  log_id FK ON DELETE CASCADE, position, evidence_id, evidence_hash,
  PRIMARY KEY(log_id, position), UNIQUE(log_id, evidence_id)

npc_field_change_processed_turns
  turn_index PK, batch_hash
```

- Accepted `role` / `appearance` / `faction` stable changes persist a short
  free-text `change_basis` describing only what this change added / removed /
  rewrote (written by the same LLM call that produced the change);
  `last_scene_summary` persists its whole new value as basis. The basis is used
  at retrieval time as the node's primary evidence basis; it is never derived
  from a character diff, so retained facts cannot trigger or support a later
  node.
- The write API requires a non-empty `change_basis` (at most 80 characters) for
  every accepted `role` / `appearance` / `faction` change — enforced at the
  accepted-change model, the prepared write model, and defensively in
  `prepare_accepted_field_changes`. `NULL` is therefore un-creatable through
  current writes. Stored rows with a null basis read back with
  `basis_complete=False`.

- Evidence hashes reuse `history_document_text_hash` over the exact UTF-8 text
  (no trim or normalization), so later text edits break the pointer instead of
  silently re-attributing semantics.
- One turn's logs, evidence, and processed marker are written atomically in a
  single SQLite transaction; any unknown ID, non-scene paragraph, wrong
  turn/scene, or duplicate reference rolls back the whole batch.
- The same turn and batch hash replay idempotently; a same-turn different batch
  outside the confirmed-history reset path fails closed. Exactly one node exists
  per `(npc, field, turn)`.
- Only `source="proposal"` changes with non-empty paragraph evidence that
  actually changed the snapshot are logged. The writable set is
  `role` / `appearance` / `faction` / `last_scene_summary`; CurrentState-synced
  fields and the frozen personality/ability fields are never logged.

### 10.2 Field-history retrieval

`NPCProfileHistoryBridge` turns these logs into relation candidates for Context
Facts under the trigger/association/selection contract in §8.1. It matches
SearchPlan intents against the identity surface
(canonical names, permanent aliases; transient aliases excluded) and the field
basis topic and scopes topic matching to the intent's resolved identities.
Identity and topic matching trigger field-change nodes; they never claim a
lexical match against the attached History evidence. Inactive profiles require
an explicit exact name/alias input. Every link carries its per-intent match
reasons, and missing evidence or stale hashes are skipped diagnostically. The
trigger matcher and node-evidence support are deterministic and add no LLM call;
no internal NPC IDs, field names, reasons, or scores enter the model
payload. All deterministically topic-triggered nodes enter node-evidence
support (no pre-support add-back or link cap); the primary node basis is the
persisted `change_basis` for `role` / `appearance` / `faction` (with no
full-value context backfeed, so a later change's aggregate value can never
support an earlier node), `last_scene_summary` keeps its whole-value
`basis_complete=True` basis, and legacy no-basis logs degrade to
`basis_complete=False` (incomplete-not-false-delta, fail open) instead of
claiming a delta; relation ranking
uses node-evidence support before trigger tier and recency (recency only as an
equal-quality tie-break), per the §8.1 contract.

CurrentState participants, canonical names and permanent aliases drive profile
selection. Until a formal name or permanent alias is first confirmed in prose,
temporary descriptions can also select the profile, including abbreviated player
references such as “那个矿工” for “扛着镐的矿工”. Entries written at T expire
after confirmation of T+2 unless refreshed. The first formal hit clears them
immediately and disables subsequent writes and recall through temporary aliases.
A description-only appearance can make the profile visible in the records drawer
after its temporary terms expire. The name and permanent-alias counters continue
to track formal mentions, and only permanent terms are eligible for highlighting.
Only current permanent aliases can count as formal mentions. Removing an alias
drops its count and preserves the NPC's recorded appearance.

Every profile has a persistent disclosure level
`remote < face_to_face < intimate`. Remote exposes identity plus the
`last_scene_summary`/`last_scene_turn` pair and social style;
face-to-face additionally exposes appearance, personality, conflict style,
known abilities, and core motivation. Intimate adds the hidden secret. A
unique match in the current scene roster gives a remote NPC a read-only
face-to-face projection during generation. Confirmation persists that upgrade
for NPCs in the final scene roster. Only a confirmed staged authorization
persists the secret reveal for an existing NPC.

## 11. Director Agent Common Layer

The common layer consists of:

- `DirectorObservation`: phase-neutral world and resource observation;
- `DirectorSkillSpec`: phase, mutation permission, description, and argument
  schema;
- `DirectorDecisionBatch`: at most six ordered skill requests;
- `DirectorSkillService`: registration, argument/resource validation, and
  execution;
- `DirectorAgent`: phase-specific generation or confirmation decision call;
- `DirectorStageResult`: read-only materials admitted to composition.

Generation and confirmation use separate Chinese decision prompts and trace task
names. Every non-empty skill request requires request-level `guidance`; empty
request batches are valid. Mutating skills cannot be registered for generation.
The stage prompts insert Markdown rules from registered skill specs alongside
shared rules. The display schema enumerates only currently registered skills,
and validation feedback lists them when rejecting an unavailable skill. The
recent director log records original skill names from both phases.
Free-text guidance is capped at 500 characters when parsing a decision, with a
diagnostic on truncation. Generation materials and derived new-actor inputs use
the same cap. Generation stage reasoning accepts the decision salvage limit of
750 characters.

### Recent Director Log

A bounded per-save `director_log` record keeps the last three confirmed turns of
each phase's decision (`reasoning` plus programmatically assembled measure
summaries, with resource names resolved from stores).
Recent entries are ordered by descending turn and timestamp, with confirmation
before generation when both are equal.
The generation decision is attached to its pending turn variant
(`director_log_entry`), so rerolls and rephrases each carry their own entry and
only the confirmed variant reaches the durable log. At confirmation commit the
confirmed variant's generation entry and the confirmation result are written as
one `director_log` transaction inside the same `campaign.db` transaction that
commits the rest of the turn. Generation records requests that produced admitted
materials. Confirmation prefers actual execution results such
as created IDs, titles, and actor names. Log persistence retries three times and
then fails open with a diagnostic rather than invalidating an otherwise committed
turn. Older turns are pruned.

Both Director observations receive the recent log (`recent_director_log`, newest
first, at most six entries): generation reads confirmed cross-turn history, while
confirmation also prepends the current variant's generation entry. The log is
advisory continuity context — agents must not re-execute logged measures,
confirmation must not mirror an already-introduced NPC, and generation should not
prematurely surface assets confirmation is still cultivating.

The Agent chooses and coordinates skills. Specialist Event, NPC, Setting, and
profile services retain ownership of their schemas and content generation.

## 12. Director Agent Generation Skills

Generation exposes four read-only skills:

- `present_event(event_id, hook_id, actors=[...])` for one unconsumed
  hidden-event Hook; `actors` is optional and declares existing NPCs that this
  presentation arranges into the turn;
- `intrude_engaged_event(event_id, actors=[...])`, at most once per decision
  batch. It brings the event back into direct contact or arranges an external
  development when the protagonist is occupied elsewhere. `actors` is required
  and names which of the event's cast join the turn's arranged participants.
  An explicit `[]` stages the intervention without
  scheduling any NPCs. Event actors are never equal to
  this turn's participants: unlisted actors do not auto-enter, and the
  selection cannot be omitted. Blank names or names that do not match the
  event cast after normalization reject the entire request before producing
  a stage material; unknown-name errors include the available cast names;
- `introduce_npc(npc_id=None, spontaneous=None, view_mode="face_to_face")`: accepts either a prepared Director NPC draft ID (`npc_id`) under Draft-First policy, or a lightweight JIT spontaneous character card (`spontaneous`) when no draft matches; spontaneous creation strictly requires `view_mode` of `face_to_face`;
- `reveal_npc_secret(npc_id)` for a selected profile with a nonblank secret
  whose disclosure level is below `intimate`.

The observation includes player input, projected Action Judgments, CoreMemory,
CurrentState, retrieved context, recent summaries/logs, active hidden and engaged
Events, prepared Director NPC drafts, and selected NPC Profiles. NPC Profiles are
the bounded union described in section 4 rather than
the full store. Introduced Director NPCs are no longer observable as drafts; they
remain visible through their promoted profiles.

An Action Extractor hit on a hidden Event creates a read-only
`touched_event_candidates` projection. The Director observes that Event in its
engaged list with `touched_this_turn=true`. Composer automatically receives a
compact projection of engaged Events and directly touched hidden candidates.
The cast in this projection provides context for the writer. Arrivals are
scheduled through explicit stage materials. A touch leaves the stored stage
unchanged until confirmation. Untouched hidden Events reach Composer through
`present_event` Hook material.

The generation Director observes hidden Events even after their Hooks are
exhausted, so those Events can still inform NPC and disclosure decisions. Each
observed Hook pool lists only unconsumed Hooks. `present_event` is registered
when at least one observed hidden Event has an unconsumed Hook. Selection and
execution both require the Hook ID to belong to the selected Event and remain
unconsumed. The request validator checks that named actors of an engaged Event
belong to its registered cast. Invalid names are returned as model retry
feedback. An empty actor list remains valid.

Each successful request produces one `DirectorStageMaterial`:

```text
kind: event | engaged_event | npc
resource_id
guidance
payload
```

Recoverable request execution failures emit diagnostics. Successful materials
continue to composition, and an empty material list is valid.

The material schema accepts these three kinds. Resource references separately
support Setting references for current Director operations.

`guidance` tells Composer how to use the admitted material without deciding the
protagonist's response or prewriting prose. For `introduce_npc`, the Agent selects
a `view_mode` — `remote`
(remote/indirect contact), `face_to_face` (in-person or combat), or `intimate`
(deep exchange or mind-reading) — instead of picking individual fields. The
backend enforces a hard-coded whitelist per mode as a physical firewall:
`remote` sends identity context plus `last_scene_summary` and `social_style`;
`face_to_face` additionally sends `appearance`,
`personality_trait`, `conflict_style`, `known_abilities`, and `core_motivation`.
`intimate` adds `hidden_secret` and remains available when introducing a
prepared draft. For an existing profile, `reveal_npc_secret` stages the NPC's
identity and secret for this composition. Confirmation sets the stored level
to `intimate` and can still apply disclosure upgrades from older pending drafts.

Materials are permissions and constraints, not mandatory plot beats. Generation
does not consume Hooks, change Event stages, promote NPC drafts, persist
disclosure upgrades, or alter Setting state.

## 13. Director Agent Confirmation Skills

Confirmation exposes these mutating skills when applicable:

- `create_npc(setting_requirements[1])`
- `create_event(role, setting_requirements[1], actors)`
- `activate_prepared_event(template_id)`
- `maintain_event(event_id, tasks, fact_changes)`

`maintain_event` is exposed for active Events. Its runtime input schema binds
allowed tasks to each Event ID: hidden Events allow `update_situation`, `engage`,
and `resolve`; engaged Events allow `update_situation` and `resolve`. Expiry is
not a selectable task. One request combines tasks for one Event; a batch cannot
maintain the same Event twice. After selecting tasks, the Director describes
important confirmed fact changes in `fact_changes` (empty when none);
free-text `guidance` explains the operation choices.
Only `update_situation` invokes an additional model (`director_event_update`). It
receives the accepted prose, Scene Facts, current Event, player input, CoreMemory,
and updated CurrentState, plus `fact_changes` and the active NPC profiles still
present at scene end that are absent from the Event's cast. Cast lookup resolves
Director draft references to promoted profile identities. The updater returns
`reason`, `add_facts`, `invalidate_fact_ids`, and optional
`add_actor_npc_ids` for candidates materially involved in the confirmed Event
progress. A maintenance request that resolves the Event receives no candidates.
The leading reason explains the evidence for additions and each invalidation;
it remains in the model output trace, not in the Event fact list.
Invalidation references must belong to this Event's active facts. Each update
can add at most three facts of at most 80 characters each. Before FIFO runs,
validation checks the deduplicated projected count against the ten-fact limit
or requires a net decrease for an already over-limit Event. The oldest active
unpinned entries are then deactivated until the Event fits. Old text and IDs
remain stored, and new facts receive program IDs. `intent` and `plan` are
read-only context. There is no backstage simulation.
`engage` and `resolve` use the Director's decision directly. The Director
resolves the Event when its subject can no longer pursue the current plan or
its local conflict has ended. Remaining leads may become a later Event.
Normal resolution stores its reason and turn without automatic final impact. All changes join the
existing deferred mutation plan and confirmation transaction. The recent Director
log summarizes successful maintenance with the Event title, tasks, and newly
bound actors. Event creation
availability uses the decision-entry snapshot, so a slot closed by maintenance
becomes available to the next confirmation Director decision.

`create_event` is the only skill that creates an Event. Its `actors` list is a
discriminated union: `source=existing` references an active Director NPC or NPC
Profile by `npc_id`, while `source=new` carries the guidance used to create a new
Director NPC. At least one real actor is required; an organization name cannot
stand in for an actor and actor-less events are rejected before the Selector.
Existing and new actors may be mixed, with at most six actors and at most three
new actors. A rejected request is dropped with its concrete validation error fed
back for the single retry, so the model can choose an existing NPC or request a
new one rather than seeing a generic conflict message.
The skill is registered only when no hidden or engaged Event exists and permits
at most one request per confirmation batch. Other confirmation skills remain
available while the Event slot is occupied.

The backend assigns every requested actor a stable request-local `actor_key` and
passes resolved existing-NPC Director views plus new-NPC guidance to the Event
Designer as mandatory inputs. The Designer must return exactly one
`role_in_event` for every supplied key; an output validator rejects missing,
duplicate, or invented actor keys. The backend, not the Designer, assembles the
final actor references. New NPC creation additionally receives its validated
event role. `subject` is the Event's core causal identity; the actor list is the
concrete cast. Independent NPC assets use `create_npc` alone.

The confirmation observation exposes compact identity rows for all profiles,
but full Director detail for at most eight profiles selected from Scene Facts and
active Event actors. It separately carries prepared drafts,
active Events, and compact Setting references. This keeps resource matching
possible without importing every full NPC profile.

The confirmation decision prompt requires `create_npc` to use
structured guidance with `name`, `purpose`, and `description`; `create_event` and
the other skills use free text. When structured guidance is supplied, the common
skill layer validates the full object, but specialist handlers receive only
`name: purpose`; `description` is intentionally discarded as a honeypot for
unbounded model elaboration.

Every `create_npc` and `create_event` request carries a
`setting_requirements` array of exactly 1 entry. Each entry declares a `kind`
(`faction | location | item | lore`), a `setting_description` describing the
Setting itself (not the NPC or event), and either an existing `matched_setting_id`
(resolved against the turn-start Settings snapshot) or `matched_setting_id` left
`null` when no adequate Setting exists yet.

Before either creation wave, a batch containing `create_event` absorbs all
same-batch `create_npc` requests as additional `source=new` event actors. Only
their forwarded `name: purpose` guidance is used; `description` remains a
discarded honeypot. The standalone NPC requests and their Setting requirements
are removed from execution. Converted actors use the event's Setting and the
design-first, NPC-second, final-composition creation flow. Without `create_event`, NPC
requests execute independently as before. This conversion is internal to the
executor; neither Agent needs a different decision protocol.

When `create_event` is available, the confirmation Director receives one draw
each for Event cause, opposing party, and tone in that skill's description.
Each dimension has an independent shuffled deck (6, 6, and 5 cards), persisted
in `campaign.db` as `event_creative_decks`. Nonempty decks are consumed in order;
an empty deck is shuffled only when the next creation attempt needs a card.
Saved decks store stable card IDs. On load, original Chinese labels are mapped
to those IDs and retired cards are skipped, preserving the surviving order.
The next successful Event creation saves the updated decks in ID form.
Removing the last card leaves that deck empty. Older saves without this optional
table or its state start with empty decks; opening the campaign adds
the table without requiring a save-format migration.

The executor draws on an in-memory copy before the Director decides. Only a
successful Event creation stages the remaining decks in the Director mutation
plan, and the whole confirmation commits them with the Event. No creation,
discarded creation, or failed confirmation consumes saved cards. Model retries
reuse the same skill description and draw. A new attempt starts from the saved
decks, so it may reshuffle an empty deck; it does not reshuffle a nonempty deck.
Undo/Redo and save export/import preserve the deck order through the existing
database snapshots. NPC CreativeBrief sampling is unchanged.

Confirmation then executes Director requests in two waves. Wave A resolves the one
Setting requirement attached to each dependent request. A valid turn-start
`matched_setting_id` is reused; `null`, an unknown ID, or a kind mismatch causes
Setting creation. Missing requirements with the same `(kind,
setting_description)` share one Setting Creator call; distinct groups are created
independently with at most three workers. Each call receives the same compact
turn-start Setting catalog. The executor checks generated names in request order
using the store's normalized name key. A conflicting name or a recoverable
creation failure drops only requests dependent on that result.

Wave B executes the remaining requests with at most three workers. The event
receives its original actors plus converted new-actor requests. The original
Director input limits still apply before conversion; the event output can hold
eleven actor roles: six requested actors plus five converted NPC requests.
The first-stage Designer (`director_event_design`) returns `actor_roles` for
exactly its supplied actors, followed by `additional_npcs` for up to three
characters it needs. Both lists use unique `actor_key` and `role_in_event`.
Original new actors are created first, then additional actors, using the existing
NPC Creator and its random CreativeBrief. Existing actors keep their profiles.
Each creation receives the initial design, original actor material, and full
profiles of earlier creations, including their secrets and abilities.
The final Event Composer (`director_event_compose`) then receives the design and
all completed actor profiles and creates the final Event. It can develop the
initial design using those profiles. Actor references are assembled by the
backend. A failure during final composition discards the Event request and its
staged actors. A new Setting persists only if a successful request uses it.
The additional actor requests remain creation metadata, not a persisted Event field.
`create_npc` and `create_event` receive their resolved Setting,
including facts, in the same confirmation turn. Request ordering is preserved in
the execution result. Handlers read through the confirmation's operation-level
stores and shared SQLite connection. Each handler returns its own pending
mutations, and the executor gathers successful changes in request order. A
savepoint protects their writes inside the confirmation transaction. A recoverable
plan rejection rolls back the Director batch and leaves the other confirmation
work eligible to commit. Cancellation, storage errors and integrity failures
propagate to the confirmation boundary.

The first-stage Designer requires exactly one resolved Setting. It receives
still-unused facts as `{fact_id, content}`, and already-used facts as content-only
background. IDs remain stable within the static Setting (`fact_1`, `fact_2`, ...).
Its required `selected_setting_fact_ids` must select at least one available fact;
actor keys and Fact IDs are validated before continuing.
NPC creation and final Event composition receive all public facts and only the
selected hidden facts, using one shared projection without changing the source
Setting or renumbering IDs. First-stage selections are persisted on the Event.
Public facts remain general background; selected hidden facts can guide backstage
causality while normal player surfaces retain the existing disclosure rules.

The confirmation Director's compact Setting catalog marks
`event_creation_available`; a dynamic `create_event` argument validator rejects
an existing Setting whose Facts are all used, while leaving that Setting available
to other skills. A genuinely missing Setting remains valid and becomes eligible
after Wave A creates it with concrete Facts. Existing actor references must resolve
to a non-retired Director NPC draft or an active NPC profile. A decision cannot
resolve an Event and bind an actor to the same Event in one batch.
For conflict avoidance it also receives every existing Event's compact causal
core; resolved Events additionally expose `resolved_reason` and
`final_world_impact`, so a new Event can respect the actual settled outcome.

## 14. Director Event

`DirectorEvent` is a long-lived world event with a single stage
`hidden | engaged | resolved`. There is one Event type, not a role split; an
Event may be closely tied to the protagonist's current or near-accessible
situation (competition, obstacles, losses, new opportunities), but it never
decides the player's action or reverses adjudicated results. It carries:

- an event overview `conception`, core acting `subject`, goal `intent`, current
  action `plan`, and one-line `macro_intent`;
- `current_situation`: established backstage facts with program-assigned stable
  `fact_id`, text `fact`, an `active` flag, and optional `pinned` status. Creation and updates select
  established facts later Event handling must rely on, retaining their concrete
  scope rather than inferring progress or feasibility. Momentary actions,
  dialogue, or positions stay in scene history. Creation initializes these facts;
  confirmation Director maintenance records subsequent confirmed changes through
  additions and invalidations. Opening preset authors can pin facts for direct
  opening Events and for prepared Events. Each new or edited preset Event can
  pin up to five initial facts, leaving five slots for ordinary facts.
  Pinned facts count toward the ten-fact limit, survive FIFO, and can be
  explicitly invalidated when the story contradicts them. New model compositions
  exceeding ten facts are retried before the Event is created. Model-created
  facts are unpinned. Semantic views include
  only active facts. IDs survive store round-trips,
  actor binding, and snapshots. Existing event JSON using `method` loads as
  `plan`, and records without facts load with an empty fact list; no historical
  facts are synthesized. This extends the JSON record without changing SQLite
  tables or requiring a campaign rewrite;
- a consumable Hook Pool: each hook has a kind (auditory/visual/rumor/
  item/environment), content, trigger anchors, and a `consumed` flag;
- an actor list: each entry carries a `name` and an optional `DirectorResourceRef`
  to a bound NPC;
- `source_setting_ids` and `source_setting_fact_ids`, recording the Setting and
  exact Facts used to instantiate the Event, with an empty default Fact-ID list;
- `world_impact`: the permanent world change applied if the player ignores the
  event; it is stored on the Event and is not applied to Setting persistence;
- `deadline_clock`: an absolute `WorldClock(day, phase)` deadline computed by
  the backend from the final Composer's bounded `duration_phases` (`1-140`); turn indexes are
  never used for expiry;
- `final_world_impact`: the actual settled impact, or null when no automatic
  impact is applied;
- resolution reason and turn.

The persisted `conception` keeps the final Composer's event overview alive after
creation: it appears in `semantic_view()` with `plan` and active facts (so later design duplicate checks,
reviewers, the Generation observation, NPC creation, and engaged-event
composition all see it) and has an empty default. It is never
part of the player-facing `project_director_event` projection, and a hidden
event's `present_event` material still exposes only its Hook.

The confirmation creation gate admits a new Event when no hidden or engaged
Event exists, and creates at most one per batch. Concentrating on one active
conflict keeps its hooks playable and its resolution within the available
narrative space. Setting Fact IDs trace the event's source material; confirmed
prose supplies evidence of what actually happened. Existing active Events
progress through the normal three-stage lifecycle:

```text
hidden -> engaged -> resolved
```

User presets may also install dormant Event templates in `prepared_events`.
They have relative duration and optional activation guidance. From Turn 1,
when the active slot is free, a viable template pool offers the confirmation
Director only `activate_prepared_event` for adding an Event. The Director may
skip it. Once there are no viable templates, `create_event` is available again.
Activation creates a `hidden` Event with a deadline relative to the confirmed
world clock and marks its template used in the same transaction. Dormant
templates have no running deadlines and consume no Setting facts. Their table
shares campaign snapshots, so Undo makes a template available again and Redo
restores its original Event and deadline. Existing archives and snapshots with
neither the table nor its schema entry open with an empty pool.

Confirmation handles Event changes in this order:

```text
NPC/Setting updates -> Hook consumption -> confirmation Director
  -> fixed engaged-expiry handling -> hidden-expiry settlement
```

Hook consumption maps the selected variant's text-bound `director_usages` back
to admitted `present_event` materials. Each new Hook material has a distinct
`resource_id` (`event_id:hook_id`); the payload retains the Event ID. Legacy IDs
work when they identify one Hook; ambiguous legacy IDs do not prove adoption of
an individual Hook. Unused, edited, unbound, or unmatched receipts do not consume
Hooks. Repeated application preserves the first consumption turn.

The confirmation Director receives all active Event facts and plans, plus the
complete Hook pool with anchors, consumption flags and consumption turns. It
therefore retains contact evidence after consumption is recorded. Contact and
ordinary resolution are selected through `maintain_event`; there are no fixed
hidden-contact or not-yet-due engaged-review model calls. Hook presentation alone
does not change Event stage.

Expiry remains mandatory outside the skill. Program code compares the updated
World Clock with `deadline_clock` after maintenance, using the persisted stage:

- a hidden Event still hidden at expiry closes with its original `world_impact`;
- an Event first engaged this turn at expiry closes its backstage management
  without final impact, directly using this turn's confirmed involvement;
- pre-existing engaged Events reaching expiry receive one fixed batch call to
  `DirectorEventExpiryReviewer` (`director_event_expire`). It only outputs the
  Event ID, reason, required `player_still_involved`, and `final_world_impact`.
  Continued actual involvement closes backstage management without impact;
  disengagement closes with the reviewer-derived final impact. Ordinary conflict
  resolution is handled by the Director before this call. The expiry contract
  has no `action`, `resolved_reason`, or keep-tracking choice, and receives no
  optional Director guidance. Its scene summaries include the current turn's
  summary alongside the recent saved summaries.

Being nearby or mentioning an Event is not continued intervention. Expiry only
runs for pre-existing active Events, uses world time rather than turn counts,
and cannot be omitted by the Director. Handled expiry-model parse/validation
failures retain the current state and emit diagnostics; hidden expiry still runs.
Dry runs do not write. Hook consumption, fact and stage changes, and expiry all
share the campaign confirmation transaction, rollback and Undo/Redo snapshots.
Generic `DirectorResourceRef` keeps Event ownership independent of NPC lifecycle.

During generation the Action Extractor still provides read-only
`touched_event_candidates` for direct targeting of visible traces. Generation
never consumes Hooks or changes persisted stages. `world_impact` remains outside
the Composer's admitted engaged-event payload.

## 15. Director NPC and Creative Brief

`DirectorNPCDraft` is a reusable private character asset:

```text
prepared -> introduced -> retired
```

Creation receives CoreMemory, existing/reserved names, the resolved source
Setting including facts, request-level Director guidance, the current turn, and
a programmatically drawn `CreativeBrief`. The brief varies world connection,
life phase, desire pattern, and baseline temperament. Guidance owns the intended
identity/function; random dimensions may enrich internal characterization but
cannot override confirmed facts or guidance. In the Director confirmation
workflow, creating an independent draft or a new Event actor always requires one
resolved Setting.

Generation observes and may stage only `prepared` drafts. Confirmation preparation
uses the selected Composer result's `npc_usages` before Scene Facts extraction.
Both `appeared` and `mentioned_only` qualify: used prepared drafts (including event
actors) become `introduced` and receive an NPCProfile; used spontaneous cards are
backfilled at the same stage. Existing profiles are preserved, unmatched names
and unused materials do not create profiles. Draft promotion retains the selected
initial disclosure level (event actors use `face_to_face`). These writes share the
confirmation transaction and rollback cache policy. An authored prepared NPC
needs an `appeared` receipt and retains authored aliases on promotion.
A receipt is usable only when
its source text hash matches the accepted text; edited prose and legacy results
without a source hash skip this automatic creation step and still confirm normally.
The staged NPC is not pre-added to CurrentState participants: whether the
character is actually present is decided by the normal StateUpdater from the
confirmed prose's scene-ending snapshot, so a Director NPC that is merely
mentioned in dialogue is not registered as a scene participant.

## 16. World Setting

World Setting is the reusable non-character world-knowledge layer. Ordinary
one-off objects, places, and organizations remain in confirmed prose/history
unless initialization or the confirmation Director explicitly creates a durable
Setting.

`WorldSetting` contains:

- kind: `faction | location | item | lore`;
- unique name (at most 10 characters) and summary (at most 100 characters);
- optional aliases supplied by an opening preset or configured in the records
  drawer;
- public and Director-visible hidden facts, each at most 100 characters;
- optional explicit relationships to existing Settings;
- creation turn, timestamps, and a persistent `hit_count`.

Settings are static in the current contract. They are created by the Opening
Setting flow or confirmation Director through the same specialist Setting
Creator; ordinary scene text never semantically extracts, creates, or evolves a
Setting. When an eligible Setting name or alias occurs in accepted scene text,
its `hit_count` is incremented once for that turn. A Setting created later in the
same confirmation starts with `hit_count=1` if its generated name already occurs
in the accepted text. The Setting Creator leaves aliases empty. Old saves load
with empty Setting aliases and retain their existing counts. The same eligible
terms link current and historical prose to the public Setting card.

Static Fact strings remain the canonical Setting storage format. Event selection
assigns IDs only in its input projection. Before a later Event is instantiated,
the Selector collects `source_setting_fact_ids` from prior Events using the same
`source_setting_id`. Used Facts remain visible as `{content}` context but lose
their `fact_id`; unused Facts remain `{fact_id, content}`. This preserves factual
context while preventing the same Setting Fact from grounding multiple Events.

During generation, a deterministic SettingRetriever may admit at most four
relevant Settings into retrieved context as public views only. Authored aliases
can match the player's text, current location, search entities, or search topics.
An organization's public text may omit its individual agents. Retrieval follows exact
NPC source Setting IDs or full faction names in addition to its text routes.
Both retrieval paths share one internal NPC input. The history search plan uses
permanent NPC aliases, and Setting lookup can also match the temporary NPC
aliases of a character without a formal hit.
A focus NPC named in the input, a retrieval topic, or a parsed action gives a
linked Setting a single 0.35 bonus. Links from bystanders share the existing
0.15-per-person presence channel, capped at two people and deduplicated across
names, aliases, and link kinds. These contributions add to the other retrieval
signals. Relation metadata stays internal. Director and Composer share the same
public projection, and the relation does not establish character knowledge.
Hidden facts never reach retrieved context through retrieval.
Confirmation Director observations and
Setting Creator deduplication receive compact references without facts;
NPC/Event specialists receive the one resolved Setting including facts. Composer
receives public Setting views only through retrieved context; hidden Setting facts
must first become Event causality and can reach the scene only through observable
Event Hooks or an admitted engaged Event.

## 17. Narrative Composition and Rewrite

`NarrativeComposerAgent` performs outcome realization, planning, and prose in
one structured LLM call. Deterministic Action Judgments own the outcome bands;
the single composition call keeps their realization and prose coherent while
limiting model latency and token use.
Its context contains:

- player input and deterministic Action Judgments;
- CoreMemory and CurrentState;
- retrieved context;
- selected NPC disclosure views;
- `DirectorStageResult` (which may contain no admitted material);
- compact context for engaged Events and hidden Events directly touched this turn;
- the most recent confirmed short-term scene.

The output contains one concrete resolution fact per action, a stopping point,
one to four planned events, scene reasoning, scene prose, closing prompt, and up
to five next-action directions. Every Action Judgment must be covered exactly
once without changing its outcome band, and every action must be represented by
a planned event. `director_reason` records how admitted Director material
affected the plan and may be empty when the Director decision admits no
material. An empty `DirectorStageResult` does not mean that the Director stage
was skipped.

Composer also emits `npc_usages` immediately after scene prose: input NPC archive
names, their in-prose surfaces, and `appeared`/`mentioned_only` presence.
Record accuracy is assessed offline; surplus names or imprecise surface mappings
do not reject prose or trigger a semantic validation retry. Basic structured
parsing remains in place. Records travel with `SceneWriterResult` and
pending variants; a program-generated text hash identifies their source prose.
Older saved results default to an empty list. Confirmation preparation consumes
these records for draft promotion and spontaneous backfill, with identical
creation eligibility for `appeared` and `mentioned_only`. All downstream identity
and evidence projections now use the same valid usage roster, including already
formal NPCs. Facts, state and summary projections carry that identity into later
event review and Director observation. `director_reason` and its position remain unchanged.

Composer also emits `director_usages` after `npc_usages`, before the closing
prompt: a list of input Director material `resource_id` strings actually used in
the prose. Partial use counts as use, each resource appears once, and no use
produces an empty list. The input material list remains the complete reference
for identifying unused resources. Resource association accuracy is assessed offline.
The records travel with `SceneWriterResult` and pending variants, defaulting to
an empty list for older saves. `director_usages_for_text` uses the existing
`npc_usages_text_hash` as the shared source-prose hash, returning no records for
edited or unbound text. Confirmation uses these receipts for deterministic Hook
consumption as described in section 14. Event contact, resolution, and expiry
are still handled by the existing reviewers.

Rephrase reruns the entire Composer with the saved authoritative context; prior
resolution facts, events, and prose are not frozen as an intermediate contract.
Feedback rewrite first chooses `revise_from_source`, `recompose`, or
`no_rewrite`; it cannot change the player action or deterministic outcome band.
When Canon validation is enabled, any new composition/rephrase/rewrite passes
through the same Canon tail and may receive at most one additional source
rewrite.

## 18. Shared LLM Runtime, Protocols, and Model Catalog

All structured LLM tasks receive a compact JSON Schema with Pydantic-generated
`title` metadata removed but validation constraints preserved. `LLMGateway`
appends a generic anti-copy contract whenever `output_schema_json` is supplied,
forbidding Schema definition keys in the returned instance. If a weak model
still wraps otherwise valid data in `$defs/properties/type` scaffolding, the
gateway extracts same-named root data fields when present, otherwise fields
nested under `properties`, validates the candidate normally, and records the
effective validated shape in the trace; unsalvageable output follows the normal
retry path.

System Prompt templates strictly adhere to a **Static-First 4-Tier layout**
(Tier 1: static instructions, schemas, anti-copy and format rules; Tier 2:
semi-static CoreMemory and world baselines; Tier 3: dynamic retrieved context,
current state, and NPC views; Tier 4: turn-specific player inputs and scene
text) to maximize server-side KV cache hit rates across LLM providers.
`PromptLoader` provides thread-safe in-memory template compilation caching with
per-dependency `_FileStamp(mtime_ns, size)` hot-reloading and dynamic file
discovery, ensuring zero content reads on warm calls.

`TokenUsage` captures provider `cached_tokens` (supporting OpenAI/DeepSeek,
Anthropic, and Gemini usage payloads) and exposes computed `cache_hit_rate`
across pipeline operations and traces.

LLM calls go through a single `PydanticAIProvider` over the Pydantic AI Direct
Model API (no per-operator provider classes). `protocol` is one of
`openai_responses | openai_chat | anthropic_messages | gemini` and defaults to
`openai_chat`. `Base URL` is an
optional override per protocol: empty means the protocol's official default
(delegated to its SDK); an explicit value (e.g. an OpenCode Go gateway domain)
wins for all four protocols. Sync and streaming requests use one long-lived
async SDK event loop so cached clients never cross closed event loops; stream
close/cancel still stops the in-flight task promptly. Models are cached per
model name. The Responses path explicitly disables server-side
storage (`store=false`). `thinking=true` only sends `extra_body.thinking` on
`openai_chat` and is rejected at config validation for the other three
protocols. The DeepSeek service maps an explicit `false` to
`thinking.type=disabled`; OpenCode Go maps it to `reasoning_effort=none` only
for its `deepseek-*` OpenAI Chat models. Providers without a verified mapping
still omit it.
Prompt rendering, JSON parsing, schema
validation, salvage/retry, trace/diagnostics and cancel/degrade stay in
`LLMGateway`.

JSON parsing strips code fences, then makes one conservative local repair
before falling into the feedback retry: for the P06 shape — an ASCII `"` string
closed by a curly quote that swallowed a raw newline (`Invalid control
character`) — the right double curly quote immediately before the control
character is replaced with `"` and the text is re-parsed. The rewrite requires
that curly quote to be an *unmatched closer*: if the string already contains an
open `“` content quote, the trailing `”` is the prose's own closing quote and
the text is left untouched, so content is never silently deleted. A `\u` escape
inside the string also makes the content quotes unreadable without a full escape
parser, so the scan bails out and leaves the text alone. Any other JSON
error, or a repair that still fails, keeps the normal failure/retry path; curly
quotes inside otherwise-valid strings are never touched. A
`llm_output_json_recovered` diagnostic records when the repair is used.

Every formal LLM call owns one 120-second total logical-call deadline for both
sync and streaming requests on all four protocols. Vendor SDK timeouts only
bound idle reads, so the project enforces the total itself: sync calls run
under `asyncio.wait_for` on the shared SDK loop, and the cancellable stream
consumer runs under the same boundary from response-stream entry through its
final chunk. Expiry cancels the in-flight request and closes the HTTP stream
instead of abandoning it behind a new watchdog thread. Known SDK clients
additionally disable invisible
retries (`max_retries=0` for the OpenAI/Anthropic clients, a single attempt
for Gemini), and models of one provider instance share one configured vendor
client. Connection tests keep their own shorter 30-second boundary and never
change the formal constant. There is no
user-editable timeout setting and no per-provider timeout table in this phase.

Provider-call lifecycle is recorded independently of the complete trace file in
`llm_call_events.jsonl`: each attempt emits `llm_call_started` before the
provider returns, then exactly one terminal event (`llm_call_succeeded`,
`llm_call_failed`, `llm_call_timed_out`, or `llm_call_cancelled`) under the
same `call_id`. Lifecycle fields are limited to `trace_id`, `call_id`, `task`,
`attempt`, `model`, `protocol`, start time, elapsed time, timeout, error code,
and transport attempts; they never carry prompts, outputs, API keys,
authorization material, or custom header values. The complete
`llm_traces.jsonl` keeps its one-record-per-call semantics and full I/O.

Provider-service request requirements are separate from wire protocols. The
OpenCode Go preset applies its `opencode_go` request profile on all of its
OpenAI Chat, OpenAI Responses, and Anthropic Messages model routes. It sends a
LoreLoop User-Agent and the active campaign ID as `x-opencode-session`. Custom
services at `opencode.ai` whose URL path contains a `go` segment use the same
profile. Without an active campaign, the header uses a process UUID. Each
connection test instead uses its own temporary UUID. Other provider presets
send no custom headers by default.

The Provider/model directory is read from models.dev (`GET
/api/player/model-presets`), normalized to provider rows of
`provider_id/provider_name/model_id/model_name/protocol/base_url/status`
on exactly the four protocols above; unknown npm packages, endpoints
with unresolved `${...}` templates, missing endpoints, and entries
needing unimplemented auth are skipped per model row, never guessed.
Per-model `provider.npm/api/shape` overrides win over the provider default
(e.g. OpenCode Go responses/messages models); `shape=responses/completions`
selects the corresponding OpenAI wire protocol.
Explicit refreshes try a 10s live refresh, then fall back to the last-good cache,
the shipped MIT-attributed trimmed snapshot (also bundled into the
desktop build), and finally an empty directory; refresh never modifies
user model configuration and the app never loads upstream npm packages.
Opening model settings reads the last-good local cache or shipped snapshot
without waiting for the network. Only `?refresh=1`, sent by the service-area
refresh button, requests upstream updates; the backend defaults to local reads.
Selecting a directory entry resolves (in the settings UI)
`preset_id + model_id` to that row's catalog `protocol/base_url/model_id`
and stores the resolved values together with the selection metadata
(`preset_id`, `model_id`) in `StoredModelConfig`; user-typed Protocol,
Base URL, or Model ID always wins and directory refreshes never rewrite
saved configs. `Custom` needs no directory entry and accepts any of the
four protocols with arbitrary Base URL and Model ID. Services without selection
metadata use Custom. Unknown or delisted
`preset_id` values are kept as-is and remain editable, testable, and
savable.

Saved model services are a set (format v3) with a stable `config_id`,
a display name, independent per-service protected API Key, and a single
`active_config_id`. Non-Custom services are unique by `preset_id`
(rejected at the atomic write boundary, including concurrent requests);
Custom allows multiple entries distinguished by `config_id`. Keys never
leak into public responses (only `has_api_key`), and a new service or an
edit that changes provider/endpoint must supply its own Key — editing
only a model reuses the stored Key. The store reads format v3 directly;
unreadable configurations retain their original file and report the cause.
The management surface (`/api/player/model-configs`, activate/delete) drives
service switching.
Explicit model setup opens the shared global Model Services page, where users
can add a service or edit one with a missing Key by its saved ID. Missing
configuration does not force setup on startup or prevent returning to the library. The
editor keeps Provider identity locked, including after connection tests; fresh
draft Provider changes clear the typed Key and update the service name. Key
hints distinguish retaining this service's Key from an endpoint/protocol change
that requires a new Key, and closing a dirty draft asks before discarding it.

The add editor shows a fixed search field, an independently scrolling list of
common Providers, an expand/collapse button for all remaining Providers, and
an always-visible Custom action while choosing a Provider. Typing searches all
remaining Providers directly. Connection fields and test/save actions stay
hidden until a Provider or Custom is explicitly selected; the hidden fields
are disabled and submission is guarded while choosing. New editors reset to
the common list and focus the search field. Editing
locks Provider identity. Custom needs no user-supplied name: its list label is
derived from the URL hostname (without credentials/query) and model, while
config_id keeps multiple entries separate. Existing name fields remain readable.

The model field is one editable ID input with optional suggestions. There is no
manual/list mode switch or confirmation checkbox. Keyboard highlight stays in
the input; Enter selects without submitting and Escape closes suggestions.
Protocol uses the shared custom select, including its Songti triangle and
selection mark; model suggestions and the input share the same theme font and
text size. Required/optional labels follow the creation form, with API Key
required only when a new key is actually needed. Model deletion and dirty-editor
leave use the shared confirmation dialog and await the user's decision.
Protocol and Base URL live in connection settings: Custom, incomplete targets
and manually changed targets are expanded, while complete preset connections
start collapsed with their protocol/address summary visible. A fresh catalog draft
without a model row requires an explicit protocol and address before testing;
Custom can explicitly use an SDK default address. Catalog refresh updates only
candidates, with editor-session checks on asynchronous UI updates. Key ownership
and activation follow the existing backend rules. Thinking remains an optional
advanced extension, available only on openai_chat.

`model_settings.js` owns the service list, editor drafts, connection tests,
catalog cache/request tokens, and editor sessions. `app.js` binds it once and
uses its open/busy and editor-leave entries; explicit callbacks check application
conflicts, refresh controls, and reload the active configuration. The single list
and editor live in the global page shell, reached from the library or reading
controls. The current service uses a filled region; remaining services use compact
rows. Connection fields, catalog suggestions and test results use the existing
editor logic. The form is width-limited, and its action row stays fixed to the
viewport bottom, including at the document end. Creation uses the same fixed
action-bar treatment: page-background color, inset buttons, clear secondary
actions and a shared prominent primary action. ResizeObserver records each bar
height to reserve content space and keep toast feedback above the controls. Model setup remains available in `needs_model`. Editing a service
only changes its private draft; `state.modelConfig` continues to represent the
server's active service. Failed list reads offer an explicit retry and are not
presented as an empty service list.

List loading, explicit catalog refresh, testing, saving, activation, and deletion
share one busy flag. Conflicting handlers and close/Escape entries check that
flag, while controls restore Provider identity and protocol restrictions after
completion. Missing-Key services can be edited but cannot be activated. Ordinary
catalog enhancement remains asynchronous, with request tokens and editor-session
checks preventing stale responses from changing a new draft.

Successful writes apply the returned list directly. Application state reloads
when activation changes or the active service is edited; saving/deleting an
inactive service keeps the current service. A failed write preserves the draft
and typed Key. If only the subsequent application reload fails, the successful
write remains visible and feedback distinguishes it from a failed save. A
persistent notice offers a read-only synchronization retry without repeating the
completed save or activation; successful synchronization clears it. The explicit
configure-and-continue callback runs after model writes and internal navigation
finish, so navigation locks cannot consume the continuation intent prematurely.

## 19. Player, Debug, and Operation Surfaces

The player entry module `app.js` assembles feature controllers and owns bootstrap,
cross-feature reload and recovery, page coordination, and shared action admission.
`reading_view.js` owns story rendering, dice details, paging, and the turn navigator.
`pending_scene.js` owns draft selection and editing, `turn_actions.js` owns
generation and its live stream, and `confirmation.js` owns confirmation and its
durable outcome lookup. `initialization.js` owns form stages, drafts, submission,
and initialization recovery. `campaign_settings.js` owns application-level rule and display
controls. `codex_profile.js` owns story highlights and profile popovers, including
evidence navigation through the reading controller. Native ES modules use
explicit callbacks for application coordination. The Windows spec collects the
player assets recursively.

`app_navigation.js` owns reading, library, creation, model-list and model-editor
views and their scroll/focus context, separately from the operation mode. The brand and Journey Library control use
guarded in-page navigation instead of reloading the document. Leaving reading
retains its DOM, unsent input, selected candidate and disclosures; returning does
not reload state or subscribe again. Scroll context is save-scoped and invalidated
when another save becomes active, together with the old unsent input. Dirty
editors use their existing leave protection, and conflicting writes or manual
refresh block navigation. Hidden reading surfaces and archive entrances are inert;
drawers/popovers close before switching, and focus returns to a visible control.

Cold startup lands in the Journey Library, including when no model service is
configured. An empty library returns an empty list and no active save. Model
configuration and the preset catalog are available before any campaign runtime
opens. The first successful create or import activates its save.
`journey_library.js` owns the single save list and create, import,
rename, copy, export and delete interactions through the existing save APIs.
The current journey has a prominent filled region; other journeys use compact
rows, and secondary management actions live in each journey's menu. Metadata
uses existing public save fields and never requests a generated story summary.
Player save responses retain the individual `save` result from lifecycle writes,
using the same public-field allow-list as the list. Create/import entry uses that
result ID, which may differ from the active save for an imported journey; server
paths remain excluded from both representations.
Selecting a journey enters reading or its saved initialization stage directly;
continuing the current journey does not switch saves again. Initialization drafts
load before installing the new player state, so a failed read is retried on entry.
New/import naming uses a main-content task page, while rename/delete use focused dialogs. Failed
writes preserve input; successful creation/import followed by a read failure
retries reading and entry without repeating the completed write. List failures
remain distinct from an empty library. Unconfigured users can manage saves;
explicit configure-and-continue resumes the selected journey after configuration.
The empty library links to the Presets page for both bundled and user presets.
It also offers blank-save creation and ZIP import and shows model setup when
needed. The library loads its own save list; the Presets page loads the
catalog. The blank-save naming form links to the same Presets page.
`/api/player/saves/create` accepts
an optional fixed `preset_id`: it imports a complete independent copy with a new
save ID. With an existing active save, the copy starts inactive. The normal
entry flow opens reading at its unconfirmed opening. An explicit duplicate name is rejected;
automatic preset names receive a numeric suffix. Listing does not create a save
or call a model. Model configuration and committed-write/read-failure retries
continue the same saved copy. Import naming does not display presets. Presets
have no special runtime mode after creation; normal edit, confirmation and
Undo/Redo behavior applies.
Journey Library, Current Journey and Model Services navigation sit together
immediately after the logo on the left, including while reading. Current Journey
reuses the active-save continuation path and is selected in reading or creation;
it is disabled without an active journey and preserves existing leave guards. The duplicate right-hand library
button is removed. Navigation hover/focus uses a low-contrast foreground tint across the header height; the
smaller model-status label sits below Model Services without adding horizontal
width, using success color when configured and warning color when unconfigured.
Navigation type and gaps are compact while preserving full labels. Narrow reading windows separate navigation and story actions
into two rows to preserve complete labels and usable action targets. The top
navigation is shared with the global model list and editor. Model
navigation records its reading/library/creation source: editor Back returns to
the list, while Escape can return to the source with its position and focus.
Global pages use the top navigation rather than duplicate header return buttons;
creation retains its bottom save-and-return action, and naming/import tasks
retain Cancel. Exiting the editor
checks unsaved changes, invalidates its session, closes suggestions and clears the
Key field. Ordinary saves and service activation remain on the model page; only
an explicit configure-and-continue intent enters the chosen journey. Leaving the
module cancels that intent. Deferred navigation callbacks restore scroll without
reclaiming focus from a newly focused editor input.

Initialization uses a single full creation page in the global shell rather than
a dialog. New and unfinished journeys enter the same stored stage. The initial
form groups world, protagonist and story expectations without forcing a wizard
page per group. Review hides the initial form behind a read-only summary and
focuses the editable public world conventions. Confirmed conventions remain
locked and offer only continuation of opening generation. Generation and
recovery show their actual stage and keep conflicting controls locked; no new
background-execution or cancellation behavior is introduced. Ability descriptions
use multiline fields, while draft capture and submit validation retain the
existing initialization contract.

Leaving creation saves the raw draft through the existing API, including before
entering model settings. Save failure keeps the page and input, exposes the cause
and allows retry without requiring a complete form. A model-module return
restores creation, while ordinary model changes stay on the model page. An
explicit generation request blocked by missing model configuration carries only
that continuation, returns to creation after successful configuration and resumes
it once; cancelling model navigation clears the continuation. Completed setup
moves the visible page to review from the top, and a completed opening moves an
already-visible creation page to reading with its pending opening, never directly
to confirmed history. Background recovery in the library consumes and saves
results without switching pages. Full creation uses existing draft/setup and
Operation helpers; editable presets remain a separate follow-up.

Generation and confirmation can continue while the library is visible. Errors
and outcome-verification actions use the same nodes on the visible page. Delayed
scroll, paging and observer callbacks cannot move the hidden page. Background
reloads do not open model or initialization editors; initialization recovery still
consumes its result and saves the stage without presenting the creation page in
the library. Explicit continue opens that saved stage. With no model configured, library refresh can update the save list.
Unsaved journey names and rename drafts block manual refresh. The refresh
uses the current save selected by the server. A visible creation page retains
its live form on a same-save refresh. A hidden creation page loads its saved draft.

The reading column is capped at 790px, leaving roughly 720px for scene prose
on a wide desktop. Confirmed turns use open prose with a fine separator;
pending and streaming scenes retain a light container and visible status.
Each turn starts with a right-aligned action bubble and its adjacent turn
number (or opening label). History and the active action share the same
rendering helper. Active navigation lands at the action group, and generation
and recovery reuse the selected turn/run identity rather than numbering each
candidate as a new turn. Unknown identities show a generation label.
Submitting an action, retrying a turn or opening, and requesting a feedback
rewrite scroll to the live action and progress as soon as they appear.

The default narrative size is 18px across the initial UI and reader-preferences
store. Existing valid preferences, including 16.5px, remain unchanged.
Prose highlights use inline underlines, theme-colored text for each highlight kind,
and a faint background that strengthens on hover or keyboard focus, without
changing prose spacing or typography. Highlights preserve profile access,
keyboard focus, and text selection. The desktop WebView enables text selection.
A click ending an active selection leaves the selected range intact. The fixed composer's gradient follows the
theme background; its measured height supplies reading bottom padding and
navigation clearance as the input expands.

NPC and Setting quick lookup share the archive's reading hierarchy: name,
labeled identity and faction fields (category beside a Setting name), a
plain-text summary, then details. Long identity text wraps
in its own field rather than being joined to the faction as a subtitle.
Summaries have a light surface without internal rules or invented quotation
marks. NPC location, traits, aliases, abilities, and appearance appear once;
appearance serves as the summary only when no recent-scene record exists.
Recent-scene links refer to the current profile's record, including from older
prose, and retain the existing paginated history jump. Quick lookup stays public
in both experience modes and is also used by in-scene participant buttons.

Desktop lookup floats near its trigger and remains draggable; narrow windows
use a modal. Long details scroll inside the lookup, leaving its header reachable.
Only the content region scrolls; the outer dialog does not reserve a second
scrollbar gutter. Text padding belongs to the scrolling content so the scrollbar
remains at the dialog edge rather than being inset with the text.
Close/Escape returns focus without scrolling to a connected trigger; a turn jump
closes obstructing archive drawers through their existing draft-discard guard
and then navigates, without returning focus to the old trigger.

All four archive categories share a fine outer card boundary, a compact neutral-tinted name row,
and space between cards. The name row's native button spans the available width
and explicitly says expand/collapse with an 18px arrow; editing is independent.
Identity, faction and the complete summary retain their layout, typography and
surface in both states. Expansion adds the remaining details, without restyling
or unclipping existing text. Interior fields use alignment and spacing; abilities
and appearance use section headings, and creator details have a weaker separator.
Existing editing controls, save/dirty handling,
and view permissions remain authoritative; creator-only material appears in a
separate details section and never in the public overview. All four panes have
a title/count and a close button that is disabled during record saving. The
shared record-card builder renders category-specific content within that shell.
Continuity exposes its kind/status and deadline before the full progress summary;
location, starting turn, related entities and a distinct premise remain in details.
Only active Continuity items keep their existing edit entry. Director Events expose
stage/deadline and macro intent, with actors, hooks, method, impacts and resolution
reason in read-only details. Neither summary adds quotation marks. Concluded and
cancelled Continuity items and resolved Events remain in named archive groups,
whose native buttons explicitly expand/collapse and preserve expansion state.
Category subtitles use
only fields present in the projection; the current records API does not provide
Setting kind, so the archive does not invent one to match the quick lookup.

An empty category retains its navigation entry, title, zero count and close button,
with a plain text empty-state title and a short explanation instead of an empty
card or a creation control. If only archived items exist, the active area says
there are no ongoing items, followed by the archive group; the count still includes
those archived records. This is distinct from a completely empty category.
Empty descriptions explain each category's contents. Event loading is separate
from a successful empty result: an unread/failed event list has no numeric count.
Loading and failure are shown in the pane and header; failures preserve the API's
diagnostic message and offer a retry. Only a successful empty response displays
zero and the normal empty-state description. Save/mode changes reset this event
read state, and obsolete request failures cannot replace a newer projection.
The initial save load refreshes rail counts without opening the archive.
Concurrent refresh requests coalesce, and any queued refresh deferred during
generation or confirmation runs when the player returns to idle or pending.

The records rail keeps the in-game Codex as the higher-priority entry with an
accent fill, stronger label and straight top/bottom rules, without a rounded
frame or shadow. Its open state accents the rules and fill and reverses the arrow,
independently of that permanent priority. Category buttons
are highlighted only while their corresponding archive pane is open; inactive
hover uses a neutral, straight-edged fill with top/bottom rules. Selected entries
keep that same geometry with accent colors. Both entry types expose their actual expanded state and
controlled drawer, with a shared themed keyboard focus ring. Full accessible
names include category counts even when narrow layouts hide the visible labels.
Desktop counts are quiet aligned numerals rather than notification badges;
zero counts are hidden on the rail while the archive header still shows zero.
The desktop rail keeps a stable width; narrow layouts retain the existing icon
buttons and use quieter positive-count badges without introducing short labels.

The in-game Codex uses labelled scene metadata rows, a compact protagonist
summary and a single grouped resource list. Only present characters with a
matching public profile are semantic buttons styled like inline story NPC
references (tinted text, subtle fill and underline); unmatched names and the
protagonist remain plain text. Populated inventory/asset groups use native disclosures, initially
open and preserving their current choice during in-page refreshes. Empty groups
show their count and a static explanation. Resource names wrap in full, zero
amounts and quantities stay visible, and unknown money is labelled unrecorded.
The drawer provides the sole scrolling region instead of a nested inventory
scroll area. Typography, controls and surfaces follow the reader theme.

The sepia and light themes use a uniform reading background. Shared surface,
raised and editor tokens keep the top bar, composer and Codex at or below the
reading background's brightness; separation comes from borders and restrained
tone differences. Their previous brighter surfaces and downward-darkening page
gradients competed with the prose. The dark theme's palette remains independent.

The system-control drawer groups journey/save controls, adjudication/generation,
reading/display and management entrances under visible headings. Names and short
explanations have separate lines; select and checkbox labels identify their actual
controls. Save creation/management use light text actions, while management
entrances use full-row buttons. Core Memory remains creator-only. The header
stays visible while a single body region scrolls. Select rows stack when the
body's available width is narrow, including resized drawers; other rows keep
switches aligned to the right. Controls follow the reader theme and retain their
existing save, busy and draft-protection behavior. Opening focuses the close
button; closing from within returns focus to the system-control entrance.

Mode switches have larger targets, while difficulty exposes three choices and
its current dice rule. Difficulty choices share the original setting value and
write endpoint, lock while saving and restore the last confirmed value on failure.
Font options preview the same font stacks used by the reader; theme options carry
small color samples. Save menus wrap full names and the closed control provides
its full value as a tooltip. Management entrances are full-row buttons. Menu and
trigger typography share normal weight and size, except for the explicit font
previews. Character triangles and selected stars are retained and use the fixed
Songti stack regardless of reader font. Public lookup dialogs bind dismissal
handlers synchronously when opened, so an immediate Escape restores focus.

The refresh-state button and F5/Ctrl+R check for recoverable operations and
otherwise use the standard player state load. A separate confirmation allows
the player to resume unfinished work. Same-save refresh preserves unsent
actions, the selected draft when it still exists, and the scroll offset within
the loaded story. Earlier history uses the regular paging controls.
Busy operations, unsaved edits, and uncertain confirmation outcomes guard
refresh. A completed refresh clears transient feedback from the error card.

Auxiliary surfaces follow the reading area's straight-edged, filled-region
language. Codex overviews, archive entries, saves, services and Core Memory use
filled bands with top/bottom rules instead of rounded four-sided cards. Archive
summaries sit directly in their parent region; internal hierarchy comes from
labels, spacing and lighter separators. Form fields and selection menus use
straight geometry, while action buttons retain their shared reading-area style.
Floating lookups retain the boundary and elevation needed to separate them from
the story. NPC, Continuity, Setting and Event entry titles share a 20px semibold
theme-accent style with slightly inset heading spacing, distinct from internal
fields. Left archive panels and inline lookup windows share a theme-specific
short edge shadow and a compact outer shadow. While the right workspace is open,
its backdrop covers the left navigation rail as well as the story; the existing
inert background prevents interaction with those covered entries.
Reading typography, theme brightness and interaction contracts remain
unchanged.

`management_workspace.js` keeps system controls and Core Memory in one right-hand
surface. Save management lives exclusively in the Journey Library and model
services use their single global list/editor. The control home retains entries
to those pages and a current model summary. Entering model services closes the
workspace; returning restores reading rather than opening the old drawer. Save
APIs, model configuration formats and archive formats are unchanged.

Management pages replace the control home rather than stacking dialogs. Back
returns to their parent with its scroll and focus. A single backdrop, fixed
navigation header and content-specific widths serve the workspace pages. The open workspace contains keyboard focus and makes the
reading background inert, restoring it when closed. Small screens use the full width for management. Only the
content region scrolls; Core Memory actions stay in the footer. Compact controls
retain their existing adjustable width; child pages use their task-specific
width. Core Memory guards prevent leaving during writes or silently losing
edited drafts; model pages enforce their corresponding guards in global
navigation. The original endpoints and save formats are unchanged.

The composer shares the 790px reading-width limit and keeps its padding and
line height stable through focus changes. Its visible label and help text
identify next-action input, feedback on a pending scene, or an opening that
must be confirmed first. The mode label follows the selected reader font. Focus and blur do not collapse a multi-line draft;
input sizing retains the existing 210px cap and scrolls longer content.

Scene endings place the original closing question immediately after the prose,
then a shared information strip for action resolutions and optional usage.
Both rows use aligned label/content columns with theme-based top, bottom, and
row separators; their labels, action text, usage, and details follow the selected
reader font while counts retain tabular numerals; narrow windows stack labels
above content. With no visible
rows, the strip has no visible frame or reserved height. Outcomes precede their
action descriptions in a shared 72px column. Outcome badges center their text
without wrapping, including the four-character partial-success label. Full mode
keeps that same result row and places three compact detail rows under the action:
single/two/three-die selection with numbered chips and the adopted value,
semantic positive/negative modifier tags, and arithmetic with the final value
emphasized. Long modifier reasons wrap within their tag. Existing roll selection
and final values are retained, without a duplicate outcome or nested cards. Missing modifier
records are described without suggesting a reroll just to inspect them.

Pending versions and the confirmation/edit/rewrite/discard groups share a
bottom toolbar on desktop and wrap by group on narrow windows. Existing action
admission, editor save/cancel, and confirmation progress remain in force. The
rewrite list opens explicitly by button, closes on Escape or focus leaving the
group, and stays closed while disabled; Escape returns focus to its trigger.

The usage row contains a native details control, collapsed to a total and an
expand link by default. Missing input/output counts produce an incomplete-record
label rather than a misleading total. Expanded generation/confirmation counts,
cache figures, and named call-detail links stay in the content column. The
application-level visibility preference hides or shows usage in place. Dice
display changes replace only resolution rows, preserving narrative and editor
DOM, the selected version, expanded usage, and the visible narrative anchor;
request failures restore the native and custom-select display. Call-detail
popovers identify the stage through an accessible name, omit a visible heading,
and use compact rows with the existing text-button style for close; close or
Escape returns focus to the invoking link. Usage collection and persistence remain owned by the existing
controller/runtime.

Generation progress also follows the dice-display preference: hidden mode uses
neutral phase labels, outcome mode shows the emitted outcomes without dice,
and full mode may show the public dice values. Multiple emitted judgments are
listed together rather than presenting the first outcome as the whole turn.
These are generation progress reports, not confirmed history.

Suggested directions appear after confirmed reading content as an open two-column
list, switching to one column below 640px. Items use spacing and fine row
separators instead of individually framed or clickable cards. Two-column lists
with multiple items have a fine center divider split by row, leaving the same
14px clearance around horizontal separators as around the center gap. The
center divider is hidden in the single-column layout. The list shares
the information strip's soft theme background and top/bottom separators, with
12px/14px internal padding; items have no separate fill, radius, or shadow.
The direction type remains above the action text; frontend `directionType` and
`suggestion-type` names clarify its purpose while the existing `level` data field
is retained. Explicit benefit/risk labels and all suggestion text follow the
reader font, with original projected wording kept intact.

Only each item's named text button fills the main input. It reads “填入行动”
for an empty input and “替换输入” when text is present, focuses the input, and
reuses the existing undo-preserving text replacement. It never submits an action
by itself. Button state and handler share the existing main-input admission
rules plus the requirement that no scene is pending; writes and other busy
operations therefore cannot replace a draft through this entry. Pending scenes
hide the module, and valid zero/fewer-than-four projections remain zero/fewer
items rather than adding filler suggestions.

Disabled controls share visual feedback in `styles.css`: buttons use 0.55
opacity, text inputs/selects use 0.7, and disabled controls drop action shadows
and use a not-allowed cursor. Hidden checkbox switches dim their visible track
instead of revealing the input. These rules also match descendants disabled by
a fieldset; initialization no longer dims the entire fieldset a second time.
Button hover/press and form focus emphasis apply only to enabled controls.
The rewrite menu stays closed while its trigger is disabled. Existing native
disabled states, custom-select synchronization, and action admission still own
whether an operation can execute.

Initialization serializes setup generation, regeneration, opening submission,
recovery subscriptions, and closing draft saves with one local operation marker.
Conflicting actions and fields stay locked through result-draft saving and stream
completion; native and custom selects share the same disabled state. Closing and
Escape wait for the current operation; an idle close saves the raw draft first.
After a failure, controls follow the current stage, keeping committed setup
read-only. A draft-save failure before setup or opening submission preserves the current
form and unlocks retry without querying operation recovery, since no operation
has been submitted. Interrupted or unverified operations
stay recoverable across a page reload. The player polls operation status and
saves recovered campaign setup results into the initialization draft before
acknowledging the operation.

Operation changes pass through `app.js::setOperationMode`, which updates the
DOM-free state setter and refreshes controls. Pending-card controls and confirmation
progress update in place, preserving the scene editor and its unsaved text.
`renderPending` still rebuilds content when scene data or the selected variant
changes. `confirmation.js` uses the same state callback while retaining outcome
verification and recovery. This separates control updates from content replacement
so feature changes do not erase drafts merely by changing operation status.

The DOM-free `state.js` helpers `canChangePlayerState`, `canUsePending`, and
`canSubmitPlayerInput` supply shared action conditions to controls and handlers.
`app.js` adds current editor and write ownership through `playerActionContext`.
Generation, confirmation, save changes, and pending-text writes block conflicting
actions through their actual request lifetime; displaying or dismissing an error
does not release an unfinished request. Short writes release ownership after the
updated save projection is installed, before target-save recovery starts. A save
change loads its own projection rather than reusing the previous save's cache.

An open scene editor must be saved or cancelled before confirming, selecting
another candidate scene, or rewriting. Saving locks the editor and conflicting
save changes; failure keeps the same text and editor. A save switch still asks
before abandoning an unsaved edit and replaces it only after success. Control
refreshes and same-target reloads retain the live editor. Actions awaiting a
confirmation dialog recheck the active save and candidate scene before writing.

`confirmation.js` checks application admission before a new confirmation and
shares the unresolved save/turn identity with the state projection. Unknown or
in-progress confirmation results block further writes and save changes across
all candidates in that save; the outcome verification control stays available.
Successful confirmation or recovery clears the unresolved identity. The existing
confirmed-result handling remains authoritative when a later refresh fails.

The player surface provides:

- initialization;
- generation, reroll, rephrase, feedback rewrite, scene editing, confirmation,
  and pending-scene discard;
- paginated confirmed history, NPC highlights, Action Preview, dice
  visibility, and token usage;
- save create/switch/rename/delete, ZIP import/export, and Undo/Redo;
- clickable public NPC/Setting highlights in current and historical prose;
- a live Records drawer for Continuity, NPC Profiles, World Settings, and (in
  creator mode) a read-only Director Event browser.

While an opening awaits confirmation, the main input and submit button are
disabled and prompt the player to confirm or regenerate the opening. The submit
handler also rejects opening feedback before consuming input, preserving existing
text through button and keyboard entry points. For an ordinary pending turn,
the main input submits feedback rewrite; without a pending turn, idle input
submits a new player action.

The HTTP player API currently uses explicit allow-list projections. Local desktop
error feedback may expose the diagnostic log location or a file location needed
for troubleshooting; credentials and undisclosed story material remain private.
Highlights contain only public NPC/Setting fields. Player and creator modes
are experience choices controlled by the same local owner. Model inputs and
generated narrative follow the domain's information disclosure rules.

Experience mode is the surface switch, toggled from the settings drawer in both
modes. The interface uses `general` for player mode and `advanced` for creator
mode, and sends that view explicitly when loading or editing records. The HTTP
API accepts the requested view, defaulting to `general`, and validates the
view and editable fields. The shared Director generation/confirmation quality
flow runs in both modes:

- general lists NPCs with a recorded appearance and Settings with
  `hit_count>0`; it exposes editable NPC public content including aliases, and
  Setting `name/aliases/summary/public_facts`;
- advanced lists all NPCs and Settings, additionally exposing editable NPC
  motivation/secret/behavior/note fields and Setting `hidden_facts`;
- the `last_scene_summary`/`last_scene_turn` pair is a program + evidence driven
  derived record: it is projected read-only in both views (records drawer and
  clickable NPC highlight card) and is never editable — ordinary field edits
  cannot clear or rewrite it, and submitting either key is rejected;
- Continuity is identical in both views. Both premise and lifecycle state are
  displayed, but only active items may edit `subject/entities/location`;
  premise, current state, status, kind, deadline, evidence, and turn metadata
  remain program-owned;
- NPC/Setting IDs, provenance, counters, timestamps, lifecycle fields, source
  links, and disclosure level are never editable. NPC name conflicts are checked
  against canonical names and aliases before save.

Token usage is a normal, reader-controlled surface in both modes: the
projection always carries `token_usage` on confirmed history turns and pending
variants, and an application-level `show_token_usage` preference stored in the
local reader-preferences file decides whether the pipeline/token footers are
displayed. A pipeline with calls but no reported counts shows “模型服务未返回用量”
and keeps its module details. Cache reads, cache creation and hit rate are
included in live usage events and retained in the per-call details. The display
preference is application-level. Model-service
configuration is infrastructure and is likewise available in both modes. The
player UI hides creator-only surfaces (`data-creator-only` elements: the Event
tab and the Core Memory editor) via a `body[data-ui-mode="player"]` rule.

The local owner can use two dedicated endpoints, exposed by the creator interface:

- `GET /api/player/events` lists all Director Events with full detail (role,
  stage, subject/intent/method, hook pool, actors, impacts, deadline, turn
  stamps). It is a browse-only projection; Events remain Director-owned.
- `GET`/`POST /api/player/core-memory` read and replace the Core Memory item
  list. Each item is validated against the `CoreMemoryItem` schema; newly added
  items are always marked `source="player"` with a server-generated ID, while
  existing items keep their original source so campaign-setup provenance is
  never rewritten.

The records drawer reads on open and refreshes after player saves and
confirmations. While the drawer is open and maintenance is still running, it
checks every ten seconds when no editor or player operation is active. The
editor compares the controls in open record forms to their original values,
including disabled controls during a save. In-flight responses preserve open
editors. Closing or changing views prompts before discarding dirty edits.

`core_memory_editor.js` owns the Core Memory draft, DOM, loading, saving and
unsaved-change guard. `app.js` binds and opens it, supplies action admission,
and includes its busy state in `playerActionContext`. The shared management
workspace owns Back, Escape and closing, consulting the editor before leaving. Uninitialized memory
shows an explanation and an empty, non-writable editor. Saving locks its inputs,
add/delete actions, and closing until completion; failures keep the draft and
successful saves apply the returned items without a second read.

`records.js` owns the archive drawer, polling, dirty-state tracking, and record
projection. `record_card.js` binds individual record displays and editors.
Record saves and experience-mode changes share a local busy state that locks
editing controls and rejects conflicting close, category, and save changes.
Writes use the shared player action admission, preventing overlap with generation
or confirmation. Failure restores editable controls and retains the draft;
disabled fields still participate in dirty detection. Reading and expanding
record cards remain available during a save.

Cost-and-quality controls live in a dedicated settings-drawer section with one
independent switch per capability. Each switch shows a compact one-line hint in
the drawer; a per-switch "ⓘ" button opens a shared popover with the full impact
text:

- Canon post-validation (`canon_validation_enabled`, application-level, default off):
  gating the confirmation tail of generation/rephrase/feedback rewrites. The
  full note explains that disabling it can produce content that conflicts with
  the established world or facts while saving tokens.
- Token usage display (`show_token_usage`, application-level reader preference):
  display-only; the note states it has no effect on generation quality or
  actual cost.
- One-click confirmation (`one_click_confirm`): see below.

Essential NPC/Setting continuity maintenance runs inline in the confirmation
pipeline and has no toggle; it can never be disabled. Budgeting, monetary
estimation, and a model price table are not part of this surface.

One-click confirmation is an opt-in, application-level reader preference
(`one_click_confirm`, default off) surfaced as a toggle whose "ⓘ" popover
carries the risk note (Token consumption, LLM randomness on prose quality,
results entering the confirmation flow directly). When enabled, only the
*user-input generation* path
auto-confirms the default candidate (the latest variant) through the ordinary
`/api/player/confirm` operation after a successful generation — it never fires
for opening generation, rephrase, reroll, feedback rewrite, cancellation, or
generation failure. Recovery may resume an interrupted ordinary user-input
generation; if that resume successfully produces its pending scene, the same
one-click policy runs once after recovery. Initialization, confirmation, and
non-generation recovery never trigger it. A failed auto-confirmation falls
back to the full pending card (multi-version selection and manual editing), so
recovery, retry, and rollback remain available; confirmed turns stay undoable.

The local application keeps difficulty, dice display, character limit, canon
validation and experience mode in `campaign_settings.json` in its configuration
directory. New, switched, copied, and imported campaigns use these settings.
Undo and Redo preserve application preferences. Export excludes legacy
`settings.json`, and import accepts older ZIPs while skipping that file.
Global rule edits can be saved during save management. Malformed rules fall back
to product defaults and the next settings edit replaces the malformed file.
Read I/O failures fall back to defaults with a diagnostic. A save attempt
preserves a file it cannot read.

A new generation takes one immutable snapshot of the current difficulty, dice
display, character limit, canon validation switch, and experience mode. Explicit
difficulty and character limits on the request take precedence. Pending turns
and openings store the snapshot in their journal. Rerolls, rephrases, feedback
rewrites, opening rewrites, and confirmation retries inherit the selected
variant’s rules, including after a restart. Legacy journals use their recorded
fields and product defaults for missing rules. Dice display and records
visibility still follow the current UI settings. Saving a known setting
preserves unrelated keys in `campaign_settings.json`. The settings drawer disables
difficulty and canon validation while an opening or ordinary scene awaits
confirmation. Dice display, experience mode and reading preferences remain
editable during pending review.

Generation, confirmation, initialization and summary maintenance share one
OperationManager. Save tasks reserve the runtime separately. Before a new
confirmation, only prior summary maintenance is drained. The default SSE buffer
retains the most recent 100 events per operation. A player operation remains
recoverable until consumed, replaced by a newer result in the same flow, or
evicted from bounded history. Committing a draft retires recovery entries for
its group. The player consumes live SSE for new requests and polls operation
detail on reconnect. It loads durable state at completion and resolves
confirmation uncertainty through the saved confirmation outcome. The player
shell is loaded from the server. Uncaught window errors can be reported to
the local diagnostic endpoint. A timed-out operation ends with code `timeout` and a player message naming the
operation ("生成剧情…"/"确认回合…") plus the 120-second boundary; it never
offers the model-settings action and never confuses archive reads, model
calls, or local connection errors. Completion progress labels describe the
next phase once a step finishes (e.g. after `scene_facts_done` the UI shows
the world-state update phase, after `scene_summarized` the parallel tail
phase). The confirmation second wave runs three nodes concurrently, so the UI
tracks their completions and always names what is still pending instead of
leaving a stale sibling label on screen. After
confirmation, the already-saved per-turn summary is maintained asynchronously.
At 13 active level-one summaries, maintenance condenses the oldest 10 and
keeps the newest three available for detailed recall alongside the recent
verbatim scene. Each higher level can condense into the next once it has 10
active summaries. Maintenance failure is diagnostic and does not undo the
confirmed turn. The debug surface additionally exposes
graph-step payloads, trace inputs/outputs, Context search/evidence, Continuity
lifecycle operations, state changes, maintenance jobs, pending variants, and all
Director/Setting stores. The retrieval debug card shows both relation
channels' retrieval funnels: matched/archived Continuity counts, valid/stale/
invalid/degraded links, and candidates/hits for both the Continuity and NPC
field-history bridges; these counts are diagnostic only and never reach the
player surface or the LLM payload.

Runtime errors at HTTP/SSE boundaries and failed Operations are written through
`DiagnosticLogger`, with a diagnostic ID and the actual local log location in
user feedback. A temporary-directory log is attempted when the preferred log
fails; if both fail, feedback explicitly says the record was not saved. No
console is required. The error card offers text copy without uploading logs.
Diagnostic messages and tracebacks redact configured API keys, known environment
secrets, and common credential forms. Operation failure projections preserve the
same safe cause and diagnostic location across SSE and operation queries.
The player error card appends provider-specific action guidance separately from
the backend cause, including during confirmation-result checks. It uses the
frontend cause only when the backend message is absent, and does not append
guidance already present in that message.

Important skipped/degraded capabilities produce safe `runtime_notice` events.
Notices do not replace an Operation's current workflow step.
Only approved warning codes are translated to public messages. Player feedback
excludes raw model warning text, evidence, and Director material. The player
error card shows the latest live notice as dismissible feedback while the
operation continues. Readers at the bottom can see the new card immediately.
An operation error or confirmation recovery takes priority. Player state and
records do not store or replay notices. Maintenance failures preserve the
completed confirmation outcome.

## 20. Existing Verification Tools

Choose from the available checks according to the affected behavior and risk:

```bash
python3 -m compileall -q app
node --check app/debug_static/app.js
node --check app/player_static/app.js
UV_CACHE_DIR=/tmp/uv-cache PYTHONPATH=. uv run pytest -q
PYTHONPATH=. uv run python scripts/benchmark_context_retrieval.py --check
PYTHONPATH=. uv run python scripts/benchmark_npc_baseline.py --check
```

The Context History benchmark checker reports differences against
`benchmarks/context_retrieval/baseline.json` and checks per-case must/weighted
recall, forbidden evidence and domain invariant regressions (38 cases, benchmark
version 3,
must recall `42/42`, weighted recall `135/137`, and zero forbidden evidence or
invariant violations). The NPC pipeline benchmark uses the same per-case
quality-regression policy and reports other differences against
`benchmarks/npc_baseline/baseline_batch.json` (25 cases, weighted `285/291`,
20 logical calls). `baseline.json` records the SHA-256 of `cases.json`. These
figures are recorded checkpoints for the existing tools. Choose comparisons
according to the behavior being checked; hash-seed reruns can investigate
ordering drift.

The test suite currently covers generation/confirmation, domain evidence and
disclosure rules, retrieval, NPC/Director/Setting behavior, persistence, recovery,
current-format file handling, model adapters, and frontend behavior. Test updates
follow the product behavior and interfaces served by the implementation.

Tests that use the default save request the function-scoped `campaign_runtime`
fixture, directly or through a service fixture. It reconfigures the shared runtime
to an isolated directory and closes it after use. Pure functions and independent
stores run with their own dependencies; collection-time data-root isolation keeps
runtime imports away from personal saves. Pending items entering persistence use
the same schema-backed objects as generation, so persistence failures propagate
through the ordinary save path.

Compiled graph builders use `functools.cache`, keyed by their actual structural
arguments, including the canon-validation switch. Test replacements of cached
nodes require explicit cache clearing. Generation-prefix content and confirmation
retry caches retain their separate lifecycles. Frontend checks import actual
modules for data conversion, draft preservation and confirmation outcomes.
Confirmation checks cover unknown results preventing resubmission and successful
saves surviving a later refresh failure. Packaging checks derive
application metadata from `APP_VERSION` and check the actual action references.

Tests are grouped by the owning domain: NPC selection and NPC update feedback
live with NPC tests; retrieval benchmarks own ranking comparisons. Graph tests
check usable pending results, authoritative outcomes and saved initialization,
while related cases share their input construction. Ordinary model assignment
and framework-default checks are omitted. Original accepted prose and protected
fields are still compared exactly where their content is the contract.

Verification of infrastructure changes focuses on preserved player behavior:
generation leaves editable pending content; confirmation accepts the selected
text; saved progress reopens; normal Undo/Redo works; actual input/file failures
are explained. Relevant domain tests and existing retrieval/NPC benchmarks can
check that business behavior is preserved. Review snapshot differences for
their effect on product behavior. Infrastructure changes preserve retrieval,
domain evidence rules, and narrative capabilities.

## 21. Failure Policy

This section describes the current failure handling of LLM-dependent modules.
Module-specific fallback values belong to their domains. Schema layers, attempt
bookkeeping, warning identifiers, and test registries describe how the current
code handles results. Changes preserve domain validation and accepted player
content.

Core principles:

- player content has priority over derived-state completeness: an auxiliary
  LLM module failure must not prevent the player from confirming already
  accepted prose;
- user cancellation and integrity failures may abort; Provider timeouts follow
  the LLM failure policy and degrade; process-crash recovery is governed by
  the recovery mechanisms described elsewhere;
- rollback protects state consistency and never negates player-confirmed
  content;
- a generation main model with no output does not fabricate prose; the system
  preserves player input and offers an actionable path instead;
- after retries are exhausted, soft-truncating free-text fields is preferred
  over dropping the field entirely. Length contracts use three levels per
  field: Prompt Limit H (the quality target shown in the prompt schema),
  Accept Limit A (the first-attempt receive bound — output within `(H, A]` is
  accepted without any length retry), and Salvage Limit S (soft_text only:
  the final keep bound after retries are exhausted; output above S is
  truncated with a `*_truncated` warning). Invariant `H <= A <= S`.
  `strict_name/strict_label` fields have no truncation (no effective S):
  first attempt above A triggers the single feedback retry; a second attempt
  still above A drops the containing item or applies a module-legal fallback.
  identifier/reference/enum fields get no buffer and no truncation and keep
  exact-value validation. The current gateway wire schema exposes strings up to
  at least S (or leaves them unbounded) to `output_validator` so the
  domain layer can classify by attempt; the prompt schema displays H. The
  test-side registry `app/tests/test_llm_length_policy.py` records every
  constrained field as `task + field path + kind + H/A/S` and fails when a
  new constrained field lacks classification.

Processing decisions (not exception types):

- `no_effect`: the failure has no state impact; continue. A warning is
  recorded only when an abnormal item is actually ignored, not for normal
  short-circuits (empty input, no roll needed, no atomic actions).
- `correctable`: the output/evidence/semantics can be corrected; retry once
  with feedback.
- `degradable`: the module returns its legal fallback value.
- `integrity`: storage/transaction/program invariant failure; abort and
  rollback while preserving Pending.

Base policy:

```text
first attempt
  -> no_effect      -> continue (warning only if an abnormal item was ignored)
  -> correctable    -> retry with feedback once
                        -> second failure -> degrade
  -> degradable     -> degrade
  -> integrity      -> abort and rollback, preserve Pending
```

Permanent Provider errors are not a processing decision: the Provider
classifier decides “do not retry”, and the module then chooses `degradable`.
Provider timeouts are likewise never retried by the Gateway itself: one
120-second logical call ends as a timeout, while output parse/validation
feedback retries keep their existing contract. A correctable failure is
granted at most one feedback retry; nested retry
stacks are avoided before module migration is complete. This is the Gateway
default (`max_retries=1`), not a global hard limit; the generation H1–H7 call
paths do not override it, so they run at most two model calls per task.

### Scene Facts (Module A)

- `SceneFactSet` carries `degraded` and `degraded_reasons`; normal extraction
  is `degraded=false`, any salvage/fallback result is `degraded=true` with the
  affected component reasons recorded.
- Scene Facts uses a loose top-level container plus component validation:
  - `facts` and `npc_mentions` are validated separately;
  - missing/extra top-level fields, empty `scene_focus`, or more than 12
    `facts` / `npc_mentions` are correctable and enter the one feedback retry;
  - invalid evidence references are reported as correctable, not silently
    removed.
- After the single feedback retry is exhausted:
  - if only `npc_mentions` failed, keep valid `facts` and drop `npc_mentions`;
  - if `facts` failed, keep only `npc_mentions` with valid paragraph evidence
    and strip all fact references;
  - if no usable component remains, return an empty degraded `SceneFactSet`.
- Salvage uses components from one validation attempt only; it never merges
  components across attempts.
- Provider failures, unparseable output, and final validation failure degrade
  through the same rules. Other exceptions are integrity failures.
- Input invariants: non-empty `scene_text` requires `scene_paragraphs`, and
  `scene_paragraphs` document IDs must be unique.
- Downstream conditional inputs:
  - StateUpdater always receives `paragraph_texts` and its operations and
    frame may cite `evidence_paragraph_ids` instead of `evidence_fact_ids`;
  - ActionPreview receives `scene_text` only when `SceneFactSet.facts` is
    empty;
  - the StateUpdater prompt treats confirmed paragraph prose as the primary
    source and Scene Facts as auxiliary reference; other consumers treat
    Scene Facts and fallback paragraph/scene text as equal authoritative
    sources when facts are empty.

### StateUpdater (Module B)

- StateUpdater always receives the full ID-tagged `paragraph_texts` of the
  confirmed turn as primary observation material; `scene_facts_json` stays as
  auxiliary compressed reference and never gates the paragraph input.
- The prompt schema (`StateResolutionOutput`) exposes visible status, inventory,
  money, and fixed asset additions and removals. The Gateway receives
  `StateResolutionOutputLoose` (`decision` + raw `frame` + `operations`).
  The frame is parsed into `FinalSceneFrame`
  (`final_location`, `day_offset >= 0`, `final_phase`,
  `active_present_npcs`, `departed_npcs`, evidence IDs); operations are parsed
  per item into `StateOperation`. Location, participant, and clock operations
  emitted by the model are dropped with `state_update_operation_compiled_by_frame`
  because the engine compiles them from the frame. Retired temporary asset
  operations are dropped with `state_update_operation_retired`. Both warnings
  allow valid operations in the same response to proceed without a retry.
- Evidence tolerance is strip-first and never retried: unknown fact/paragraph
  IDs are removed with a warning, and a frame or operation left without valid
  evidence is ignored (`frame_ignored_no_evidence` /
  `state_update_operation_dropped`). Structural/schema problems (missing type,
  duplicate `operation_id`, unexpected top-level fields, malformed frame)
  still trigger the Gateway's single feedback correction (at most two model
  calls).
- After retries are exhausted, the updater salvages one attempt only:
  prefer the latest attempt with valid operations, otherwise the latest
  attempt with a valid frame, otherwise keep the previous `CurrentState`.
- The deterministic diff engine (`compile_frame_operations`) compiles the
  frame into auditable atomic operations inside the final `StateChangeSet`:
  relocation emits `location_change`; the relocation eviction guard removes
  every previous participant absent from `active_present_npcs`;
  `departed_npcs` remove explicitly departed participants; new entries of
  `active_present_npcs` emit `participant_add`. Names are normalized through
  the NPC alias map, the player is never added or removed, presence wins over
  a conflicting departure, and alias variants deduplicate to one canonical
  add.
- `calculate_phase_advance(current_phase, day_offset, target_phase)` resolves
  the clock step count by table lookup over the seven-phase ring instead of
  trusting model arithmetic; inputs that cannot form a non-negative advance
  leave the clock unchanged with a `frame_time_ignored` warning.
- No-op operations (absent participant removal, unchanged location or visible
  status, etc.) remain skipped with a warning and never retried. Provider
  failures and exhausted validation/parse failures degrade; user cancellation
  and integrity failures (including final `CurrentState` validation)
  propagate.

### Scene Summary (Module C)

- `SceneSummarizer` keeps the prompt schema strict (`content` max 300 for turn
  summaries, 400 for condensation) while the Gateway validation schema allows
  up to 150% (450/600) so over-limit content can be salvaged.
- `output_validator` uses `on_attempt_start` to save each attempt's usable
  candidate (non-empty after trimming and within 150%).
  - first attempt above the hard limit triggers the normal feedback retry;
  - second attempt above the hard limit but within 150% is accepted and kept as
    is;
  - second attempt above 150% is truncated to 150%.
- After retries are exhausted, candidates are chosen second-first, then first,
  then:
  - `summarize_turn` returns a deterministic placeholder;
  - `condense` returns `None`; maintenance call sites do not save or mark
    sources condensed, leaving them active for a later retry.
- `SceneSummarizer.last_warnings` reports `scene_summary_truncated`,
  `scene_summary_fallback`, and `scene_summary_condense_skipped`; confirmation
  and maintenance nodes emit these as diagnostics.
- Blank scene text skips the LLM and returns a deterministic no-content
  summary. Empty `source_summaries` for condensation remains an integrity
  failure.
- Only LLM parse/validation/provider failures degrade; cancellation and
  integrity failures propagate.

### NPC Update (Module D)

- `NPCBatchUpdate` is a loose wire envelope: extra top-level fields are allowed
  and the 256-entry cap is enforced inside `output_validator`, so a bad
  top-level shape does not discard valid entries.
- `NPCBatchUpdater.process` uses `output_validator` + `on_attempt_start` to
  call `parse_batch_updates` per attempt and save each attempt's valid entries
  and warnings.
- Correctable failures (invalid entries/fields, missing required
  `scene_summary`, top-level extras, over-limit) trigger one feedback retry;
  the validator also checks that every expected appeared NPC produced a
  `scene_summary`. After retries are exhausted, the second attempt's usable
  subset is preferred, then the first attempt's, then an empty batch with
  `npc_batch_fallback`; an entry is usable only when it belongs to an expected
  appeared NPC and has a scene summary or at least one stable change.
- Provider/parse/output-validation failures at the LLM boundary return an
  empty batch with `npc_batch_fallback`; deterministic alias acceptance,
  CurrentState→NPC sync, mention hits, and new NPC candidates still run.
- Soft truncation: `scene_summary` hard 160 / soft 240,
  `change_basis` hard 80 / soft 120. First attempt enforces hard limits;
  second attempt keeps up to soft limits and truncates only above them.
- Persistent limits for `last_scene_summary` and `change_basis` were raised to
  the soft limits (240/120) to match accepted values.
- Existing per-entry/per-field salvage remains unchanged for non-length
  errors.

### Continuity (Module E)

- `ContinuityProjector` keeps the prompt schema strict (hard limits) while the
  Gateway uses a loose top-level array (`RootModel[list[Any]]`) and
  `output_validator` parses each operation.
- Per-operation schema/evidence errors, references to non-active `item_id`, and
  multiple operations for the same `item_id` are correctable on the first
  attempt; on the second attempt the conflicting operations are dropped while
  unrelated valid operations are kept.
- After retries are exhausted, the second attempt's valid operations are
  preferred, then the first attempt's, then an empty projection with
  `continuity_fallback`.
- Free-text fields use soft limits internally and persist with soft limits:
  `premise` 240/360, `state_delta` 240/360, `new_current_state` 800/1200,
  `reason` 160/240, `subject` 80/120. Hard display schema remains for the
  prompt. `evidence_basis_primary` was raised to accommodate
  `state_delta + reason`.
- `ContinuityProjector.last_warnings` reports `continuity_fallback`,
  `continuity_operation_dropped`, and `continuity_truncated`;
  `continuity_project_node` emits them as diagnostics. When both attempts have
  no usable operations, the last attempt's warnings are preserved and
  `continuity_fallback` is appended.
- Free-text fields are stripped before parsing/truncation so pure-whitespace
  values fail validation naturally.
- No confirmed scene paragraphs skips the LLM and returns an empty projection.

### Action Preview (Module F)

- Three-layer schema:
  - Gateway: `ActionPreviewResultLoose(previews: list[Any])`, extra allowed;
  - prompt: `ActionPreviewResultDisplay` with exactly 4 unique labels;
  - internal `ActionPreviewResult`: 0–4 unique previews.
- `ActionPreviewAgent` uses `output_validator` + `on_attempt_start`; schema
  errors, duplicate labels, or count != 4 trigger feedback retry on every
  attempt; the second attempt drops invalid/duplicate/over-cap previews and
  keeps valid unique previews up to 4.
- Text fields are trimmed before parsing; pure whitespace is correctable.
- Extra fields inside a preview are preserved before validation so Pydantic
  rejects them; they are not silently removed.
- After retries, the second attempt's valid previews are preferred, then the
  first attempt's, then an empty result with `action_preview_fallback`; last
  attempt warnings are preserved when nothing is usable.
- Top-level extra fields are reported but do not discard valid previews.
- `ActionPreviewAgent.last_warnings` reports `action_preview_fallback`,
  `action_preview_dropped`, `action_preview_count`, and
  `action_preview_top_level`; `action_preview_node` emits diagnostics only when
  computed.

### Director (Module G)

- `DirectorAgent` uses the same per-request salvage strategy for generation and
  confirmation: loose Gateway container, strict prompt schema, `output_validator`
  reuses `DirectorSkillService` for validation, and conflicts keep earlier
  requests in original order.
- First attempt with invalid/conflicting requests triggers feedback retry;
  second attempt drops invalid/conflicting requests and keeps valid unique
  requests. If nothing remains, returns an empty decision batch with
  `director_decision_fallback`.
- Missing/invalid or over-500-character `reasoning` uses a fixed fallback and
  does not discard valid requests.
- `DirectorConfirmationExecutor` returns immediately for empty decisions
  (no skill execution and no Director mutation batch).
- Decision LLM, Setting/NPC creation LLM, Event fact-update LLM, and pre-write preprocessing failures
  discard the mutation plan and return empty executions with
  `director_execution_fallback`. Mutation-plan validation, canonical DB write,
  outer transaction commit/rollback, and runtime recovery failures propagate.
- `director_event_expiry_node` calls the expiry reviewer only for
  due Events. Parse/validation failures skip that batch and emit
  `director_event_review_fallback`; deterministic Hook consumption and hidden
  expiry remain independent. Workflow/domain `ValueError`s propagate as
  integrity failures. Fact-update validation checks invalidation IDs against
  the target Event's active facts before adding anything to the mutation plan.
- Diagnostics are aggregated by `DirectorConfirmationExecutor` and emitted once
  by the node; `DirectorGenerationExecutor` also aggregates generation warnings
  and its node emits them into diagnostics.

### Generation: Context retrieval (H1)

- `ContextFactsService` produces a deterministic `RetrievedContext` without a
  model call. Blank player input skips retrieval and produces an empty payload.
- Retrieval and NPC selection failures propagate. Missing and stale individual
  Continuity sources emit diagnostics and are omitted.
- New prefixes persist structured context and the verbatim window. A legacy
  prefix containing only transcribed facts is ineligible for generation
  reuse. Legacy pending drafts keep their prose, rulings and staged materials.
  Rephrase and feedback rewrite rebuild retrieval after checking the pending
  draft’s confirmed state.

### Generation: Action Parser (H2)

- Each atomic action represents a unit that can be judged independently. The
  prompt groups setup and dialogue that serve the same immediate goal in one
  action, preserving those details in the action text and method. Distinct
  targets and steps with independent outcomes remain separate actions.
- The displayed contract requires `input_status` after `analysis`. Old saved
  `ActionParseResult` objects default to `valid`. The loose gateway container
  defers item validation to the parser so malformed optional data cannot
  override an explicit `off_topic` or `meta_or_injection` classification.
- For either warning status, silently filter malformed actions, topics and
  hidden event references without retrying. A warning with no usable action
  allows editing only. The model cannot supply player-facing warning text.
- Missing or unknown status, a `valid` result without a usable action, blank
  action fields, invalid topics (at most eight) or unknown hidden event IDs
  trigger feedback retry. A classified warning takes priority. Otherwise keep
  one explicitly valid attempt with actions, preferring the second attempt.
  Never combine components from different attempts. If no actions survive,
  record `action_extract_fallback`. In the absence of an explicit rejection,
  any `valid` decision permits immediate fallback. Only a missing classification
  across all attempts requires the player's permission to use that fallback.
- Duplicate `action_id` and non-contiguous `sequence` are repaired by
  `ActionSelfCheck`, not treated as retry errors.
- Blank user input is no-effect and does not call the LLM.

### Generation: Roll Modifier (H3)

- `RollModifierEvaluator` uses `LLMRollModifierBatchLoose` with per-modifier
  salvage; the prompt still shows the strict batch schema.
- `output_validator` validates action IDs, trims `label`/`reason`, keeps at most
  two modifiers per action, and trims totals above 8 by dropping the
  lower-absolute-value modifier.
- After retries, second-attempt valid modifiers are preferred, then first-attempt,
  then an empty `RollModifierBatch` with `roll_modifier_fallback`; deterministic
  rolls still run with no modifiers.
- No roll actions short-circuit without calling the LLM.
- `RollModifierEvaluator.last_warnings` reports `roll_modifier_fallback` and
  `roll_modifier_dropped`; the node emits them.

### Generation: Action Judgments (H4)

- `build_action_judgments` deterministically maps every parsed action and roll
  to an immutable `outcome_band`; non-roll actions are automatic successes.
- The judgments are emitted to the player immediately after roll resolution and
  do not wait for narrative composition.
- Missing roll results remain integrity failures and propagate. No LLM fallback
  invents an action outcome.

### Generation: Canon Query / Consistency / Revision (H6)

- `NarrativeCanonQueryAgent` uses a loose draft set and per-query salvage;
  invalid queries are correctable once, then valid second-attempt queries are
  preferred, then first-attempt, then an empty query set with
  `canon_query_fallback`.
- Empty canon queries still proceed through evidence retrieval and a
  non-canon-only consistency check.
- Blank scene prose remains an integrity failure owned by the Composer (H5); the
  canon tail never wraps it into a successful empty-query result.
- `paragraph_ids` on canon queries are projection metadata only; the retriever
  does not depend on them, so no additional validation is introduced.
- `check_narrative_consistency_node` catches LLM errors and returns a `pass`
  review as the continue-generation control signal, but marks
  `validation_skipped=true` in the event/diagnostics so “not checked” is not
  confused with “passed”.
- Consistency is not salvaged assertion-by-assertion; an unavailable check skips
  revision and preserves the original composition.
- `revise_narrative_node` catches LLM errors, keeps the original composition,
  and emits `narrative_revision_fallback` with the revision instruction for
  visibility.

### Generation: Composer (H5)

- The prompt exposes an 80-character hard target for each `resolved_fact`; the
  Gateway accepts up to 120 and the domain validator soft-truncates only above
  180. Invalid, missing, duplicate, or outcome-changing action resolutions are
  rejected as a whole rather than silently fabricating replacements.
- The Composer must return nonblank scene prose, one resolution per Action
  Judgment, and planned-event coverage for every action. Parse or validation
  failures propagate after the Gateway retry, so no invalid pending turn is
  created.
- Normal generation, Reroll, and Rephrase all invoke this same full Composer.
  Rephrase preserves authoritative inputs and deterministic outcome bands, not
  a previous LLM-generated plan.
- Opening uses `OpeningSceneAgent`, not `NarrativeComposerAgent`; H5 does not
  cover it.

### Generation: Rewrite Strategy Selector (H7)

- `RewriteReasonCode` adds `strategy_unavailable`; the frontend shows
  “暂时无法判断修改方式，原文已保留，可重试”.
- If strategy selection fails after the Gateway feedback retry, the stream
  returns a conservative `no_rewrite` decision with `strategy_unavailable` and
  emits `rewrite_strategy_fallback`; it does not enter the rewrite graph.
- Empty or over-long input remains an integrity-style `ValueError` at the stream
  entry; `source_scene_text` length is bounded by the Pending turn's `max_chars`,
  and `user_feedback` by 2000 characters. The fallback is only for LLM failures.
