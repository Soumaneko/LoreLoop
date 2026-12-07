from __future__ import annotations

from dataclasses import dataclass, field

from app.core.text import normalize_compact_key
from app.domain.director.schemas import DirectorResourceRef
from app.domain.director_event.creative_brief import EventCreativeDecks
from app.domain.director_event.prepared import PreparedEvent
from app.domain.director_event.schemas import DirectorEvent
from app.domain.director_npc.schemas import DirectorNPCDraft
from app.domain.npc_profile.schemas import NPCProfile
from app.domain.world_setting.schemas import WorldSetting
from app.runtime.sqlite import transaction


class DirectorPlanRejected(ValueError):
    """A proposed Director batch conflicts with the current campaign."""


@dataclass(frozen=True)
class DirectorPendingActorBinding:
    """A deferred Event actor binding waiting for the batch commit."""

    event_id: str
    actor_name: str
    actor_ref: DirectorResourceRef
    turn_index: int


@dataclass
class DirectorPendingMutationPlan:
    """Deferred writes accumulated by confirmation handlers.

    Handlers never write to stores directly. All intended mutations are
    collected here from successful requests and committed as one batch.
    """

    settings: list[WorldSetting] = field(default_factory=list)
    npc_drafts: list[DirectorNPCDraft] = field(default_factory=list)
    events: list[DirectorEvent] = field(default_factory=list)
    prepared_event_updates: list[PreparedEvent] = field(default_factory=list)
    event_creative_decks: EventCreativeDecks | None = None
    event_updates: list[DirectorEvent] = field(default_factory=list)
    profile_upserts: list[NPCProfile] = field(default_factory=list)
    actor_bindings: list[DirectorPendingActorBinding] = field(
        default_factory=list
    )


def apply_director_mutations(
    plan: DirectorPendingMutationPlan,
    uow,
) -> None:
    """Roll back this batch separately if the caller can recover from a rejection."""
    with uow.transaction() as connection, transaction(connection):
        _validate_director_plan(plan, uow)
        _apply_director_plan(plan, uow)


def _validate_director_plan(
    plan: DirectorPendingMutationPlan,
    uow,
) -> None:
    settings = plan.settings
    npc_drafts = plan.npc_drafts
    events = plan.events
    actor_bindings = plan.actor_bindings
    if plan.event_creative_decks is not None and len(events) != 1:
        raise ValueError("Event creative decks require exactly one created Event")

    world_setting_store = uow.world_setting
    if any(world_setting_store.get_by_id(item.setting_id) for item in settings):
        raise RuntimeError("Director commit would overwrite an existing Setting")
    if settings:
        names = {normalize_compact_key(item.name) for item in world_setting_store.list_all()}
        for setting in settings:
            name = normalize_compact_key(setting.name)
            if name in names:
                raise DirectorPlanRejected("Director commit contains a conflicting Setting name")
            names.add(name)
    director_npc_store = uow.director_npc
    if any(director_npc_store.get_by_id(item.draft_id) for item in npc_drafts):
        raise RuntimeError("Director commit would overwrite an existing NPC draft")
    director_event_store = uow.director_event
    if any(director_event_store.get_by_id(item.event_id) for item in events):
        raise RuntimeError("Director commit would overwrite an existing Event")
    if len(events) > 1:
        raise ValueError("Director commit may create at most one Event")
    resolved_event_ids = {
        update.event_id for update in plan.event_updates if not update.is_active()
    }
    remaining_active = [
        event
        for event in director_event_store.list_active()
        if event.event_id not in resolved_event_ids
    ]
    if events and remaining_active:
        raise DirectorPlanRejected(
            "Director commit would create an Event while another Event is active"
        )
    prepared_update_ids = [
        template.template_id for template in plan.prepared_event_updates
    ]
    if len(prepared_update_ids) != len(set(prepared_update_ids)):
        raise ValueError("Director commit contains duplicate prepared Event updates")
    created_event_ids = {event.event_id for event in events}
    for update in plan.prepared_event_updates:
        current = uow.prepared_event.get_by_id(update.template_id)
        if current is None:
            raise ValueError("prepared Event update references an unknown template")
        if not current.is_available():
            raise ValueError("prepared Event update references an activated template")
        if update.used_event_id not in created_event_ids:
            raise ValueError(
                "prepared Event update must reference an Event created in this batch"
            )
    update_ids = [event.event_id for event in plan.event_updates]
    if len(update_ids) != len(set(update_ids)):
        raise ValueError("Director commit contains duplicate Event updates")
    for update in plan.event_updates:
        current = director_event_store.get_by_id(update.event_id)
        if current is None or not current.is_active():
            raise ValueError("Event update references an unknown active Event")
    seen_event_ids: set[str] = set()
    for binding in actor_bindings:
        if binding.event_id in resolved_event_ids:
            raise DirectorPlanRejected("Director commit cannot bind an actor to an Event it resolves")
        if binding.event_id in seen_event_ids:
            continue
        existing = director_event_store.get_by_id(binding.event_id)
        if existing is None:
            raise DirectorPlanRejected("actor binding references an unknown DirectorEvent")
        if not existing.is_active():
            raise DirectorPlanRejected("actor binding references a resolved DirectorEvent")
        seen_event_ids.add(binding.event_id)
    return None


def _apply_director_plan(
    plan: DirectorPendingMutationPlan,
    uow,
) -> None:
    settings = plan.settings
    npc_drafts = plan.npc_drafts
    events = plan.events
    profile_upserts = plan.profile_upserts
    actor_bindings = plan.actor_bindings
    if settings:
        store = uow.world_setting
        for setting in settings:
            store.save(setting)
    if npc_drafts:
        store = uow.director_npc
        for draft in npc_drafts:
            store.save(draft)
    if events:
        store = uow.director_event
        for event in events:
            store.save(event)
    if plan.prepared_event_updates:
        store = uow.prepared_event
        for template in plan.prepared_event_updates:
            store.save(template)
    if plan.event_creative_decks is not None:
        uow.event_creative_decks.save(plan.event_creative_decks)
    for event in plan.event_updates:
        uow.director_event.save(event)
    if profile_upserts:
        store = uow.npc_profile
        for profile in profile_upserts:
            store.upsert(profile)
    if actor_bindings:
        store = uow.director_event
        for binding in actor_bindings:
            store.bind_actor(
                binding.event_id,
                actor_name=binding.actor_name,
                actor_ref=binding.actor_ref,
                turn_index=binding.turn_index,
            )
