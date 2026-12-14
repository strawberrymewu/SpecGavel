"""Pre-flight environment readiness gate (Exit Code 2 on failure)."""

from __future__ import annotations

from specgavel.harness_guard.http_hook import EnvTransportError, HttpTransport, RequestsTransport
from specgavel.harness_guard.protocols import AuthProvider, StateObserver
from specgavel.models import PreflightCheckItem, PreflightReport


class PreflightGate:
    """Runs mandatory lightweight environment checks before any business tests execute."""

    def __init__(
        self,
        base_url: str,
        auth_provider: AuthProvider,
        state_observer: StateObserver,
        health_path: str = "/health",
        timeout_sec: float = 3.0,
        transport: HttpTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.auth_provider = auth_provider
        self.state_observer = state_observer
        self.health_path = health_path
        self.timeout_sec = timeout_sec
        self.transport: HttpTransport = transport or RequestsTransport()

    def run(self, run_id: str) -> PreflightReport:
        checks: list[PreflightCheckItem] = []

        url = f"{self.base_url}{self.health_path}"
        try:
            resp = self.transport.request("GET", url, timeout=self.timeout_sec)
            ok = 200 <= resp.status_code < 300
            checks.append(
                PreflightCheckItem(
                    name="http_gateway_health",
                    passed=ok,
                    detail=f"GET {url} -> {resp.status_code}",
                )
            )
        except EnvTransportError as exc:
            checks.append(
                PreflightCheckItem(
                    name="http_gateway_health",
                    passed=False,
                    detail=f"GET {url} failed: {exc}",
                )
            )

        auth_ok, auth_detail = self.auth_provider.check_health()
        checks.append(
            PreflightCheckItem(name="auth_provider", passed=auth_ok, detail=auth_detail)
        )

        obs_ok, obs_detail = self.state_observer.ping()
        checks.append(
            PreflightCheckItem(name="state_observer", passed=obs_ok, detail=obs_detail)
        )

        return PreflightReport(
            run_id=run_id,
            passed=all(item.passed for item in checks),
            checks=checks,
        )
