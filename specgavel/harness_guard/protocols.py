"""Extension protocols for SpecGavel Harness Guard."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Protocol, runtime_checkable


@dataclass(frozen=True)
class AuthContext:
    role: str
    actor_id: str
    headers: dict[str, str] = field(default_factory=dict)
    cookies: dict[str, str] = field(default_factory=dict)
    query_params: dict[str, str] = field(default_factory=dict)


@runtime_checkable
class AuthProvider(Protocol):
    """Authentication and sensitive-key declaration protocol."""

    def check_health(self) -> tuple[bool, str]:
        """Verify credential issuer / accounts during Pre-flight."""
        ...

    def get_auth_context(self, role: str, actor_id: str) -> AuthContext:
        """Issue or retrieve auth context for an isolated actor."""
        ...

    def redacted_keys(self) -> set[str]:
        """Declare lowercase header/JSON keys to mask centrally."""
        ...


@dataclass(frozen=True)
class AllocatedSubject:
    """Concurrency-safe test subject and seed bindings for a single case."""

    actor_id: str
    tenant_id: str | None = None
    seeds: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class SubjectAllocator(Protocol):
    """Allocates isolated test subjects without requiring a run_id DB column."""

    def allocate(
        self, run_id: str, case_id: str, preconditions: dict[str, Any]
    ) -> AllocatedSubject:
        ...

    def release(self, subject: AllocatedSubject) -> None:
        ...


class ObserverMode(str, Enum):
    DB_DIRECT = "db_direct"
    READONLY_API = "readonly_api"
    BLACKBOX_HTTP = "blackbox_http"


@dataclass(frozen=True)
class CorrelationScope:
    """Primary-key and subject-scoped observation boundary."""

    run_id: str
    case_id: str
    actor_id: str
    tenant_id: str | None = None
    correlation_keys: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class StateSnapshot:
    captured_at_ms: int
    mode: ObserverMode
    entities: dict[str, list[dict[str, Any]]]


@dataclass(frozen=True)
class StateDiff:
    scope: CorrelationScope
    baseline: StateSnapshot
    before: StateSnapshot
    after: StateSnapshot
    changes: dict[str, dict[str, Any]]
    settled: bool = True


@runtime_checkable
class StateObserver(Protocol):
    """State observation protocol supporting baseline, key-scoped diff, and async polling."""

    @property
    def mode(self) -> ObserverMode:
        ...

    def ping(self) -> tuple[bool, str]:
        ...

    def capture_baseline(
        self, scope: CorrelationScope, baseline_targets: list[str]
    ) -> StateSnapshot:
        ...

    def capture_before(
        self, scope: CorrelationScope, targets: list[str]
    ) -> StateSnapshot:
        ...

    def capture_after(
        self,
        scope: CorrelationScope,
        targets: list[str],
        eventual_timeout_sec: float = 0.0,
    ) -> StateSnapshot:
        ...

    def compute_diff(
        self,
        scope: CorrelationScope,
        baseline: StateSnapshot,
        before: StateSnapshot,
        after: StateSnapshot,
    ) -> StateDiff:
        ...


@dataclass(frozen=True)
class OracleVerdict:
    passed: bool
    source_rule_id: str
    reason: str
    details: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class OracleFunction(Protocol):
    """Pure read-only oracle function protocol for complex/concurrency invariants."""

    def __call__(
        self,
        traces: list[dict[str, Any]],
        baseline: dict[str, Any],
        state_diff: dict[str, Any],
    ) -> OracleVerdict:
        ...
