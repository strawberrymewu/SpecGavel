---
skill_id: 04_execution
name: Execution & Evidence Capture Skill
stage: SUITE_EXECUTION
description: Execute locked vectors via HarnessHttpClient and collect redacted traces and baseline/post StateDiffs.
allowed_tools:
  - read_spec
  - execute_http
  - read_traces
---

# 04 Execution Skill

1. Enforce `PRE_EXECUTION` hook (`PREFLIGHT_CHECK` passed + three-way SHA-256 contract lock intact).
2. Capture `baseline`, `before`, execute single or concurrent HTTP operations, extract correlation primary keys, and capture `after` (with bounded async polling when `eventual_timeout_sec > 0`).
3. Persist centrally redacted `RawHttpTrace` and `StateDiff` to `raw_traces/`.
