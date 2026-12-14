"""Load SpecContract and ContractSuiteFile from YAML/JSON."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from specgavel.models import ContractSuiteFile, SpecContract


def _read_structured(path: Path) -> dict[str, Any]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Expected mapping in {path}, got {type(raw).__name__}")
    return raw


def load_spec_contract(path: str | Path) -> SpecContract:
    return SpecContract.model_validate(_read_structured(Path(path)))


def load_contract_suite(path: str | Path) -> ContractSuiteFile:
    return ContractSuiteFile.model_validate(_read_structured(Path(path)))


def discover_contract_files(contracts_dir: str | Path) -> list[Path]:
    root = Path(contracts_dir)
    if not root.exists():
        return []
    return sorted(
        list(root.glob("*.contract.yaml")) + list(root.glob("*.contract.yml"))
    )


def discover_oracle_files(vectors: list[Any], base_dir: str | Path) -> list[Path]:
    root = Path(base_dir)
    seen: dict[Path, None] = {}
    for vec in vectors:
        oracle_ref = getattr(vec, "oracle_ref", None)
        if not oracle_ref:
            continue
        rel_file = oracle_ref.split(":", 1)[0]
        candidate = (root / rel_file).resolve()
        if candidate.exists():
            seen[candidate] = None
    return sorted(seen.keys())
