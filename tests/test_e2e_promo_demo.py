"""End-to-end test spinning up PromoDemoBackend (Starlette + SQLite) and running run -> regress."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from click.testing import CliRunner

from examples.promo_demo.demo_adapters import PromoDemoSubjectAllocator
from examples.promo_demo.mock_server import PromoDemoBackend, build_app
from specgavel.agents.orchestrator import RunOrchestrator
from specgavel.cli import main as cli_main
from specgavel.config import SpecGavelConfig
from specgavel.evidence.bundle import load_bug_reports
from specgavel.evidence.metrics import compute_metrics
from specgavel.harness_guard.adapters import BearerTokenAuthProvider, SqliteStateObserver
from specgavel.harness_guard.http_hook import AsgiTestTransport
from specgavel.models import BugStatus, RunState

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class TestE2EPromoDemo(unittest.TestCase):
    def test_bug_discovery_and_regression_fix_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db_path = tmp_path / "promo.db"
            reports_dir = tmp_path / "reports"

            # Real Starlette + SQLite backend in buggy race_condition mode
            backend = PromoDemoBackend(db_path=db_path, bug_mode="race_condition")
            app = build_app(backend)

            cfg = SpecGavelConfig.from_yaml(PROJECT_ROOT / "specgavel.yaml")
            cfg.base_url = "http://testserver"
            cfg.reports_dir = str(reports_dir)

            auth = BearerTokenAuthProvider()
            allocator = PromoDemoSubjectAllocator(backend)
            observer = SqliteStateObserver(
                db_path=db_path,
                table_key_filters={
                    "promo_ledger": "actor_id",
                    "coupon_pools": "pool_id",
                    "coupon_claims": "pool_id",
                },
            )
            orch = RunOrchestrator(
                config=cfg,
                auth_provider=auth,
                subject_allocator=allocator,
                state_observer=observer,
                root_dir=PROJECT_ROOT,
                transport=AsgiTestTransport(app),
            )

            # Phase 1: Full run detects race_condition bug while promo cases still pass
            res1 = orch.execute(mode="run", run_id="run_buggy_001")
            self.assertEqual(res1.final_state, RunState.EVIDENCE_SEALED)
            self.assertEqual(res1.exit_code, 1)
            assert res1.bundle is not None
            self.assertEqual(len(res1.bundle.bug_reports), 1)
            bug = res1.bundle.bug_reports[0]
            self.assertEqual(bug.status, BugStatus.OPEN)
            self.assertEqual(bug.case_id, "test_coupon_concurrent_grab_10_to_1")
            self.assertEqual(bug.source_rule_id, "RULE-COUPON-CONCURRENCY-002")

            # All 3 rules executed & audited (per-case state machine did not abort promo cases)
            assert res1.bundle.deterministic_audit is not None
            self.assertEqual(res1.bundle.deterministic_audit.rule_coverage_rate, 1.0)
            self.assertTrue(res1.bundle.deterministic_audit.passed)

            # Verify centralized redaction in raw_traces
            promo_trace = json.loads(
                (reports_dir / "run_buggy_001" / "raw_traces" / "test_promo_exact_threshold.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(
                promo_trace["traces"][0]["request_headers"]["Authorization"],
                "***REDACTED***",
            )

            # Phase 2: Fix the bug on backend and run `regress`
            backend.bug_mode = "none"
            res2 = orch.execute(mode="regress", run_id="run_fix_002")
            self.assertEqual(res2.final_state, RunState.EVIDENCE_SEALED)
            self.assertEqual(res2.exit_code, 0)
            assert res2.bundle is not None
            self.assertEqual(res2.bundle.bug_reports, [])
            # Regression must pass PREFLIGHT_CHECK before REGRESSION_SCOPE
            self.assertEqual(res2.bundle.state_history[1], "PREFLIGHT_CHECK")
            self.assertEqual(res2.bundle.state_history[2], "REGRESSION_SCOPE")

            # Historical bug transitioned to VERIFIED_FIXED
            updated_bugs = load_bug_reports(reports_dir)
            self.assertEqual(len(updated_bugs), 1)
            self.assertEqual(updated_bugs[0].status, BugStatus.VERIFIED_FIXED)
            self.assertEqual(updated_bugs[0].verified_in_run_id, "run_fix_002")

            # Verify metrics aggregation
            metrics_snap = compute_metrics(reports_dir)
            self.assertEqual(metrics_snap.total_runs, 2)
            self.assertEqual(metrics_snap.rule_coverage_rate, 1.0)
            self.assertEqual(metrics_snap.evidence_completeness_rate, 1.0)

            # Verify CLI verify-contract
            runner = CliRunner()
            cli_res = runner.invoke(
                cli_main,
                ["verify-contract", "--config", str(PROJECT_ROOT / "specgavel.yaml")],
            )
            self.assertEqual(cli_res.exit_code, 0, msg=cli_res.output)
            self.assertIn("contract_file_sha256", cli_res.output)


if __name__ == "__main__":
    unittest.main()
