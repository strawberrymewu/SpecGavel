---
skill_id: 06_regression
name: Fix-and-Regression Skill
stage: GLOBAL_AUDIT
description: Scope minimal regression vectors from OPEN BugReports and Git Diff, verify fixes, and close verified bugs.
allowed_tools:
  - read_spec
  - read_traces
  - close_bug
---

# 06 Regression Skill

1. Always execute `PREFLIGHT_CHECK` before scoping regression.
2. Combine `OPEN` / `REOPENED` `BugReport` cases with `RuleSpec` rules impacted by `Git Diff`.
3. Verify all selected cases pass execution and `DeterministicAuditGate`.
4. Transition `BugReport.status` to `VERIFIED_FIXED` only when `regression_verified=True` via `ToolGateway`.
