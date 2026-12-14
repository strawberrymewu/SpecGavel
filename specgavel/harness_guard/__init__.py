"""Layer 1 deterministic Harness Guard modules."""

from specgavel.harness_guard.assertions import evaluate_assertions, evaluate_oracle
from specgavel.harness_guard.http_hook import HarnessHttpClient
from specgavel.harness_guard.lock import (
    ContractTamperError,
    assert_contracts_intact,
    compute_contract_hashes,
    verify_contract_hashes,
)
from specgavel.harness_guard.preflight import PreflightGate
from specgavel.harness_guard.protocols import (
    AllocatedSubject,
    AuthContext,
    AuthProvider,
    CorrelationScope,
    ObserverMode,
    OracleFunction,
    OracleVerdict,
    StateDiff,
    StateObserver,
    StateSnapshot,
    SubjectAllocator,
)
from specgavel.harness_guard.redactor import EvidenceRedactor

__all__ = [
    "AllocatedSubject",
    "AuthContext",
    "AuthProvider",
    "ContractTamperError",
    "CorrelationScope",
    "EvidenceRedactor",
    "HarnessHttpClient",
    "ObserverMode",
    "OracleFunction",
    "OracleVerdict",
    "PreflightGate",
    "StateDiff",
    "StateObserver",
    "StateSnapshot",
    "SubjectAllocator",
    "assert_contracts_intact",
    "compute_contract_hashes",
    "evaluate_assertions",
    "evaluate_oracle",
    "verify_contract_hashes",
]
