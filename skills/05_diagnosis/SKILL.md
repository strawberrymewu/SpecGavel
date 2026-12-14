---
skill_id: 05_diagnosis
name: Failure Diagnosis Skill
stage: CASE_TRIAGING
description: Classify failures into ENV_ISSUE, DATA_ISSUE, SCRIPT_ISSUE, or PRODUCT_BUG with strict anti-tamper boundaries.
allowed_tools:
  - read_spec
  - read_traces
  - reset_subject
  - patch_glue_script
---

# 05 Diagnosis Skill

1. Inspect `raw_traces/<case_id>.json` (`traces`, `baseline`, `before`, `after`, `changes`).
2. Apply deterministic pre-filters first (502/503/504/timeout -> `ENV_ISSUE`; 409 seed conflict -> `DATA_ISSUE`).
3. If glue parameter mapping failed -> emit glue-only patch (`WAIT_USER` approval required; never touch `contracts/` or `oracles/`).
4. If assertions or pure Oracle failed against valid baseline and trace -> immediately classify `PRODUCT_BUG`, stop retrying this case, and seal `BugReport`.
