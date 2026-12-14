"""Read-only pure Python Oracle verifying 10-to-1 coupon concurrency invariant."""

from __future__ import annotations

from typing import Any

from specgavel.harness_guard.protocols import OracleVerdict


def verify_single_winner(
    traces: list[dict[str, Any]],
    baseline: dict[str, Any],
    state_diff: dict[str, Any],
) -> OracleVerdict:
    rule_id = "RULE-COUPON-CONCURRENCY-002"
    statuses = [t["status_code"] for t in traces]
    success_count = sum(1 for s in statuses if s == 200)
    conflict_count = sum(1 for s in statuses if s == 409)

    after_pools = state_diff.get("after", {}).get("coupon_pools", [])
    remaining = after_pools[0]["remaining_stock"] if after_pools else None
    claims_inserted = (
        state_diff.get("changes", {}).get("coupon_claims", {}).get("inserted_count", 0)
    )

    ok = (
        len(traces) == 10
        and success_count == 1
        and conflict_count == 9
        and remaining == 0
        and claims_inserted == 1
    )
    reason = (
        "Single winner invariant satisfied (1x200, 9x409, remaining_stock=0, claims_inserted=1)"
        if ok
        else (
            f"Concurrency invariant violated: total={len(traces)}, 200s={success_count}, "
            f"409s={conflict_count}, remaining_stock={remaining}, claims_inserted={claims_inserted}"
        )
    )
    return OracleVerdict(
        passed=ok,
        source_rule_id=rule_id,
        reason=reason,
        details={
            "success_count": success_count,
            "conflict_count": conflict_count,
            "remaining_stock": remaining,
            "claims_inserted": claims_inserted,
        },
    )
