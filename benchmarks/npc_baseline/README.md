# NPC Pipeline Baseline Micro-benchmark

The v5 runner follows the Composer usage roster. Synthetic fixtures explicitly
provide `npc_usages`; their old identity annotations were converted into fixture
inputs, not inferred by the runtime. The batch prompt receives the appeared
roster plus the complete ordered scene paragraphs once, and no longer consumes
Scene Facts. Surfaces are merged into aliases without fixed/temporary
classification.

The 25-case replay is runnable with the existing recordings. Its replay adapter
flattens the historical nested scene-summary wire shape without changing raw
recordings. Existing gold, recorded outputs and the v3 accepted baseline remain
historical; v5 has no accepted baseline yet. The old weighted score below does not
measure the new identity contract. Review gold expectations before accepting a new
baseline; this change did not run a new formal NPC benchmark.

The input/gold contract and the recorded LLM outputs are deliberately split:

- `fixtures_batch.json` is the input + gold contract and the only fingerprint
  source. It never contains recorded LLM output; changing it requires deliberate
  baseline review.
- `recordings/batch.json` holds the `npc_batch_update` recorded outputs, token
  usage, and attempts. A `--record` run changes this file but NOT the contract,
  so comparison proceeds instead of being refused.

## Historical checkpoint (v3)

Accepted with 25 cases covering the ticket-01 categories plus 8
`last_scene_summary` contracts re-scored for the batch architecture
(mention/exact/resolution are deterministic resolver outputs; the LLM is
measured on field changes, aliases, warnings, and no-ops). Recorded from a
live API run on 2026-08-12 (second take, accepted); re-recorded for the v8
schema on 2026-08-14; expanded with `last_scene` on 2026-08-31:

- weighted gold recall: `285/291`
- forbidden violations: `0`
- invariant violations: `0`
- logical gateway calls: `20` (0 calls when identity resolution finds no
  resolvable appeared NPC, e.g. player-only, org/place, or mentioned-only cases)
- provider attempts: `20` (all first-round successes)
- real provider tokens, ALL attempts included:
  `prompt_tokens=38551`, `completion_tokens=2291`

A below-full score is a feature, not a bug: the gold encodes the desired
contract and the model may fail it, so a fix scores higher and the improvement
is measurable. The `role` + `faction` linkage is genuinely exercised (both
written together on `mixed_turn`); the remaining 9 points are exact-string
scoring, not omitted or wrong field updates:

- `stable_fields_with_evidence` (9/12): role/faction exact.
- `stable_appearance_with_evidence` (3/6): appearance truncated to "左眼有一条
  旧疤" instead of the evidenced full sentence.
- `ability_append_dedup_cap` (3/6): the evidenced "隐匿身法" is now added, but
  the gold expects the ability name "隐匿" (exact-string mismatch).

A semantically tolerant scorer (accepting these values) is a candidate follow-up
improvement and does not block the baseline.

## Usage

The default backend is `batch`; bare invocations exercise the production path:

```bash
PYTHONPATH=. uv run python scripts/benchmark_npc_baseline.py            # compare quality and display report differences
PYTHONPATH=. uv run python scripts/benchmark_npc_baseline.py --check    # reject quality regressions; display other report differences
PYTHONPATH=. uv run python scripts/benchmark_npc_baseline.py --update-baseline
```

Refresh recorded LLM outputs and provider tokens via a real gateway (requires
`OPENAI_API_KEY` / `OPENAI_BASE_URL`, see `.env.example`). Refuses to overwrite
an existing recordings file without `--overwrite` and uses a per-run trace id,
so re-runs never read stale traces:

```bash
PYTHONPATH=. uv run python scripts/benchmark_npc_baseline.py --record --overwrite
```

Rebuild recordings from an existing trace file without new LLM calls (recovers
retry tokens and attempts), and re-record a single case against a changed
fixture (both honour `--overwrite`):

```bash
PYTHONPATH=. uv run python scripts/benchmark_npc_baseline.py --replay-trace .bench/npc_baseline/run-<token>/traces.jsonl --overwrite
PYTHONPATH=. uv run python scripts/benchmark_npc_baseline.py --record --only mixed_turn --overwrite
```

`--only` merges into the existing recordings file instead of replacing it.
`--replay-trace` refuses stale traces: it requires a single run in the file,
every fixture case present, and verifies each case's recorded inputs against
the current fixture (the deterministic `npc_batch_json` projection), naming any
case that must be re-recorded with `--record --only <case_id>`.

## Labels

`gold` expectations are scored directly, with no judge LLM:

- `mention_recall`: receipt surfaces from `npc_usages` that must/should be
  present for the deterministic resolver. Generic pronouns are excluded from
  this contract.
- `forbidden_mentions`: names that must never be emitted (orgs, places, player).
- `exact_expectations`: existing targets that must keep their `npc_id` for a
  canonical/permanent-alias surface (deterministic resolver output).
- `resolution_expectations`: `name -> existing|new` as the deterministic
  resolver decides (existing profile hit vs minimal candidate).
- `alias_expectations` / `forbidden_aliases`: alias additions persisted to a
  profile (only `explicit_fixed_alias` relations persist; temporary descriptors
  resolve but never persist).
- `stable_field_expectations`: updater-modifiable fields that must end at a
  value (CurrentState-synced `last_known_location` and
  LLM `stable_changes` — `role` / `appearance` / `faction` — all included).
- `forbidden_field_changes`: fields that must remain unchanged after the batch update.
- `new_npc_expectations` / `forbidden_new_names`: minimal candidates offered to
  the Director (an unmatched named person becomes a candidate; the player never
  does).
- `warning_expectations`: expected per-field drop codes from the batch
  admission.
- `no_op_expectations`: profiles that must end with no updater-modifiable field
  delta. Aliases, hit counts, `source_scene_ids` and timestamps are deliberately
  out of scope for this check.
- Call count is enforced per backend policy (batch `0-1`); it is not part of the
  shared gold.

`must` expectations weigh 3, `should` weigh 1. A `forbidden` or `invariant`
violation fails the run. Per-case `prompt_metrics` record the single
`npc_batch_update` prompt's `resolved_npcs`, `evidence_paragraphs` (the complete
paragraph list provided once), and `content_chars` so token growth can be
measured (see `large_roster`). `prompt_content_chars` and `token_usage_total` feed the
aggregate; token figures are `null` until a real `--record` run.

## Determinism

The offline path (`--check`) replays the recorded `npc_batch_update` outputs
through a stub gateway and re-runs `apply_npc_batch_update` exactly as
production does (fixed `admitted_at`): same resolution order, admission,
warning order, and store mutation. Report differences remain available for review. The check fails on per-case
quality regressions, forbidden results, or domain invariant regressions;
changes to observations such as token usage do not fail the check.

## Last-scene contracts

The 8 `last_scene_*` contracts (`appeared_action_summary` etc.) are now part
of the accepted `fixtures_batch.json` / `recordings/batch.json` /
`baseline_batch.json` and are covered by the same `--check` gate. The
`last_scene_contract` scores:

- `npc_presence`: `appeared` vs `mentioned_only`;
- `last_scene_summary`: 20–160 chars with required/forbidden terms and 1–4 evidence IDs;
- `last_scene_batch_scope`: appeared vs mentioned-only batch membership.
