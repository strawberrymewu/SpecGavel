"""Centralized recursive redactor for traces, snapshots, and evidence."""

from __future__ import annotations

from typing import Any


class EvidenceRedactor:
    """Masks sensitive keys uniformly across headers, bodies, and state snapshots."""

    def __init__(
        self,
        sensitive_keys: set[str] | list[str],
        mask_pattern: str = "***REDACTED***",
    ) -> None:
        self.sensitive_keys = {k.strip().lower() for k in sensitive_keys if k.strip()}
        self.mask_pattern = mask_pattern

    def redact(self, value: Any) -> Any:
        if isinstance(value, dict):
            result: dict[Any, Any] = {}
            for k, v in value.items():
                if isinstance(k, str) and k.strip().lower() in self.sensitive_keys:
                    result[k] = self.mask_pattern
                else:
                    result[k] = self.redact(v)
            return result
        if isinstance(value, list):
            return [self.redact(item) for item in value]
        if isinstance(value, tuple):
            return [self.redact(item) for item in value]
        return value
