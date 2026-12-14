"""Standalone zero-LLM, zero-DB Layer 1 minimal example."""

from __future__ import annotations

import tempfile
from pathlib import Path

from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from specgavel.agents.orchestrator import RunOrchestrator
from specgavel.config import AdaptersConfig, OrchestratorConfig, SpecGavelConfig
from specgavel.harness_guard.factory import build_adapters
from specgavel.harness_guard.http_hook import AsgiTestTransport


def main() -> None:
    app = Starlette(
        routes=[
            Route("/health", lambda r: JSONResponse({"status": "ok"})),
            Route(
                "/api/ping",
                lambda r: JSONResponse({"pong": True, "service": "minimal"}),
                methods=["GET"],
            ),
        ]
    )

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "contracts").mkdir()
        (root / "spec.yaml").write_text(
            """
spec_id: SPEC-MINIMAL-01
version: "1.0"
rules:
  - rule_id: RULE-PING-001
    title: Ping endpoint returns pong=true
    condition: Service is healthy
    action: GET /api/ping returns 200 and pong=true
    acceptance: ["status_code == 200 and body.pong == true"]
""",
            encoding="utf-8",
        )
        (root / "contracts" / "ping.contract.yaml").write_text(
            """
spec_id: SPEC-MINIMAL-01
vectors:
  - case_id: test_ping
    source_rule_ids: [RULE-PING-001]
    input_vector:
      operation: GET /api/ping
    assertions:
      - assertion_id: AST-PING-1
        source_rule_id: RULE-PING-001
        target_layer: http_response
        path: $.status_code
        operator: eq
        expected: 200
      - assertion_id: AST-PING-2
        source_rule_id: RULE-PING-001
        target_layer: http_response
        path: $.body.pong
        operator: eq
        expected: true
""",
            encoding="utf-8",
        )

        cfg = SpecGavelConfig(
            base_url="http://testserver",
            reports_dir="reports",
            contracts_dir="contracts",
            oracles_dir="oracles",
            spec_file="spec.yaml",
            adapters=AdaptersConfig(state_observer="noop"),
            orchestrator=OrchestratorConfig(enable_llm_verifier=False),
        )
        auth, allocator, observer = build_adapters(cfg, root_dir=root)
        orch = RunOrchestrator(
            config=cfg,
            auth_provider=auth,
            subject_allocator=allocator,
            state_observer=observer,
            root_dir=root,
            transport=AsgiTestTransport(app),
        )
        result = orch.execute(mode="run", run_id="minimal_demo_001")
        print("Final state:", result.final_state.value)
        print("Exit code:", result.exit_code)
        print("Manifest:", result.manifest_path)


if __name__ == "__main__":
    main()
