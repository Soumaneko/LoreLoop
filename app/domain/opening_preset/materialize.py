from dataclasses import dataclass
from uuid import NAMESPACE_URL, uuid5

from app.domain.core_memory import build_initial_current_state
from app.domain.current_state.schemas import ParticipantState, WorldClock
from app.domain.director.schemas import DirectorResourceRef
from app.domain.director_event.schemas import DirectorActorRef
from app.domain.director_npc.schemas import DirectorNPCDraft
from app.domain.npc_profile.schemas import NPCProfile
from app.domain.opening_foundation.schemas import InitialResources, OpeningFoundation
from app.domain.world_setting.schemas import WorldSetting, setting_matches_text

from .schemas import OpeningPreset, PresetEvent


def build_preset_foundation(preset: OpeningPreset) -> OpeningFoundation:
    opening = preset.opening
    return OpeningFoundation(
        starting_location=opening.location,
        protagonist_opening_situation=opening.situation or opening.location.description,
        initial_resources=opening.resources or InitialResources(),
    )


def build_opening_state(config, proposal, foundation, preset=None):
    state = build_initial_current_state(
        config,
        location=foundation.starting_location.name,
        currency_unit=proposal.currency_unit,
        inventory=foundation.initial_resources.inventory,
        money=foundation.initial_resources.money,
        fixed_assets=foundation.initial_resources.fixed_assets,
    )
    if preset is not None:
        opening = preset.opening
        if opening.world_clock is not None:
            state.world_clock = opening.world_clock
        if opening.visible_status is not None:
            state.player.visible_status = opening.visible_status
        npcs = {npc.key: npc for npc in preset.npcs}
        state.scene.participants.extend(
            ParticipantState(name=npcs[key].name)
            for key in opening.participant_keys
        )
    return state


def project_opening_context(preset: OpeningPreset | None):
    if preset is None:
        return None
    return {
        "settings": [
            {
                "name": setting.name,
                "kind": setting.kind,
                "summary": setting.summary,
                "public_facts": [fact.text for fact in setting.public_facts],
            }
            for setting in preset.settings
        ],
        "npcs": [
            NPCProfile(
                **npc.model_dump(include=set(NPCProfile.model_fields))
            ).disclosure_view().model_dump(
                exclude_none=True,
                exclude={"hidden_secret", "core_motivation", "director_notes"},
            )
            for npc in preset.npcs if npc.status == "active"
        ],
        "event_material": [
            {
                "hooks": [
                    {"kind": hook.kind, "content": hook.content}
                    for hook in event.hook_pool if hook.hook_id in event.opening_hook_ids
                ],
            }
            for event in preset.events if event.opening_hook_ids
        ],
    }


@dataclass
class OpeningAssets:
    preset: OpeningPreset
    setting_ids: dict[str, str]
    npc_ids: dict[str, str]
    event_ids: dict[str, str]

    @classmethod
    def resolve(cls, preset: OpeningPreset, *, save_id: str):
        def asset_id(prefix, key):
            return f"{prefix}_{uuid5(NAMESPACE_URL, f'loreloop:{save_id}:{prefix}:{key}').hex}"

        return cls(
            preset,
            {item.key: asset_id("setting", item.key) for item in preset.settings},
            {
                item.key: asset_id("npc" if item.status == "active" else "director_npc", item.key)
                for item in preset.npcs
            },
            {
                item.key: asset_id("prepared_event" if item.status == "prepared" else "director_event", item.key)
                for item in preset.events
            },
        )

    def active_profile(self, item, *, scene_id: str) -> NPCProfile:
        in_scene = item.key in self.preset.opening.participant_keys
        fields = item.model_dump(include=set(NPCProfile.model_fields))
        if in_scene and item.disclosure_level == "remote":
            fields["disclosure_level"] = "face_to_face"
        return NPCProfile(
            **fields,
            npc_id=self.npc_ids[item.key], created_turn=0, introduced_turn=0,
            source_setting_ids=[self.setting_ids[key] for key in item.source_setting_keys],
            source_scene_ids=[scene_id] if in_scene else [],
        )

    def install_settings_and_npcs(self, uow, *, scene_id: str):
        uow.world_setting.save_many([
            WorldSetting(
                setting_id=self.setting_ids[item.key],
                kind=item.kind,
                name=item.name,
                aliases=list(item.aliases),
                summary=item.summary,
                public_facts=[fact.text for fact in item.public_facts],
                hidden_facts=[fact.text for fact in item.hidden_facts],
                related_setting_ids=[self.setting_ids[key] for key in item.related_setting_keys],
                created_turn=0,
            )
            for item in self.preset.settings
        ])
        for item in self.preset.npcs:
            if item.status == "active":
                uow.npc_profile.upsert(self.active_profile(item, scene_id=scene_id))
            else:
                uow.director_npc.save(DirectorNPCDraft(
                    **item.model_dump(include=set(DirectorNPCDraft.model_fields)),
                    draft_id=self.npc_ids[item.key], authored_prepared=True, created_turn=0,
                    source_setting_ids=[self.setting_ids[key] for key in item.source_setting_keys],
                ))

    def install_events(self, uow, *, clock: WorldClock):
        from app.domain.director_event.prepared import PreparedEvent

        names = {npc.key: npc.name for npc in self.preset.npcs}
        for item in self.preset.events:
            actors = [
                DirectorActorRef(
                    name=names[key],
                    ref=DirectorResourceRef(kind="npc", resource_id=self.npc_ids[key]),
                )
                for key in item.actors
            ]
            source_facts = self._source_facts(item)
            values = dict(
                actors=actors,
                source_setting_ids=[self.setting_ids[key] for key in item.source_setting_keys],
                source_setting_fact_ids=list(source_facts),
            )
            composition = item.composition()
            if item.status == "prepared":
                uow.prepared_event.save(PreparedEvent(
                    template_id=self.event_ids[item.key],
                    activation_hint=item.activation_hint or "",
                    event=composition,
                    source_fact_texts=source_facts,
                    pinned_fact_indices=item.pinned_fact_indices(),
                    **values,
                ))
            else:
                event = composition.to_event(
                    pinned_fact_indices=item.pinned_fact_indices(),
                    turn_index=0,
                    current_clock=clock,
                    **values,
                )
                uow.director_event.save(event.model_copy(update={
                    "event_id": self.event_ids[item.key],
                    "hook_pool": [
                        hook.model_copy(update={"consumed": True, "consumed_turn": 0})
                        if hook.hook_id in item.opening_hook_ids else hook
                        for hook in event.hook_pool
                    ],
                }))

    def _source_facts(self, item: PresetEvent) -> dict[str, str]:
        if not item.source_facts:
            return {}
        setting = next(setting for setting in self.preset.settings if setting.key == item.source_setting_keys[0])
        indices = {
            fact.key: (f"fact_{index}", fact.text)
            for index, fact in enumerate(setting.public_facts + setting.hidden_facts, start=1)
        }
        return dict(indices[reference.fact_key] for reference in item.source_facts)

    def record_authored_mentions(self, uow, scene_text: str):
        folded = scene_text.casefold()
        for setting in self.preset.settings:
            if setting_matches_text(setting, folded):
                uow.world_setting.record_mention(self.setting_ids[setting.key])
        self.record_npc_mentions(uow, scene_text)

    def record_npc_mentions(self, uow, scene_text: str):
        folded = scene_text.casefold()
        for npc in self.preset.npcs:
            if npc.status != "active":
                continue
            profile = uow.npc_profile.get_by_id(self.npc_ids[npc.key])
            if not profile.name_hit_count and npc.name.casefold() in folded:
                uow.npc_profile.record_mention(profile.npc_id, npc.name)
            for alias in npc.aliases:
                if not profile.alias_hit_counts.get(alias) and alias.casefold() in folded:
                    uow.npc_profile.record_mention(profile.npc_id, alias)
