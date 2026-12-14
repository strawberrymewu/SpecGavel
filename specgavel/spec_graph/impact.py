"""Git Diff and open bug report impact selection for regression re-entry."""

from __future__ import annotations

import subprocess
from pathlib import Path

from specgavel.models import BugReport, BugStatus, SpecContract, TestVectorContract


def get_changed_files_from_git(since_commit: str, repo_dir: str | Path = ".") -> list[str]:
    """Return changed file paths since a given git commit; returns [] if not a git repo."""
    try:
        proc = subprocess.run(
            ["git", "diff", "--name-only", since_commit, "HEAD"],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            return []
        return [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    except OSError:
        return []


def select_regression_vectors(
    spec: SpecContract,
    vectors: list[TestVectorContract],
    open_bugs: list[BugReport],
    changed_files: list[str] | None = None,
) -> list[TestVectorContract]:
    """Select vectors tied to OPEN/REOPENED bugs plus rules impacted by changed files."""
    target_case_ids: set[str] = {
        bug.case_id
        for bug in open_bugs
        if bug.status in (BugStatus.OPEN, BugStatus.REOPENED)
    }
    target_rule_ids: set[str] = {
        bug.source_rule_id
        for bug in open_bugs
        if bug.status in (BugStatus.OPEN, BugStatus.REOPENED)
    }

    if changed_files:
        joined = "\n".join(changed_files).lower()
        for rule in spec.rules:
            # Match if any target operation path segment or keyword appears in changed files
            for op in rule.target_operations:
                op_tokens = [t.lower() for t in op.replace("/", " ").split() if len(t) > 2 and t.lower() not in {"get", "post", "put", "delete", "api", "v1"}]
                if any(tok in joined for tok in op_tokens):
                    target_rule_ids.add(rule.rule_id)

    if not target_case_ids and not target_rule_ids:
        return list(vectors)

    selected = [
        vec
        for vec in vectors
        if vec.case_id in target_case_ids
        or any(rid in target_rule_ids for rid in vec.source_rule_ids)
    ]
    return selected or list(vectors)
