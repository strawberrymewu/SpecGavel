"""Pluggable LLMProvider protocol, OpenAI-compatible client, and offline rule-based fallback."""

from __future__ import annotations

import json
import os
import re
from typing import Any, Protocol, runtime_checkable

import requests
import yaml

from specgavel.config import LLMConfig


@runtime_checkable
class LLMProvider(Protocol):
    """Minimal structured-JSON LLM provider protocol for Layer 2 skills."""

    def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        schema_name: str,
    ) -> dict[str, Any]:
        """Return a parsed JSON object matching the requested schema_name."""
        ...


class OpenAICompatibleLLMProvider:
    """Calls any OpenAI-compatible /chat/completions endpoint with JSON output."""

    def __init__(self, config: LLMConfig) -> None:
        self.config = config

    def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        schema_name: str,
    ) -> dict[str, Any]:
        api_key = os.getenv(self.config.api_key_env, "")
        if not api_key:
            raise RuntimeError(
                f"Missing LLM API key in environment variable '{self.config.api_key_env}'"
            )

        url = f"{self.config.base_url.rstrip('/')}/chat/completions"
        resp = requests.post(
            url,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": self.config.model,
                "temperature": self.config.temperature,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {
                        "role": "user",
                        "content": f"[TargetSchema: {schema_name}]\n\n{user_prompt}",
                    },
                ],
            },
            timeout=self.config.timeout_sec,
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]
        parsed = json.loads(content)
        if not isinstance(parsed, dict):
            raise ValueError(f"Expected JSON object from LLM, got {type(parsed).__name__}")
        return parsed


class RuleBasedFallbackProvider:
    """
    Zero-key deterministic offline provider implementing LLMProvider.
    Allows running `compile`, `IndependentSemanticVerifier`, and `DiagnosisAgent` without API keys.
    """

    _RULE_HEADER_RE = re.compile(r"^#{2,4}\s+(RULE-[A-Z0-9_-]+)\s*[:：-]?\s*(.*)$")

    def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        schema_name: str,
    ) -> dict[str, Any]:
        if schema_name == "SpecContract":
            return self._compile_spec_from_markdown(user_prompt)
        if schema_name == "ContractSuiteFile":
            return self._compile_vectors_from_spec(user_prompt)
        if schema_name == "VerifierFindingsPayload":
            return self._audit_bundle_deterministically(user_prompt)
        if schema_name == "TriageDiagnosis":
            return self._diagnose_deterministically(user_prompt)
        raise ValueError(f"Unsupported schema_name '{schema_name}' in RuleBasedFallbackProvider")

    def _compile_spec_from_markdown(self, user_prompt: str) -> dict[str, Any]:
        spec_id = "SPEC-AUTO-01"
        m_id = re.search(r"^spec_id:\s*(\S+)", user_prompt, re.MULTILINE)
        if m_id:
            spec_id = m_id.group(1)

        req_section = user_prompt.split("## Requirement Markdown", 1)[-1]
        if "## OpenAPI Spec" in req_section:
            req_section, openapi_raw = req_section.split("## OpenAPI Spec", 1)
        else:
            openapi_raw = ""

        operations: list[str] = []
        if openapi_raw.strip():
            try:
                oa = yaml.safe_load(openapi_raw) or {}
                for p, methods in (oa.get("paths") or {}).items():
                    if isinstance(methods, dict):
                        for method in methods:
                            if method.lower() in {"get", "post", "put", "delete", "patch"}:
                                operations.append(f"{method.upper()} {p}")
            except yaml.YAMLError:
                pass

        rules: list[dict[str, Any]] = []
        current: dict[str, Any] | None = None
        for raw_line in req_section.splitlines():
            line = raw_line.strip()
            hdr = self._RULE_HEADER_RE.match(line)
            if hdr:
                if current is not None:
                    rules.append(self._finalize_rule(current, operations))
                current = {
                    "rule_id": hdr.group(1),
                    "title": hdr.group(2).strip() or hdr.group(1),
                    "condition": "",
                    "action": "",
                    "constraints": [],
                    "acceptance": [],
                    "target_operations": [],
                }
                continue
            if current is None or not line:
                continue
            cleaned = line.lstrip("-* ").strip()
            if cleaned.startswith(("条件：", "条件:", "Condition:", "Given:")):
                current["condition"] = cleaned.split(":", 1)[-1].split("：", 1)[-1].strip()
            elif cleaned.startswith(("动作：", "动作:", "Action:", "When:")):
                current["action"] = cleaned.split(":", 1)[-1].split("：", 1)[-1].strip()
            elif cleaned.startswith(("约束：", "约束:", "Constraint:")):
                current["constraints"].append(cleaned.split(":", 1)[-1].split("：", 1)[-1].strip())
            elif cleaned.startswith(("验收：", "验收:", "Acceptance:", "Then:")):
                current["acceptance"].append(cleaned.split(":", 1)[-1].split("：", 1)[-1].strip())
            elif cleaned.startswith(("接口：", "接口:", "Operation:")):
                current["target_operations"].append(cleaned.split(":", 1)[-1].split("：", 1)[-1].strip())

        if current is not None:
            rules.append(self._finalize_rule(current, operations))

        if not rules:
            # Fallback single rule parsed from non-empty requirement text
            text_lines = [ln.strip("-*# ") for ln in req_section.splitlines() if ln.strip()]
            summary = text_lines[0] if text_lines else "Default requirement rule"
            ambiguous = len(text_lines) < 2 and not operations
            rules.append(
                {
                    "rule_id": "RULE-AUTO-001",
                    "title": summary[:80],
                    "condition": summary,
                    "action": "Execute target operation and validate contract",
                    "constraints": [],
                    "acceptance": [summary],
                    "target_operations": operations[:1],
                    "ambiguity_status": "needs_clarification" if ambiguous else "clear",
                    "clarification_questions": (
                        ["Please specify concrete thresholds, operations, and expected values."]
                        if ambiguous
                        else []
                    ),
                }
            )

        return {"spec_id": spec_id, "version": "1.0", "rules": rules}

    @staticmethod
    def _finalize_rule(rule: dict[str, Any], default_ops: list[str]) -> dict[str, Any]:
        if not rule["condition"]:
            rule["condition"] = rule["title"]
        if not rule["action"]:
            rule["action"] = rule["title"]
        if not rule["acceptance"]:
            rule["acceptance"] = [f"Verify {rule['title']} succeeds with HTTP 200"]
        if not rule["target_operations"] and default_ops:
            rule["target_operations"] = [default_ops[0]]
        ambiguous = any(tok in (rule["condition"] + rule["action"]) for tok in ("待定", "TBD", "??"))
        rule["ambiguity_status"] = "needs_clarification" if ambiguous else "clear"
        rule["clarification_questions"] = (
            [f"Clarify ambiguous specification in {rule['rule_id']}"] if ambiguous else []
        )
        return rule

    def _compile_vectors_from_spec(self, user_prompt: str) -> dict[str, Any]:
        spec_block = user_prompt.split("## SpecContract", 1)[-1]
        if "## OpenAPI Spec" in spec_block:
            spec_block = spec_block.split("## OpenAPI Spec", 1)[0]
        spec_data = json.loads(spec_block)
        vectors: list[dict[str, Any]] = []
        for idx, rule in enumerate(spec_data.get("rules", []), start=1):
            rid = rule["rule_id"]
            ops = rule.get("target_operations") or ["GET /health"]
            op = ops[0]
            case_id = f"test_{rid.lower().replace('-', '_')}"
            vectors.append(
                {
                    "case_id": case_id,
                    "source_rule_ids": [rid],
                    "baseline_targets": [],
                    "state_targets": [],
                    "preconditions": {},
                    "input_vector": {
                        "operation": op,
                        "actor_role": "buyer",
                        "concurrency": 1,
                        "business_params": {},
                    },
                    "assertions": [
                        {
                            "assertion_id": f"AST-{idx:03d}",
                            "source_rule_id": rid,
                            "target_layer": "http_response",
                            "targets": [],
                            "path": "$.status_code",
                            "operator": "eq",
                            "expected": 200,
                        }
                    ],
                }
            )
        return {"spec_id": spec_data.get("spec_id", "SPEC-AUTO-01"), "vectors": vectors}

    def _audit_bundle_deterministically(self, user_prompt: str) -> dict[str, Any]:
        payload = json.loads(user_prompt)
        rules_by_id = {r["rule_id"]: r for r in payload.get("spec_rules", [])}
        findings: list[dict[str, Any]] = []
        for case in payload.get("executed_cases", []):
            assertions = case.get("assertions", [])
            has_state_or_oracle = bool(case.get("oracle_ref")) or any(
                a.get("target_layer") in {"state_diff", "async_state"} for a in assertions
            )
            only_status = bool(assertions) and all(
                a.get("path") == "$.status_code" for a in assertions
            )
            for rid in case.get("source_rule_ids", []):
                rule = rules_by_id.get(rid, {})
                if rule.get("high_risk") and only_status and not has_state_or_oracle:
                    findings.append(
                        {
                            "severity": "blocker",
                            "source_rule_id": rid,
                            "finding_type": "weak_assertion",
                            "detail": (
                                f"Offline audit: high-risk rule {rid} only checks $.status_code "
                                "without body field or state_diff/oracle verification."
                            ),
                        }
                    )
        return {"findings": findings}

    def _diagnose_deterministically(self, user_prompt: str) -> dict[str, Any]:
        payload = json.loads(user_prompt)
        summary = str(payload.get("failure_summary", ""))
        trace_data = payload.get("trace_data", {})
        status = trace_data.get("status_code")
        if status in {502, 503, 504} or "timeout" in summary.lower():
            quadrant = "ENV_ISSUE"
        elif status == 409:
            quadrant = "DATA_ISSUE"
        elif "KeyError" in summary or "Invalid operation" in summary:
            quadrant = "SCRIPT_ISSUE"
        else:
            quadrant = "PRODUCT_BUG"
        return {
            "quadrant": quadrant,
            "deterministic_hit": "offline_rule_fallback",
            "summary": summary or f"Offline diagnosis classified as {quadrant}",
        }
