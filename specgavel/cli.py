"""SpecGavel CLI: init, compile, preflight, verify-contract, run, resume, regress, fuzz, metrics."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import click
import yaml

from specgavel.agents.orchestrator import RunOrchestrator
from specgavel.agents.skill_runtime import SpecCompilerAgent
from specgavel.config import SpecGavelConfig
from specgavel.evidence.metrics import compute_metrics
from specgavel.harness_guard.factory import build_adapters, build_llm_provider
from specgavel.harness_guard.lock import compute_contract_hashes, verify_contract_hashes
from specgavel.harness_guard.preflight import PreflightGate
from specgavel.models import ContractHashes
from specgavel.plugins.fuzz_plugin import OpenApiFuzzPlugin
from specgavel.spec_graph.loader import (
    discover_contract_files,
    discover_oracle_files,
    load_contract_suite,
)

_STARTER_CONFIG = """project_name: SpecGavelDemo
base_url: "http://127.0.0.1:8000"
reports_dir: "reports"
contracts_dir: "contracts"
oracles_dir: "oracles"
skills_dir: "skills"
spec_file: "spec.yaml"

llm:
  provider: "offline"
  model: "gpt-4o-mini"
  api_key_env: "SPECGAVEL_LLM_API_KEY"

adapters:
  auth_provider: "bearer"
  subject_allocator: "default"
  state_observer: "noop"

orchestrator:
  max_data_retries: 2
  max_env_retries: 1
  env_circuit_breaker_threshold: 3
  max_audit_build_loops: 2
  enable_llm_verifier: true
"""

_STARTER_REQ = """# Sample Requirement

### RULE-SAMPLE-001: Health Endpoint Check
- 条件：服务正常启动后请求 GET /health
- 动作：返回服务健康状态 JSON
- 约束：响应码必须为 200
- 验收：status_code == 200
- 接口：GET /health
"""


def _load_expected_hashes(hashes_file: str | None) -> ContractHashes | None:
    if not hashes_file:
        return None
    return ContractHashes.model_validate_json(
        Path(hashes_file).read_text(encoding="utf-8")
    )


@click.group()
def main() -> None:
    """SpecGavel: Spec-driven autonomous testing harness CLI."""


@main.command()
@click.option("--dir", "target_dir", default=".", show_default=True, help="Workspace directory to initialize.")
@click.option("--force", is_flag=True, default=False, help="Overwrite existing starter files.")
def init(target_dir: str, force: bool) -> None:
    """Scaffold a starter SpecGavel workspace (no API key required)."""
    root = Path(target_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    for sub in ("contracts", "oracles", "reports"):
        (root / sub).mkdir(exist_ok=True)

    files = {
        root / "specgavel.yaml": _STARTER_CONFIG,
        root / "requirements.md": _STARTER_REQ,
    }
    created: list[str] = []
    for path, content in files.items():
        if not path.exists() or force:
            path.write_text(content, encoding="utf-8")
            created.append(str(path))
    click.echo(json.dumps({"initialized": str(root), "created": created}, indent=2))


@main.command("compile")
@click.option("--req", "req_path", required=True, help="Requirement Markdown file path.")
@click.option("--openapi", "openapi_path", default=None, help="Optional OpenAPI YAML/JSON file.")
@click.option("--spec-id", default="SPEC-AUTO-01", show_default=True)
@click.option("--offline", is_flag=True, default=False, help="Force deterministic offline compiler (no API key).")
@click.option("--config", "config_path", default="specgavel.yaml", show_default=True)
def compile_spec(
    req_path: str,
    openapi_path: str | None,
    spec_id: str,
    offline: bool,
    config_path: str,
) -> None:
    """Compile Markdown requirement + OpenAPI into SpecContract & TestVectorContract files."""
    root = Path(config_path).resolve().parent
    cfg = SpecGavelConfig.from_yaml(config_path)
    llm = build_llm_provider(cfg, offline=offline)
    compiler = SpecCompilerAgent(llm=llm, skills_dir=root / cfg.skills_dir)

    req_md = Path(req_path).read_text(encoding="utf-8")
    openapi_text = Path(openapi_path).read_text(encoding="utf-8") if openapi_path else None

    spec_out = (root / cfg.spec_file).resolve()
    contract_out = (root / cfg.contracts_dir / f"{spec_id.lower()}.contract.yaml").resolve()
    spec, suite = compiler.compile_to_disk(
        requirement_markdown=req_md,
        spec_out_path=spec_out,
        contract_out_path=contract_out,
        openapi_text=openapi_text,
        spec_id=spec_id,
    )
    click.echo(
        json.dumps(
            {
                "spec_id": spec.spec_id,
                "rules": len(spec.rules),
                "vectors": len(suite.vectors),
                "spec_file": str(spec_out),
                "contract_file": str(contract_out),
            },
            indent=2,
        )
    )


@main.command()
@click.option("--config", "config_path", default="specgavel.yaml", show_default=True)
@click.option("--db", "db_path", default=None, help="Override SQLite database path.")
def preflight(config_path: str, db_path: str | None) -> None:
    """Run mandatory environment readiness checks."""
    root = Path(config_path).resolve().parent
    cfg = SpecGavelConfig.from_yaml(config_path)
    auth, _, observer = build_adapters(cfg, root_dir=root, db_path_override=db_path)
    report = PreflightGate(cfg.base_url, auth, observer).run("preflight_cli")
    click.echo(report.model_dump_json(indent=2))
    sys.exit(0 if report.passed else 2)


@main.command("verify-contract")
@click.option("--config", "config_path", default="specgavel.yaml", show_default=True)
@click.option("--hashes-file", default=None, help="Optional JSON file containing ContractHashes.")
@click.option("--write-lock", default=None, help="Write computed ContractHashes JSON to file.")
def verify_contract(config_path: str, hashes_file: str | None, write_lock: str | None) -> None:
    """Compute, lock, or verify three-way SHA-256 contract hashes."""
    root = Path(config_path).resolve().parent
    cfg = SpecGavelConfig.from_yaml(config_path)
    spec_path = (root / cfg.spec_file).resolve()
    contract_files = discover_contract_files(root / cfg.contracts_dir)
    vectors = [v for cf in contract_files for v in load_contract_suite(cf).vectors]
    oracle_files = discover_oracle_files(vectors, root)

    if hashes_file:
        expected = _load_expected_hashes(hashes_file)
        assert expected is not None
        tampered = verify_contract_hashes(expected, spec_path, root_dir=root)
        if tampered:
            click.echo(f"TAMPERED: {', '.join(tampered)}", err=True)
            sys.exit(1)
        click.echo("Contract hashes verified intact.")
        return

    hashes = compute_contract_hashes(spec_path, contract_files, oracle_files, root_dir=root)
    payload = hashes.model_dump_json(indent=2)
    if write_lock:
        lock_path = Path(write_lock)
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path.write_text(payload, encoding="utf-8")
    click.echo(payload)


@main.command()
@click.option("--config", "config_path", default="specgavel.yaml", show_default=True)
@click.option("--db", "db_path", default=None, help="Override SQLite database path.")
@click.option("--hashes-file", default=None, help="Optional locked ContractHashes JSON file.")
def run(config_path: str, db_path: str | None, hashes_file: str | None) -> None:
    """Run full SpecGavel harness suite."""
    root = Path(config_path).resolve().parent
    cfg = SpecGavelConfig.from_yaml(config_path)
    auth, allocator, observer = build_adapters(cfg, root_dir=root, db_path_override=db_path)
    llm = build_llm_provider(cfg) if cfg.orchestrator.enable_llm_verifier else None
    orch = RunOrchestrator(cfg, auth, allocator, observer, root_dir=root, llm_provider=llm)
    res = orch.execute(mode="run", expected_hashes=_load_expected_hashes(hashes_file))
    click.echo(
        json.dumps(
            {
                "run_id": res.run_id,
                "final_state": res.final_state.value,
                "exit_code": res.exit_code,
                "manifest": str(res.manifest_path) if res.manifest_path else None,
                "checkpoint": str(res.checkpoint_path) if res.checkpoint_path else None,
            },
            indent=2,
        )
    )
    sys.exit(res.exit_code)


@main.command()
@click.option("--config", "config_path", default="specgavel.yaml", show_default=True)
@click.option("--db", "db_path", default=None, help="Override SQLite database path.")
@click.option("--since-commit", default=None, help="Git commit SHA for impact analysis.")
@click.option("--hashes-file", default=None, help="Optional locked ContractHashes JSON file.")
def regress(
    config_path: str,
    db_path: str | None,
    since_commit: str | None,
    hashes_file: str | None,
) -> None:
    """Re-enter harness on OPEN bugs and Git Diff impacted rules."""
    root = Path(config_path).resolve().parent
    cfg = SpecGavelConfig.from_yaml(config_path)
    auth, allocator, observer = build_adapters(cfg, root_dir=root, db_path_override=db_path)
    llm = build_llm_provider(cfg) if cfg.orchestrator.enable_llm_verifier else None
    orch = RunOrchestrator(cfg, auth, allocator, observer, root_dir=root, llm_provider=llm)
    res = orch.execute(
        mode="regress",
        since_commit=since_commit,
        expected_hashes=_load_expected_hashes(hashes_file),
    )
    click.echo(
        json.dumps(
            {
                "run_id": res.run_id,
                "final_state": res.final_state.value,
                "exit_code": res.exit_code,
                "manifest": str(res.manifest_path) if res.manifest_path else None,
            },
            indent=2,
        )
    )
    sys.exit(res.exit_code)


@main.command()
@click.argument("run_id")
@click.option("--config", "config_path", default="specgavel.yaml", show_default=True)
@click.option("--db", "db_path", default=None, help="Override SQLite database path.")
@click.option(
    "--approve",
    is_flag=True,
    default=False,
    help="Approve pending WAIT_USER gate (clarification or patch) and resume.",
)
def resume(config_path: str, db_path: str | None, run_id: str, approve: bool) -> None:
    """Resume a paused or interrupted SpecGavel run from state.json."""
    root = Path(config_path).resolve().parent
    cfg = SpecGavelConfig.from_yaml(config_path)
    auth, allocator, observer = build_adapters(cfg, root_dir=root, db_path_override=db_path)
    llm = build_llm_provider(cfg) if cfg.orchestrator.enable_llm_verifier else None
    orch = RunOrchestrator(cfg, auth, allocator, observer, root_dir=root, llm_provider=llm)
    res = orch.resume(run_id=run_id, approval_granted=approve)
    click.echo(
        json.dumps(
            {
                "run_id": res.run_id,
                "final_state": res.final_state.value,
                "exit_code": res.exit_code,
                "manifest": str(res.manifest_path) if res.manifest_path else None,
                "checkpoint": str(res.checkpoint_path) if res.checkpoint_path else None,
            },
            indent=2,
        )
    )
    sys.exit(res.exit_code)


@main.command()
@click.option("--openapi", "openapi_path", required=True, help="OpenAPI 3.x YAML/JSON file.")
@click.option("--config", "config_path", default="specgavel.yaml", show_default=True)
def fuzz(openapi_path: str, config_path: str) -> None:
    """Run boundary/5xx fuzz probes from an OpenAPI schema."""
    root = Path(config_path).resolve().parent
    cfg = SpecGavelConfig.from_yaml(config_path)
    auth, _, _ = build_adapters(cfg, root_dir=root)
    headers = auth.get_auth_context("buyer", "fuzz_actor").headers
    doc = yaml.safe_load(Path(openapi_path).read_text(encoding="utf-8")) or {}
    findings = OpenApiFuzzPlugin(base_url=cfg.base_url).run_fuzz(doc, headers=headers)
    server_errors = [f for f in findings if f.is_server_error]
    click.echo(
        json.dumps(
            {
                "total_probes": len(findings),
                "server_errors": len(server_errors),
                "findings": [
                    {
                        "operation": f.operation,
                        "mutation": f.mutation_name,
                        "status_code": f.status_code,
                        "is_server_error": f.is_server_error,
                    }
                    for f in findings
                ],
            },
            indent=2,
        )
    )
    sys.exit(1 if server_errors else 0)


@main.command()
@click.option("--config", "config_path", default="specgavel.yaml", show_default=True)
def metrics(config_path: str) -> None:
    """Print aggregated SpecGavel quality and convergence metrics."""
    root = Path(config_path).resolve().parent
    cfg = SpecGavelConfig.from_yaml(config_path)
    snap = compute_metrics(root / cfg.reports_dir)
    click.echo(snap.model_dump_json(indent=2))


if __name__ == "__main__":
    main()
