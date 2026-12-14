---
skill_id: 03_data
name: Test Data & Isolation Skill
stage: SUITE_EXECUTION
description: Allocate isolated test actors, primary-key seeds, and preconditions without relying on external run_id columns.
allowed_tools:
  - read_spec
  - allocate_subject
  - reset_subject
---

# 03 Data Skill

1. Never mutate shared production or staging rows directly.
2. Allocate per-case isolated subjects (`actor_id` / `tenant_id` / seeded pools) via `SubjectAllocator`.
3. Resolve `${seed.*}` placeholders into `InputVectorSpec.business_params` without altering locked numeric constraints.
4. On `DATA_ISSUE`, release and reallocate within `max_data_retries` (<= 2).
