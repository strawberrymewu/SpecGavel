"""Unit tests for three-way ContractLock and centralized EvidenceRedactor."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from specgavel.harness_guard.lock import (
    ContractTamperError,
    assert_contracts_intact,
    compute_contract_hashes,
    verify_contract_hashes,
)
from specgavel.harness_guard.redactor import EvidenceRedactor


class TestLockAndRedactor(unittest.TestCase):
    def test_three_way_tamper_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = root / "spec.yaml"
            contract = root / "contracts" / "demo.contract.yaml"
            oracle = root / "oracles" / "check.py"
            contract.parent.mkdir(parents=True)
            oracle.parent.mkdir(parents=True)

            spec.write_text("spec_id: S1\n", encoding="utf-8")
            contract.write_text("expected: 17000\n", encoding="utf-8")
            oracle.write_text("def verify(t, b, d): return True\n", encoding="utf-8")

            hashes = compute_contract_hashes(spec, [contract], [oracle], root_dir=root)
            self.assertEqual(verify_contract_hashes(hashes, spec, root_dir=root), [])

            # Tamper contract YAML only (without touching spec) -> must still catch!
            contract.write_text("expected: 99999\n", encoding="utf-8")
            tampered = verify_contract_hashes(hashes, spec, root_dir=root)
            self.assertEqual(tampered, ["contracts/demo.contract.yaml"])
            with self.assertRaises(ContractTamperError):
                assert_contracts_intact(hashes, spec, root_dir=root)

            # Restore contract, tamper oracle -> must catch!
            contract.write_text("expected: 17000\n", encoding="utf-8")
            oracle.write_text("def verify(t, b, d): return False\n", encoding="utf-8")
            self.assertEqual(
                verify_contract_hashes(hashes, spec, root_dir=root),
                ["oracles/check.py"],
            )

    def test_centralized_recursive_redactor(self) -> None:
        redactor = EvidenceRedactor(
            sensitive_keys={"authorization", "password", "mobile"},
            mask_pattern="***MASKED***",
        )
        raw = {
            "headers": {"Authorization": "Bearer secret-jwt", "Content-Type": "application/json"},
            "users": [
                {"name": "alice", "mobile": "13800138000", "PASSWORD": "123"},
            ],
        }
        cleaned = redactor.redact(raw)
        self.assertEqual(cleaned["headers"]["Authorization"], "***MASKED***")
        self.assertEqual(cleaned["headers"]["Content-Type"], "application/json")
        self.assertEqual(cleaned["users"][0]["mobile"], "***MASKED***")
        self.assertEqual(cleaned["users"][0]["PASSWORD"], "***MASKED***")
        self.assertEqual(cleaned["users"][0]["name"], "alice")


if __name__ == "__main__":
    unittest.main()
