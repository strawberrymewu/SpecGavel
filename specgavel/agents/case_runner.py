"""Inner CaseStateMachine: per-case execution, bounded retries, and deterministic triage."""

from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from specgavel.config import OrchestratorConfig
from specgavel.evidence.bundle import EvidenceWriter
from specgavel.harness_guard.assertions import evaluate_assertions, evaluate_oracle
from specgavel.harness_guard.http_hook import EnvTransportError, HarnessHttpClient
from specgavel.harness_guard.lock import assert_contracts_intact
from specgavel.harness_guard.protocols import (
    AllocatedSubject,
    CorrelationScope,
    StateObserver,
    SubjectAllocator,
)
from specgavel.models import (
    AssertionEvaluation,
    BugReport,
    BugStatus,
    CaseState,
    ContractHashes,
    OracleEvaluation,
    RawHttpTrace,
    TriageQuadrant,
    TriageRecord,
    TestVectorContract,
)

_SEED_PATTERN = re.compile(r"^\$\{seed\.([a-zA-Z0-9_]+)\}$")


def _resolve_params(value: Any, seeds: dict[str, Any]) -> Any:
    if isinstance(value, str):
        match = _SEED_PATTERN.match(value)
        if match:
            key = match.group(1)
            if key not in seeds:
                raise KeyError(f"Missing seed key '{key}' in SubjectAllocator")
            return seeds[key]
        return value
    if isinstance(value, dict):
        return {k: _resolve_params(v, seeds) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve_params(v, seeds) for v in value]
    return value


@dataclass
class CaseExecutionOutcome:
    case_id: str
    final_state: CaseState
    state_history: list[CaseState] = field(default_factory=list)
    traces: list[RawHttpTrace] = field(default_factory=list)
    assertion_results: list[AssertionEvaluation] = field(default_factory=list)
    oracle_results: list[OracleEvaluation] = field(default_factory=list)
    triage_record: TriageRecord | None = None
    bug_report: BugReport | None = None


class CaseStateMachine:
    """Executes a single TestVectorContract with isolated subject and bounded triage."""

    def __init__(
        self,
        http_client: HarnessHttpClient,
        subject_allocator: SubjectAllocator,
        state_observer: StateObserver,
        evidence_writer: EvidenceWriter,
        orchestrator_config: OrchestratorConfig,
        root_dir: Path,
    ) -> None:
        self.http_client = http_client
        self.subject_allocator = subject_allocator
        self.state_observer = state_observer
        self.evidence_writer = evidence_writer
        self.cfg = orchestrator_config
        self.root_dir = root_dir

    def run_case(
        self,
        run_id: str,
        vector: TestVectorContract,
        locked_hashes: ContractHashes,
        spec_path: Path,
    ) -> CaseExecutionOutcome:
        history: list[CaseState] = [CaseState.CASE_PENDING]
        data_retries = 0
        env_retries = 0

        # Aggregate state targets declared explicitly on vector or contract assertions
        state_targets = sorted(
            set(vector.state_targets)
            | {
                t
                for ast in vector.assertions
                for t in ast.targets
                if ast.target_layer in {"state_diff", "async_state"}
            }
        )
        if vector.oracle_ref and not state_targets:
            state_targets = list(vector.baseline_targets)

        async_timeouts = [
            ast.eventual_timeout_sec or 0.0
            for ast in vector.assertions
            if ast.target_layer == "async_state"
        ]
        eventual_timeout = max(async_timeouts, default=0.0)

        while True:
            history.append(CaseState.CASE_RUNNING)
            assert_contracts_intact(locked_hashes, spec_path, root_dir=self.root_dir)

            subject: AllocatedSubject | None = None
            try:
                subject = self.subject_allocator.allocate(
                    run_id, vector.case_id, vector.preconditions
                )
                payload = _resolve_params(
                    vector.input_vector.business_params, subject.seeds
                )
                pre_corr = {
                    k: v
                    for k, v in payload.items()
                    if isinstance(k, str) and k.endswith("_id")
                }
                scope = CorrelationScope(
                    run_id=run_id,
                    case_id=vector.case_id,
                    actor_id=subject.actor_id,
                    tenant_id=subject.tenant_id,
                    correlation_keys=pre_corr,
                )

                baseline_snap = self.state_observer.capture_baseline(
                    scope, vector.baseline_targets
                )
                before_snap = self.state_observer.capture_before(scope, state_targets)

                actor_ids = [
                    subject.actor_id if i == 0 else f"{subject.actor_id}_{i}"
                    for i in range(vector.input_vector.concurrency)
                ]
                traces, extracted_keys = self.http_client.execute_operation(
                    run_id=run_id,
                    case_id=vector.case_id,
                    operation=vector.input_vector.operation,
                    role=vector.input_vector.actor_role,
                    actor_ids=actor_ids,
                    payload=payload,
                    concurrency=vector.input_vector.concurrency,
                )

                # Merge extracted primary keys into scope for accurate state lookup
                merged_corr = {**scope.correlation_keys, **extracted_keys}
                for k, v in payload.items():
                    if k.endswith("_id") and k not in merged_corr:
                        merged_corr[k] = v
                post_scope = CorrelationScope(
                    run_id=run_id,
                    case_id=vector.case_id,
                    actor_id=subject.actor_id,
                    tenant_id=subject.tenant_id,
                    correlation_keys=merged_corr,
                )

                after_snap = self.state_observer.capture_after(
                    post_scope, state_targets, eventual_timeout_sec=eventual_timeout
                )
                state_diff = self.state_observer.compute_diff(
                    post_scope, baseline_snap, before_snap, after_snap
                )

                trace_dicts = [t.model_dump(mode="json") for t in traces]
                self.evidence_writer.write_case_trace(
                    run_id, vector.case_id, trace_dicts, state_diff
                )

                assertion_evals = evaluate_assertions(
                    vector.case_id, vector.assertions, traces, state_diff
                )
                oracle_evals: list[OracleEvaluation] = []
                if vector.oracle_ref:
                    oracle_evals.append(
                        evaluate_oracle(
                            vector.case_id,
                            vector.oracle_ref,
                            traces,
                            state_diff,
                            root_dir=self.root_dir,
                        )
                    )

                all_passed = all(a.passed for a in assertion_evals) and all(
                    o.passed for o in oracle_evals
                )
                if all_passed:
                    history.append(CaseState.CASE_PASSED)
                    return CaseExecutionOutcome(
                        case_id=vector.case_id,
                        final_state=CaseState.CASE_PASSED,
                        state_history=history,
                        traces=traces,
                        assertion_results=assertion_evals,
                        oracle_results=oracle_evals,
                    )

                # Triage failure: check if deterministic DATA_ISSUE (e.g. 409/422 seed conflict) vs PRODUCT_BUG
                history.append(CaseState.CASE_TRIAGING)
                primary = traces[0] if traces else None
                if (
                    primary is not None
                    and primary.status_code == 409
                    and data_retries < self.cfg.max_data_retries
                    and vector.input_vector.concurrency == 1
                ):
                    data_retries += 1
                    continue

                if primary is not None and primary.status_code == 409 and vector.input_vector.concurrency == 1:
                    history.append(CaseState.CASE_NEEDS_HUMAN)
                    triage = TriageRecord(
                        case_id=vector.case_id,
                        source_rule_ids=vector.source_rule_ids,
                        quadrant=TriageQuadrant.DATA_ISSUE,
                        deterministic_hit="http_409_seed_conflict",
                        retry_count=data_retries,
                        summary="DATA_ISSUE retries exhausted on 409 conflict.",
                    )
                    return CaseExecutionOutcome(
                        case_id=vector.case_id,
                        final_state=CaseState.CASE_NEEDS_HUMAN,
                        state_history=history,
                        traces=traces,
                        assertion_results=assertion_evals,
                        oracle_results=oracle_evals,
                        triage_record=triage,
                    )

                # Confirmed PRODUCT_BUG: stop this case immediately, report with evidence
                failed_msgs = [
                    f"{a.assertion_id} (expected={a.expected_value}, actual={a.actual_value})"
                    for a in assertion_evals
                    if not a.passed
                ] + [
                    f"{o.oracle_ref} ({o.reason})"
                    for o in oracle_evals
                    if not o.passed
                ]
                summary = "; ".join(failed_msgs)
                history.append(CaseState.CASE_BUG_CONFIRMED)
                bug = BugReport(
                    bug_id=f"BUG-{uuid.uuid4().hex[:8].upper()}",
                    run_id=run_id,
                    status=BugStatus.OPEN,
                    source_rule_id=vector.source_rule_ids[0],
                    case_id=vector.case_id,
                    title=f"{vector.case_id} violated {vector.source_rule_ids[0]}",
                    repro_trace_id=primary.trace_id if primary else "none",
                    baseline_snapshot_ref=f"raw_traces/{vector.case_id}.json",
                    state_diff_summary=state_diff.changes,
                )
                triage = TriageRecord(
                    case_id=vector.case_id,
                    source_rule_ids=vector.source_rule_ids,
                    quadrant=TriageQuadrant.PRODUCT_BUG,
                    retry_count=data_retries + env_retries,
                    summary=summary,
                )
                return CaseExecutionOutcome(
                    case_id=vector.case_id,
                    final_state=CaseState.CASE_BUG_CONFIRMED,
                    state_history=history,
                    traces=traces,
                    assertion_results=assertion_evals,
                    oracle_results=oracle_evals,
                    triage_record=triage,
                    bug_report=bug,
                )

            except EnvTransportError as exc:
                history.append(CaseState.CASE_TRIAGING)
                if env_retries < self.cfg.max_env_retries:
                    env_retries += 1
                    time.sleep(0.1 * env_retries)
                    continue
                history.append(CaseState.ENV_CIRCUIT_SIGNAL)
                triage = TriageRecord(
                    case_id=vector.case_id,
                    source_rule_ids=vector.source_rule_ids,
                    quadrant=TriageQuadrant.ENV_ISSUE,
                    deterministic_hit="transport_or_gateway_error",
                    retry_count=env_retries,
                    summary=str(exc),
                )
                return CaseExecutionOutcome(
                    case_id=vector.case_id,
                    final_state=CaseState.ENV_CIRCUIT_SIGNAL,
                    state_history=history,
                    triage_record=triage,
                )

            except (KeyError, ValueError) as exc:
                history.append(CaseState.CASE_TRIAGING)
                history.append(CaseState.CASE_PATCH_PENDING)
                triage = TriageRecord(
                    case_id=vector.case_id,
                    source_rule_ids=vector.source_rule_ids,
                    quadrant=TriageQuadrant.SCRIPT_ISSUE,
                    deterministic_hit="glue_seed_or_param_error",
                    summary=str(exc),
                )
                return CaseExecutionOutcome(
                    case_id=vector.case_id,
                    final_state=CaseState.CASE_PATCH_PENDING,
                    state_history=history,
                    triage_record=triage,
                )

            finally:
                if subject is not None:
                    self.subject_allocator.release(subject)
