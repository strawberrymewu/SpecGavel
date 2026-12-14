"""Tests for Layer 2 Runtime Control Plane: state.json resume, Policy/ToolGateway, Hooks, Convergence, and Skills."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from specgavel.agents.hooks import BeforeDeliveryGateHook, HookRegistry
from specgavel.agents.orchestrator import RunOrchestrator
from specgavel.agents.policy import HumanApprovalRequiredError, PolicyViolationError
from specgavel.agents.skills import discover_skills
from specgavel.agents.state_store import ConvergenceTracker, JsonFileStateStore
from specgavel.agents.tool_gateway import ControlledToolGateway
from specgavel.config import OrchestratorConfig, SpecGavelConfig
from specgavel.harness_guard.adapters import BearerTokenAuthProvider, DefaultSubjectAllocator
from specgavel.harness_guard.http_hook import AsgiTestTransport
from specgavel.harness_guard.protocols import CorrelationScope, ObserverMode, StateDiff, StateSnapshot
from specgavel.models import (
    BugReport,
    ContractHashes,
    ConvergencePolicy,
    DeterministicAuditResult,
    EvidenceBundle,
    HookPhase,
    RunCheckpointState,
    RunState,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class _HealthyDummyObserver:
    @property
    def mode(self) -> ObserverMode:
        return ObserverMode.READONLY_API

    def ping(self) -> tuple[bool, str]:
        return True, "ok"

    def capture_baseline(self, scope: CorrelationScope, baseline_targets: list[str]) -> StateSnapshot:
        return StateSnapshot(captured_at_ms=0, mode=self.mode, entities={})

    def capture_before(self, scope: CorrelationScope, targets: list[str]) -> StateSnapshot:
        return StateSnapshot(captured_at_ms=0, mode=self.mode, entities={})

    def capture_after(
        self, scope: CorrelationScope, targets: list[str], eventual_timeout_sec: float = 0.0
    ) -> StateSnapshot:
        return StateSnapshot(captured_at_ms=0, mode=self.mode, entities={})

    def compute_diff(
        self, scope: CorrelationScope, baseline: StateSnapshot, before: StateSnapshot, after: StateSnapshot
    ) -> StateDiff:
        return StateDiff(scope=scope, baseline=baseline, before=before, after=after, changes={})


class TestRuntimeControlPlane(unittest.TestCase):
    def test_checkpoint_save_and_resume_from_wait_user(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "contracts").mkdir(parents=True)
            (root / "spec.yaml").write_text(
                """
spec_id: S-RESUME
version: "1.0"
rules:
  - rule_id: RULE-R1
    title: Health check rule
    condition: Always
    action: Return 200
    acceptance: ["status 200"]
    ambiguity_status: needs_clarification
""",
                encoding="utf-8",
            )
            (root / "contracts" / "r1.contract.yaml").write_text(
                """
spec_id: S-RESUME
vectors:
  - case_id: case_ping
    source_rule_ids: [RULE-R1]
    input_vector:
      operation: GET /ping
    assertions:
      - assertion_id: A1
        source_rule_id: RULE-R1
        target_layer: http_response
        path: $.status_code
        operator: eq
        expected: 200
""",
                encoding="utf-8",
            )

            app = Starlette(
                routes=[
                    Route("/health", lambda r: JSONResponse({"ok": True})),
                    Route("/ping", lambda r: JSONResponse({"pong": True})),
                ]
            )
            cfg = SpecGavelConfig(
                base_url="http://testserver",
                reports_dir="reports",
                contracts_dir="contracts",
                oracles_dir="oracles",
                spec_file="spec.yaml",
                orchestrator=OrchestratorConfig(),
            )
            orch = RunOrchestrator(
                cfg,
                BearerTokenAuthProvider(),
                DefaultSubjectAllocator(),
                _HealthyDummyObserver(),
                root_dir=root,
                transport=AsgiTestTransport(app),
            )

            # 1. Run pauses at WAIT_USER and writes state.json
            res1 = orch.execute(mode="run", run_id="run_pause_01")
            self.assertEqual(res1.final_state, RunState.WAIT_USER)
            self.assertEqual(res1.exit_code, 3)
            self.assertIsNotNone(res1.checkpoint_path)

            store = JsonFileStateStore(root / "reports")
            cp1 = store.load("run_pause_01")
            self.assertEqual(cp1.status, "WAITING_USER")
            self.assertEqual(cp1.next_action, "resolve_spec_ambiguity")
            self.assertEqual(cp1.quality_gates.input_gate, "FAILED")

            # 2. Resume after user clarification/approval -> completes full pipeline
            res2 = orch.resume(run_id="run_pause_01", approval_granted=True)
            self.assertEqual(res2.final_state, RunState.EVIDENCE_SEALED)
            self.assertEqual(res2.exit_code, 0)

            cp2 = store.load("run_pause_01")
            self.assertEqual(cp2.status, "COMPLETED")
            self.assertEqual(cp2.quality_gates.input_gate, "PASSED")
            self.assertEqual(cp2.quality_gates.execution_gate, "PASSED")
            self.assertEqual(cp2.quality_gates.delivery_gate, "PASSED")
            self.assertEqual(cp2.completed_case_ids, ["case_ping"])

    def test_policy_engine_and_tool_gateway_permissions(self) -> None:
        gw = ControlledToolGateway()
        gw.register("read_spec", lambda args: {"ok": True})
        gw.register("patch_glue_script", lambda args: {"patched": args["path"]})
        gw.register("close_bug", lambda args: {"closed": args["bug_id"]})

        # Allowed read_spec
        self.assertEqual(gw.invoke("CASE_TRIAGING", "triage", "read_spec", {}), {"ok": True})

        # Hard DENY on contracts/ or oracles/ even via patch_glue_script
        with self.assertRaises(PolicyViolationError):
            gw.invoke(
                "CASE_BUILD",
                "builder",
                "patch_glue_script",
                {"path": "contracts/promo.contract.yaml"},
            )
        with self.assertRaises(PolicyViolationError):
            gw.invoke(
                "CASE_TRIAGING",
                "triage",
                "modify_oracle",
                {"path": "oracles/coupon_concurrency.py"},
            )

        # Require human approval on glue script patch during CASE_TRIAGING
        with self.assertRaises(HumanApprovalRequiredError):
            gw.invoke(
                "CASE_TRIAGING",
                "triage",
                "patch_glue_script",
                {"path": "tests/test_glue.py"},
            )

        # Closing bug without regression_verified=True requires human approval
        with self.assertRaises(HumanApprovalRequiredError):
            gw.invoke("GLOBAL_AUDIT", "orchestrator", "close_bug", {"bug_id": "BUG-1"})

        # Closing bug WITH regression_verified=True is allowed in GLOBAL_AUDIT
        res = gw.invoke(
            "GLOBAL_AUDIT",
            "orchestrator",
            "close_bug",
            {"bug_id": "BUG-1", "regression_verified": True},
        )
        self.assertEqual(res, {"closed": "BUG-1"})
        self.assertEqual(len(gw.audit_log), 6)

    def test_convergence_diminishing_returns_stops_loop(self) -> None:
        tracker = ConvergenceTracker(
            ConvergencePolicy(
                max_iterations=5,
                min_coverage_gain_per_round=0.05,
                max_no_gain_streak=2,
            )
        )
        state = RunCheckpointState(
            run_id="r_conv",
            mode="run",
            spec_id="S1",
            current_stage="GLOBAL_AUDIT",
            status="RUNNING",
            updated_at=datetime.now(timezone.utc),
        )
        stop1, _, state = tracker.evaluate_round(state, 0.50)
        self.assertFalse(stop1)
        stop2, _, state = tracker.evaluate_round(state, 0.51)  # gain 0.01 < 0.05 -> streak=1
        self.assertFalse(stop2)
        stop3, reason3, state = tracker.evaluate_round(state, 0.51)  # streak=2 -> STOP!
        self.assertTrue(stop3)
        self.assertIn("stalled", reason3)

    def test_before_delivery_hook_and_skill_discovery(self) -> None:
        hooks = HookRegistry([BeforeDeliveryGateHook(fail_on_open_bugs=True)])
        bad_bundle = EvidenceBundle(
            run_id="r_bad",
            mode="run",
            spec_id="S1",
            hashes=ContractHashes(spec_sha256="abc"),
            preflight_passed=True,
            deterministic_audit=DeterministicAuditResult(
                passed=False,
                rule_coverage_rate=0.5,
                uncovered_rule_ids=["RULE-2"],
            ),
            bug_reports=[
                BugReport(
                    bug_id="BUG-1",
                    run_id="r_bad",
                    source_rule_id="RULE-1",
                    case_id="c1",
                    title="t",
                    repro_trace_id="tr1",
                )
            ],
        )
        ok, reasons = hooks.run_phase(HookPhase.BEFORE_DELIVERY, {"bundle": bad_bundle})
        self.assertFalse(ok)
        self.assertTrue(any("RULE-2" in r for r in reasons))
        self.assertTrue(any("BUG-1" in r for r in reasons))

        skills = discover_skills(PROJECT_ROOT / "skills")
        self.assertEqual(
            sorted(skills.keys()),
            [
                "01_requirement",
                "02_design",
                "03_data",
                "04_execution",
                "05_diagnosis",
                "06_regression",
            ],
        )
        self.assertIn("read_spec", skills["01_requirement"].allowed_tools)
        self.assertIn("close_bug", skills["06_regression"].allowed_tools)


if __name__ == "__main__":
    unittest.main()
