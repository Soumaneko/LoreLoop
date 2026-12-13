"""Initial Event design before actor creation and final composition."""

import json
from typing import cast

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.llm import LLMGateway
from app.core.llm.schema import display_schema_json

from .schemas import DirectorEventActorRole

CONCEPTION_PROMPT_TARGET = 100
CONCEPTION_HARD_LIMIT = 200


class DirectorEventDesign(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    current_story_direction: str = Field(min_length=1)
    conception: str = Field(min_length=1, max_length=CONCEPTION_HARD_LIMIT)
    subject: str = Field(min_length=1)
    actor_roles: list[DirectorEventActorRole] = Field(max_length=6)
    additional_npcs: list[DirectorEventActorRole] = Field(max_length=3)
    conflict_core: str = Field(min_length=1)

    @model_validator(mode="after")
    def unique_references(self):
        keys = [role.actor_key for role in [*self.actor_roles, *self.additional_npcs]]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate actor_key across actor lists")
        return self


class DirectorEventDesigner:
    def __init__(self, llm: LLMGateway):
        self.llm = llm

    def design(
        self, *, input_data: dict, trace_id: str | None = None,
    ) -> DirectorEventDesign:
        """Create the initial design from prepared Event creation inputs."""
        required_keys = {
            actor["actor_key"]
            for actor in json.loads(input_data["required_actors_json"])
        }

        def validate_design(design: DirectorEventDesign) -> None:
            if {role.actor_key for role in design.actor_roles} != required_keys:
                raise ValueError("actor_roles must cover exactly every required actor_key")

        return cast(
            DirectorEventDesign,
            self.llm.run(
                task="director_event_design",
                input_data={
                    **input_data,
                    "output_schema_json": display_schema_json(
                        DirectorEventDesign,
                        max_lengths={"conception": CONCEPTION_PROMPT_TARGET},
                    ),
                },
                output_schema=DirectorEventDesign,
                temperature=0.3,
                trace_id=trace_id,
                output_validator=validate_design,
            ),
        )
