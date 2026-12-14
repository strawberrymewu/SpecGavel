"""Configuration loader for specgavel.yaml."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

from specgavel.models import ConvergencePolicy


class RedactionConfig(BaseModel):
    global_sensitive_keys: list[str] = Field(
        default_factory=lambda: [
            "password",
            "secret",
            "token",
            "authorization",
            "mobile",
            "id_card",
            "api_key",
            "x-api-key",
        ]
    )
    mask_pattern: str = "***REDACTED***"


class CorrelationExtractorConfig(BaseModel):
    jsonpath: str
    key_name: str


class HarnessConfig(BaseModel):
    request_timeout_sec: float = 10.0
    redaction: RedactionConfig = Field(default_factory=RedactionConfig)
    correlation_extractors: list[CorrelationExtractorConfig] = Field(default_factory=list)


class LLMConfig(BaseModel):
    provider: str = "offline"  # "offline" (RuleBasedFallbackProvider) | "openai_compatible"
    base_url: str = "https://api.openai.com/v1"
    model: str = "gpt-4o-mini"
    api_key_env: str = "SPECGAVEL_LLM_API_KEY"
    temperature: float = 0.0
    timeout_sec: float = 30.0


class AdaptersConfig(BaseModel):
    """Configurable adapter selection (built-in names or 'module.path:ClassName')."""

    auth_provider: str = "bearer"
    subject_allocator: str = "default"
    state_observer: str = "sqlite"  # "sqlite" | "readonly_api" | "noop" | "pkg.mod:Class"
    db_path: str = "demo.db"
    table_key_filters: dict[str, str] = Field(default_factory=dict)
    readonly_endpoints: dict[str, str] = Field(default_factory=dict)
    default_seeds: dict[str, Any] = Field(default_factory=dict)
    role_tokens: dict[str, str] = Field(default_factory=dict)


class OrchestratorConfig(BaseModel):
    max_data_retries: int = 2
    max_env_retries: int = 1
    env_circuit_breaker_threshold: int = 3
    max_audit_build_loops: int = 2
    enable_llm_verifier: bool = False
    convergence: ConvergencePolicy = Field(default_factory=ConvergencePolicy)


class SpecGavelConfig(BaseModel):
    project_name: str = "SpecGavel"
    base_url: str = "http://127.0.0.1:18080"
    reports_dir: str = "reports"
    contracts_dir: str = "contracts"
    oracles_dir: str = "oracles"
    skills_dir: str = "skills"
    spec_file: str = "spec.yaml"
    llm: LLMConfig = Field(default_factory=LLMConfig)
    adapters: AdaptersConfig = Field(default_factory=AdaptersConfig)
    orchestrator: OrchestratorConfig = Field(default_factory=OrchestratorConfig)
    harness: HarnessConfig = Field(default_factory=HarnessConfig)

    @classmethod
    def from_yaml(cls, path: str | Path) -> "SpecGavelConfig":
        raw: dict[str, Any] = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        return cls.model_validate(raw)
