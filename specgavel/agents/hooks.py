"""Three-layer deterministic QualityHooks (Input, Execution, Before-Delivery)."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from specgavel.models import AmbiguityStatus, EvidenceBundle, HookPhase, SpecContract


@runtime_checkable
class QualityHook(Protocol):
    phase: HookPhase

    def run(self, context: dict[str, Any]) -> tuple[bool, list[str]]:
        ...


class InputSpecHook:
    """Input Gate (POST_DESIGN): ensures spec has no unresolved ambiguity and vectors exist."""

    phase = HookPhase.POST_DESIGN

    def run(self, context: dict[str, Any]) -> tuple[bool, list[str]]:
        spec: SpecContract | None = context.get("spec")
        vectors: list[Any] = context.get("vectors", [])
        reasons: list[str] = []

        if spec is None:
            return False, ["Missing SpecContract in context"]
        ambiguous = [
            r.rule_id for r in spec.rules if r.ambiguity_status == AmbiguityStatus.NEEDS_CLARIFICATION
        ]
        if ambiguous:
            reasons.append(f"Unresolved spec ambiguities: {', '.join(ambiguous)}")
        if not vectors:
            reasons.append("No TestVectorContract entries bound to SpecContract")
        return len(reasons) == 0, reasons


class PreExecutionGateHook:
    """Execution Gate (PRE_EXECUTION): verifies preflight health and non-empty hashes."""

    phase = HookPhase.PRE_EXECUTION

    def run(self, context: dict[str, Any]) -> tuple[bool, list[str]]:
        preflight_passed = bool(context.get("preflight_passed", False))
        tampered = context.get("tampered_files", [])
        reasons: list[str] = []

        if not preflight_passed:
            reasons.append("Pre-flight gate did not pass")
        if tampered:
            reasons.append(f"Tampered contract files detected: {', '.join(tampered)}")
        return len(reasons) == 0, reasons


class BeforeDeliveryGateHook:
    """Delivery Gate (BEFORE_DELIVERY): validates coverage, evidence completeness, and open bugs."""

    phase = HookPhase.BEFORE_DELIVERY

    def __init__(self, fail_on_open_bugs: bool = True) -> None:
        self.fail_on_open_bugs = fail_on_open_bugs

    def run(self, context: dict[str, Any]) -> tuple[bool, list[str]]:
        bundle: EvidenceBundle | None = context.get("bundle")
        reasons: list[str] = []
        if bundle is None:
            return False, ["Missing EvidenceBundle"]
        if not bundle.preflight_passed:
            reasons.append("Preflight check failed")
        if bundle.deterministic_audit is None:
            reasons.append("DeterministicAuditResult missing")
        else:
            if bundle.deterministic_audit.tampered_files:
                reasons.append(
                    f"Tampered files: {', '.join(bundle.deterministic_audit.tampered_files)}"
                )
            if bundle.deterministic_audit.uncovered_rule_ids:
                reasons.append(
                    f"Uncovered rules: {', '.join(bundle.deterministic_audit.uncovered_rule_ids)}"
                )
        if self.fail_on_open_bugs and bundle.bug_reports:
            open_ids = [b.bug_id for b in bundle.bug_reports]
            reasons.append(f"Unresolved bugs discovered: {', '.join(open_ids)}")
        return len(reasons) == 0, reasons


class HookRegistry:
    """Executes registered deterministic hooks for a given HookPhase."""

    def __init__(self, hooks: list[QualityHook] | None = None) -> None:
        self._hooks: list[QualityHook] = list(hooks or [])

    def register(self, hook: QualityHook) -> None:
        self._hooks.append(hook)

    def run_phase(self, phase: HookPhase, context: dict[str, Any]) -> tuple[bool, list[str]]:
        all_reasons: list[str] = []
        passed = True
        for hook in self._hooks:
            if hook.phase != phase:
                continue
            ok, reasons = hook.run(context)
            if not ok:
                passed = False
            all_reasons.extend(reasons)
        return passed, all_reasons
