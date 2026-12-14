"""Starlette + SQLite mock server for SpecGavel promo and coupon concurrency demo."""

from __future__ import annotations

import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route


class PromoDemoBackend:
    """Thread-safe / toggleable-bug SQLite backend for promo and coupon endpoints."""

    def __init__(self, db_path: str | Path, bug_mode: str = "none") -> None:
        self.db_path = Path(db_path)
        self.bug_mode = bug_mode  # "none" | "race_condition" | "wrong_promo_math"
        self._lock = threading.Lock()
        self.init_db()

    def init_db(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as conn:
            conn.executescript(
                """
                DROP TABLE IF EXISTS skus;
                DROP TABLE IF EXISTS promo_rules;
                DROP TABLE IF EXISTS orders;
                DROP TABLE IF EXISTS promo_ledger;
                DROP TABLE IF EXISTS coupon_pools;
                DROP TABLE IF EXISTS coupon_claims;

                CREATE TABLE skus (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    price_cents INTEGER NOT NULL
                );
                CREATE TABLE promo_rules (
                    id TEXT PRIMARY KEY,
                    threshold_cents INTEGER NOT NULL,
                    discount_cents INTEGER NOT NULL
                );
                CREATE TABLE orders (
                    id TEXT PRIMARY KEY,
                    order_id TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    sku_id TEXT NOT NULL,
                    total_cents INTEGER NOT NULL,
                    discount_cents INTEGER NOT NULL,
                    payable_amount INTEGER NOT NULL
                );
                CREATE TABLE promo_ledger (
                    id TEXT PRIMARY KEY,
                    order_id TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    rule_id TEXT NOT NULL,
                    discount_cents INTEGER NOT NULL
                );
                CREATE TABLE coupon_pools (
                    id TEXT PRIMARY KEY,
                    pool_id TEXT NOT NULL,
                    remaining_stock INTEGER NOT NULL
                );
                CREATE TABLE coupon_claims (
                    id TEXT PRIMARY KEY,
                    coupon_record_id TEXT NOT NULL,
                    pool_id TEXT NOT NULL,
                    actor_id TEXT NOT NULL
                );
                """
            )
            conn.execute(
                "INSERT INTO skus (id, name, price_cents) VALUES (?, ?, ?)",
                ("SKU-200", "Mechanical Keyboard", 20000),
            )
            conn.execute(
                "INSERT INTO skus (id, name, price_cents) VALUES (?, ?, ?)",
                ("SKU-150", "USB-C Hub", 15000),
            )
            conn.execute(
                "INSERT INTO promo_rules (id, threshold_cents, discount_cents) VALUES (?, ?, ?)",
                ("PROMO-200-30", 20000, 3000),
            )
            conn.execute(
                "INSERT INTO coupon_pools (id, pool_id, remaining_stock) VALUES (?, ?, ?)",
                ("POOL-LIMITED-1", "POOL-LIMITED-1", 1),
            )

    def reset_coupon_pool(self, pool_id: str, stock: int = 1) -> None:
        with self._lock, sqlite3.connect(self.db_path) as conn:
            conn.execute("DELETE FROM coupon_claims WHERE pool_id = ?", (pool_id,))
            conn.execute(
                "INSERT OR REPLACE INTO coupon_pools (id, pool_id, remaining_stock) VALUES (?, ?, ?)",
                (pool_id, pool_id, stock),
            )

    def create_order(self, actor_id: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        sku_id = payload.get("sku_id", "")
        quantity = int(payload.get("quantity", 1))
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            sku = conn.execute("SELECT * FROM skus WHERE id = ?", (sku_id,)).fetchone()
            if sku is None:
                return 404, {"error": f"Unknown sku_id {sku_id}"}
            rule = conn.execute("SELECT * FROM promo_rules WHERE id = 'PROMO-200-30'").fetchone()

            total = int(sku["price_cents"]) * quantity
            if self.bug_mode == "wrong_promo_math":
                # Intentional bug: applies discount even below threshold!
                discount = int(rule["discount_cents"])
            else:
                discount = int(rule["discount_cents"]) if total >= int(rule["threshold_cents"]) else 0

            payable = max(0, total - discount)
            order_id = f"ORD-{uuid.uuid4().hex[:10].upper()}"
            conn.execute(
                """
                INSERT INTO orders (id, order_id, actor_id, sku_id, total_cents, discount_cents, payable_amount)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (order_id, order_id, actor_id, sku_id, total, discount, payable),
            )
            if discount > 0:
                ledger_id = f"LED-{uuid.uuid4().hex[:10].upper()}"
                conn.execute(
                    """
                    INSERT INTO promo_ledger (id, order_id, actor_id, rule_id, discount_cents)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (ledger_id, order_id, actor_id, rule["id"], discount),
                )

        return 200, {
            "order_id": order_id,
            "total_cents": total,
            "discount_cents": discount,
            "payable_amount": payable,
        }

    def grab_coupon(self, actor_id: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        pool_id = payload.get("pool_id", "")
        if self.bug_mode == "race_condition":
            # Intentional TOCTOU race bug: checks stock outside lock and sleeps before decrementing
            with sqlite3.connect(self.db_path, timeout=5.0) as conn:
                conn.row_factory = sqlite3.Row
                row = conn.execute(
                    "SELECT remaining_stock FROM coupon_pools WHERE pool_id = ?", (pool_id,)
                ).fetchone()
                if row is None:
                    return 404, {"error": "pool not found"}
                if int(row["remaining_stock"]) <= 0:
                    return 409, {"error": "out of stock"}
            time.sleep(0.05)
            record_id = f"CP-{uuid.uuid4().hex[:10].upper()}"
            with sqlite3.connect(self.db_path, timeout=5.0) as conn:
                conn.execute(
                    "UPDATE coupon_pools SET remaining_stock = remaining_stock - 1 WHERE pool_id = ?",
                    (pool_id,),
                )
                conn.execute(
                    "INSERT INTO coupon_claims (id, coupon_record_id, pool_id, actor_id) VALUES (?, ?, ?, ?)",
                    (record_id, record_id, pool_id, actor_id),
                )
            return 200, {"coupon_record_id": record_id, "pool_id": pool_id}

        # Fixed atomic path
        with self._lock, sqlite3.connect(self.db_path, timeout=5.0) as conn:
            cur = conn.execute(
                "UPDATE coupon_pools SET remaining_stock = remaining_stock - 1 WHERE pool_id = ? AND remaining_stock > 0",
                (pool_id,),
            )
            if cur.rowcount == 0:
                return 409, {"error": "out of stock"}
            record_id = f"CP-{uuid.uuid4().hex[:10].upper()}"
            conn.execute(
                "INSERT INTO coupon_claims (id, coupon_record_id, pool_id, actor_id) VALUES (?, ?, ?, ?)",
                (record_id, record_id, pool_id, actor_id),
            )
            return 200, {"coupon_record_id": record_id, "pool_id": pool_id}


def build_app(backend: PromoDemoBackend) -> Starlette:
    async def health(_: Request) -> JSONResponse:
        return JSONResponse({"status": "ok", "bug_mode": backend.bug_mode})

    async def orders(request: Request) -> JSONResponse:
        actor_id = request.headers.get("X-Actor-Id", "anonymous")
        payload = await request.json()
        code, body = backend.create_order(actor_id, payload)
        return JSONResponse(body, status_code=code)

    async def grab_coupon(request: Request) -> JSONResponse:
        actor_id = request.headers.get("X-Actor-Id", "anonymous")
        payload = await request.json()
        code, body = backend.grab_coupon(actor_id, payload)
        return JSONResponse(body, status_code=code)

    async def readonly_promo_ledger(request: Request) -> JSONResponse:
        actor_id = request.query_params.get("actor_id", "")
        with sqlite3.connect(backend.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = (
                conn.execute(
                    "SELECT * FROM promo_ledger WHERE actor_id LIKE ?", (f"{actor_id}%",)
                ).fetchall()
                if actor_id
                else conn.execute("SELECT * FROM promo_ledger").fetchall()
            )
            return JSONResponse({"items": [dict(r) for r in rows]})

    async def readonly_coupon_pools(request: Request) -> JSONResponse:
        pool_id = request.query_params.get("pool_id", "")
        with sqlite3.connect(backend.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = (
                conn.execute(
                    "SELECT * FROM coupon_pools WHERE pool_id = ?", (pool_id,)
                ).fetchall()
                if pool_id
                else conn.execute("SELECT * FROM coupon_pools").fetchall()
            )
            return JSONResponse({"items": [dict(r) for r in rows]})

    return Starlette(
        routes=[
            Route("/health", health, methods=["GET"]),
            Route("/api/v1/orders", orders, methods=["POST"]),
            Route("/api/v1/coupons/grab", grab_coupon, methods=["POST"]),
            Route("/api/v1/readonly/promo-ledger", readonly_promo_ledger, methods=["GET"]),
            Route("/api/v1/readonly/coupon-pools", readonly_coupon_pools, methods=["GET"]),
        ]
    )


if __name__ == "__main__":
    import os
    import uvicorn

    db_file = os.getenv("PROMO_DEMO_DB", "demo.db")
    bug_mode = os.getenv("PROMO_DEMO_BUG_MODE", "none")
    uvicorn.run(
        build_app(PromoDemoBackend(db_path=db_file, bug_mode=bug_mode)),
        host="127.0.0.1",
        port=int(os.getenv("PROMO_DEMO_PORT", "18080")),
    )
