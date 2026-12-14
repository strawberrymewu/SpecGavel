"""Core Pydantic v2 data models for SpecGavel."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


class AmbiguityStatus(str, Enum):
    CLEAR = "clear"
    NEEDS_CLARIFICATION = "needs_clarification"


class RuleSpec(BaseModel):
    """Single structured business rule (minimum traceable unit)."""

    rule_id: str = Field(..., pattern=r"^RULE-[A-Z0-9_-]+$")
    title: str
    condition: str
    action: str
    constraints: list[str] = Field(default_factory=list)
    acceptance: list[str] = Field(..., min_length=1)
    target_operations: list[str] = Field(default_factory=list)
    high_risk: bool = False
    ambiguity_status: AmbiguityStatus = AmbiguityStatus.CLEAR
    clarification_questions: list[str] = Field(default_factory=list)


class SpecContract(BaseModel):
    """Compiled and lockable requirement specification contract."""

    spec_id: str
    version: str
    source_files: list[str] = Field(default_factory=list)
    openapi_ref: str | None = None
    rules: list[RuleSpec] = Field(..., min_length=1)


class AssertionOperator(str, Enum):
    EQ = "eq"
    NE = "ne"
    GT = "gt"
    GTE = "gte"
    LT = "lt"
    LTE = "lte"
    IN = "in"
    CONTAINS = "contains"
    REGEX = "regex"
    DELTA_EQ = "delta_eq"
    EXISTS = "exists"


class ContractAssertion(BaseModel):
    """Declarative assertion bound to a Spec rule with explicit state targets."""

    assertion_id: str
    source_rule_id: str
    target_layer: Literal["http_response", "state_diff", "async_state"]
    targets: list[str] = Field(default_factory=list)
    path: str
    operator: AssertionOperator
    expected: Any
    eventual_timeout_sec: float | None = None


class InputVectorSpec(BaseModel):
    """Locked business input vector preventing glue scripts from gaming inputs."""

    operation: str
    actor_role: str = "buyer"
    concurrency: int = Field(default=1, ge=1)
    business_params: dict[str, Any] = Field(default_factory=dict)


class TestVectorContract(BaseModel):
    """Complete test oracle: preconditions + locked inputs + assertions/pure oracle."""

    case_id: str
    source_rule_ids: list[str] = Field(..., min_length=1)
    baseline_targets: list[str] = Field(default_factory=list)
    state_targets: list[str] = Field(default_factory=list)
    preconditions: dict[str, Any] = Field(default_factory=dict)
    input_vector: InputVectorSpec
    assertions: list[ContractAssertion] = Field(default_factory=list)
    oracle_ref: str | None = None


class ContractSuiteFile(BaseModel):
    """Read-only contract suite stored in contracts/*.contract.yaml."""

    spec_id: str
    vectors: list[TestVectorContract] = Field(..., min_length=1)


class ContractHashes(BaseModel):
    """Three-way anti-tamper hashes covering spec, contract YAML, and oracle code."""

    spec_sha256: str
    contract_file_sha256: dict[str, str] = Field(default_factory=dict)
    oracle_file_sha256: dict[str, str] = Field(default_factory=dict)


class TriageQuadrant(str, Enum):
    ENV_ISSUE = "ENV_ISSUE"
    DATA_ISSUE = "DATA_ISSUE"
    SCRIPT_ISSUE = "SCRIPT_ISSUE"
    PRODUCT_BUG = "PRODUCT_BUG"


class InterventionReason(str, Enum):
    SPEC_AMBIGUITY = "spec_ambiguity"
    CONTRACT_CHANGE = "contract_change"
    SCRIPT_PATCH_APPROVAL = "script_patch_approval"
    HIGH_RISK_DECISION = "high_risk_decision"


class BugStatus(str, Enum):
    OPEN = "OPEN"
    VERIFIED_FIXED = "VERIFIED_FIXED"
    REOPENED = "REOPENED"


class RunState(str, Enum):
    INIT = "INIT"
    PREFLIGHT_CHECK = "PREFLIGHT_CHECK"
    ENV_BLOCKED = "ENV_BLOCKED"
    SPEC_ANALYSIS = "SPEC_ANALYSIS"
    REGRESSION_SCOPE = "REGRESSION_SCOPE"
    WAIT_USER = "WAIT_USER"
    CONTRACT_LOCK = "CONTRACT_LOCK"
    CASE_BUILD = "CASE_BUILD"
    SUITE_EXECUTION = "SUITE_EXECUTION"
    GLOBAL_AUDIT = "GLOBAL_AUDIT"
    EVIDENCE_SEALED = "EVIDENCE_SEALED"


class CaseState(str, Enum):
    CASE_PENDING = "CASE_PENDING"
    CASE_RUNNING = "CASE_RUNNING"
    CASE_PASSED = "CASE_PASSED"
    CASE_TRIAGING = "CASE_TRIAGING"
    CASE_PATCH_PENDING = "CASE_PATCH_PENDING"
    CASE_BUG_CONFIRMED = "CASE_BUG_CONFIRMED"
    CASE_NEEDS_HUMAN = "CASE_NEEDS_HUMAN"
    ENV_CIRCUIT_SIGNAL = "ENV_CIRCUIT_SIGNAL"


class RawHttpTrace(BaseModel):
    trace_id: str
    run_id: str
    case_id: str
    actor_id: str
    timestamp: datetime
    method: str
    url: str
    request_headers: dict[str, str]
    request_body: Any = None
    status_code: int
    response_headers: dict[str, str]
    response_body: Any = None
    latency_ms: float


class AssertionEvaluation(BaseModel):
    assertion_id: str
    case_id: str
    source_rule_id: str
    passed: bool
    actual_value: Any
    expected_value: Any
    evidence_ref: str


class OracleEvaluation(BaseModel):
    oracle_ref: str
    case_id: str
    source_rule_id: str
    passed: bool
    reason: str
    details: dict[str, Any] = Field(default_factory=dict)


class DeterministicAuditResult(BaseModel):
    """Zero-LLM deterministic audit checks."""

    passed: bool
    rule_coverage_rate: float
    uncovered_rule_ids: list[str] = Field(default_factory=list)
    rules_without_state_or_oracle: list[str] = Field(default_factory=list)
    tampered_files: list[str] = Field(default_factory=list)


class VerifierFinding(BaseModel):
    severity: Literal["blocker", "warning", "info"]
    source_rule_id: str
    finding_type: Literal[
        "missing_rule_coverage",
        "weak_assertion",
        "missing_state_check",
        "logic_mismatch",
        "consistent",
    ]
    detail: str


class TriageRecord(BaseModel):
    case_id: str
    source_rule_ids: list[str]
    quadrant: TriageQuadrant
    deterministic_hit: str | None = None
    retry_count: int = 0
    patch_diff_path: str | None = None
    summary: str


class BugReport(BaseModel):
    bug_id: str
    run_id: str
    status: BugStatus = BugStatus.OPEN
    source_rule_id: str
    case_id: str
    title: str
    repro_trace_id: str
    baseline_snapshot_ref: str | None = None
    state_diff_summary: dict[str, Any] = Field(default_factory=dict)
    verified_in_run_id: str | None = None


class PreflightCheckItem(BaseModel):
    name: str
    passed: bool
    detail: str


class PreflightReport(BaseModel):
    run_id: str
    passed: bool
    checks: list[PreflightCheckItem] = Field(default_factory=list)


class EvidenceBundle(BaseModel):
    run_id: str
    mode: Literal["run", "regress"]
    spec_id: str
    hashes: ContractHashes
    git_commit: str | None = None
    preflight_passed: bool
    state_history: list[str] = Field(default_factory=list)
    raw_traces: list[RawHttpTrace] = Field(default_factory=list)
    assertion_results: list[AssertionEvaluation] = Field(default_factory=list)
    oracle_results: list[OracleEvaluation] = Field(default_factory=list)
    deterministic_audit: DeterministicAuditResult | None = None
    verifier_findings: list[VerifierFinding] = Field(default_factory=list)
    triage_records: list[TriageRecord] = Field(default_factory=list)
    bug_reports: list[BugReport] = Field(default_factory=list)
    interventions: dict[InterventionReason, int] = Field(default_factory=dict)


class MetricsSnapshot(BaseModel):
    total_runs: int
    rule_coverage_rate: float
    valid_bug_rate: float
    false_positive_rate: float
    avg_mttd_seconds: float
    avg_regression_cycle_seconds: float
    interventions_by_reason: dict[InterventionReason, int]
    evidence_completeness_rate: float


class PolicyDecision(str, Enum):
    ALLOW = "allow"
    DENY = "deny"
    REQUIRE_HUMAN_APPROVAL = "require_human_approval"


class HookPhase(str, Enum):
    PRE_ANALYSIS = "pre_analysis"
    POST_DESIGN = "post_design"
    PRE_EXECUTION = "pre_execution"
    POST_EXECUTION = "post_execution"
    ON_FAILURE = "on_failure"
    BEFORE_DELIVERY = "before_delivery"


class QualityGateStatus(BaseModel):
    """Three-layer quality gate status snapshot."""

    input_gate: Literal["PENDING", "PASSED", "FAILED"] = "PENDING"
    execution_gate: Literal["PENDING", "PASSED", "FAILED"] = "PENDING"
    delivery_gate: Literal["PENDING", "PASSED", "FAILED"] = "PENDING"


class ConvergencePolicy(BaseModel):
    """Diminishing-returns and iteration-limit convergence controls."""

    max_iterations: int = 3
    min_coverage_gain_per_round: float = 0.01
    max_no_gain_streak: int = 2


class ToolAuditEntry(BaseModel):
    timestamp: datetime
    stage: str
    actor_role: str
    tool_name: str
    decision: PolicyDecision
    detail: str = ""


class RunCheckpointState(BaseModel):
    """Persisted to reports/<run_id>/state.json for checkpoint & resume."""

    run_id: str
    mode: Literal["run", "regress"]
    spec_id: str
    current_stage: str
    status: Literal["RUNNING", "WAITING_USER", "BLOCKED", "COMPLETED", "ABORTED"]
    completed_stages: list[str] = Field(default_factory=list)
    quality_gates: QualityGateStatus = Field(default_factory=QualityGateStatus)
    completed_case_ids: list[str] = Field(default_factory=list)
    pending_patch_cases: list[str] = Field(default_factory=list)
    iteration_round: int = 0
    last_rule_coverage_rate: float = 0.0
    no_gain_streak: int = 0
    evidence_refs: list[str] = Field(default_factory=list)
    tool_audit_log: list[ToolAuditEntry] = Field(default_factory=list)
    next_action: str = ""
    updated_at: datetime
