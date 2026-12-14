"""Factory resolving built-in or custom dotted-path adapters from SpecGavelConfig."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from typing import Any

from specgavel.agents.llm import (
    LLMProvider,
    OpenAICompatibleLLMProvider,
    RuleBasedFallbackProvider,
)
from specgavel.config import SpecGavelConfig
from specgavel.harness_guard.adapters import (
    BearerTokenAuthProvider,
    DefaultSubjectAllocator,
    ReadonlyApiStateObserver,
    SqliteStateObserver,
)
from specgavel.harness_guard.http_hook import HttpTransport
from specgavel.harness_guard.protocols import (
    AuthProvider,
    CorrelationScope,
    ObserverMode,
    StateDiff,
    StateObserver,
    StateSnapshot,
    SubjectAllocator,
)


class NoopStateObserver:
    """Blackbox fallback observer when neither DB nor read-only API endpoints are configured."""

    @property
    def mode(self) -> ObserverMode:
        return ObserverMode.BLACKBOX_HTTP

    def ping(self) -> tuple[bool, str]:
        return True, "NoopStateObserver (blackbox mode)"

    def capture_baseline(
        self, scope: CorrelationScope, baseline_targets: list[str]
    ) -> StateSnapshot:
        return StateSnapshot(captured_at_ms=0, mode=self.mode, entities={})

    def capture_before(self, scope: CorrelationScope, targets: list[str]) -> StateSnapshot:
        return StateSnapshot(captured_at_ms=0, mode=self.mode, entities={})

    def capture_after(
        self,
        scope: CorrelationScope,
        targets: list[str],
        eventual_timeout_sec: float = 0.0,
    ) -> StateSnapshot:
        return StateSnapshot(captured_at_ms=0, mode=self.mode, entities={})

    def compute_diff(
        self,
        scope: CorrelationScope,
        baseline: StateSnapshot,
        before: StateSnapshot,
        after: StateSnapshot,
    ) -> StateDiff:
        return StateDiff(scope=scope, baseline=baseline, before=before, after=after, changes={})


def _import_symbol(spec: str, root_dir: Path) -> Any:
    if ":" not in spec:
        raise ValueError(f"Expected 'module.path:SymbolName', got '{spec}'")
    mod_name, attr = spec.split(":", 1)
    root_str = str(root_dir.resolve())
    if root_str not in sys.path:
        sys.path.insert(0, root_str)
    module = importlib.import_module(mod_name)
    return getattr(module, attr)


def build_adapters(
    cfg: SpecGavelConfig,
    root_dir: str | Path = ".",
    db_path_override: str | None = None,
    transport: HttpTransport | None = None,
) -> tuple[AuthProvider, SubjectAllocator, StateObserver]:
    root = Path(root_dir).resolve()
    acfg = cfg.adapters

    if acfg.auth_provider == "bearer":
        auth: AuthProvider = BearerTokenAuthProvider(role_tokens=acfg.role_tokens or None)
    else:
        auth = _import_symbol(acfg.auth_provider, root)()

    if acfg.subject_allocator == "default":
        allocator: SubjectAllocator = DefaultSubjectAllocator(
            default_seeds=acfg.default_seeds or None
        )
    else:
        allocator = _import_symbol(acfg.subject_allocator, root)()

    if acfg.state_observer == "sqlite":
        resolved_db = Path(db_path_override or acfg.db_path)
        if not resolved_db.is_absolute():
            resolved_db = (root / resolved_db).resolve()
        observer: StateObserver = SqliteStateObserver(
            db_path=resolved_db,
            table_key_filters=acfg.table_key_filters,
        )
    elif acfg.state_observer == "readonly_api":
        observer = ReadonlyApiStateObserver(
            base_url=cfg.base_url,
            target_endpoints=acfg.readonly_endpoints,
            auth_provider=auth,
            transport=transport,
        )
    elif acfg.state_observer == "noop":
        observer = NoopStateObserver()
    else:
        observer = _import_symbol(acfg.state_observer, root)()

    return auth, allocator, observer


def build_llm_provider(cfg: SpecGavelConfig, offline: bool = False) -> LLMProvider:
    if offline or cfg.llm.provider == "offline":
        return RuleBasedFallbackProvider()
    return OpenAICompatibleLLMProvider(cfg.llm)
