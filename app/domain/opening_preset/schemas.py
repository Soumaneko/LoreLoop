from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter, ValidationInfo, field_validator, model_validator

from app.core.text import normalize_compact_key
from app.domain.action_preview import ActionPreviewResult
from app.domain.confirmed_history import build_turn_documents
from app.domain.continuity.schemas import ContinuityCreateOperation, ContinuityItemDraft
from app.domain.core_memory import CampaignSetupProposal, InitConfig
from app.domain.current_state.schemas import WorldClock
from app.domain.director_event.prepared import AuthoredEventComposition
from app.domain.director_event.schemas import MAX_ACTIVE_EVENT_FACTS, MAX_PINNED_INITIAL_EVENT_FACTS
from app.domain.npc_profile.changes import AcceptedNPCFieldChange, SCALAR_FIELD_LITERAL
from app.domain.npc_profile.schemas import NPC_LAST_SCENE_SUMMARY_MAX_LENGTH, KnownAbility, NPCDisclosureLevel, discard_legacy_npc_attitude
from app.domain.opening_foundation.schemas import InitialResources, OpeningLocation
from app.domain.world_setting.schemas import SettingFact, SettingKind, clean_setting_aliases

AssetKey = Annotated[str, Field(min_length=1, max_length=80, pattern=r"^[\w.-]+$")]
Text = Annotated[str, Field(min_length=1, max_length=1200)]


class AuthoringModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, hide_input_in_errors=True)


class PresetFact(AuthoringModel):
    key: AssetKey
    text: SettingFact


class PresetSetting(AuthoringModel):
    key: AssetKey
    kind: SettingKind
    name: str = Field(min_length=1, max_length=10)
    aliases: list[str] = Field(default_factory=list)
    summary: str = Field(min_length=1, max_length=100)
    public_facts: list[PresetFact] = Field(default_factory=list, max_length=5)
    hidden_facts: list[PresetFact] = Field(default_factory=list, max_length=3)
    related_setting_keys: list[AssetKey] = Field(default_factory=list, max_length=6)

    @model_validator(mode="after")
    def validate_facts(self):
        facts = self.public_facts + self.hidden_facts
        if not facts:
            raise ValueError("Setting 至少需要一条事实")
        if len({fact.key for fact in facts}) != len(facts):
            raise ValueError("Setting 的事实键必须唯一")
        if len({fact.text for fact in facts}) != len(facts):
            raise ValueError("Setting 的事实内容必须唯一")
        self.aliases = clean_setting_aliases(self.name, self.aliases)
        return self


class PresetAbility(KnownAbility):
    description: str = Field(min_length=1, max_length=180)


class PresetNPC(AuthoringModel):
    _read_legacy_attitude = model_validator(mode="before")(discard_legacy_npc_attitude)

    key: AssetKey
    name: str = Field(min_length=1, max_length=120)
    status: Literal["active", "prepared"]
    aliases: list[Text] = Field(default_factory=list, max_length=12)
    role: Text
    faction: Text | None = None
    appearance: Text
    personality_trait: str = Field(min_length=1, max_length=60)
    known_abilities: list[PresetAbility] = Field(default_factory=list, max_length=5)
    core_motivation: Text
    hidden_secret: Text
    conflict_style: Text
    social_style: Text
    last_known_location: Text | None = None
    director_notes: Text | None = None
    disclosure_level: NPCDisclosureLevel = "face_to_face"
    source_setting_keys: list[AssetKey] = Field(default_factory=list, max_length=4)


class PresetEventFact(AuthoringModel):
    fact: Text
    pinned: bool = Field(default=False, strict=True)


class PresetFactReference(AuthoringModel):
    setting_key: AssetKey
    fact_key: AssetKey


class PresetEvent(AuthoredEventComposition, AuthoringModel):
    key: AssetKey
    status: Literal["staged", "prepared"] = "staged"
    current_situation: list[Annotated[str, Field(min_length=1)] | PresetEventFact] = Field(min_length=1)
    actors: list[AssetKey] = Field(default_factory=list, max_length=20)
    source_setting_keys: list[AssetKey] = Field(default_factory=list, max_length=4)
    source_facts: list[PresetFactReference] = Field(default_factory=list, max_length=8)
    activation_hint: Text | None = None

    @model_validator(mode="before")
    @classmethod
    def read_legacy_opening(cls, data, info: ValidationInfo):
        if not isinstance(data, dict) or "macro_intent" not in data or "conflict_core" in data:
            return data
        if (info.context or {}).get("authoring"):
            raise ValueError("请使用新版事件字段，旧预设请从导入入口迁移")
        return {**data, "status": "staged"} if data.get("status") == "hidden" else data

    @model_validator(mode="after")
    def validate_opening(self, info: ValidationInfo):
        context = info.context or {}
        if len(self.current_situation) > MAX_ACTIVE_EVENT_FACTS and (
            context.get("authoring")
            or any(isinstance(item, PresetEventFact) for item in self.current_situation)
        ):
            raise ValueError(f"每个事件的初始事实不能超过 {MAX_ACTIVE_EVENT_FACTS} 条")
        if (context.get("authoring") or context.get("importing")) and (
            len(self.pinned_fact_indices()) > MAX_PINNED_INITIAL_EVENT_FACTS
        ):
            raise ValueError(f"每个事件的长期事实最多 {MAX_PINNED_INITIAL_EVENT_FACTS} 条")
        return self

    def fact_texts(self) -> list[str]:
        return [row if isinstance(row, str) else row.fact for row in self.current_situation]

    def pinned_fact_indices(self) -> list[int]:
        return [
            index for index, row in enumerate(self.current_situation)
            if isinstance(row, PresetEventFact) and row.pinned
        ]

    def composition(self) -> AuthoredEventComposition:
        values = self.model_dump(include=set(AuthoredEventComposition.model_fields))
        values["current_situation"] = self.fact_texts()
        return AuthoredEventComposition.model_validate(values)


class OpeningOptions(AuthoringModel):
    mode: Literal["auto", "authored"]
    location: OpeningLocation
    situation: str | None = Field(default=None, min_length=1, max_length=800)
    resources: InitialResources | None = None
    world_clock: WorldClock | None = None
    participant_keys: list[AssetKey] = Field(default_factory=list, max_length=20)
    visible_status: Text | None = None
    scene_text: Annotated[str, StringConstraints(strip_whitespace=False, min_length=1, max_length=60000)] | None = None
    closing_prompt: str = Field(default="", max_length=1200)
    action_preview: ActionPreviewResult | None = None

    @model_validator(mode="before")
    @classmethod
    def discard_legacy_temporary_assets(cls, data):
        if isinstance(data, dict) and "temporary_assets" in data:
            return {key: value for key, value in data.items() if key != "temporary_assets"}
        return data

    @model_validator(mode="after")
    def validate_mode(self):
        if self.scene_text is not None and not self.scene_text.strip():
            raise ValueError("开场正文不能为空白")
        if self.mode == "authored" and not self.scene_text:
            raise ValueError("自带正文需要开场正文")
        if self.mode == "auto" and (self.scene_text or self.action_preview or self.closing_prompt):
            raise ValueError("正文、结束提示和行动建议属于自带正文模式")
        return self


ParagraphIndex = Annotated[int, Field(strict=True, ge=1)]
_ACCEPTED_CHANGE = TypeAdapter(AcceptedNPCFieldChange)


class CompiledContinuityEntry(AuthoringModel):
    item: ContinuityItemDraft
    reason: str
    evidence_paragraphs: list[ParagraphIndex] = Field(min_length=1, max_length=8)

    def resolve(self, documents: dict[int, str]) -> ContinuityCreateOperation:
        return ContinuityCreateOperation(
            operation="create", item=self.item, reason=self.reason,
            evidence_ids=[documents[index] for index in self.evidence_paragraphs],
        )


class CompiledNPCFieldChange(AuthoringModel):
    field_name: SCALAR_FIELD_LITERAL | Literal["known_abilities"]
    operation: Literal["set", "add"] = "set"
    old_value: str | None = None
    new_value: str | None = None
    change_basis: str | None = None
    additions: list[KnownAbility] | None = None
    source: Literal["proposal", "current_state_sync"] = "proposal"
    evidence_paragraphs: list[ParagraphIndex] = Field(default_factory=list)

    def resolve(self, *, npc_id: str, name: str, documents: dict[int, str]) -> AcceptedNPCFieldChange:
        fields = self.model_dump(exclude={"field_name", "evidence_paragraphs"}, exclude_none=True)
        return _ACCEPTED_CHANGE.validate_python({
            **fields, "field": self.field_name, "npc_id": npc_id, "canonical_name": name,
            "turn_index": 0, "evidence_ids": [documents[index] for index in self.evidence_paragraphs],
        })


class CompiledNPCUpdate(AuthoringModel):
    npc_key: AssetKey
    last_scene_summary: Annotated[str, Field(min_length=1, max_length=NPC_LAST_SCENE_SUMMARY_MAX_LENGTH)] | None = None
    field_changes: list[CompiledNPCFieldChange] = Field(default_factory=list)

    @field_validator("field_changes", mode="before")
    @classmethod
    def _discard_legacy_attitude_changes(cls, changes):
        if isinstance(changes, list):
            return [
                change for change in changes
                if not isinstance(change, dict) or change.get("field_name") != "attitude_to_player"
            ]
        return changes


class CompiledOpening(AuthoringModel):
    summary: Text
    action_preview: ActionPreviewResult | None = None
    continuity: list[CompiledContinuityEntry] = Field(default_factory=list)
    npc_updates: list[CompiledNPCUpdate] = Field(default_factory=list)


class OpeningPreset(AuthoringModel):
    schema_version: Literal[1] = 1
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=600)
    config: InitConfig
    campaign_setup: CampaignSetupProposal
    opening: OpeningOptions
    settings: list[PresetSetting] = Field(default_factory=list, max_length=100)
    npcs: list[PresetNPC] = Field(default_factory=list, max_length=100)
    events: list[PresetEvent] = Field(default_factory=list, max_length=100)
    compiled_opening: CompiledOpening | None = None

    @field_validator("schema_version", mode="before")
    @classmethod
    def validate_version(cls, value):
        if type(value) is not int:
            raise ValueError("预设版本必须是整数")
        return value

    @field_validator("events")
    @classmethod
    def validate_event_sources(cls, events, info: ValidationInfo):
        # Existing archives keep their public references for recovery and editing.
        if (info.context or {}).get("stored"):
            return events
        public = {(setting.key, fact.key) for setting in info.data.get("settings", [])
                  for fact in setting.public_facts}
        for index, event in enumerate(events):
            for pos, ref in enumerate(event.source_facts):
                if (ref.setting_key, ref.fact_key) in public:
                    raise ValueError(f"events.{index}.source_facts.{pos} 只能引用隐藏事实，请移除公开事实引用")
        return events

    @model_validator(mode="after")
    def validate_references(self):
        if sum(event.status == "staged" for event in self.events) > 1:
            raise ValueError("开场最多有一个待切入事件")

        for field in ("settings", "npcs", "events"):
            seen = set()
            for index, item in enumerate(getattr(self, field)):
                if item.key in seen:
                    raise ValueError(f"{field}.{index}.key 存在重复资产键")
                seen.add(item.key)

        settings = {setting.key: setting for setting in self.settings}
        npcs = {npc.key: npc for npc in self.npcs}
        setting_names = set()
        for index, setting in enumerate(self.settings):
            name = normalize_compact_key(setting.name)
            if not name or name in setting_names:
                raise ValueError(f"settings.{index}.name 为空或重复")
            setting_names.add(name)
            require_keys(setting.related_setting_keys, settings.keys() - {setting.key},
                         f"settings.{index}.related_setting_keys")

        names = {normalize_compact_key(self.config.protagonist_name)}
        for index, npc in enumerate(self.npcs):
            for raw in (npc.name, *npc.aliases):
                name = normalize_compact_key(raw)
                if not name or name in names:
                    raise ValueError(f"npcs.{index} 的姓名或别名为空或重复")
                names.add(name)
            require_keys(npc.source_setting_keys, settings, f"npcs.{index}.source_setting_keys")

        require_keys(self.opening.participant_keys,
                     {npc.key for npc in self.npcs if npc.status == "active"},
                     "opening.participant_keys")
        for index, event in enumerate(self.events):
            require_keys(event.actors, npcs, f"events.{index}.actors")
            require_keys(event.source_setting_keys, settings, f"events.{index}.source_setting_keys")
            if event.source_facts:
                if len(event.source_setting_keys) != 1:
                    raise ValueError(f"events.{index}.source_facts 需要一个来源 Setting")
                setting = settings[event.source_setting_keys[0]]
                require_keys(
                    [(ref.setting_key, ref.fact_key) for ref in event.source_facts],
                    {(setting.key, fact.key) for fact in setting.public_facts + setting.hidden_facts},
                    f"events.{index}.source_facts",
                )
        return self

    @model_validator(mode="after")
    def validate_protagonist(self):
        if not self.config.protagonist_introduction:
            raise ValueError("config.protagonist_introduction 主角介绍不能为空")
        return self


    @model_validator(mode="after")
    def validate_compiled_opening(self):
        compiled = self.compiled_opening
        if compiled is None:
            return self
        if self.opening.mode != "authored":
            raise ValueError("仅自带正文预设可包含 compiled_opening")
        documents = {
            document.paragraph_index: document.document_id
            for document in build_turn_documents(
                scene_id="opening", turn_index=0, user_input="", scene_text=self.opening.scene_text,
            )
        }
        active = {npc.key: npc for npc in self.npcs if npc.status == "active"}
        require_keys([update.npc_key for update in compiled.npc_updates], active,
                     "compiled_opening.npc_updates")
        for entry in compiled.continuity:
            require_keys(entry.evidence_paragraphs, documents, "compiled_opening.continuity.evidence_paragraphs")
            entry.resolve(documents)
        for update in compiled.npc_updates:
            if len({change.field_name for change in update.field_changes}) != len(update.field_changes):
                raise ValueError("compiled_opening.npc_updates.field_changes 包含重复字段")
            for change in update.field_changes:
                require_keys(change.evidence_paragraphs, documents, "compiled_opening.npc_updates.evidence_paragraphs")
                change.resolve(npc_id=update.npc_key, name=active[update.npc_key].name, documents=documents)
                if change.field_name == "last_scene_summary" and change.new_value != update.last_scene_summary:
                    raise ValueError("NPC 最近场景摘要与字段变更不一致")
        return self


def require_keys(keys, available, path):
    if len(keys) != len(set(keys)):
        raise ValueError(f"{path} 包含重复引用")
    for index, key in enumerate(keys):
        if key not in available:
            raise ValueError(f"{path}.{index} 引用了不可用的条目")
