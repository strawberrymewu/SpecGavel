"""Built-in reference adapters for AuthProvider, SubjectAllocator, and StateObserver."""

from __future__ import annotations

import os
import re
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any

_SQL_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _safe_ident(name: str) -> str:
    if not _SQL_IDENT_RE.match(name):
        raise ValueError(f"Unsafe SQL identifier: {name!r}")
    return name

from specgavel.harness_guard.http_hook import EnvTransportError, HttpTransport, RequestsTransport
from specgavel.harness_guard.protocols import (
    AllocatedSubject,
    AuthContext,
    AuthProvider,
    CorrelationScope,
    ObserverMode,
    StateDiff,
    StateSnapshot,
)


def _compute_entity_diff(
    scope: CorrelationScope,
    baseline: StateSnapshot,
    before: StateSnapshot,
    after: StateSnapshot,
    settled: bool = True,
) -> StateDiff:
    """Shared StateDiff calculation across DB_DIRECT and READONLY_API observers."""
    changes: dict[str, dict[str, Any]] = {}
    all_tables = sorted(set(before.entities.keys()) | set(after.entities.keys()))
    for tbl in all_tables:
        b_rows = before.entities.get(tbl, [])
        a_rows = after.entities.get(tbl, [])
        b_by_id = {r.get("id", idx): r for idx, r in enumerate(b_rows)}
        a_by_id = {r.get("id", idx): r for idx, r in enumerate(a_rows)}
        inserted = [row for k, row in a_by_id.items() if k not in b_by_id]
        deleted = [row for k, row in b_by_id.items() if k not in a_by_id]
        updated = [
            {"before": b_by_id[k], "after": a_by_id[k]}
            for k in a_by_id
            if k in b_by_id and b_by_id[k] != a_by_id[k]
        ]
        changes[tbl] = {
            "inserted_count": len(inserted),
            "deleted_count": len(deleted),
            "updated_count": len(updated),
            "inserted": inserted,
            "updated": updated,
            "deleted": deleted,
        }
    return StateDiff(
        scope=scope,
        baseline=baseline,
        before=before,
        after=after,
        changes=changes,
        settled=settled,
    )


class BearerTokenAuthProvider:
    """Minimal Bearer token AuthProvider reading role tokens from environment or defaults."""

    def __init__(self, role_tokens: dict[str, str] | None = None) -> None:
        self.role_tokens = role_tokens or {
            "buyer": os.getenv("SPECGAVEL_BUYER_TOKEN", "demo-buyer-token"),
            "admin": os.getenv("SPECGAVEL_ADMIN_TOKEN", "demo-admin-token"),
        }

    def check_health(self) -> tuple[bool, str]:
        if not self.role_tokens:
            return False, "No role tokens configured"
        return True, f"Configured roles: {', '.join(sorted(self.role_tokens.keys()))}"

    def get_auth_context(self, role: str, actor_id: str) -> AuthContext:
        token = self.role_tokens.get(role) or next(iter(self.role_tokens.values()))
        return AuthContext(
            role=role,
            actor_id=actor_id,
            headers={"Authorization": f"Bearer {token}", "X-Actor-Id": actor_id},
        )

    def redacted_keys(self) -> set[str]:
        return {"authorization", "x-api-key", "token"}


class DefaultSubjectAllocator:
    """Generates isolated actor IDs per run/case without mutating external DB schemas."""

    def __init__(self, default_seeds: dict[str, Any] | None = None) -> None:
        self.default_seeds = default_seeds or {}

    def allocate(
        self, run_id: str, case_id: str, preconditions: dict[str, Any]
    ) -> AllocatedSubject:
        actor_id = f"actor_{run_id[-6:]}_{uuid.uuid4().hex[:8]}"
        return AllocatedSubject(actor_id=actor_id, seeds=dict(self.default_seeds))

    def release(self, subject: AllocatedSubject) -> None:
        return None


class SqliteStateObserver:
    """Reference DB_DIRECT StateObserver using stdlib sqlite3."""

    def __init__(
        self,
        db_path: str | Path,
        table_key_filters: dict[str, str] | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.table_key_filters = table_key_filters or {}

    @property
    def mode(self) -> ObserverMode:
        return ObserverMode.DB_DIRECT

    def ping(self) -> tuple[bool, str]:
        if not self.db_path.exists():
            return False, f"SQLite database not found: {self.db_path}"
        try:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute("SELECT 1").fetchone()
            return True, f"SQLite reachable: {self.db_path.name}"
        except sqlite3.Error as exc:
            return False, f"SQLite ping failed: {exc}"

    def _query_table(
        self, conn: sqlite3.Connection, table: str, scope: CorrelationScope, is_baseline: bool
    ) -> list[dict[str, Any]]:
        safe_table = _safe_ident(table)
        conn.row_factory = sqlite3.Row
        filter_col = self.table_key_filters.get(table)
        if not is_baseline and filter_col:
            safe_col = _safe_ident(filter_col)
            if filter_col in scope.correlation_keys:
                val = scope.correlation_keys[filter_col]
                if isinstance(val, list):
                    placeholders = ",".join("?" for _ in val)
                    rows = conn.execute(
                        f"SELECT * FROM {safe_table} WHERE {safe_col} IN ({placeholders})", val
                    ).fetchall()
                else:
                    rows = conn.execute(
                        f"SELECT * FROM {safe_table} WHERE {safe_col} = ?", (val,)
                    ).fetchall()
                return [dict(r) for r in rows]
            if filter_col == "actor_id":
                rows = conn.execute(
                    f"SELECT * FROM {safe_table} WHERE actor_id LIKE ?", (f"{scope.actor_id}%",)
                ).fetchall()
                return [dict(r) for r in rows]
        rows = conn.execute(f"SELECT * FROM {safe_table}").fetchall()
        return [dict(r) for r in rows]

    def _capture(
        self, scope: CorrelationScope, targets: list[str], is_baseline: bool = False
    ) -> StateSnapshot:
        entities: dict[str, list[dict[str, Any]]] = {}
        if targets:
            with sqlite3.connect(self.db_path) as conn:
                for tbl in targets:
                    entities[tbl] = self._query_table(conn, tbl, scope, is_baseline)
        return StateSnapshot(
            captured_at_ms=int(time.time() * 1000),
            mode=self.mode,
            entities=entities,
        )

    def capture_baseline(
        self, scope: CorrelationScope, baseline_targets: list[str]
    ) -> StateSnapshot:
        return self._capture(scope, baseline_targets, is_baseline=True)

    def capture_before(self, scope: CorrelationScope, targets: list[str]) -> StateSnapshot:
        return self._capture(scope, targets, is_baseline=False)

    def capture_after(
        self,
        scope: CorrelationScope,
        targets: list[str],
        eventual_timeout_sec: float = 0.0,
    ) -> StateSnapshot:
        if eventual_timeout_sec <= 0:
            return self._capture(scope, targets, is_baseline=False)
        deadline = time.monotonic() + eventual_timeout_sec
        snap = self._capture(scope, targets, is_baseline=False)
        while time.monotonic() < deadline:
            if any(snap.entities.get(t) for t in targets):
                return snap
            time.sleep(0.05)
            snap = self._capture(scope, targets, is_baseline=False)
        return snap

    def compute_diff(
        self,
        scope: CorrelationScope,
        baseline: StateSnapshot,
        before: StateSnapshot,
        after: StateSnapshot,
    ) -> StateDiff:
        return _compute_entity_diff(scope, baseline, before, after, settled=True)


class ReadonlyApiStateObserver:
    """
    Graceful-degradation StateObserver for environments without direct DB access.
    Queries read-only reconciliation endpoints over HttpTransport with async polling support.
    """

    def __init__(
        self,
        base_url: str,
        target_endpoints: dict[str, str],
        auth_provider: AuthProvider | None = None,
        ping_path: str = "/health",
        transport: HttpTransport | None = None,
        timeout_sec: float = 5.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.target_endpoints = target_endpoints
        self.auth_provider = auth_provider
        self.ping_path = ping_path
        self.transport: HttpTransport = transport or RequestsTransport()
        self.timeout_sec = timeout_sec

    @property
    def mode(self) -> ObserverMode:
        return ObserverMode.READONLY_API

    def ping(self) -> tuple[bool, str]:
        url = f"{self.base_url}{self.ping_path}"
        try:
            resp = self.transport.request("GET", url, timeout=self.timeout_sec)
            ok = 200 <= resp.status_code < 300
            return ok, f"ReadonlyAPI GET {url} -> {resp.status_code}"
        except EnvTransportError as exc:
            return False, str(exc)

    def _query_endpoint(
        self, target: str, scope: CorrelationScope, is_baseline: bool
    ) -> list[dict[str, Any]]:
        path = self.target_endpoints.get(target)
        if not path:
            return []
        url = f"{self.base_url}{path}"
        headers = (
            self.auth_provider.get_auth_context("admin", scope.actor_id).headers
            if self.auth_provider
            else {}
        )
        params: dict[str, str] = {}
        if not is_baseline:
            params["actor_id"] = scope.actor_id
            for k, v in scope.correlation_keys.items():
                params[k] = str(v)

        resp = self.transport.request(
            "GET", url, headers=headers, params=params, timeout=self.timeout_sec
        )
        if resp.status_code >= 400:
            return []
        body = resp.json()
        if isinstance(body, list):
            return body
        if isinstance(body, dict):
            items = body.get("items")
            if isinstance(items, list):
                return items
            return [body]
        return []

    def _capture(
        self, scope: CorrelationScope, targets: list[str], is_baseline: bool = False
    ) -> StateSnapshot:
        entities = {
            t: self._query_endpoint(t, scope, is_baseline=is_baseline)
            for t in targets
        }
        return StateSnapshot(
            captured_at_ms=int(time.time() * 1000),
            mode=self.mode,
            entities=entities,
        )

    def capture_baseline(
        self, scope: CorrelationScope, baseline_targets: list[str]
    ) -> StateSnapshot:
        return self._capture(scope, baseline_targets, is_baseline=True)

    def capture_before(self, scope: CorrelationScope, targets: list[str]) -> StateSnapshot:
        return self._capture(scope, targets, is_baseline=False)

    def capture_after(
        self,
        scope: CorrelationScope,
        targets: list[str],
        eventual_timeout_sec: float = 0.0,
    ) -> StateSnapshot:
        if eventual_timeout_sec <= 0:
            return self._capture(scope, targets, is_baseline=False)
        deadline = time.monotonic() + eventual_timeout_sec
        snap = self._capture(scope, targets, is_baseline=False)
        while time.monotonic() < deadline:
            if any(snap.entities.get(t) for t in targets):
                return snap
            time.sleep(0.05)
            snap = self._capture(scope, targets, is_baseline=False)
        return snap

    def compute_diff(
        self,
        scope: CorrelationScope,
        baseline: StateSnapshot,
        before: StateSnapshot,
        after: StateSnapshot,
    ) -> StateDiff:
        return _compute_entity_diff(scope, baseline, before, after, settled=True)
