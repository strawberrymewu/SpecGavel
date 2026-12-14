"""Controlled ToolGateway routing all agent tool calls through PolicyEngine + audit log."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable, Protocol, runtime_checkable

from specgavel.agents.policy import (
    DefaultPolicyEngine,
    HumanApprovalRequiredError,
    PolicyEngine,
    PolicyViolationError,
)
from specgavel.models import PolicyDecision, ToolAuditEntry


@runtime_checkable
class ToolGateway(Protocol):
    def invoke(
        self, stage: str, actor_role: str, tool_name: str, args: dict[str, Any]
    ) -> dict[str, Any]:
        ...


class ControlledToolGateway:
    """Enforces PolicyEngine authorization and records an immutable audit trail."""

    def __init__(self, policy_engine: PolicyEngine | None = None) -> None:
        self.policy_engine: PolicyEngine = policy_engine or DefaultPolicyEngine()
        self._tools: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {}
        self.audit_log: list[ToolAuditEntry] = []

    def register(
        self, tool_name: str, handler: Callable[[dict[str, Any]], dict[str, Any]]
    ) -> None:
        self._tools[tool_name] = handler

    def invoke(
        self, stage: str, actor_role: str, tool_name: str, args: dict[str, Any]
    ) -> dict[str, Any]:
        decision = self.policy_engine.authorize(stage, actor_role, tool_name, args)
        entry = ToolAuditEntry(
            timestamp=datetime.now(timezone.utc),
            stage=stage,
            actor_role=actor_role,
            tool_name=tool_name,
            decision=decision,
            detail=f"args_keys={sorted(args.keys())}",
        )
        self.audit_log.append(entry)

        if decision == PolicyDecision.DENY:
            raise PolicyViolationError(
                f"PolicyEngine denied '{tool_name}' for role='{actor_role}' at stage='{stage}'"
            )
        if decision == PolicyDecision.REQUIRE_HUMAN_APPROVAL:
            raise HumanApprovalRequiredError(
                f"Action '{tool_name}' at stage='{stage}' requires WAIT_USER human approval"
            )

        handler = self._tools.get(tool_name)
        if handler is None:
            raise KeyError(f"Tool '{tool_name}' is not registered in ToolGateway")
        return handler(args)
