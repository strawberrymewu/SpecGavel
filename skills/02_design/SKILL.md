---
skill_id: 02_design
name: Test Design Skill
stage: CASE_BUILD
description: Compile RuleSpec rules into complete TestVectorContracts (preconditions + inputs + assertions/oracles).
allowed_tools:
  - read_spec
  - patch_glue_script
---

# 02 Design Skill

1. For each `RuleSpec`, produce happy-path, boundary, negative, and concurrency `TestVectorContract` entries.
2. Bind every `ContractAssertion` and `oracle_ref` to an explicit `source_rule_id`.
3. Declare `baseline_targets` and `state_targets` explicitly so `StateObserver` captures objective truth.
4. Route complex calculations (proportional allocation) and concurrency invariants (10-to-1) to pure Python `oracles/*.py` functions.
