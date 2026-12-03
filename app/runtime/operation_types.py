from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


RecoveryKind = Literal["generation", "confirmation", "initialization"]


@dataclass(frozen=True)
class OperationPolicy:
    operation_type: str
    exclusive_key: str
    player_visible: bool = False
    cancellable: bool = False
    recovery_kind: RecoveryKind | None = None


OPERATION_POLICIES = {
    policy.operation_type: policy
    for policy in (
        OperationPolicy(
            "generation",
            "generation",
            player_visible=True,
            cancellable=True,
            recovery_kind="generation",
        ),
        OperationPolicy(
            "rephrase",
            "generation",
            player_visible=True,
            cancellable=True,
            recovery_kind="generation",
        ),
        OperationPolicy(
            "reroll",
            "generation",
            player_visible=True,
            cancellable=True,
            recovery_kind="generation",
        ),
        OperationPolicy(
            "feedback_rewrite",
            "generation",
            player_visible=True,
            cancellable=True,
            recovery_kind="generation",
        ),
        OperationPolicy(
            "opening_rewrite",
            "generation",
            player_visible=True,
            cancellable=True,
            recovery_kind="generation",
        ),
        OperationPolicy(
            "confirmation",
            "confirmation",
            player_visible=True,
            recovery_kind="confirmation",
        ),
        OperationPolicy(
            "initialization_campaign_setup",
            "initialization",
            player_visible=True,
            recovery_kind="initialization",
        ),
        OperationPolicy(
            "initialization_opening",
            "initialization",
            player_visible=True,
            recovery_kind="initialization",
        ),
    )
}


def operation_policy(operation_type: str) -> OperationPolicy:
    try:
        return OPERATION_POLICIES[operation_type]
    except KeyError as exc:
        raise ValueError(f"Unknown managed operation type: {operation_type}") from exc


PLAYER_OPERATION_TYPES = frozenset(
    operation_type
    for operation_type, policy in OPERATION_POLICIES.items()
    if policy.player_visible
)
