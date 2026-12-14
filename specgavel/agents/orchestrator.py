"""Outer RunOrchestrator state machine with state.json checkpointing, hooks, and resume."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from specgavel.agents.audit import DeterministicAuditGate
from specgavel.agents.case_runner import CaseStateMachine
from specgavel.agents.hooks import (
    BeforeDeliveryGateHook,
    HookRegistry,
    InputSpecHook,
    PreExecutionGateHook,
)
from specgavel.agents.llm import LLMProvider, RuleBasedFallbackProvider
from specgavel.agents.policy import DefaultPolicyEngine
from specgavel.agents.skill_runtime import IndependentSemanticVerifier
from specgavel.agents.state_store import ConvergenceTracker, JsonFileStateStore
from specgavel.agents.tool_gateway import ControlledToolGateway
from specgavel.config import SpecGavelConfig
from specgavel.evidence.bundle import EvidenceWriter, load_bug_reports, persist_updated_bugs
from specgavel.harness_guard.http_hook import HarnessHttpClient, HttpTransport, RequestsTransport
from specgavel.harness_guard.lock import compute_contract_hashes, verify_contract_hashes
from specgavel.harness_guard.preflight import PreflightGate
from specgavel.harness_guard.protocols import AuthProvider, StateObserver, SubjectAllocator
from specgavel.harness_guard.redactor import EvidenceRedactor
from specgavel.models import (
    AmbiguityStatus,
    BugReport,
    BugStatus,
    CaseState,
    ContractHashes,
    EvidenceBundle,
    HookPhase,
    InterventionReason,
    QualityGateStatus,
    RunCheckpointState,
    RunState,
    TestVectorContract,
)
from specgavel.spec_graph.impact import get_changed_files_from_git, select_regression_vectors
from specgavel.spec_graph.loader import (
    discover_contract_files,
    discover_oracle_files,
    load_contract_suite,
    load_spec_contract,
)


@dataclass
class RunResult:
    run_id: str
    exit_code: int
    final_state: RunState
    bundle: EvidenceBundle | None = None
    manifest_path: Path | None = None
    checkpoint_path: Path | None = None


class RunOrchestrator:
    """Deterministic outer pipeline orchestrator with persisted checkpoints and quality hooks."""

    def __init__(
        self,
        config: SpecGavelConfig,
        auth_provider: AuthProvider,
        subject_allocator: SubjectAllocator,
        state_observer: StateObserver,
        root_dir: str | Path = ".",
        transport: HttpTransport | None = None,
        llm_provider: LLMProvider | None = None,
    ) -> None:
        self.config = config
        self.auth_provider = auth_provider
        self.subject_allocator = subject_allocator
        self.state_observer = state_observer
        self.root_dir = Path(root_dir).resolve()
        self.transport: HttpTransport = transport or RequestsTransport()
        self.llm_provider: LLMProvider | None = llm_provider or (
            RuleBasedFallbackProvider() if config.llm.provider == "offline" else None
        )

        sensitive_keys = set(config.harness.redaction.global_sensitive_keys) | set(
            auth_provider.redacted_keys()
        )
        self.redactor = EvidenceRedactor(
            sensitive_keys=sensitive_keys,
            mask_pattern=config.harness.redaction.mask_pattern,
        )
        self.reports_root = (self.root_dir / config.reports_dir).resolve()
        self.evidence_writer = EvidenceWriter(self.reports_root, self.redactor)
        self.state_store = JsonFileStateStore(self.reports_root)
        self.policy_engine = DefaultPolicyEngine()
        self.tool_gateway = ControlledToolGateway(self.policy_engine)
        self.convergence = ConvergenceTracker(config.orchestrator.convergence)
        self.hooks = HookRegistry(
            [
                InputSpecHook(),
                PreExecutionGateHook(),
                BeforeDeliveryGateHook(fail_on_open_bugs=True),
            ]
        )

        self.http_client = HarnessHttpClient(
            base_url=config.base_url,
            auth_provider=auth_provider,
            redactor=self.redactor,
            extractors=config.harness.correlation_extractors,
            timeout_sec=config.harness.request_timeout_sec,
            transport=self.transport,
        )
        self.case_runner = CaseStateMachine(
            http_client=self.http_client,
            subject_allocator=subject_allocator,
            state_observer=state_observer,
            evidence_writer=self.evidence_writer,
            orchestrator_config=config.orchestrator,
            root_dir=self.root_dir,
        )
        self.audit_gate = DeterministicAuditGate()
        self._register_gateway_tools()

    def _register_gateway_tools(self) -> None:
        self.tool_gateway.register(
            "read_spec",
            lambda args: {"spec_file": str(self.root_dir / self.config.spec_file)},
        )
        self.tool_gateway.register(
            "read_traces",
            lambda args: {
                "trace_path": str(
                    self.reports_root
                    / str(args.get("run_id", ""))
                    / "raw_traces"
                    / f"{args.get('case_id', '')}.json"
                )
            },
        )
        self.tool_gateway.register(
            "close_bug",
            lambda args: {
                "bug_id": args.get("bug_id"),
                "status": BugStatus.VERIFIED_FIXED.value,
            },
        )

    def _save_checkpoint(self, state: RunCheckpointState) -> Path:
        self.state_store.save(state)
        return self.state_store.state_path(state.run_id)

    def execute(
        self,
        mode: Literal["run", "regress"] = "run",
        since_commit: str | None = None,
        run_id: str | None = None,
        expected_hashes: ContractHashes | None = None,
    ) -> RunResult:
        rid = run_id or f"run_{uuid.uuid4().hex[:10]}"
        spec_path = (self.root_dir / self.config.spec_file).resolve()
        spec = load_spec_contract(spec_path)
        checkpoint = RunCheckpointState(
            run_id=rid,
            mode=mode,
            spec_id=spec.spec_id,
            current_stage=RunState.INIT.value,
            status="RUNNING",
            next_action="preflight_check",
            updated_at=datetime.now(timezone.utc),
        )
        self._save_checkpoint(checkpoint)
        return self._run_pipeline(
            checkpoint=checkpoint,
            spec_path=spec_path,
            spec=spec,
            since_commit=since_commit,
            expected_hashes=expected_hashes,
            skip_case_ids=set(),
            ignore_ambiguity=False,
        )

    def resume(
        self,
        run_id: str,
        approval_granted: bool = False,
        since_commit: str | None = None,
        expected_hashes: ContractHashes | None = None,
    ) -> RunResult:
        """Resume a paused (WAITING_USER) or interrupted run from reports/<run_id>/state.json."""
        checkpoint = self.state_store.load(run_id)
        spec_path = (self.root_dir / self.config.spec_file).resolve()
        spec = load_spec_contract(spec_path)

        checkpoint = checkpoint.model_copy(
            update={"status": "RUNNING", "next_action": "resume_preflight"}
        )
        self._save_checkpoint(checkpoint)

        return self._run_pipeline(
            checkpoint=checkpoint,
            spec_path=spec_path,
            spec=spec,
            since_commit=since_commit,
            expected_hashes=expected_hashes,
            skip_case_ids=set(checkpoint.completed_case_ids),
            ignore_ambiguity=approval_granted,
            patch_approved=approval_granted,
        )

    def _run_pipeline(
        self,
        checkpoint: RunCheckpointState,
        spec_path: Path,
        spec,
        since_commit: str | None,
        expected_hashes: ContractHashes | None,
        skip_case_ids: set[str],
        ignore_ambiguity: bool,
        patch_approved: bool = False,
    ) -> RunResult:
        rid = checkpoint.run_id
        mode = checkpoint.mode
        state_history: list[str] = [RunState.INIT.value]
        interventions: dict[InterventionReason, int] = {}

        # 1. Mandatory PREFLIGHT_CHECK for run, regress, and resume
        state_history.append(RunState.PREFLIGHT_CHECK.value)
        preflight = PreflightGate(
            base_url=self.config.base_url,
            auth_provider=self.auth_provider,
            state_observer=self.state_observer,
            transport=self.transport,
        ).run(rid)
        self.evidence_writer.write_preflight(preflight)
        if not preflight.passed:
            state_history.append(RunState.ENV_BLOCKED.value)
            checkpoint = checkpoint.model_copy(
                update={
                    "current_stage": RunState.ENV_BLOCKED.value,
                    "status": "BLOCKED",
                    "quality_gates": checkpoint.quality_gates.model_copy(
                        update={"input_gate": "FAILED"}
                    ),
                    "next_action": "fix_environment_and_retry",
                }
            )
            cp_path = self._save_checkpoint(checkpoint)
            return RunResult(
                run_id=rid,
                exit_code=2,
                final_state=RunState.ENV_BLOCKED,
                checkpoint_path=cp_path,
            )

        # 2. Load Contract Suites & evaluate SPEC_ANALYSIS / REGRESSION_SCOPE
        contracts_dir = (self.root_dir / self.config.contracts_dir).resolve()
        contract_files = discover_contract_files(contracts_dir)
        all_vectors: list[TestVectorContract] = []
        for cfile in contract_files:
            suite = load_contract_suite(cfile)
            all_vectors.extend(suite.vectors)

        if mode == "run":
            state_history.append(RunState.SPEC_ANALYSIS.value)
            ambiguous = (
                []
                if ignore_ambiguity
                else [
                    r
                    for r in spec.rules
                    if r.ambiguity_status == AmbiguityStatus.NEEDS_CLARIFICATION
                ]
            )
            if ambiguous:
                state_history.append(RunState.WAIT_USER.value)
                interventions[InterventionReason.SPEC_AMBIGUITY] = len(ambiguous)
                checkpoint = checkpoint.model_copy(
                    update={
                        "current_stage": RunState.WAIT_USER.value,
                        "status": "WAITING_USER",
                        "completed_stages": list(
                            dict.fromkeys([*checkpoint.completed_stages, RunState.PREFLIGHT_CHECK.value])
                        ),
                        "quality_gates": checkpoint.quality_gates.model_copy(
                            update={"input_gate": "FAILED"}
                        ),
                        "next_action": "resolve_spec_ambiguity",
                    }
                )
                cp_path = self._save_checkpoint(checkpoint)
                return RunResult(
                    run_id=rid,
                    exit_code=3,
                    final_state=RunState.WAIT_USER,
                    checkpoint_path=cp_path,
                )
            selected_vectors = all_vectors
        else:
            state_history.append(RunState.REGRESSION_SCOPE.value)
            historical_bugs = load_bug_reports(self.reports_root)
            changed_files = (
                get_changed_files_from_git(since_commit, self.root_dir)
                if since_commit
                else []
            )
            selected_vectors = select_regression_vectors(
                spec=spec,
                vectors=all_vectors,
                open_bugs=historical_bugs,
                changed_files=changed_files,
            )

        # Input Gate Hook (POST_DESIGN)
        input_ok, _ = self.hooks.run_phase(
            HookPhase.POST_DESIGN,
            {"spec": spec, "vectors": selected_vectors},
        )
        if not input_ok and not ignore_ambiguity:
            state_history.append(RunState.WAIT_USER.value)
            checkpoint = checkpoint.model_copy(
                update={
                    "current_stage": RunState.WAIT_USER.value,
                    "status": "WAITING_USER",
                    "next_action": "fix_input_gate",
                }
            )
            cp_path = self._save_checkpoint(checkpoint)
            return RunResult(
                run_id=rid,
                exit_code=3,
                final_state=RunState.WAIT_USER,
                checkpoint_path=cp_path,
            )

        # 3. CONTRACT_LOCK + PRE_EXECUTION Hook
        state_history.append(RunState.CONTRACT_LOCK.value)
        oracle_files = discover_oracle_files(all_vectors, self.root_dir)
        locked_hashes = expected_hashes or compute_contract_hashes(
            spec_path=spec_path,
            contract_files=contract_files,
            oracle_files=oracle_files,
            root_dir=self.root_dir,
        )
        tampered = verify_contract_hashes(locked_hashes, spec_path, root_dir=self.root_dir)
        pre_exec_ok, _ = self.hooks.run_phase(
            HookPhase.PRE_EXECUTION,
            {"preflight_passed": preflight.passed, "tampered_files": tampered},
        )
        if not pre_exec_ok:
            checkpoint = checkpoint.model_copy(
                update={
                    "current_stage": RunState.ENV_BLOCKED.value,
                    "status": "BLOCKED",
                    "quality_gates": checkpoint.quality_gates.model_copy(
                        update={"input_gate": "FAILED"}
                    ),
                }
            )
            cp_path = self._save_checkpoint(checkpoint)
            return RunResult(
                run_id=rid,
                exit_code=1,
                final_state=RunState.ENV_BLOCKED,
                checkpoint_path=cp_path,
            )

        checkpoint = checkpoint.model_copy(
            update={
                "current_stage": RunState.SUITE_EXECUTION.value,
                "completed_stages": list(
                    dict.fromkeys(
                        [
                            *checkpoint.completed_stages,
                            RunState.PREFLIGHT_CHECK.value,
                            RunState.CONTRACT_LOCK.value,
                        ]
                    )
                ),
                "quality_gates": checkpoint.quality_gates.model_copy(
                    update={"input_gate": "PASSED"}
                ),
                "next_action": "execute_cases",
            }
        )
        self._save_checkpoint(checkpoint)

        # 4. SUITE_EXECUTION via per-case CaseStateMachine
        state_history.append(RunState.CASE_BUILD.value)
        state_history.append(RunState.SUITE_EXECUTION.value)

        traces = []
        assertion_results = []
        oracle_results = []
        triage_records = []
        new_bugs: list[BugReport] = []
        passed_case_ids: set[str] = set(skip_case_ids)
        pending_patch_cases: list[str] = []
        env_circuit_signals = 0

        vectors_to_run = [v for v in selected_vectors if v.case_id not in skip_case_ids]
        for vec in vectors_to_run:
            outcome = self.case_runner.run_case(
                run_id=rid,
                vector=vec,
                locked_hashes=locked_hashes,
                spec_path=spec_path,
            )
            traces.extend(outcome.traces)
            assertion_results.extend(outcome.assertion_results)
            oracle_results.extend(outcome.oracle_results)
            if outcome.triage_record is not None:
                triage_records.append(outcome.triage_record)
            if outcome.bug_report is not None:
                new_bugs.append(outcome.bug_report)

            if outcome.final_state == CaseState.CASE_PASSED:
                passed_case_ids.add(vec.case_id)
            elif outcome.final_state == CaseState.CASE_PATCH_PENDING:
                pending_patch_cases.append(vec.case_id)
            elif outcome.final_state == CaseState.ENV_CIRCUIT_SIGNAL:
                env_circuit_signals += 1
                if env_circuit_signals >= self.config.orchestrator.env_circuit_breaker_threshold:
                    state_history.append(RunState.ENV_BLOCKED.value)
                    checkpoint = checkpoint.model_copy(
                        update={
                            "current_stage": RunState.ENV_BLOCKED.value,
                            "status": "BLOCKED",
                            "quality_gates": checkpoint.quality_gates.model_copy(
                                update={"execution_gate": "FAILED"}
                            ),
                            "completed_case_ids": sorted(passed_case_ids),
                        }
                    )
                    cp_path = self._save_checkpoint(checkpoint)
                    return RunResult(
                        run_id=rid,
                        exit_code=2,
                        final_state=RunState.ENV_BLOCKED,
                        checkpoint_path=cp_path,
                    )

            checkpoint = checkpoint.model_copy(
                update={
                    "completed_case_ids": sorted(passed_case_ids),
                    "pending_patch_cases": pending_patch_cases,
                }
            )
            self._save_checkpoint(checkpoint)

        # Pause for human patch approval if any case hit SCRIPT_ISSUE and patch is not yet approved
        if pending_patch_cases and not patch_approved:
            state_history.append(RunState.WAIT_USER.value)
            interventions[InterventionReason.SCRIPT_PATCH_APPROVAL] = len(pending_patch_cases)
            checkpoint = checkpoint.model_copy(
                update={
                    "current_stage": RunState.WAIT_USER.value,
                    "status": "WAITING_USER",
                    "quality_gates": checkpoint.quality_gates.model_copy(
                        update={"execution_gate": "FAILED"}
                    ),
                    "tool_audit_log": self.tool_gateway.audit_log,
                    "next_action": "approve_script_patch",
                }
            )
            cp_path = self._save_checkpoint(checkpoint)
            return RunResult(
                run_id=rid,
                exit_code=3,
                final_state=RunState.WAIT_USER,
                checkpoint_path=cp_path,
            )

        # 5. GLOBAL_AUDIT + ConvergenceTracker + BeforeDeliveryGateHook
        state_history.append(RunState.GLOBAL_AUDIT.value)
        expected_rule_ids = (
            sorted({rid_val for v in selected_vectors for rid_val in v.source_rule_ids})
            if mode == "regress"
            else [r.rule_id for r in spec.rules]
        )
        det_audit, findings = self.audit_gate.evaluate(
            spec=spec,
            vectors=selected_vectors,
            assertion_results=assertion_results,
            oracle_results=oracle_results,
            locked_hashes=locked_hashes,
            spec_path=spec_path,
            root_dir=self.root_dir,
            expected_rule_ids=expected_rule_ids,
        )
        _, _, checkpoint = self.convergence.evaluate_round(
            checkpoint, det_audit.rule_coverage_rate
        )

        if mode == "regress":
            historical_bugs = load_bug_reports(self.reports_root)
            updated_bugs: list[BugReport] = []
            for bug in historical_bugs:
                if (
                    bug.status in (BugStatus.OPEN, BugStatus.REOPENED)
                    and bug.case_id in passed_case_ids
                ):
                    self.tool_gateway.invoke(
                        stage=RunState.GLOBAL_AUDIT.value,
                        actor_role="orchestrator",
                        tool_name="close_bug",
                        args={"bug_id": bug.bug_id, "regression_verified": True},
                    )
                    bug.status = BugStatus.VERIFIED_FIXED
                    bug.verified_in_run_id = rid
                    updated_bugs.append(bug)
            if updated_bugs:
                persist_updated_bugs(self.reports_root, updated_bugs)

        # 6. EVIDENCE_SEALED + BEFORE_DELIVERY Hook
        state_history.append(RunState.EVIDENCE_SEALED.value)
        bundle = EvidenceBundle(
            run_id=rid,
            mode=mode,
            spec_id=spec.spec_id,
            hashes=locked_hashes,
            preflight_passed=preflight.passed,
            state_history=state_history,
            raw_traces=traces,
            assertion_results=assertion_results,
            oracle_results=oracle_results,
            deterministic_audit=det_audit,
            verifier_findings=findings,
            triage_records=triage_records,
            bug_reports=new_bugs,
            interventions=interventions,
        )
        if self.config.orchestrator.enable_llm_verifier and self.llm_provider is not None:
            sem_findings = IndependentSemanticVerifier(self.llm_provider).audit_bundle(
                spec=spec,
                vectors=selected_vectors,
                bundle=bundle,
            )
            findings.extend(sem_findings)
            bundle = bundle.model_copy(update={"verifier_findings": findings})

        manifest_path = self.evidence_writer.seal_bundle(bundle)

        delivery_ok, _ = self.hooks.run_phase(
            HookPhase.BEFORE_DELIVERY,
            {"bundle": bundle},
        )
        has_verifier_blocker = any(f.severity == "blocker" for f in findings)
        checkpoint = checkpoint.model_copy(
            update={
                "current_stage": RunState.EVIDENCE_SEALED.value,
                "status": "COMPLETED",
                "completed_stages": list(
                    dict.fromkeys(
                        [
                            *checkpoint.completed_stages,
                            RunState.SUITE_EXECUTION.value,
                            RunState.GLOBAL_AUDIT.value,
                            RunState.EVIDENCE_SEALED.value,
                        ]
                    )
                ),
                "quality_gates": QualityGateStatus(
                    input_gate="PASSED",
                    execution_gate="PASSED" if not pending_patch_cases else "FAILED",
                    delivery_gate="PASSED" if delivery_ok else "FAILED",
                ),
                "evidence_refs": [str(manifest_path)],
                "tool_audit_log": self.tool_gateway.audit_log,
                "next_action": "done",
            }
        )
        cp_path = self._save_checkpoint(checkpoint)

        exit_code = 1 if (new_bugs or not det_audit.passed or has_verifier_blocker) else 0
        return RunResult(
            run_id=rid,
            exit_code=exit_code,
            final_state=RunState.EVIDENCE_SEALED,
            bundle=bundle,
            manifest_path=manifest_path,
            checkpoint_path=cp_path,
        )
