from __future__ import annotations

from collections.abc import Sequence

from app.core.text import normalize_compact_key
from app.domain.context_facts.schemas import (
    ContextNPC,
    ContextSearchPlan,
    SettingMatch,
    SettingSelection,
)
from app.domain.current_state import CurrentState
from app.domain.world_setting import WorldSettingStore
from app.domain.world_setting.schemas import WorldSetting, setting_match_terms


class SettingRetriever:
    """Deterministic retrieval of relevant public World Settings for Context Facts.

    Only publicly known Setting facts are projected here; hidden facts never
    leave the World Setting store through this path.
    """

    def __init__(self, store: WorldSettingStore):
        self.store = store

    def retrieve(
        self,
        *,
        user_input: str,
        current_state: CurrentState,
        search_plan: ContextSearchPlan,
        npcs: Sequence[ContextNPC] = (),
        focus_npc_terms: Sequence[str] = (),
        limit: int = 4,
    ) -> SettingSelection:
        settings = self.store.list_all()
        matches = self.score_settings(
            settings, user_input=user_input, current_state=current_state,
            search_plan=search_plan, npcs=npcs, focus_npc_terms=focus_npc_terms,
        )
        matches = [match for match in matches if match.score > 0]
        matches.sort(key=lambda match: (match.score, match.setting_id), reverse=True)
        return SettingSelection(settings=matches[:limit], active_count=len(settings))

    @staticmethod
    def score_settings(
        settings: Sequence[WorldSetting], *, user_input: str, current_state: CurrentState,
        search_plan: ContextSearchPlan, npcs: Sequence[ContextNPC],
        focus_npc_terms: Sequence[str] = (),
    ) -> list[SettingMatch]:
        user_text = user_input.casefold()
        location = current_state.scene.location.strip().casefold()
        participant_terms = {
            name.strip().casefold()
            for name in current_state.scene.participant_names
            if name.strip()
        }
        entity_terms = {
            surface.strip().casefold()
            for intent in search_plan.intents
            for entity in intent.entities
            for surface in [entity.name, *entity.aliases]
            if surface.strip()
        }
        topic_terms = {
            topic.strip().casefold()
            for intent in search_plan.intents
            for topic in intent.topics
            if topic.strip()
        }

        focus_terms = {normalize_compact_key(term) for term in focus_npc_terms}
        compact_input = normalize_compact_key(user_input)
        participant_identities = {term: term for term in participant_terms}
        focus_links: list[ContextNPC] = []
        bystander_links: list[ContextNPC] = []
        for npc in npcs:
            surfaces = {
                term.strip().casefold()
                for term in (npc.name, *npc.aliases, *npc.transient_aliases)
                if term.strip()
            }
            present_as = participant_terms & surfaces
            for term in present_as:
                participant_identities[term] = npc.name.strip().casefold()
            if any(
                key in focus_terms or key in compact_input
                for surface in surfaces
                if (key := normalize_compact_key(surface))
            ):
                focus_links.append(npc)
            elif present_as:
                bystander_links.append(npc)

        matches: list[SettingMatch] = []
        for setting in settings:
            name = setting.name.strip().casefold()
            public_text = " ".join(
                [setting.name, *setting.aliases, setting.summary, *setting.public_facts]
            ).casefold()
            names = {name, *(term.casefold() for term in setting_match_terms(setting))}
            matched_location = location in names
            matched_name_in_input = any(term and term in user_text for term in names)
            matched_entities = sorted({
                term for term in entity_terms
                if term and term in public_text
            })
            matched_topics = sorted({
                term for term in topic_terms
                if term and term in public_text
            })
            matched_focus_npcs = {
                npc.name.strip().casefold()
                for npc in focus_links
                if _links_to_setting(npc, setting.setting_id, name)
            }
            matched_participants = {
                identity for term, identity in participant_identities.items() if term in public_text
            }
            matched_participants.update(
                npc.name.strip().casefold()
                for npc in bystander_links
                if _links_to_setting(npc, setting.setting_id, name)
            )
            matched_participants.difference_update(matched_focus_npcs)
            score = (
                (0.50 if matched_location else 0.0)
                + (0.40 if matched_name_in_input else 0.0)
                + (0.35 if matched_focus_npcs else 0.0)
                + 0.30 * min(2, len(matched_entities))
                + 0.20 * min(2, len(matched_topics))
                + 0.15 * min(2, len(matched_participants))
            )
            matches.append(SettingMatch(
                setting_id=setting.setting_id,
                kind=setting.kind,
                name=setting.name,
                summary=setting.summary,
                public_facts=list(setting.public_facts),
                matched_location=matched_location,
                matched_name_in_input=matched_name_in_input,
                matched_entities=matched_entities,
                matched_topics=matched_topics,
                score=round(score, 6),
            ))

        return matches


def _links_to_setting(npc: ContextNPC, setting_id: str, setting_name: str) -> bool:
    return setting_id in npc.source_setting_ids or (npc.faction or "").strip().casefold() == setting_name
