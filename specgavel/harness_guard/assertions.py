"""Declarative assertion evaluator and pure Python Oracle function loader."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from typing import Any

from specgavel.harness_guard.http_hook import resolve_dot_path
from specgavel.harness_guard.protocols import OracleFunction, OracleVerdict, StateDiff
from specgavel.models import (
    AssertionEvaluation,
    AssertionOperator,
    ContractAssertion,
    OracleEvaluation,
    RawHttpTrace,
)


def _compare(operator: AssertionOperator, actual: Any, expected: Any) -> bool:
    if operator == AssertionOperator.EXISTS:
        return (actual is not None) if expected else (actual is None)
    if actual is None and operator not in {AssertionOperator.EQ, AssertionOperator.NE}:
        return False
    if operator == AssertionOperator.EQ:
        return actual == expected
    if operator == AssertionOperator.NE:
        return actual != expected
    if operator == AssertionOperator.GT:
        return actual > expected
    if operator == AssertionOperator.GTE:
        return actual >= expected
    if operator == AssertionOperator.LT:
        return actual < expected
    if operator == AssertionOperator.LTE:
        return actual <= expected
    if operator == AssertionOperator.IN:
        return actual in expected
    if operator == AssertionOperator.CONTAINS:
        return expected in actual
    if operator == AssertionOperator.REGEX:
        return bool(re.search(str(expected), str(actual)))
    if operator == AssertionOperator.DELTA_EQ:
        return actual == expected
    return False


def evaluate_assertions(
    case_id: str,
    assertions: list[ContractAssertion],
    traces: list[RawHttpTrace],
    state_diff: StateDiff,
) -> list[AssertionEvaluation]:
    results: list[AssertionEvaluation] = []
    primary_trace = traces[0] if traces else None

    http_envelope: dict[str, Any] = {}
    if primary_trace is not None:
        http_envelope = {
            "status_code": primary_trace.status_code,
            "body": primary_trace.response_body,
            "headers": primary_trace.response_headers,
        }

    diff_envelope: dict[str, Any] = {
        "settled": state_diff.settled,
        "changes": state_diff.changes,
        "baseline": state_diff.baseline.entities,
        "before": state_diff.before.entities,
        "after": state_diff.after.entities,
    }

    for ast in assertions:
        if ast.target_layer == "http_response":
            found, actual = resolve_dot_path(http_envelope, ast.path)
            ref = primary_trace.trace_id if primary_trace else "no_trace"
        else:
            found, actual = resolve_dot_path(diff_envelope, ast.path)
            ref = f"state_diff:{case_id}"

        passed = (
            _compare(ast.operator, actual if found else None, ast.expected)
            if (found or ast.operator == AssertionOperator.EXISTS)
            else False
        )
        results.append(
            AssertionEvaluation(
                assertion_id=ast.assertion_id,
                case_id=case_id,
                source_rule_id=ast.source_rule_id,
                passed=passed,
                actual_value=actual if found else "<MISSING>",
                expected_value=ast.expected,
                evidence_ref=ref,
            )
        )
    return results


def load_oracle_callable(oracle_ref: str, root_dir: Path | None = None) -> OracleFunction:
    if ":" not in oracle_ref:
        raise ValueError(f"Invalid oracle_ref '{oracle_ref}', expected 'path/to/file.py:func_name'")
    rel_path, func_name = oracle_ref.split(":", 1)
    file_path = ((root_dir or Path.cwd()) / rel_path).resolve()
    if not file_path.exists():
        raise FileNotFoundError(f"Oracle module not found: {file_path}")

    spec = importlib.util.spec_from_file_location(f"specgavel_oracle_{file_path.stem}", file_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load oracle module from {file_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    fn = getattr(module, func_name, None)
    if fn is None or not callable(fn):
        raise AttributeError(f"Oracle function '{func_name}' not found in {file_path}")
    return fn


def evaluate_oracle(
    case_id: str,
    oracle_ref: str,
    traces: list[RawHttpTrace],
    state_diff: StateDiff,
    root_dir: Path | None = None,
) -> OracleEvaluation:
    fn = load_oracle_callable(oracle_ref, root_dir=root_dir)
    trace_dicts = [t.model_dump(mode="json") for t in traces]
    diff_dict = {
        "settled": state_diff.settled,
        "changes": state_diff.changes,
        "before": state_diff.before.entities,
        "after": state_diff.after.entities,
    }
    verdict: OracleVerdict = fn(trace_dicts, state_diff.baseline.entities, diff_dict)
    return OracleEvaluation(
        oracle_ref=oracle_ref,
        case_id=case_id,
        source_rule_id=verdict.source_rule_id,
        passed=verdict.passed,
        reason=verdict.reason,
        details=verdict.details,
    )
