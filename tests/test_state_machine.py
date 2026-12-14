"""Unit tests for dual-layer state machines: preflight gate, ambiguity, and circuit breaker."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from specgavel.agents.orchestrator import RunOrchestrator
from specgavel.config import OrchestratorConfig, SpecGavelConfig
from specgavel.harness_guard.adapters import (
    BearerTokenAuthProvider,
    DefaultSubjectAllocator,
)
from specgavel.harness_guard.protocols import (
    CorrelationScope,
    ObserverMode,
    StateDiff,
    StateSnapshot,
)
from specgavel.models import RunState


class _DummyObserver:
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


class TestStateMachineGuards(unittest.TestCase):
    def _write_minimal_workspace(self, root: Path, ambiguous: bool = False) -> SpecGavelConfig:
        (root / "contracts").mkdir(parents=True, exist_ok=True)
        amb_val = "needs_clarification" if ambiguous else "clear"
        (root / "spec.yaml").write_text(
            f"""
spec_id: S-MIN
version: "1.0"
rules:
  - rule_id: RULE-001
    title: Ping rule
    condition: Always
    action: Return 200
    acceptance: ["status 200"]
    ambiguity_status: {amb_val}
""",
            encoding="utf-8",
        )
        (root / "contracts" / "min.contract.yaml").write_text(
            """
spec_id: S-MIN
vectors:
  - case_id: case_1
    source_rule_ids: [RULE-001]
    input_vector:
      operation: GET /ping
    assertions:
      - assertion_id: A1
        source_rule_id: RULE-001
        target_layer: http_response
        path: $.status_code
        operator: eq
        expected: 200
  - case_id: case_2
    source_rule_ids: [RULE-001]
    input_vector:
      operation: GET /ping
    assertions:
      - assertion_id: A2
        source_rule_id: RULE-001
        target_layer: http_response
        path: $.status_code
        operator: eq
        expected: 200
""",
            encoding="utf-8",
        )
        return SpecGavelConfig(
            base_url="http://127.0.0.1:59999",
            reports_dir="reports",
            contracts_dir="contracts",
            oracles_dir="oracles",
            spec_file="spec.yaml",
            orchestrator=OrchestratorConfig(
                max_env_retries=0,
                env_circuit_breaker_threshold=2,
            ),
        )

    def test_preflight_blocks_both_run_and_regress(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = self._write_minimal_workspace(root)
            orch = RunOrchestrator(
                cfg, BearerTokenAuthProvider(), DefaultSubjectAllocator(), _DummyObserver(), root_dir=root
            )
            for mode in ("run", "regress"):
                res = orch.execute(mode=mode)  # type: ignore[arg-type]
                self.assertEqual(res.exit_code, 2)
                self.assertEqual(res.final_state, RunState.ENV_BLOCKED)

    def test_ambiguity_pauses_at_wait_user(self) -> None:
        from starlette.applications import Starlette
        from starlette.responses import JSONResponse
        from starlette.routing import Route

        from specgavel.harness_guard.http_hook import AsgiTestTransport

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = self._write_minimal_workspace(root, ambiguous=True)
            app = Starlette(routes=[Route("/health", lambda r: JSONResponse({"ok": True}))])
            cfg.base_url = "http://testserver"
            orch = RunOrchestrator(
                cfg,
                BearerTokenAuthProvider(),
                DefaultSubjectAllocator(),
                _DummyObserver(),
                root_dir=root,
                transport=AsgiTestTransport(app),
            )
            res = orch.execute(mode="run")
            self.assertEqual(res.final_state, RunState.WAIT_USER)
            self.assertEqual(res.exit_code, 3)

    def test_env_circuit_breaker_and_data_retry_limit(self) -> None:
        from starlette.applications import Starlette
        from starlette.requests import Request
        from starlette.responses import JSONResponse
        from starlette.routing import Route

        from specgavel.harness_guard.http_hook import AsgiTestTransport

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = self._write_minimal_workspace(root, ambiguous=False)
            cfg.base_url = "http://testserver"

            # 1) Gateway returns 502 on /ping -> ENV_ISSUE triggers global circuit breaker -> ENV_BLOCKED
            app_502 = Starlette(
                routes=[
                    Route("/health", lambda r: JSONResponse({"ok": True})),
                    Route("/ping", lambda r: JSONResponse({"err": "bad gateway"}, status_code=502)),
                ]
            )
            orch_env = RunOrchestrator(
                cfg,
                BearerTokenAuthProvider(),
                DefaultSubjectAllocator(),
                _DummyObserver(),
                root_dir=root,
                transport=AsgiTestTransport(app_502),
            )
            res_env = orch_env.execute(mode="run")
            self.assertEqual(res_env.final_state, RunState.ENV_BLOCKED)
            self.assertEqual(res_env.exit_code, 2)

            # 2) Endpoint returns 409 conflict twice, then 200 on 3rd attempt (max_data_retries=2)
            attempts = {"case_1": 0}

            async def ping_handler(request: Request) -> JSONResponse:
                attempts["case_1"] += 1
                if attempts["case_1"] <= 2:
                    return JSONResponse({"err": "conflict"}, status_code=409)
                return JSONResponse({"ok": True}, status_code=200)

            app_409 = Starlette(
                routes=[
                    Route("/health", lambda r: JSONResponse({"ok": True})),
                    Route("/ping", ping_handler),
                ]
            )
            # Keep only case_1 for clean counter check
            (root / "contracts" / "min.contract.yaml").write_text(
                """
spec_id: S-MIN
vectors:
  - case_id: case_1
    source_rule_ids: [RULE-001]
    input_vector:
      operation: GET /ping
    assertions:
      - assertion_id: A1
        source_rule_id: RULE-001
        target_layer: http_response
        path: $.status_code
        operator: eq
        expected: 200
""",
                encoding="utf-8",
            )
            orch_data = RunOrchestrator(
                cfg,
                BearerTokenAuthProvider(),
                DefaultSubjectAllocator(),
                _DummyObserver(),
                root_dir=root,
                transport=AsgiTestTransport(app_409),
            )
            res_data = orch_data.execute(mode="run")
            self.assertEqual(res_data.final_state, RunState.EVIDENCE_SEALED)
            self.assertEqual(res_data.exit_code, 0)
            self.assertEqual(attempts["case_1"], 3)


if __name__ == "__main__":
    unittest.main()
