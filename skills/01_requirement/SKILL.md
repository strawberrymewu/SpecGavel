---
skill_id: 01_requirement
name: Requirement Analysis Skill
stage: SPEC_ANALYSIS
description: Parse natural-language specs and OpenAPI contracts into unambiguous RuleSpec entries.
allowed_tools:
  - read_spec
  - modify_contract
---

# 01 Requirement Skill

1. Read requirement Markdown and OpenAPI schema via `ToolGateway.invoke("SPEC_ANALYSIS", ..., "read_spec", ...)`.
2. Decompose every business rule into `condition`, `action`, `constraints`, `acceptance`, and `target_operations` (`RuleSpec`).
3. Mark `ambiguity_status = needs_clarification` whenever thresholds, precedence, or error codes are ambiguous—never guess.
4. Pass `POST_DESIGN` Input Gate only after all ambiguities are clarified and locked.
