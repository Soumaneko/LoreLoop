from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable

from pydantic import BaseModel, ValidationError

from app.core.cancellation import raise_if_cancelled
from app.core.llm.errors import LLMOutputParseError, LLMOutputValidationError, LLMProviderError
from app.core.llm.schema import display_schema_json

from .schemas import (
    DirectorDecisionBatch,
    DirectorGuidance,
    DirectorPhase,
    DirectorSkillExecution,
    DirectorSkillExecutionBatch,
    DirectorSkillSpec,
)

if TYPE_CHECKING:
    from app.runtime.director_mutation import DirectorPendingMutationPlan


DIRECTOR_MODEL_FAILURES = (LLMOutputParseError, LLMOutputValidationError, LLMProviderError)


class DirectorRequestRejected(ValueError):
    """A skill request or its proposed output cannot be used."""


@dataclass(frozen=True)
class DirectorWarning:
    code: str
    message: str


@dataclass(frozen=True)
class DirectorSkillMutation:
    output: dict
    plan: DirectorPendingMutationPlan


def _guidance_key(guidance) -> str:
    if isinstance(guidance, DirectorGuidance):
        return json.dumps(
            {"name": guidance.name, "purpose": guidance.purpose},
            ensure_ascii=False,
            sort_keys=True,
        )
    return json.dumps(str(guidance), ensure_ascii=False, sort_keys=True)


def _guidance_text(guidance) -> str:
    """Forward guidance to handlers.

    Structured guidance forwards ``name: purpose`` and intentionally discards
    the ``description`` honeypot.
    """
    if isinstance(guidance, DirectorGuidance):
        return f"{guidance.name}: {guidance.purpose}"
    return str(guidance)


def _guidance_ok(guidance) -> bool:
    if isinstance(guidance, DirectorGuidance):
        return bool(
            guidance.name.strip()
            and guidance.purpose.strip()
            and guidance.description.strip()
        )
    return bool(str(guidance).strip())


DirectorSkillHandler = Callable[[BaseModel, str | None], BaseModel | dict | DirectorSkillMutation | None]
DirectorArgumentsValidator = Callable[[BaseModel], None]
#: Validates the full set of parsed arguments for one skill within a batch.
DirectorBatchValidator = Callable[[list[BaseModel]], None]


@dataclass(frozen=True)
class _RegisteredSkill:
    spec: DirectorSkillSpec
    arguments_model: type[BaseModel]
    handler: DirectorSkillHandler
    arguments_validator: DirectorArgumentsValidator | None
    batch_validator: DirectorBatchValidator | None


class DirectorSkillService:
    """Small registry that owns skill discovery, validation, and execution."""

    def __init__(self) -> None:
        self._skills: dict[str, _RegisteredSkill] = {}
        self.last_warnings: list[DirectorWarning] = []
        self.last_mutations: list[DirectorPendingMutationPlan] = []

    def register(
        self,
        *,
        name: str,
        description: str,
        phases: set[DirectorPhase],
        mutates: bool,
        arguments_model: type[BaseModel],
        handler: DirectorSkillHandler,
        arguments_validator: DirectorArgumentsValidator | None = None,
        max_requests_per_batch: int | None = None,
        batch_validator: DirectorBatchValidator | None = None,
        input_targets: dict[str | tuple[str, ...], int] | None = None,
        prompt_rules: dict[str, str] | None = None,
    ) -> None:
        if name in self._skills:
            raise ValueError(f"director skill already registered: {name}")
        if not phases:
            raise ValueError("director skill must support at least one phase")
        if mutates and "generation" in phases:
            raise ValueError(
                "mutating director skills cannot run during generation"
            )
        spec = DirectorSkillSpec(
            name=name,
            description=description,
            phases=sorted(phases),
            mutates=mutates,
            input_schema=json.loads(display_schema_json(
                arguments_model,
                max_lengths=input_targets or {},
            )),
            max_requests_per_batch=max_requests_per_batch,
            prompt_rules=prompt_rules or {},
        )
        self._skills[name] = _RegisteredSkill(
            spec=spec,
            arguments_model=arguments_model,
            handler=handler,
            arguments_validator=arguments_validator,
            batch_validator=batch_validator,
        )

    def specs_for_phase(self, phase: DirectorPhase) -> list[DirectorSkillSpec]:
        return [
            registered.spec
            for registered in self._skills.values()
            if phase in registered.spec.phases
        ]

    def validate_batch(
        self,
        batch: DirectorDecisionBatch,
        *,
        phase: DirectorPhase,
    ) -> None:
        request_keys = [
            (
                request.skill,
                json.dumps(
                    request.arguments,
                    ensure_ascii=False,
                    sort_keys=True,
                ),
                _guidance_key(request.guidance),
            )
            for request in batch.requests
        ]
        if len(request_keys) != len(set(request_keys)):
            raise DirectorRequestRejected("duplicate director skill request in one batch")
        request_counts: dict[str, int] = {}
        arguments_by_skill: dict[str, list[BaseModel]] = {}
        for request in batch.requests:
            registered = self._skills.get(request.skill)
            if registered is None or phase not in registered.spec.phases:
                problem = (
                    f"unknown director skill: {request.skill}" if registered is None
                    else f"director skill {request.skill} is unavailable in {phase}"
                )
                available = [spec.name for spec in self.specs_for_phase(phase)]
                raise DirectorRequestRejected(
                    f"{problem}; available skills: {available}"
                )
            if not _guidance_ok(request.guidance):
                raise DirectorRequestRejected("director skills require guidance")
            request_counts[request.skill] = (
                request_counts.get(request.skill, 0) + 1
            )
            limit = registered.spec.max_requests_per_batch
            if limit is not None and request_counts[request.skill] > limit:
                raise DirectorRequestRejected(
                    f"director skill {request.skill} allows at most "
                    f"{limit} request(s) per batch"
                )
            try:
                arguments = registered.arguments_model.model_validate(request.arguments)
            except ValidationError as exc:
                raise DirectorRequestRejected(str(exc)) from exc
            arguments_by_skill.setdefault(request.skill, []).append(arguments)
            if registered.arguments_validator is not None:
                registered.arguments_validator(arguments)
        for skill, arguments in arguments_by_skill.items():
            batch_validator = self._skills[skill].batch_validator
            if batch_validator is not None:
                batch_validator(arguments)
        if phase == "confirmation":
            maintenance = (
                getattr(args, "root", args)
                for args in arguments_by_skill.get("maintain_event", [])
            )
            resolved_event_ids = {
                args.event_id for args in maintenance if "resolve" in args.tasks
            }
            if any(
                args.event_id in resolved_event_ids
                for args in arguments_by_skill.get("bind_event_actor", [])
            ):
                raise DirectorRequestRejected("cannot bind an actor and resolve the same Event in one batch")

    def execute_batch(
        self,
        batch: DirectorDecisionBatch,
        *,
        phase: DirectorPhase,
        max_workers: int = 1,
        output_model: type[BaseModel] | None = None,
    ) -> DirectorSkillExecutionBatch:
        self.last_warnings = []
        self.last_mutations = []
        self.validate_batch(batch, phase=phase)
        if max_workers < 1:
            raise ValueError("director skill max_workers must be >= 1")

        def execute(request):
            raise_if_cancelled()
            try:
                execution, mutation = self._execute_request(request, output_model)
            except (*DIRECTOR_MODEL_FAILURES, DirectorRequestRejected) as exc:
                return None, None, DirectorWarning(
                    code="director_request_execution_failed",
                    message=f"{request.skill} ({request.request_id}): {exc}",
                )
            return execution, mutation, None

        if len(batch.requests) < 2 or max_workers == 1:
            results = [execute(request) for request in batch.requests]
        else:
            with ThreadPoolExecutor(
                max_workers=min(max_workers, len(batch.requests)),
                thread_name_prefix="director-skill",
            ) as executor:
                futures = [
                    executor.submit(copy_context().run, execute, request)
                    for request in batch.requests
                ]
                results = [future.result() for future in futures]
        raise_if_cancelled()
        executions = []
        for execution, mutation, warning in results:
            if warning is not None:
                self.last_warnings.append(warning)
            if mutation is not None:
                self.last_mutations.append(mutation)
            if execution is not None:
                executions.append(execution)
        return DirectorSkillExecutionBatch(executions=executions)

    def _execute_request(self, request, output_model):
        registered = self._skills[request.skill]
        arguments = registered.arguments_model.model_validate(
            request.arguments
        )
        guidance = _guidance_text(request.guidance)
        raw_output = registered.handler(arguments, guidance)
        mutation = None
        if isinstance(raw_output, DirectorSkillMutation):
            mutation = raw_output.plan
            raw_output = raw_output.output
        if raw_output is None:
            output = {}
        elif isinstance(raw_output, BaseModel):
            output = raw_output.model_dump(mode="json")
        elif isinstance(raw_output, dict):
            output = raw_output
        else:
            raise TypeError(
                "director skill handler must return BaseModel, dict, or None"
            )
        if output_model is not None:
            try:
                output = output_model.model_validate(output).model_dump(mode="json")
            except ValidationError as exc:
                raise DirectorRequestRejected(str(exc)) from exc
        return (
            DirectorSkillExecution(
                request_id=request.request_id,
                skill=request.skill,
                output=output,
                guidance=guidance,
            ),
            mutation,
        )
