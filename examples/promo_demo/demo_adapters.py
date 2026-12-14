"""Demo SubjectAllocator wiring isolated pool seeds for PromoDemoBackend."""

from __future__ import annotations

import uuid

from examples.promo_demo.mock_server import PromoDemoBackend
from specgavel.harness_guard.protocols import AllocatedSubject


class PromoDemoSubjectAllocator:
    """Provides isolated coupon pool seeds and SKU references per test case."""

    def __init__(self, backend: PromoDemoBackend) -> None:
        self.backend = backend

    def allocate(
        self, run_id: str, case_id: str, preconditions: dict
    ) -> AllocatedSubject:
        actor_id = f"buyer_{run_id[-6:]}_{uuid.uuid4().hex[:6]}"
        pool_id = f"POOL_{uuid.uuid4().hex[:8].upper()}"
        if "coupon_remaining_stock" in preconditions:
            self.backend.reset_coupon_pool(
                pool_id, stock=int(preconditions["coupon_remaining_stock"])
            )
        return AllocatedSubject(
            actor_id=actor_id,
            seeds={
                "eligible_sku_id": "SKU-200",
                "cheap_sku_id": "SKU-150",
                "limited_pool_id": pool_id,
            },
        )

    def release(self, subject: AllocatedSubject) -> None:
        return None
