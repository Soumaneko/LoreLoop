from __future__ import annotations

from functools import partial
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.ids import new_hex_id
from app.core.text import eligible_highlight_term
from app.core.time import utc_now


SettingKind = Literal["faction", "location", "item", "lore"]
SettingFact = Annotated[str, Field(min_length=1, max_length=100)]
SettingID = Annotated[str, Field(min_length=1, max_length=100)]


_new_setting_id = partial(new_hex_id, prefix="setting", length=12)


def setting_appears_in_text(name: str, folded_text: str) -> bool:
    """What counts as an effective setting mention in folded body text."""
    term = str(name).strip()
    return eligible_highlight_term(term) and term.casefold() in folded_text


def clean_setting_aliases(name: str, aliases: list[str]) -> list[str]:
    cleaned: list[str] = []
    seen = {name.casefold()}
    for value in aliases:
        term = value.strip()
        key = term.casefold()
        if not term or key in seen:
            continue
        seen.add(key)
        cleaned.append(term)
    return cleaned


def setting_match_terms(setting) -> list[str]:
    """Stripped, eligible name and alias terms used for mention matching."""
    terms: list[str] = []
    seen: set[str] = set()
    for raw in [setting.name, *setting.aliases]:
        term = str(raw).strip()
        key = term.casefold()
        if not eligible_highlight_term(term) or key in seen:
            continue
        seen.add(key)
        terms.append(term)
    return terms


def setting_matches_text(setting, folded_text: str) -> bool:
    """Whether a setting's name or an alias appears in folded body text."""
    return any(
        setting_appears_in_text(term, folded_text)
        for term in setting_match_terms(setting)
    )


class SettingCreateOutput(BaseModel):
    """Creative output produced by the dedicated Setting creator."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=10)
    summary: str = Field(min_length=1, max_length=100)
    public_facts: list[SettingFact] = Field(default_factory=list, max_length=5)
    hidden_facts: list[SettingFact] = Field(default_factory=list, max_length=3)

    @field_validator("public_facts", "hidden_facts")
    @classmethod
    def _clean_facts(cls, values: list[str]) -> list[str]:
        cleaned = [str(value).strip() for value in values if str(value).strip()]
        if len(cleaned) != len(set(cleaned)):
            raise ValueError("setting facts must be unique")
        return cleaned

    @model_validator(mode="after")
    def _require_concrete_facts(self):
        if not self.public_facts and not self.hidden_facts:
            raise ValueError("setting requires at least one concrete fact")
        overlap = set(self.public_facts) & set(self.hidden_facts)
        if overlap:
            raise ValueError("a setting fact cannot be both public and hidden")
        return self


class WorldSetting(BaseModel):
    """A static, Director-created non-character world asset."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    setting_id: SettingID = Field(default_factory=_new_setting_id)
    kind: SettingKind
    name: str = Field(min_length=1, max_length=10)
    aliases: list[str] = Field(default_factory=list)
    summary: str = Field(min_length=1, max_length=100)
    public_facts: list[SettingFact] = Field(default_factory=list, max_length=5)
    hidden_facts: list[SettingFact] = Field(default_factory=list, max_length=3)
    related_setting_ids: list[SettingID] = Field(default_factory=list, max_length=6)
    created_turn: int = Field(ge=0)
    created_at: str = Field(default_factory=utc_now)
    updated_at: str = Field(default_factory=utc_now)
    hit_count: int = Field(default=0, ge=0)

    @field_validator("public_facts", "hidden_facts", "related_setting_ids")
    @classmethod
    def _unique_values(cls, values: list[str]) -> list[str]:
        cleaned = [str(value).strip() for value in values if str(value).strip()]
        if len(cleaned) != len(set(cleaned)):
            raise ValueError("setting list values must be unique")
        return cleaned

    @model_validator(mode="after")
    def _validate_setting(self):
        if not self.public_facts and not self.hidden_facts:
            raise ValueError("setting requires at least one concrete fact")
        if set(self.public_facts) & set(self.hidden_facts):
            raise ValueError("a setting fact cannot be both public and hidden")
        if self.setting_id in self.related_setting_ids:
            raise ValueError("setting cannot relate to itself")
        self.aliases = clean_setting_aliases(self.name, self.aliases)
        return self

    def director_view(self) -> dict:
        return self.model_dump(
            mode="json",
            exclude={"created_at", "updated_at", "hit_count", "aliases"},
        )

    def reference_view(self) -> dict:
        """Compact identity used for Director selection and asset creation."""
        return self.model_dump(
            mode="json",
            include={
                "setting_id",
                "kind",
                "name",
                "summary",
            },
        )

    def dedup_view(self) -> dict:
        """Name-level identity used by the Setting creator for deduplication."""
        return self.model_dump(
            mode="json",
            include={
                "kind",
                "name",
                "summary",
            },
        )

    def public_view(self) -> dict:
        return self.model_dump(
            mode="json",
            include={
                "setting_id",
                "kind",
                "name",
                "aliases",
                "summary",
                "public_facts",
                "related_setting_ids",
            },
        )
