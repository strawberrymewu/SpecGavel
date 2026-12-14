"""Writes standardized, centrally redacted EvidenceBundle artifacts to reports/<run_id>/."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from specgavel.harness_guard.protocols import StateDiff
from specgavel.harness_guard.redactor import EvidenceRedactor
from specgavel.models import (
    BugReport,
    EvidenceBundle,
    PreflightReport,
)


class EvidenceWriter:
    """Persists reports/<run_id>/ artifacts in a consistent directory layout."""

    def __init__(self, reports_root: str | Path, redactor: EvidenceRedactor) -> None:
        self.reports_root = Path(reports_root)
        self.redactor = redactor

    def run_dir(self, run_id: str) -> Path:
        path = self.reports_root / run_id
        path.mkdir(parents=True, exist_ok=True)
        (path / "raw_traces").mkdir(exist_ok=True)
        (path / "bug_reports").mkdir(exist_ok=True)
        return path

    def write_preflight(self, report: PreflightReport) -> Path:
        out = self.run_dir(report.run_id) / "preflight.json"
        out.write_text(report.model_dump_json(indent=2), encoding="utf-8")
        return out

    def write_case_trace(
        self, run_id: str, case_id: str, traces: list[dict[str, Any]], diff: StateDiff
    ) -> Path:
        payload = self.redactor.redact(
            {
                "case_id": case_id,
                "traces": traces,
                "baseline": diff.baseline.entities,
                "before": diff.before.entities,
                "after": diff.after.entities,
                "changes": diff.changes,
                "settled": diff.settled,
            }
        )
        out = self.run_dir(run_id) / "raw_traces" / f"{case_id}.json"
        out.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        return out

    def seal_bundle(self, bundle: EvidenceBundle) -> Path:
        rdir = self.run_dir(bundle.run_id)
        redacted_bugs = [
            bug.model_copy(
                update={"state_diff_summary": self.redactor.redact(bug.state_diff_summary)}
            )
            for bug in bundle.bug_reports
        ]
        safe_bundle = bundle.model_copy(
            update={
                "bug_reports": redacted_bugs,
                "raw_traces": [
                    t.model_copy(
                        update={
                            "request_headers": self.redactor.redact(t.request_headers),
                            "request_body": self.redactor.redact(t.request_body),
                            "response_headers": self.redactor.redact(t.response_headers),
                            "response_body": self.redactor.redact(t.response_body),
                        }
                    )
                    for t in bundle.raw_traces
                ],
            }
        )

        # Write coverage.json
        coverage_payload = {
            "spec_id": safe_bundle.spec_id,
            "assertions": [a.model_dump(mode="json") for a in safe_bundle.assertion_results],
            "oracles": [o.model_dump(mode="json") for o in safe_bundle.oracle_results],
        }
        (rdir / "coverage.json").write_text(
            json.dumps(coverage_payload, indent=2, ensure_ascii=False), encoding="utf-8"
        )

        # Write deterministic_audit.json
        if safe_bundle.deterministic_audit is not None:
            (rdir / "deterministic_audit.json").write_text(
                safe_bundle.deterministic_audit.model_dump_json(indent=2), encoding="utf-8"
            )

        # Write verifier_audit.md
        lines = [f"# Verifier Audit ({safe_bundle.run_id})", ""]
        if not safe_bundle.verifier_findings:
            lines.append("- No semantic blocker findings reported.")
        else:
            for finding in safe_bundle.verifier_findings:
                lines.append(
                    f"- **[{finding.severity.upper()}]** `{finding.source_rule_id}` ({finding.finding_type}): {finding.detail}"
                )
        (rdir / "verifier_audit.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

        # Write triage_summary.json
        (rdir / "triage_summary.json").write_text(
            json.dumps(
                [t.model_dump(mode="json") for t in safe_bundle.triage_records],
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        # Write bug_reports/*.json
        for bug in safe_bundle.bug_reports:
            (rdir / "bug_reports" / f"{bug.bug_id}.json").write_text(
                bug.model_dump_json(indent=2), encoding="utf-8"
            )

        # Write manifest.json
        manifest_path = rdir / "manifest.json"
        manifest_path.write_text(safe_bundle.model_dump_json(indent=2), encoding="utf-8")
        return manifest_path


def load_bug_reports(reports_root: str | Path) -> list[BugReport]:
    """Load latest snapshot of every bug_id across all historical runs."""
    root = Path(reports_root)
    if not root.exists():
        return []
    latest_by_id: dict[str, BugReport] = {}
    for run_dir in sorted(root.iterdir()):
        bug_dir = run_dir / "bug_reports"
        if not bug_dir.is_dir():
            continue
        for bug_file in sorted(bug_dir.glob("*.json")):
            bug = BugReport.model_validate_json(bug_file.read_text(encoding="utf-8"))
            latest_by_id[bug.bug_id] = bug
    return list(latest_by_id.values())


def persist_updated_bugs(reports_root: str | Path, bugs: list[BugReport]) -> None:
    """Update historical bug JSON files when verified fixed in regression."""
    root = Path(reports_root)
    for bug in bugs:
        origin_file = root / bug.run_id / "bug_reports" / f"{bug.bug_id}.json"
        if origin_file.exists():
            origin_file.write_text(bug.model_dump_json(indent=2), encoding="utf-8")
