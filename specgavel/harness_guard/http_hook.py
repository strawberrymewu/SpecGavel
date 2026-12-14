"""Instrumented HTTP client capturing redacted raw traces and correlation keys."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol, runtime_checkable
from urllib.parse import urlencode, urlparse

import requests

from specgavel.config import CorrelationExtractorConfig
from specgavel.harness_guard.protocols import AuthProvider
from specgavel.harness_guard.redactor import EvidenceRedactor
from specgavel.models import RawHttpTrace


class EnvTransportError(RuntimeError):
    """Raised when an HTTP call fails at transport or gateway level (502/503/504/timeout)."""


@dataclass(frozen=True)
class TransportResponse:
    status_code: int
    headers: dict[str, str]
    body_bytes: bytes

    def json(self) -> Any:
        return json.loads(self.body_bytes.decode("utf-8"))

    @property
    def text(self) -> str:
        return self.body_bytes.decode("utf-8", errors="replace")


@runtime_checkable
class HttpTransport(Protocol):
    def request(
        self,
        method: str,
        url: str,
        headers: dict[str, str] | None = None,
        cookies: dict[str, str] | None = None,
        params: dict[str, str] | None = None,
        json_body: Any = None,
        timeout: float = 10.0,
    ) -> TransportResponse:
        ...


class RequestsTransport:
    """Default live HTTP transport backed by requests."""

    def request(
        self,
        method: str,
        url: str,
        headers: dict[str, str] | None = None,
        cookies: dict[str, str] | None = None,
        params: dict[str, str] | None = None,
        json_body: Any = None,
        timeout: float = 10.0,
    ) -> TransportResponse:
        try:
            resp = requests.request(
                method=method.upper(),
                url=url,
                headers=headers,
                cookies=cookies,
                params=params,
                json=json_body if method.upper() in {"POST", "PUT", "PATCH"} else None,
                timeout=timeout,
            )
        except requests.RequestException as exc:
            raise EnvTransportError(f"Transport error calling {method} {url}: {exc}") from exc
        return TransportResponse(
            status_code=resp.status_code,
            headers=dict(resp.headers),
            body_bytes=resp.content,
        )


class AsgiTestTransport:
    """In-process ASGI transport for Starlette/FastAPI apps without opening TCP sockets."""

    def __init__(self, app: Any) -> None:
        self.app = app

    def request(
        self,
        method: str,
        url: str,
        headers: dict[str, str] | None = None,
        cookies: dict[str, str] | None = None,
        params: dict[str, str] | None = None,
        json_body: Any = None,
        timeout: float = 10.0,
    ) -> TransportResponse:
        parsed = urlparse(url)
        query_str = parsed.query
        if params:
            extra = urlencode(params)
            query_str = f"{query_str}&{extra}" if query_str else extra

        body_bytes = (
            json.dumps(json_body).encode("utf-8")
            if (json_body is not None and method.upper() in {"POST", "PUT", "PATCH"})
            else b""
        )
        raw_headers = [
            (k.lower().encode("latin-1"), v.encode("latin-1"))
            for k, v in (headers or {}).items()
        ]
        if cookies:
            cookie_hdr = "; ".join(f"{k}={v}" for k, v in cookies.items())
            raw_headers.append((b"cookie", cookie_hdr.encode("latin-1")))

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method.upper(),
            "scheme": parsed.scheme or "http",
            "path": parsed.path or "/",
            "raw_path": (parsed.path or "/").encode("ascii"),
            "query_string": query_str.encode("ascii"),
            "headers": raw_headers,
            "server": (parsed.hostname or "testserver", parsed.port or 80),
            "client": ("127.0.0.1", 0),
        }

        async def _run() -> TransportResponse:
            sent_body = False
            status_code = 500
            resp_headers: dict[str, str] = {}
            chunks: list[bytes] = []

            async def receive() -> dict[str, Any]:
                nonlocal sent_body
                if not sent_body:
                    sent_body = True
                    return {"type": "http.request", "body": body_bytes, "more_body": False}
                return {"type": "http.disconnect"}

            async def send(message: dict[str, Any]) -> None:
                nonlocal status_code, resp_headers
                if message["type"] == "http.response.start":
                    status_code = int(message["status"])
                    resp_headers = {
                        k.decode("latin-1"): v.decode("latin-1")
                        for k, v in message.get("headers", [])
                    }
                elif message["type"] == "http.response.body":
                    chunks.append(message.get("body", b""))

            await self.app(scope, receive, send)
            return TransportResponse(
                status_code=status_code,
                headers=resp_headers,
                body_bytes=b"".join(chunks),
            )

        return asyncio.run(_run())


def resolve_dot_path(data: Any, path: str) -> tuple[bool, Any]:
    """Resolve simple paths like $.body.data.order_id or $.status_code cleanly."""
    clean = path.strip()
    if clean.startswith("$."):
        clean = clean[2:]
    elif clean == "$":
        return True, data

    cur = data
    for part in clean.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit():
            idx = int(part)
            if 0 <= idx < len(cur):
                cur = cur[idx]
            else:
                return False, None
        else:
            return False, None
    return True, cur


class HarnessHttpClient:
    """Executes single or concurrent HTTP operations while recording objective raw traces."""

    def __init__(
        self,
        base_url: str,
        auth_provider: AuthProvider,
        redactor: EvidenceRedactor,
        extractors: list[CorrelationExtractorConfig] | None = None,
        timeout_sec: float = 10.0,
        transport: HttpTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.auth_provider = auth_provider
        self.redactor = redactor
        self.extractors = extractors or []
        self.timeout_sec = timeout_sec
        self.transport: HttpTransport = transport or RequestsTransport()

    def _single_request(
        self,
        run_id: str,
        case_id: str,
        method: str,
        path: str,
        role: str,
        actor_id: str,
        payload: dict[str, Any] | None,
    ) -> tuple[RawHttpTrace, dict[str, Any]]:
        auth_ctx = self.auth_provider.get_auth_context(role=role, actor_id=actor_id)
        url = f"{self.base_url}{path}"
        headers = {"Content-Type": "application/json", **auth_ctx.headers}

        started = time.perf_counter()
        resp = self.transport.request(
            method=method.upper(),
            url=url,
            headers=headers,
            cookies=auth_ctx.cookies or None,
            params=auth_ctx.query_params or None,
            json_body=payload if method.upper() in {"POST", "PUT", "PATCH"} else None,
            timeout=self.timeout_sec,
        )
        latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
        if resp.status_code in {502, 503, 504}:
            raise EnvTransportError(f"Gateway error {resp.status_code} on {method} {url}")

        try:
            resp_body: Any = resp.json()
        except ValueError:
            resp_body = resp.text

        extracted: dict[str, Any] = {}
        envelope = {"status_code": resp.status_code, "body": resp_body, "headers": resp.headers}
        for ext in self.extractors:
            found, val = resolve_dot_path(envelope, ext.jsonpath)
            if found and val is not None:
                extracted[ext.key_name] = val

        trace = RawHttpTrace(
            trace_id=f"tr_{uuid.uuid4().hex[:12]}",
            run_id=run_id,
            case_id=case_id,
            actor_id=actor_id,
            timestamp=datetime.now(timezone.utc),
            method=method.upper(),
            url=url,
            request_headers=self.redactor.redact(headers),
            request_body=self.redactor.redact(payload),
            status_code=resp.status_code,
            response_headers=self.redactor.redact(resp.headers),
            response_body=self.redactor.redact(resp_body),
            latency_ms=latency_ms,
        )
        return trace, extracted

    def execute_operation(
        self,
        run_id: str,
        case_id: str,
        operation: str,
        role: str,
        actor_ids: list[str],
        payload: dict[str, Any] | None = None,
        concurrency: int = 1,
    ) -> tuple[list[RawHttpTrace], dict[str, Any]]:
        parts = operation.strip().split(None, 1)
        if len(parts) != 2:
            raise ValueError(f"Invalid operation format '{operation}', expected 'METHOD /path'")
        method, path = parts[0], parts[1]

        if concurrency <= 1:
            trace, extracted = self._single_request(
                run_id, case_id, method, path, role, actor_ids[0], payload
            )
            return [trace], extracted

        def _worker(idx: int) -> tuple[RawHttpTrace, dict[str, Any]]:
            actor = actor_ids[idx] if idx < len(actor_ids) else f"{actor_ids[0]}_w{idx}"
            return self._single_request(run_id, case_id, method, path, role, actor, payload)

        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            results = list(pool.map(_worker, range(concurrency)))

        traces: list[RawHttpTrace] = []
        merged_keys: dict[str, Any] = {}
        for trace, extracted in results:
            traces.append(trace)
            for k, v in extracted.items():
                merged_keys.setdefault(k, [])
                if v not in merged_keys[k]:
                    merged_keys[k].append(v)
        final_keys = {
            k: (vals[0] if len(vals) == 1 else vals)
            for k, vals in merged_keys.items()
        }
        return traces, final_keys
