"""Stage-aware PolicyEngine enforcing least-privilege agent tool permissions."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from specgavel.models import PolicyDecision, RunState


class PolicyViolationError(PermissionError):
    """Raised when an agent attempts a tool action forbidden in the current stage."""


class HumanApprovalRequiredError(RuntimeError):
    """Raised when an action requires explicit human sign-off via WAIT_USER."""


@runtime_checkable
class PolicyEngine(Protocol):
    """Authorizes or blocks tool invocations based on pipeline stage and role."""

    def authorize(
        self, stage: str, actor_role: str, tool_name: str, args: dict[str, Any]
    ) -> PolicyDecision:
        ...


# Stage -> Tool -> PolicyDecision matrix
_DEFAULT_MATRIX: dict[str, dict[str, PolicyDecision]] = {
    RunState.SPEC_ANALYSIS.value: {
        "read_spec": PolicyDecision.ALLOW,
        "read_traces": PolicyDecision.ALLOW,
        "modify_contract": PolicyDecision.REQUIRE_HUMAN_APPROVAL,
        "modify_oracle": PolicyDecision.REQUIRE_HUMAN_APPROVAL,
        "allocate_subject": PolicyDecision.DENY,
        "reset_subject": PolicyDecision.DENY,
        "patch_glue_script": PolicyDecision.DENY,
        "close_bug": PolicyDecision.DENY,
    },
    RunState.CASE_BUILD.value: {
        "read_spec": PolicyDecision.ALLOW,
        "read_traces": PolicyDecision.ALLOW,
        "patch_glue_script": PolicyDecision.ALLOW,
        "modify_contract": PolicyDecision.DENY,
        "modify_oracle": PolicyDecision.DENY,
        "allocate_subject": PolicyDecision.DENY,
        "reset_subject": PolicyDecision.DENY,
        "close_bug": PolicyDecision.DENY,
    },
    RunState.SUITE_EXECUTION.value: {
        "read_spec": PolicyDecision.ALLOW,
        "read_traces": PolicyDecision.ALLOW,
        "execute_http": PolicyDecision.ALLOW,
        "allocate_subject": PolicyDecision.ALLOW,
        "reset_subject": PolicyDecision.ALLOW,
        "patch_glue_script": PolicyDecision.REQUIRE_HUMAN_APPROVAL,
        "modify_contract": PolicyDecision.DENY,
        "modify_oracle": PolicyDecision.DENY,
        "close_bug": PolicyDecision.DENY,
    },
    "CASE_TRIAGING": {
        "read_spec": PolicyDecision.ALLOW,
        "read_traces": PolicyDecision.ALLOW,
        "reset_subject": PolicyDecision.ALLOW,
        "patch_glue_script": PolicyDecision.REQUIRE_HUMAN_APPROVAL,
        "modify_contract": PolicyDecision.DENY,
        "modify_oracle": PolicyDecision.DENY,
        "close_bug": PolicyDecision.DENY,
    },
    RunState.GLOBAL_AUDIT.value: {
        "read_spec": PolicyDecision.ALLOW,
        "read_traces": PolicyDecision.ALLOW,
        "patch_glue_script": PolicyDecision.ALLOW,
        "modify_contract": PolicyDecision.DENY,
        "modify_oracle": PolicyDecision.DENY,
        "allocate_subject": PolicyDecision.DENY,
        "reset_subject": PolicyDecision.DENY,
        "close_bug": PolicyDecision.REQUIRE_HUMAN_APPROVAL,
    },
}


class DefaultPolicyEngine:
    """Deterministic stage-by-tool permission matrix with hard anti-tamper guards."""

    def __init__(self, matrix: dict[str, dict[str, PolicyDecision]] | None = None) -> None:
        self.matrix = matrix or _DEFAULT_MATRIX

    def authorize(
        self, stage: str, actor_role: str, tool_name: str, args: dict[str, Any]
    ) -> PolicyDecision:
        # Hard guard: contracts/ and oracles/ can never be edited by any patch tool
        target_path = str(args.get("path", "")).replace("\\", "/")
        if tool_name == "patch_glue_script" and (
            target_path.startswith("contracts/")
            or "/contracts/" in target_path
            or target_path.startswith("oracles/")
            or "/oracles/" in target_path
        ):
            return PolicyDecision.DENY

        # In regression audit, allow closing a bug ONLY if regression_verified=True
        if stage == RunState.GLOBAL_AUDIT.value and tool_name == "close_bug":
            if args.get("regression_verified") is True:
                return PolicyDecision.ALLOW
            return PolicyDecision.REQUIRE_HUMAN_APPROVAL

        stage_rules = self.matrix.get(stage, {})
        return stage_rules.get(tool_name, PolicyDecision.DENY)
