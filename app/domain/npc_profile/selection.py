from dataclasses import dataclass

from app.core.text import normalize_compact_key
from app.domain.action.schemas import Anchor
from app.domain.context_facts.schemas import ContextHistoryEvidenceSet, RetrievedContext
from app.domain.current_state.schemas import CurrentState
from app.domain.director_event.schemas import DirectorEvent
from app.domain.npc_profile.schemas import NPCProfile
from app.domain.npc_profile.store import NPCProfileStore


@dataclass
class ContextProfileSelection:
    npc_profiles: list[NPCProfile]
    anchors: list[Anchor]


def select_context_profiles(
    *,
    user_input: str,
    current_state: CurrentState,
    npc_store: NPCProfileStore,
    limit: int = 20,
    action_names: list[str] | None = None,
) -> ContextProfileSelection:
    text = normalize_compact_key(user_input)
    explicit_names = {
        normalize_compact_key(name)
        for name in [
            *current_state.scene.participant_names,
            current_state.player.name,
        ]
    }
    action_keys = {normalize_compact_key(name) for name in action_names or []}
    action_profiles: list[NPCProfile] = []
    profiles: list[NPCProfile] = []
    for profile in npc_store.list_all():
        aliases = [*profile.aliases, *profile.recall_aliases]
        if _profile_in_names(action_keys, profile.name, aliases):
            action_profiles.append(profile)
        matched = _profile_in_names(
            explicit_names,
            profile.name,
            aliases,
        ) or _profile_mentioned(text, profile.name, aliases) or any(
            _points_to_description(text, alias) for alias in profile.recall_aliases
        )
        if not matched:
            continue
        profiles.append(profile)
        if len(profiles) >= limit and not action_keys:
            break
    if action_keys:
        profiles = merge_profile_selections(action_profiles, profiles, limit=limit)
    return ContextProfileSelection(
        npc_profiles=profiles,
        anchors=[
            Anchor(
                text=profile.name,
                normalized=profile.name,
                kind="character",
                source="explicit",
                confidence=0.9,
            )
            for profile in profiles
        ],
    )


def _profile_mentioned(user_input: str, name: str, aliases: list[str]) -> bool:
    return any(
        normalize_compact_key(value) and normalize_compact_key(value) in user_input
        for value in [name, *aliases]
    )


def _points_to_description(user_input: str, alias: str) -> bool:
    # Match abbreviated player references like “那个矿工” for “扛着镐的矿工”.
    _, separator, noun = normalize_compact_key(alias).rpartition("的")
    return bool(separator and len(noun) >= 2 and any(
        f"{prefix}{noun}" in user_input for prefix in ("那个", "这个", "那位", "这位")
    ))


def _profile_texts(profile: NPCProfile) -> list[str]:
    return [
        normalize_compact_key(value)
        for value in [profile.name, *profile.aliases, *profile.recall_aliases]
        if normalize_compact_key(value)
    ]


def select_profiles_by_fact_texts(
    *,
    texts: list[str],
    npc_store: NPCProfileStore,
    limit: int = 20,
) -> list[NPCProfile]:
    """Match NPC profiles against arbitrary text snippets (Method 1 core).

    Names and aliases are matched as substrings against each text so profiles
    relevant to the current situation stay in scope even when never named.
    """
    cleaned = [normalize_compact_key(text) for text in texts]
    cleaned = [text for text in cleaned if text]
    if not cleaned:
        return []
    selected: list[NPCProfile] = []
    for profile in npc_store.list_all():
        if any(
            any(variant in text for text in cleaned)
            for variant in _profile_texts(profile)
        ):
            selected.append(profile)
            if len(selected) >= limit:
                break
    return selected


def select_profiles_by_retrieved_context(
    *,
    retrieved_context: RetrievedContext,
    history_evidence: ContextHistoryEvidenceSet,
    npc_store: NPCProfileStore,
    limit: int = 20,
) -> list[NPCProfile]:
    texts = [excerpt.text for excerpt in retrieved_context.confirmed_history_excerpts]
    for hit in history_evidence.hits:
        texts.extend(hit.matched_entities)
    for item in retrieved_context.active_continuity:
        texts.extend([item.subject, item.premise, *item.entities, item.location or ""])
    for setting in retrieved_context.world_settings:
        texts.extend([setting.name, setting.summary, *setting.public_facts])
    return select_profiles_by_fact_texts(texts=texts, npc_store=npc_store, limit=limit)


def select_profiles_by_active_events(
    *,
    events: list[DirectorEvent],
    npc_store: NPCProfileStore,
    limit: int = 20,
) -> list[NPCProfile]:
    """Method 2: match NPC profiles linked to currently active Director events.

    Actor refs are resolved through the profile id (existing NPC) or the
    Director draft id (already-introduced NPC); name-only actors fall back to
    name/alias matching.
    """
    actors = (
        actor
        for event in events
        if event.is_active()
        for actor in event.actors
    )
    return resolve_actor_profiles(actors, npc_store, limit=limit)


def resolve_actor_profiles(
    actors,
    npc_store: NPCProfileStore,
    limit: int = 20,
) -> list[NPCProfile]:
    """Resolve a flat list of Director actor refs to active NPC profiles.

    Accepts ``DirectorActorRef`` objects or their ``model_dump`` dicts (the
    shape carried by ``DirectorEvent.semantic_view()``), so scheduling output
    that only carries the semantic view can still be resolved to profiles.
    """
    selected: list[NPCProfile] = []
    seen: set[str] = set()
    for actor in actors:
        profile = _resolve_actor_profile(actor, npc_store)
        if profile is None or profile.npc_id in seen:
            continue
        selected.append(profile)
        seen.add(profile.npc_id)
        if len(selected) >= limit:
            return selected
    return selected


def _resolve_actor_profile(actor, npc_store: NPCProfileStore) -> NPCProfile | None:
    if isinstance(actor, dict):
        ref = actor.get("ref") or None
        name = actor.get("name") or ""
    else:
        ref = actor.ref
        name = actor.name
    if ref is not None:
        if isinstance(ref, dict):
            ref_kind = ref.get("kind")
            ref_id = ref.get("resource_id") or ""
        else:
            ref_kind = ref.kind
            ref_id = ref.resource_id
        if ref_kind == "npc":
            profile = npc_store.get_by_id(ref_id)
            if profile is None:
                profile = npc_store.get_by_source_director_npc_id(ref_id)
            if profile is not None:
                return profile
    if not name:
        return None
    return npc_store.get_by_name(name)


def merge_profile_selections(
    *selections: list[NPCProfile],
    limit: int = 20,
) -> list[NPCProfile]:
    """Dedupe and bound a union of profile selections by npc_id.

    Sources are consumed round-robin so an early-saturating selection (for
    example a full ``select_context_profiles`` batch) never starves the later
    context-fact or active-event sources.
    """
    merged: list[NPCProfile] = []
    seen: set[str] = set()
    pools = [list(selection) for selection in selections if selection]
    while pools and len(merged) < limit:
        for pool in list(pools):
            if not pool:
                pools.remove(pool)
                continue
            profile = pool.pop(0)
            if profile.npc_id in seen:
                continue
            seen.add(profile.npc_id)
            merged.append(profile)
            if len(merged) >= limit:
                break
    return merged


def _profile_in_names(names: set[str], name: str, aliases: list[str]) -> bool:
    return any(
        normalized and normalized in names
        for value in [name, *aliases]
        if (normalized := normalize_compact_key(value))
    )
