"""Tests for zero-key offline CLI workflow, SCRIPT_ISSUE resume, adapter factory, and redaction invariants."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from click.testing import CliRunner
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from specgavel.agents.orchestrator import RunOrchestrator
from specgavel.agents.state_store import JsonFileStateStore
from specgavel.cli import main as cli_main
from specgavel.config import AdaptersConfig, LLMConfig, OrchestratorConfig, SpecGavelConfig
from specgavel.evidence.bundle import EvidenceWriter
from specgavel.harness_guard.adapters import SqliteStateObserver
from specgavel.harness_guard.factory import NoopStateObserver, build_adapters, build_llm_provider
from specgavel.harness_guard.http_hook import AsgiTestTransport
from specgavel.harness_guard.protocols import CorrelationScope
from specgavel.harness_guard.redactor import EvidenceRedactor
from specgavel.models import BugReport, ContractHashes, EvidenceBundle, RunState

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class TestOfflineCliAndInvariants(unittest.TestCase):
    def test_init_compile_offline_and_lock_cli(self) -> None:
        runner = CliRunner()
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            res_init = runner.invoke(cli_main, ["init", "--dir", str(ws)])
            self.assertEqual(res_init.exit_code, 0, msg=res_init.output)
            self.assertTrue((ws / "specgavel.yaml").exists())
            self.assertTrue((ws / "requirements.md").exists())

            # Replace requirements with structured multi-rule markdown + openapi
            (ws / "requirements.md").write_text(
                """
### RULE-ORD-001: 创建订单成功
- 条件：传入有效 SKU
- 动作：创建订单并返回 200
- 约束：payable_amount > 0
- 验收：HTTP 200
- 接口：POST /api/orders
""",
                encoding="utf-8",
            )
            cfg_path = ws / "specgavel.yaml"
            res_compile = runner.invoke(
                cli_main,
                [
                    "compile",
                    "--req",
                    str(ws / "requirements.md"),
                    "--spec-id",
                    "SPEC-OFFLINE-01",
                    "--offline",
                    "--config",
                    str(cfg_path),
                ],
            )
            self.assertEqual(res_compile.exit_code, 0, msg=res_compile.output)
            compiled = json.loads(res_compile.output)
            self.assertEqual(compiled["rules"], 1)
            self.assertEqual(compiled["vectors"], 1)
            self.assertTrue(Path(compiled["spec_file"]).exists())
            self.assertTrue(Path(compiled["contract_file"]).exists())

            lock_file = ws / "contract_hashes.json"
            res_lock = runner.invoke(
                cli_main,
                [
                    "verify-contract",
                    "--config",
                    str(cfg_path),
                    "--write-lock",
                    str(lock_file),
                ],
            )
            self.assertEqual(res_lock.exit_code, 0, msg=res_lock.output)
            self.assertTrue(lock_file.exists())

            res_verify = runner.invoke(
                cli_main,
                [
                    "verify-contract",
                    "--config",
                    str(cfg_path),
                    "--hashes-file",
                    str(lock_file),
                ],
            )
            self.assertEqual(res_verify.exit_code, 0, msg=res_verify.output)
            self.assertIn("verified intact", res_verify.output)

    def test_script_issue_pauses_at_wait_user_and_resumes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "contracts").mkdir(parents=True)
            (root / "spec.yaml").write_text(
                """
spec_id: S-PATCH
version: "1.0"
rules:
  - rule_id: RULE-P1
    title: Order rule
    condition: Always
    action: Create order
    acceptance: ["status 200"]
""",
                encoding="utf-8",
            )
            # Unresolved seed placeholder triggers deterministic SCRIPT_ISSUE
            (root / "contracts" / "p.contract.yaml").write_text(
                """
spec_id: S-PATCH
vectors:
  - case_id: case_missing_seed
    source_rule_ids: [RULE-P1]
    input_vector:
      operation: POST /orders
      business_params:
        sku_id: "${seed.nonexistent_sku}"
    assertions:
      - assertion_id: A1
        source_rule_id: RULE-P1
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
                    Route("/orders", lambda r: JSONResponse({"ok": True}), methods=["POST"]),
                ]
            )
            cfg = SpecGavelConfig(
                base_url="http://testserver",
                reports_dir="reports",
                contracts_dir="contracts",
                oracles_dir="oracles",
                spec_file="spec.yaml",
                llm=LLMConfig(provider="offline"),
                adapters=AdaptersConfig(state_observer="noop"),
                orchestrator=OrchestratorConfig(enable_llm_verifier=True),
            )
            auth, allocator, observer = build_adapters(cfg, root_dir=root)
            orch = RunOrchestrator(
                cfg,
                auth,
                allocator,
                observer,
                root_dir=root,
                transport=AsgiTestTransport(app),
            )
            res1 = orch.execute(mode="run", run_id="run_script_issue")
            self.assertEqual(res1.final_state, RunState.WAIT_USER)
            self.assertEqual(res1.exit_code, 3)

            cp = JsonFileStateStore(root / "reports").load("run_script_issue")
            self.assertEqual(cp.next_action, "approve_script_patch")
            self.assertEqual(cp.pending_patch_cases, ["case_missing_seed"])

            # Fix glue seed in adapter & resume with approval_granted=True
            allocator.default_seeds["nonexistent_sku"] = "SKU-OK"
            res2 = orch.resume(run_id="run_script_issue", approval_granted=True)
            self.assertEqual(res2.final_state, RunState.EVIDENCE_SEALED)
            self.assertEqual(res2.exit_code, 0)

    def test_bug_report_state_diff_centralized_redaction_invariant(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            redactor = EvidenceRedactor(
                sensitive_keys={"token", "password", "mobile"},
                mask_pattern="***REDACTED***",
            )
            writer = EvidenceWriter(root / "reports", redactor)
            bug = BugReport(
                bug_id="BUG-REDACT-1",
                run_id="r_sec",
                source_rule_id="RULE-SEC-1",
                case_id="case_sec",
                title="Sensitive field leak check",
                repro_trace_id="tr_1",
                state_diff_summary={
                    "users": {
                        "inserted": [
                            {"id": "U1", "mobile": "13800138000", "token": "secret-jwt"}
                        ]
                    }
                },
            )
            bundle = EvidenceBundle(
                run_id="r_sec",
                mode="run",
                spec_id="S-SEC",
                hashes=ContractHashes(spec_sha256="abc"),
                preflight_passed=True,
                bug_reports=[bug],
            )
            manifest_path = writer.seal_bundle(bundle)
            manifest_text = manifest_path.read_text(encoding="utf-8")
            bug_text = (root / "reports" / "r_sec" / "bug_reports" / "BUG-REDACT-1.json").read_text(
                encoding="utf-8"
            )
            for serialized in (manifest_text, bug_text):
                self.assertNotIn("13800138000", serialized)
                self.assertNotIn("secret-jwt", serialized)
                self.assertIn("***REDACTED***", serialized)

    def test_adapter_factory_and_offline_llm_provider(self) -> None:
        cfg = SpecGavelConfig(
            llm=LLMConfig(provider="offline"),
            adapters=AdaptersConfig(state_observer="noop"),
        )
        _, _, observer = build_adapters(cfg, root_dir=PROJECT_ROOT)
        self.assertIsInstance(observer, NoopStateObserver)
        llm = build_llm_provider(cfg)
        self.assertEqual(
            llm.complete_json("sys", '{"spec_rules": [], "executed_cases": []}', "VerifierFindingsPayload"),
            {"findings": []},
        )

    def test_sqlite_observer_rejects_unsafe_sql_identifier(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "test.db"
            import sqlite3
            with sqlite3.connect(db) as conn:
                conn.execute("CREATE TABLE orders (id TEXT PRIMARY KEY)")
            obs = SqliteStateObserver(db_path=db)
            scope = CorrelationScope(run_id="r1", case_id="c1", actor_id="a1")
            with self.assertRaises(ValueError):
                obs.capture_before(scope, ["orders; DROP TABLE orders--"])


if __name__ == "__main__":
    unittest.main()
