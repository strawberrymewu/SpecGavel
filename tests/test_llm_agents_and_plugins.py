"""Tests for Skill-driven LLM agents, IndependentSemanticVerifier, ReadonlyApiStateObserver, and Fuzz plugin."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from specgavel.agents.orchestrator import RunOrchestrator
from specgavel.agents.policy import PolicyViolationError
from specgavel.agents.skill_runtime import DiagnosisAgent, SpecCompilerAgent
from specgavel.agents.tool_gateway import ControlledToolGateway
from specgavel.config import OrchestratorConfig, SpecGavelConfig
from specgavel.harness_guard.adapters import (
    BearerTokenAuthProvider,
    DefaultSubjectAllocator,
    ReadonlyApiStateObserver,
)
from specgavel.harness_guard.http_hook import AsgiTestTransport
from specgavel.harness_guard.protocols import CorrelationScope, ObserverMode
from specgavel.models import RunState
from specgavel.plugins.fuzz_plugin import OpenApiFuzzPlugin

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class _ScriptedLLM:
    """Deterministic scripted LLMProvider capturing prompts for context-isolation verification."""

    def __init__(self, responses: dict[str, dict[str, Any]]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, str, str]] = []

    def complete_json(
        self, system_prompt: str, user_prompt: str, schema_name: str
    ) -> dict[str, Any]:
        self.calls.append((schema_name, system_prompt, user_prompt))
        return dict(self.responses[schema_name])


class TestLlmAgentsAndPlugins(unittest.TestCase):
    def test_spec_compiler_and_context_isolated_verifier(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            llm = _ScriptedLLM(
                {
                    "SpecContract": {
                        "spec_id": "SPEC-PAY-01",
                        "version": "1.0",
                        "rules": [
                            {
                                "rule_id": "RULE-PAY-001",
                                "title": "订单满100减20",
                                "condition": "amount >= 100",
                                "action": "discount 20",
                                "constraints": ["payable == amount - 20"],
                                "acceptance": ["status 200 and payable == 80"],
                                "target_operations": ["POST /orders"],
                                "high_risk": True,
                            }
                        ],
                    },
                    "ContractSuiteFile": {
                        "spec_id": "SPEC-PAY-01",
                        "vectors": [
                            {
                                "case_id": "test_order_100",
                                "source_rule_ids": ["RULE-PAY-001"],
                                "input_vector": {
                                    "operation": "POST /orders",
                                    "business_params": {"amount": 100},
                                },
                                "assertions": [
                                    {
                                        "assertion_id": "A1",
                                        "source_rule_id": "RULE-PAY-001",
                                        "target_layer": "http_response",
                                        "path": "$.status_code",
                                        "operator": "eq",
                                        "expected": 200,
                                    }
                                ],
                            }
                        ],
                    },
                    "VerifierFindingsPayload": {
                        "findings": [
                            {
                                "severity": "blocker",
                                "source_rule_id": "RULE-PAY-001",
                                "finding_type": "weak_assertion",
                                "detail": "High-risk rule only checks status_code 200 without verifying payable == 80.",
                            }
                        ]
                    },
                }
            )

            compiler = SpecCompilerAgent(llm=llm, skills_dir=PROJECT_ROOT / "skills")
            spec_path = root / "spec.yaml"
            contract_path = root / "contracts" / "pay.contract.yaml"
            spec, suite = compiler.compile_to_disk(
                requirement_markdown="订单满100减20",
                spec_out_path=spec_path,
                contract_out_path=contract_path,
                spec_id="SPEC-PAY-01",
            )
            self.assertEqual(spec.rules[0].rule_id, "RULE-PAY-001")
            self.assertEqual(suite.vectors[0].case_id, "test_order_100")

            # Run compiled files through RunOrchestrator with enable_llm_verifier=True
            async def create_order(req: Request) -> JSONResponse:
                return JSONResponse({"payable": 100}, status_code=200)  # Buggy server!

            app = Starlette(
                routes=[
                    Route("/health", lambda r: JSONResponse({"ok": True})),
                    Route("/orders", create_order, methods=["POST"]),
                ]
            )
            cfg = SpecGavelConfig(
                base_url="http://testserver",
                reports_dir="reports",
                contracts_dir="contracts",
                oracles_dir="oracles",
                skills_dir=str(PROJECT_ROOT / "skills"),
                spec_file="spec.yaml",
                orchestrator=OrchestratorConfig(enable_llm_verifier=True),
            )
            observer = ReadonlyApiStateObserver(
                base_url="http://testserver",
                target_endpoints={},
                transport=AsgiTestTransport(app),
            )
            orch = RunOrchestrator(
                config=cfg,
                auth_provider=BearerTokenAuthProvider(),
                subject_allocator=DefaultSubjectAllocator(),
                state_observer=observer,
                root_dir=root,
                transport=AsgiTestTransport(app),
                llm_provider=llm,
            )
            res = orch.execute(mode="run", run_id="run_llm_verify")
            self.assertEqual(res.final_state, RunState.EVIDENCE_SEALED)
            # Deterministic checks passed status_code==200, but IndependentSemanticVerifier caught weak assertion!
            self.assertEqual(res.exit_code, 1)
            assert res.bundle is not None
            self.assertTrue(
                any(f.finding_type == "weak_assertion" and f.severity == "blocker" for f in res.bundle.verifier_findings)
            )
            # Confirm context isolation: Verifier prompt receives traces_summary, NOT 02_design skill prompt
            verifier_calls = [c for c in llm.calls if c[0] == "VerifierFindingsPayload"]
            self.assertEqual(len(verifier_calls), 1)
            self.assertIn("traces_summary", verifier_calls[0][2])
            self.assertNotIn("02 Design Skill", verifier_calls[0][1])

    def test_diagnosis_agent_policy_enforcement(self) -> None:
        gw = ControlledToolGateway()
        gw.register("read_traces", lambda args: {"case_id": args["case_id"], "error": "KeyError"})
        gw.register("patch_glue_script", lambda args: {"ok": True})

        # 1. Valid glue patch triggers WAIT_USER approval
        llm_ok = _ScriptedLLM(
            {
                "TriageDiagnosis": {
                    "quadrant": "SCRIPT_ISSUE",
                    "summary": "Glue parameter mapping key mismatch",
                    "patch_target_path": "tests/glue_orders.py",
                }
            }
        )
        diag = DiagnosisAgent(llm=llm_ok, gateway=gw, skills_dir=PROJECT_ROOT / "skills")
        rec, needs_approval = diag.diagnose_failure("case_1", ["RULE-1"], "KeyError")
        self.assertEqual(rec.quadrant.value, "SCRIPT_ISSUE")
        self.assertTrue(needs_approval)

        # 2. Attempt to patch contracts/ via DiagnosisAgent is hard-blocked by PolicyEngine
        llm_tamper = _ScriptedLLM(
            {
                "TriageDiagnosis": {
                    "quadrant": "SCRIPT_ISSUE",
                    "summary": "Try relaxing contract",
                    "patch_target_path": "contracts/promo.contract.yaml",
                }
            }
        )
        diag_bad = DiagnosisAgent(llm=llm_tamper, gateway=gw, skills_dir=PROJECT_ROOT / "skills")
        with self.assertRaises(PolicyViolationError):
            diag_bad.diagnose_failure("case_1", ["RULE-1"], "Assertion failed")

    def test_readonly_api_observer_async_polling_and_fuzz_plugin(self) -> None:
        poll_count = {"n": 0}

        async def ledger_endpoint(req: Request) -> JSONResponse:
            poll_count["n"] += 1
            if poll_count["n"] == 1:
                return JSONResponse({"items": []})
            return JSONResponse({"items": [{"id": "LED-1", "actor_id": req.query_params.get("actor_id")}]})

        async def fuzz_target(req: Request) -> JSONResponse:
            body = await req.json()
            if isinstance(body.get("amount"), int) and body["amount"] < 0:
                return JSONResponse({"error": "crash"}, status_code=500)
            if "amount" not in body or not isinstance(body["amount"], int):
                return JSONResponse({"error": "validation failed"}, status_code=422)
            return JSONResponse({"ok": True})

        app = Starlette(
            routes=[
                Route("/health", lambda r: JSONResponse({"ok": True})),
                Route("/api/v1/readonly/ledger", ledger_endpoint, methods=["GET"]),
                Route("/api/v1/orders", fuzz_target, methods=["POST"]),
            ]
        )
        transport = AsgiTestTransport(app)

        observer = ReadonlyApiStateObserver(
            base_url="http://testserver",
            target_endpoints={"promo_ledger": "/api/v1/readonly/ledger"},
            auth_provider=BearerTokenAuthProvider(),
            transport=transport,
        )
        self.assertEqual(observer.mode, ObserverMode.READONLY_API)
        self.assertTrue(observer.ping()[0])

        scope = CorrelationScope(run_id="r1", case_id="c1", actor_id="actor_1")
        baseline = observer.capture_baseline(scope, [])
        before = observer.capture_before(scope, ["promo_ledger"])
        after = observer.capture_after(scope, ["promo_ledger"], eventual_timeout_sec=0.5)
        diff = observer.compute_diff(scope, baseline, before, after)
        self.assertEqual(diff.changes["promo_ledger"]["inserted_count"], 1)

        # OpenAPI fuzz plugin detects 500 crash on negative_int_amount
        openapi_doc = {
            "paths": {
                "/api/v1/orders": {
                    "post": {
                        "requestBody": {
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "required": ["amount"],
                                        "properties": {"amount": {"type": "integer"}},
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
        fuzz = OpenApiFuzzPlugin(base_url="http://testserver", transport=transport)
        findings = fuzz.run_fuzz(openapi_doc)
        server_errors = [f for f in findings if f.is_server_error]
        self.assertEqual(len(server_errors), 1)
        self.assertEqual(server_errors[0].mutation_name, "negative_int_amount")


if __name__ == "__main__":
    unittest.main()
