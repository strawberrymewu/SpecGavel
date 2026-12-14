"""Three-way SHA-256 tamper protection across Spec, Contract YAML, and Oracle files."""

from __future__ import annotations

import hashlib
from pathlib import Path

from specgavel.models import ContractHashes


class ContractTamperError(RuntimeError):
    """Raised when a locked spec, contract file, or pure oracle function changes unexpectedly."""


def compute_file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _rel_key(path: Path, root_dir: Path) -> str:
    try:
        return path.resolve().relative_to(root_dir.resolve()).as_posix()
    except ValueError:
        return path.resolve().as_posix()


def compute_contract_hashes(
    spec_path: Path,
    contract_files: list[Path],
    oracle_files: list[Path],
    root_dir: Path | None = None,
) -> ContractHashes:
    base = (root_dir or Path.cwd()).resolve()
    return ContractHashes(
        spec_sha256=compute_file_sha256(spec_path.resolve()),
        contract_file_sha256={
            _rel_key(p, base): compute_file_sha256(p.resolve())
            for p in sorted(contract_files)
        },
        oracle_file_sha256={
            _rel_key(p, base): compute_file_sha256(p.resolve())
            for p in sorted(oracle_files)
        },
    )


def verify_contract_hashes(
    expected: ContractHashes,
    spec_path: Path,
    root_dir: Path | None = None,
) -> list[str]:
    """Verify all three hash categories and return list of tampered file descriptors."""
    base = (root_dir or Path.cwd()).resolve()
    tampered: list[str] = []

    spec_resolved = spec_path.resolve()
    if not spec_resolved.exists() or compute_file_sha256(spec_resolved) != expected.spec_sha256:
        tampered.append(_rel_key(spec_resolved, base))

    for rel, expected_hash in expected.contract_file_sha256.items():
        candidate = (base / rel) if not Path(rel).is_absolute() else Path(rel)
        if not candidate.exists() or compute_file_sha256(candidate) != expected_hash:
            tampered.append(rel)

    for rel, expected_hash in expected.oracle_file_sha256.items():
        candidate = (base / rel) if not Path(rel).is_absolute() else Path(rel)
        if not candidate.exists() or compute_file_sha256(candidate) != expected_hash:
            tampered.append(rel)

    return tampered


def assert_contracts_intact(
    expected: ContractHashes,
    spec_path: Path,
    root_dir: Path | None = None,
) -> None:
    tampered = verify_contract_hashes(expected, spec_path, root_dir=root_dir)
    if tampered:
        raise ContractTamperError(
            f"Locked contract integrity check failed for: {', '.join(tampered)}"
        )
