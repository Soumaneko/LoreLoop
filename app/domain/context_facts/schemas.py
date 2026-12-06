from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.action.schemas import ActionRetrievalTopic, Anchor
from app.domain.confirmed_history.schemas import HistorySource
from app.domain.continuity import ContinuityKind, ContinuitySelection
from app.domain.current_state.schemas import CurrentState
from app.domain.npc_profile.field_history import NPCFieldHistoryName
from app.domain.world_setting.schemas import SettingKind


class LinkedNPCFieldChange(BaseModel):
    """Diagnostics-only provenance: one NPC field node behind a relation hit."""

    model_config = ConfigDict(extra="forbid")

    npc_id: str = Field(min_length=1)
    field_name: NPCFieldHistoryName
    log_id: int = Field(ge=1)


class ContextFact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fact_id: str = Field(min_length=1)
    fact: str = Field(min_length=1)
    evidence_ids: list[str] = Field(default_factory=list, max_length=4)


class ContextFactSet(BaseModel):
    """Legacy input shape for pending drafts and narrative replay fixtures."""

    model_config = ConfigDict(extra="forbid")

    turn_focus: str = Field(min_length=1)
    facts: list[ContextFact] = Field(default_factory=list, max_length=12)

    @model_validator(mode="after")
    def _validate_unique_fact_ids(self):
        fact_ids = [fact.fact_id for fact in self.facts]
        if len(fact_ids) != len(set(fact_ids)):
            raise ValueError("fact_id values must be unique")
        return self


class ContextSearchEntity(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    aliases: list[str] = Field(default_factory=list, max_length=8)


class ContextSearchIntent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    intent_id: str = Field(min_length=1)
    focus: Literal["entity", "relationship", "location", "topic"]
    origin: Literal[
        "explicit_input",
        "matched_anchor",
        "current_context",
        "relationship",
    ] = "current_context"
    entities: list[ContextSearchEntity] = Field(default_factory=list, max_length=5)
    topics: list[str] = Field(default_factory=list, max_length=16)

    @model_validator(mode="after")
    def _validate_search_material(self):
        if not self.entities and not self.topics:
            raise ValueError("context search intent requires entities or topics")
        return self


class ContextSearchPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    intents: list[ContextSearchIntent] = Field(default_factory=list)


class SupportingEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evidence_id: str = Field(min_length=1)
    turn_index: int | None = Field(default=None, ge=0)
    text: str = Field(min_length=1)


class AdjacentEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evidence_id: str = Field(min_length=1)
    turn_index: int | None = Field(default=None, ge=0)
    text: str = Field(min_length=1)


class ContextHistoryHit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evidence_id: str = Field(min_length=1)
    source_type: HistorySource
    turn_index: int = Field(ge=0)
    scene_id: str = Field(min_length=1)
    paragraph_index: int | None = Field(default=None, ge=1)
    text: str = Field(min_length=1)
    text_truncated: bool = False
    original_text_chars: int | None = Field(default=None, ge=1)
    context_before: list[AdjacentEvidence] = Field(default_factory=list)
    context_after: list[AdjacentEvidence] = Field(default_factory=list)
    matched_intent_ids: list[str] = Field(default_factory=list)
    relation_intent_ids: list[str] = Field(default_factory=list)
    linked_continuity_ids: list[str] = Field(default_factory=list)
    linked_operations: list[
        Literal["create", "update", "resolve", "cancel"]
    ] = Field(default_factory=list)
    linked_npc_changes: list[LinkedNPCFieldChange] = Field(default_factory=list)
    linked_npc_profile_ids: list[str] = Field(default_factory=list)
    relation_match_reasons: list[str] = Field(default_factory=list)
    relation_evidence_quality: float | None = Field(default=None, ge=0)
    relation_evidence_class: str | None = Field(default=None)
    matched_entities: list[str] = Field(default_factory=list)
    matched_topics: list[str] = Field(default_factory=list)
    score: float = Field(ge=0)
    supporting_evidence_ids: list[str] = Field(default_factory=list)
    supporting_evidence: list[SupportingEvidence] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_evidence_consistency(self):
        if not self.matched_intent_ids and not self.relation_intent_ids:
            raise ValueError(
                "history hit requires direct or continuity-relation intent IDs"
            )
        if self.text_truncated:
            if (
                self.original_text_chars is None
                or self.original_text_chars <= len(self.text)
            ):
                raise ValueError(
                    "truncated evidence requires a larger original_text_chars"
                )
        elif self.original_text_chars is not None:
            raise ValueError(
                "original_text_chars is only valid for truncated evidence"
            )
        supporting_ids = set(self.supporting_evidence_ids)
        provided_ids = {item.evidence_id for item in self.supporting_evidence}
        if supporting_ids != provided_ids:
            raise ValueError(
                "supporting_evidence_ids must match supporting_evidence exactly"
            )
        if len(self.supporting_evidence_ids) != len(supporting_ids):
            raise ValueError("supporting_evidence_ids must not contain duplicates")
        if self.evidence_id in supporting_ids:
            raise ValueError("supporting evidence must not duplicate the main evidence")
        if len(self.context_before) != len({
            item.evidence_id for item in self.context_before
        }):
            raise ValueError("context_before must not contain duplicate evidence IDs")
        if len(self.context_after) != len({
            item.evidence_id for item in self.context_after
        }):
            raise ValueError("context_after must not contain duplicate evidence IDs")
        if len(self.linked_npc_changes) != len({
            (item.npc_id, item.field_name, item.log_id)
            for item in self.linked_npc_changes
        }):
            raise ValueError(
                "linked_npc_changes must not contain duplicate nodes"
            )
        if len(self.linked_npc_profile_ids) != len(set(self.linked_npc_profile_ids)):
            raise ValueError("linked_npc_profile_ids must not contain duplicates")
        return self


class ContextHistoryEvidenceSet(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hits: list[ContextHistoryHit] = Field(default_factory=list)
    indexed_documents: int = Field(default=0, ge=0)
    indexed_turns: int = Field(default=0, ge=0)
    matched_active_continuities: int = Field(default=0, ge=0)
    matched_archived_continuities: int = Field(default=0, ge=0)
    matched_npc_profiles: int = Field(default=0, ge=0)
    valid_relation_links: int = Field(default=0, ge=0)
    relation_candidates_considered: int = Field(default=0, ge=0)
    relation_hits_added: int = Field(default=0, ge=0)
    stale_relation_links: int = Field(default=0, ge=0)
    invalid_relation_links: int = Field(default=0, ge=0)
    degraded_relation_links: int = Field(default=0, ge=0)
    npc_valid_links: int = Field(default=0, ge=0)
    npc_stale_links: int = Field(default=0, ge=0)
    npc_invalid_links: int = Field(default=0, ge=0)
    npc_degraded_links: int = Field(default=0, ge=0)
    npc_relation_candidates: int = Field(default=0, ge=0)
    npc_relation_hits_added: int = Field(default=0, ge=0)
    # issue 17: proposal-level funnel (per-intent, pre-cluster counts) so the
    # benchmark can see eligibility separately from final selection.
    direct_proposals_considered: int = Field(default=0, ge=0)
    relation_proposals_considered: int = Field(default=0, ge=0)
    relation_zero_stripped: int = Field(default=0, ge=0)
    relation_eligible_strong: int = Field(default=0, ge=0)
    relation_eligible_degraded: int = Field(default=0, ge=0)
    documents_selected_by_direct: int = Field(default=0, ge=0)
    documents_selected_by_relation: int = Field(default=0, ge=0)
    relation_augmented_on_selected_document: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _validate_global_evidence_uniqueness(self):
        seen: set[str] = set()
        for hit in self.hits:
            evidence_ids = [
                hit.evidence_id,
                *hit.supporting_evidence_ids,
                *(item.evidence_id for item in hit.context_before),
                *(item.evidence_id for item in hit.context_after),
            ]
            for evidence_id in evidence_ids:
                if evidence_id in seen:
                    raise ValueError(
                        f"evidence ID appears more than once: {evidence_id}"
                    )
                seen.add(evidence_id)
        return self


class SettingMatch(BaseModel):
    """A relevant World Setting admitted to Context Facts, public facts only."""

    model_config = ConfigDict(extra="forbid")

    setting_id: str = Field(min_length=1)
    kind: SettingKind
    name: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    public_facts: list[str] = Field(default_factory=list)
    matched_location: bool = False
    matched_name_in_input: bool = False
    matched_entities: list[str] = Field(default_factory=list)
    matched_topics: list[str] = Field(default_factory=list)
    score: float = Field(ge=0)


class SettingSelection(BaseModel):
    """Bounded selection of relevant public World Settings for retrieval."""

    model_config = ConfigDict(extra="forbid")

    settings: list[SettingMatch] = Field(default_factory=list, max_length=4)
    active_count: int = Field(default=0, ge=0)


class ContinuitySourceParagraph(BaseModel):
    """One raw confirmed-history paragraph bound to a continuity update."""

    model_config = ConfigDict(extra="forbid")

    evidence_id: str = Field(min_length=1)
    turn_index: int = Field(ge=0)
    text: str = Field(min_length=1)


class ContinuityInputItem(BaseModel):
    """A selected continuity item projected for downstream consumers.

    The accumulated ``current_state`` transcript is deliberately absent: the
    raw source paragraphs bound to the item's most recent update replace it, so
    downstream stages read primary prose instead of a synthesized (and potentially
    contaminated) state. ``source_evidence_ids`` reference the deduplicated
    paragraphs carried by the enclosing :class:`ContinuityInput`; items with no
    update carry no state and no paragraph references.
    """

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    kind: ContinuityKind
    subject: str = Field(min_length=1)
    premise: str = Field(min_length=1)
    source_evidence_ids: list[str] = Field(default_factory=list)
    entities: list[str] = Field(default_factory=list)
    location: str | None = Field(default=None)
    deadline: str | None = Field(default=None)


class ContinuityInput(BaseModel):
    """Continuity selection projected onto update-bound raw prose.

    ``source_evidence`` is deduplicated by ``evidence_id`` across every item,
    while each item keeps its own ordered references.
    """

    model_config = ConfigDict(extra="forbid")

    source_evidence: list[ContinuitySourceParagraph] = Field(
        default_factory=list
    )
    items: list[ContinuityInputItem] = Field(default_factory=list)


class ContinuityInputWarning(BaseModel):
    """A continuity paragraph that could not be resolved for retrieval."""

    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1)
    message: str = Field(min_length=1)


class RetrievedExcerpt(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evidence_id: str
    turn_index: int = Field(ge=0)
    text: str = Field(min_length=1)
    text_truncated: Literal[True] | None = None
    original_text_chars: int | None = Field(default=None, ge=1)


class RetrievedSetting(BaseModel):
    model_config = ConfigDict(extra="forbid")

    setting_id: str
    kind: SettingKind
    name: str
    summary: str
    public_facts: list[str] = Field(default_factory=list)


class RetrievedContext(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirmed_history_excerpts: list[RetrievedExcerpt] = Field(default_factory=list)
    active_continuity: list[ContinuityInputItem] = Field(default_factory=list)
    world_settings: list[RetrievedSetting] = Field(default_factory=list)


class ContextNPC(BaseModel):
    """Internal NPC identity and setting references used during retrieval."""

    name: str
    aliases: list[str] = Field(default_factory=list)
    transient_aliases: list[str] = Field(default_factory=list)
    source_setting_ids: list[str] = Field(default_factory=list)
    faction: str | None = None


class ContextFactsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_input: str = Field(min_length=1)
    current_state: CurrentState
    matched_anchors: list[Anchor] = Field(default_factory=list)
    retrieval_topics: list[ActionRetrievalTopic] = Field(default_factory=list)
    npcs: list[ContextNPC] = Field(default_factory=list)
    action_npc_names: list[str] = Field(default_factory=list)
    current_turn_index: int = Field(ge=0)
    exclude_turn_indices: frozenset[int] = frozenset()


class ContextFactsResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    search_plan: ContextSearchPlan
    history_evidence: ContextHistoryEvidenceSet
    continuity: ContinuitySelection
    settings: SettingSelection = Field(default_factory=SettingSelection)
    retrieved_context: RetrievedContext
    continuity_warnings: list[ContinuityInputWarning] = Field(
        default_factory=list
    )
