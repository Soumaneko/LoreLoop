# Bundled story starts

The three JSON sources under this directory produce the bundled fantasy, wuxia
and xianxia saves. Selecting a preset imports an independent save and opens the
confirmed Turn 0 in the reading view. The first player action starts Turn 1.
The archive has no Turn 0 undo snapshot, so undoing Turn 1 returns to the
confirmed opening.

## Authoring fields

- `public` supplies the selection catalog: `id`, `name`, `genre`, `world`,
  `character`, `experience` and `opening`. The catalog contains only these
  fields. Keep its opening preview synchronized with the authored text.
- `config` describes the world style, protagonist and narrative preferences.
  `campaign_setup` holds public campaign conventions. `foundation` describes
  the circumstances and resources at the start of the opening.
- `opening_scene` supplies the confirmed prose and closing prompt.
  `opening_summary` is the required text of the Turn 0 scene summary.
  `opening_action_preview` optionally supplies an `ActionPreviewResult`
  with up to four suggestions for the reading view.
- `opening_state` applies the state at the end of the prose. Its sections
  override the corresponding fields in the initial state, so a
  `resources.money` change can leave the initial inventory intact.
- `settings` holds the initial World Settings, with public and private facts.
  The compiler counts each Setting mentioned in the confirmed prose once.
- `opening_continuity` optionally defines initial continuity items. Each entry
  has an `item` (`ContinuityItemDraft`), a `reason` and `evidence_paragraphs`
  (1-based paragraph numbers in the opening). The compiler records them through
  the normal continuity service against the confirmed Turn 0 evidence.

## NPC and Event assets

All three lists below are optional and default to empty.

- `npcs` holds `NPCProfile` fields for characters who appear in the opening.
  Supply names, aliases and public or private profile details as appropriate.
  The compiler records Turn 0 and the opening scene as provenance. When
  `last_scene_summary` is present, its turn is set to 0. Names and aliases
  in the accepted prose seed the player-facing appearance counts.
- `director_npcs` holds `DirectorNPCDraft` fields for future introductions.
  The compiler sets them to `prepared` at Turn 0.
- `director_events` holds v2 `DirectorEvent` fields for the single initial
  event (`stage: "staged"` or `"active"`, with `conflict_core`, `location`,
  `active_obstacles`, `current_situation`, and `stakes_and_resolution`). Use a short
  place or area in `location` where the protagonist can encounter the event.
  List canonical NPC names in `actors`; each must resolve to a profile or prepared
  draft in this source. Use either an explicit `deadline_clock` or an integer
  `duration_phases` from 1 through 140, counted from the end of the opening.

Use Setting names in `source_setting_ids` on all three asset types. The
compiler replaces them with stored IDs. Event `source_setting_fact_ids` use
content-based `hidden_fact_id(text)` hashes (`fact_<16hex>`) matching the
referenced Setting's `hidden_facts`. An event that cites fact IDs names exactly
one source Setting because the fact IDs are local to that Setting.

## Prepared Events in custom presets

In a custom preset's `events` array, entries with `status: "prepared"`
activate once each in list order. When no Event is staged or active and
cooldown has ended, the next prepared entry takes priority over dynamic
creation. Its duration starts on activation. The optional `activation_hint`
is an author note and does not change this order.

## Rebuild

```sh
PYTHONPATH=. .venv/bin/python scripts/build_opening_presets.py
```

Add `--preset fantasy`, `--preset wuxia` or `--preset xianxia` to build one
preset. The compiler runs initialization in a temporary application
directory, saves the authored Turn 0 and exports through the normal save
pipeline. It uses no external model calls.

Commit the source JSON and the rebuilt files under `app/opening_presets`.
The desktop bundle ships that directory, which contains the public catalog
and the save archives.
