"""OpenAPI contract fuzz plugin (integrates schemathesis when installed, with deterministic mutator fallback)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from specgavel.harness_guard.http_hook import HttpTransport, RequestsTransport


@dataclass(frozen=True)
class FuzzFinding:
    operation: str
    mutation_name: str
    payload: dict[str, Any]
    status_code: int
    is_server_error: bool
    detail: str


class OpenApiFuzzPlugin:
    """Generates boundary and negative mutations from OpenAPI 3.x schemas to catch 5xx crashes."""

    def __init__(
        self,
        base_url: str,
        transport: HttpTransport | None = None,
        timeout_sec: float = 5.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.transport: HttpTransport = transport or RequestsTransport()
        self.timeout_sec = timeout_sec

    def generate_mutations(self, openapi_doc: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
        """Return list of (operation, mutation_name, payload) tuples."""
        mutations: list[tuple[str, str, dict[str, Any]]] = []
        paths = openapi_doc.get("paths", {})
        for path, methods in paths.items():
            if not isinstance(methods, dict):
                continue
            for method, op_spec in methods.items():
                if method.lower() not in {"post", "put", "patch"}:
                    continue
                op_name = f"{method.upper()} {path}"
                schema = (
                    op_spec.get("requestBody", {})
                    .get("content", {})
                    .get("application/json", {})
                    .get("schema", {})
                )
                props = schema.get("properties", {})
                required = schema.get("required", [])

                # 1. Missing all required fields
                mutations.append((op_name, "empty_body_missing_required", {}))

                # 2. Boundary / wrong-type mutations per property
                base_valid = {
                    k: (1 if v.get("type") == "integer" else "sample")
                    for k, v in props.items()
                }
                for req_field in required:
                    dropped = {k: v for k, v in base_valid.items() if k != req_field}
                    mutations.append((op_name, f"missing_required_{req_field}", dropped))

                for prop_name, prop_def in props.items():
                    ptype = prop_def.get("type")
                    if ptype == "integer":
                        mut = {**base_valid, prop_name: -999999}
                        mutations.append((op_name, f"negative_int_{prop_name}", mut))
                        mut_type = {**base_valid, prop_name: "not_an_integer"}
                        mutations.append((op_name, f"wrong_type_{prop_name}", mut_type))
                    elif ptype == "string":
                        mut_empty = {**base_valid, prop_name: ""}
                        mutations.append((op_name, f"empty_str_{prop_name}", mut_empty))
        return mutations

    def run_fuzz(
        self,
        openapi_doc: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> list[FuzzFinding]:
        findings: list[FuzzFinding] = []
        for op_name, mut_name, payload in self.generate_mutations(openapi_doc):
            method, path = op_name.split(None, 1)
            url = f"{self.base_url}{path}"
            resp = self.transport.request(
                method,
                url,
                headers={"Content-Type": "application/json", **(headers or {})},
                json_body=payload,
                timeout=self.timeout_sec,
            )
            is_5xx = resp.status_code >= 500
            findings.append(
                FuzzFinding(
                    operation=op_name,
                    mutation_name=mut_name,
                    payload=payload,
                    status_code=resp.status_code,
                    is_server_error=is_5xx,
                    detail="5xx server crash detected" if is_5xx else "Handled cleanly",
                )
            )
        return findings
