"""Two-tier audit gate: zero-LLM deterministic checks + optional semantic verifier."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from specgavel.harness_guard.lock import verify_contract_hashes
from specgavel.models import (
    AssertionEvaluation,
    ContractHashes,
    DeterministicAuditResult,
    OracleEvaluation,
    SpecContract,
    TestVectorContract,
    VerifierFinding,
)


class SemanticVerifier(Protocol):
    """Optional LLM verifier consuming only SpecContract + redacted Evidence."""

    def audit(
        self, spec: SpecContract, vectors: list[TestVectorContract]
    ) -> list[VerifierFinding]:
        ...


class DeterministicAuditGate:
    """Zero-cost, deterministic coverage, state-assertion, and anti-tamper audit."""

    def evaluate(
        self,
        spec: SpecContract,
        vectors: list[TestVectorContract],
        assertion_results: list[AssertionEvaluation],
        oracle_results: list[OracleEvaluation],
        locked_hashes: ContractHashes,
        spec_path: Path,
        root_dir: Path,
        expected_rule_ids: list[str] | None = None,
    ) -> tuple[DeterministicAuditResult, list[VerifierFinding]]:
        total_rule_ids = (
            expected_rule_ids
            if expected_rule_ids is not None
            else [r.rule_id for r in spec.rules]
        )
        covered_rules = {a.source_rule_id for a in assertion_results} | {
            o.source_rule_id for o in oracle_results
        }
        uncovered = [rid for rid in total_rule_ids if rid not in covered_rules]

        # Check which rules have at least one state_diff/async_state assertion or pure oracle
        rules_with_state_or_oracle: set[str] = {o.source_rule_id for o in oracle_results}
        for vec in vectors:
            for ast in vec.assertions:
                if ast.target_layer in {"state_diff", "async_state"}:
                    rules_with_state_or_oracle.add(ast.source_rule_id)

        rules_without_state = [
            rid for rid in covered_rules if rid not in rules_with_state_or_oracle
        ]
        tampered = verify_contract_hashes(locked_hashes, spec_path, root_dir=root_dir)
        cov_rate = (
            round((len(total_rule_ids) - len(uncovered)) / len(total_rule_ids), 4)
            if total_rule_ids
            else 1.0
        )

        passed = (not uncovered) and (not tampered)
        audit_result = DeterministicAuditResult(
            passed=passed,
            rule_coverage_rate=cov_rate,
            uncovered_rule_ids=uncovered,
            rules_without_state_or_oracle=sorted(rules_without_state),
            tampered_files=tampered,
        )

        findings: list[VerifierFinding] = []
        for rid in uncovered:
            findings.append(
                VerifierFinding(
                    severity="blocker",
                    source_rule_id=rid,
                    finding_type="missing_rule_coverage",
                    detail=f"Rule {rid} has zero executed assertions or oracles.",
                )
            )
        for rid in rules_without_state:
            findings.append(
                VerifierFinding(
                    severity="warning",
                    source_rule_id=rid,
                    finding_type="missing_state_check",
                    detail=f"Rule {rid} only checks HTTP response without StateObserver diff or Oracle.",
                )
            )
        return audit_result, findings
