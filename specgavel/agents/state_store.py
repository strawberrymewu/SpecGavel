"""Persistent state.json checkpoint store and diminishing-returns convergence tracker."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol, runtime_checkable

from specgavel.models import ConvergencePolicy, RunCheckpointState


@runtime_checkable
class StateStore(Protocol):
    """Checkpoint persistence protocol for pause/resume execution."""

    def save(self, state: RunCheckpointState) -> None:
        ...

    def load(self, run_id: str) -> RunCheckpointState:
        ...


class JsonFileStateStore:
    """Persists RunCheckpointState atomically to reports/<run_id>/state.json."""

    def __init__(self, reports_root: str | Path) -> None:
        self.reports_root = Path(reports_root)

    def state_path(self, run_id: str) -> Path:
        return self.reports_root / run_id / "state.json"

    def save(self, state: RunCheckpointState) -> None:
        target = self.state_path(state.run_id)
        target.parent.mkdir(parents=True, exist_ok=True)
        updated = state.model_copy(update={"updated_at": datetime.now(timezone.utc)})
        tmp_path = target.with_suffix(".json.tmp")
        tmp_path.write_text(updated.model_dump_json(indent=2), encoding="utf-8")
        tmp_path.replace(target)

    def load(self, run_id: str) -> RunCheckpointState:
        target = self.state_path(run_id)
        if not target.exists():
            raise FileNotFoundError(f"Checkpoint state not found: {target}")
        return RunCheckpointState.model_validate_json(target.read_text(encoding="utf-8"))


class ConvergenceTracker:
    """Enforces max_iterations and stops autonomous loops when coverage stalls."""

    def __init__(self, policy: ConvergencePolicy) -> None:
        self.policy = policy

    def evaluate_round(
        self, state: RunCheckpointState, new_coverage_rate: float
    ) -> tuple[bool, str, RunCheckpointState]:
        """
        Update iteration & no-gain streak counters and determine whether to stop.
        Returns (should_stop, reason, updated_state).
        """
        next_round = state.iteration_round + 1
        gain = new_coverage_rate - state.last_rule_coverage_rate

        if state.iteration_round == 0:
            streak = 0
        elif gain < self.policy.min_coverage_gain_per_round:
            streak = state.no_gain_streak + 1
        else:
            streak = 0

        updated = state.model_copy(
            update={
                "iteration_round": next_round,
                "last_rule_coverage_rate": new_coverage_rate,
                "no_gain_streak": streak,
            }
        )

        if next_round >= self.policy.max_iterations:
            return True, f"Reached max_iterations ({self.policy.max_iterations})", updated
        if streak >= self.policy.max_no_gain_streak:
            return (
                True,
                f"Coverage stalled for {streak} consecutive rounds (< {self.policy.min_coverage_gain_per_round:.2%})",
                updated,
            )
        return False, "continue", updated
