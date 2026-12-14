"""Skill-driven Layer 2 agents: SpecCompilerAgent, IndependentSemanticVerifier, DiagnosisAgent."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from specgavel.agents.llm import LLMProvider
from specgavel.agents.policy import HumanApprovalRequiredError
from specgavel.agents.skills import SkillSpec, discover_skills
from specgavel.agents.tool_gateway import ToolGateway
from specgavel.models import (
    ContractSuiteFile,
    EvidenceBundle,
    SpecContract,
    TestVectorContract,
    TriageQuadrant,
    TriageRecord,
    VerifierFinding,
)


def _skill_prompt(skills: dict[str, SkillSpec], skill_id: str, fallback: str) -> str:
    skill = skills.get(skill_id)
    if skill is None or not skill.instructions:
        return fallback
    return f"Skill [{skill.skill_id} - {skill.name}]:\n{skill.instructions}"


class SpecCompilerAgent:
    """Uses 01_requirement & 02_design skills to compile Markdown + OpenAPI into locked contracts."""

    def __init__(self, llm: LLMProvider, skills_dir: str | Path = "skills") -> None:
        self.llm = llm
        self.skills = discover_skills(skills_dir)

    def compile_spec(
        self,
        requirement_markdown: str,
        openapi_text: str | None = None,
        spec_id: str = "SPEC-AUTO-01",
        source_files: list[str] | None = None,
    ) -> SpecContract:
        sys_prompt = _skill_prompt(
            self.skills,
            "01_requirement",
            "Extract unambiguous RuleSpec items; mark ambiguous items as needs_clarification.",
        )
        user_prompt = (
            f"spec_id: {spec_id}\n"
            f"source_files: {json.dumps(source_files or [])}\n\n"
            f"## Requirement Markdown\n{requirement_markdown}\n"
        )
        if openapi_text:
            user_prompt += f"\n## OpenAPI Spec\n{openapi_text}\n"

        raw = self.llm.complete_json(sys_prompt, user_prompt, "SpecContract")
        raw.setdefault("spec_id", spec_id)
        raw.setdefault("version", "1.0")
        raw.setdefault("source_files", source_files or [])
        return SpecContract.model_validate(raw)

    def compile_vectors(
        self,
        spec: SpecContract,
        openapi_text: str | None = None,
    ) -> ContractSuiteFile:
        sys_prompt = _skill_prompt(
            self.skills,
            "02_design",
            "Generate complete TestVectorContract entries bound to RuleSpec.rule_id.",
        )
        user_prompt = (
            f"## SpecContract\n{spec.model_dump_json(indent=2)}\n"
        )
        if openapi_text:
            user_prompt += f"\n## OpenAPI Spec\n{openapi_text}\n"

        raw = self.llm.complete_json(sys_prompt, user_prompt, "ContractSuiteFile")
        raw.setdefault("spec_id", spec.spec_id)
        suite = ContractSuiteFile.model_validate(raw)

        valid_rule_ids = {r.rule_id for r in spec.rules}
        for vec in suite.vectors:
            unknown = [rid for rid in vec.source_rule_ids if rid not in valid_rule_ids]
            if unknown:
                raise ValueError(
                    f"Vector '{vec.case_id}' references unknown rule_ids: {unknown}"
                )
            for ast in vec.assertions:
                if ast.source_rule_id not in valid_rule_ids:
                    raise ValueError(
                        f"Assertion '{ast.assertion_id}' references unknown rule_id: {ast.source_rule_id}"
                    )
        return suite

    def compile_to_disk(
        self,
        requirement_markdown: str,
        spec_out_path: str | Path,
        contract_out_path: str | Path,
        openapi_text: str | None = None,
        spec_id: str = "SPEC-AUTO-01",
    ) -> tuple[SpecContract, ContractSuiteFile]:
        spec = self.compile_spec(
            requirement_markdown=requirement_markdown,
            openapi_text=openapi_text,
            spec_id=spec_id,
            source_files=[str(spec_out_path)],
        )
        suite = self.compile_vectors(spec, openapi_text=openapi_text)

        spec_path = Path(spec_out_path)
        contract_path = Path(contract_out_path)
        spec_path.parent.mkdir(parents=True, exist_ok=True)
        contract_path.parent.mkdir(parents=True, exist_ok=True)

        spec_path.write_text(
            yaml.safe_dump(spec.model_dump(mode="json"), sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )
        contract_path.write_text(
            yaml.safe_dump(suite.model_dump(mode="json"), sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )
        return spec, suite


class IndependentSemanticVerifier:
    """
    Context-isolated LLM semantic referee.
    Receives ONLY SpecContract + redacted EvidenceBundle (zero builder reasoning).
    """

    def __init__(self, llm: LLMProvider) -> None:
        self.llm = llm

    def audit_bundle(
        self,
        spec: SpecContract,
        vectors: list[TestVectorContract],
        bundle: EvidenceBundle,
    ) -> list[VerifierFinding]:
        system_prompt = (
            "You are an independent QA auditor. You have NO access to how the test cases were built. "
            "Compare the original SpecContract rules against the objective redacted EvidenceBundle "
            "(raw HTTP traces, assertions, oracles) and report missing constraints, weak status-only "
            "assertions, or logic mismatches as JSON {\"findings\": [...]}."
        )
        # Strictly pass objective spec + redacted evidence only
        payload = {
            "spec_rules": [r.model_dump(mode="json") for r in spec.rules],
            "executed_cases": [
                {
                    "case_id": v.case_id,
                    "source_rule_ids": v.source_rule_ids,
                    "assertions": [a.model_dump(mode="json") for a in v.assertions],
                    "oracle_ref": v.oracle_ref,
                }
                for v in vectors
            ],
            "assertion_results": [a.model_dump(mode="json") for a in bundle.assertion_results],
            "oracle_results": [o.model_dump(mode="json") for o in bundle.oracle_results],
            "traces_summary": [
                {
                    "case_id": t.case_id,
                    "method": t.method,
                    "url": t.url,
                    "status_code": t.status_code,
                    "response_body": t.response_body,
                }
                for t in bundle.raw_traces
            ],
        }
        raw = self.llm.complete_json(
            system_prompt,
            json.dumps(payload, ensure_ascii=False, indent=2),
            "VerifierFindingsPayload",
        )
        items = raw.get("findings", [])
        return [VerifierFinding.model_validate(item) for item in items]


class DiagnosisAgent:
    """
    Uses 05_diagnosis skill strictly through ToolGateway + PolicyEngine.
    Cannot bypass policy to mutate contracts/ or oracles/.
    """

    def __init__(
        self,
        llm: LLMProvider,
        gateway: ToolGateway,
        skills_dir: str | Path = "skills",
    ) -> None:
        self.llm = llm
        self.gateway = gateway
        self.skills = discover_skills(skills_dir)

    def diagnose_failure(
        self,
        case_id: str,
        source_rule_ids: list[str],
        failure_summary: str,
    ) -> tuple[TriageRecord, bool]:
        """
        Diagnose a failed case via ToolGateway.
        Returns (TriageRecord, requires_human_approval).
        """
        trace_data = self.gateway.invoke(
            stage="CASE_TRIAGING",
            actor_role="diagnosis_agent",
            tool_name="read_traces",
            args={"case_id": case_id},
        )
        sys_prompt = _skill_prompt(
            self.skills,
            "05_diagnosis",
            "Classify failure into ENV_ISSUE, DATA_ISSUE, SCRIPT_ISSUE, or PRODUCT_BUG.",
        )
        user_prompt = json.dumps(
            {
                "case_id": case_id,
                "source_rule_ids": source_rule_ids,
                "failure_summary": failure_summary,
                "trace_data": trace_data,
            },
            ensure_ascii=False,
            indent=2,
        )
        raw = self.llm.complete_json(sys_prompt, user_prompt, "TriageDiagnosis")
        raw.setdefault("case_id", case_id)
        raw.setdefault("source_rule_ids", source_rule_ids)
        proposed_target = raw.pop("patch_target_path", None)
        record = TriageRecord.model_validate(raw)

        requires_approval = False
        if record.quadrant == TriageQuadrant.SCRIPT_ISSUE and proposed_target:
            try:
                self.gateway.invoke(
                    stage="CASE_TRIAGING",
                    actor_role="diagnosis_agent",
                    tool_name="patch_glue_script",
                    args={"path": proposed_target, "case_id": case_id},
                )
            except HumanApprovalRequiredError:
                requires_approval = True

        return record, requires_approval
