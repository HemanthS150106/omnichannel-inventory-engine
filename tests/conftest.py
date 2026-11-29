"""Tests run against a real Postgres (the hard parts are about locking, so a fake DB would prove nothing).

Start one with:  docker compose up -d postgres
"""
import os

import pytest
import pytest_asyncio

from app import db, seed

TEST_DSN = os.getenv("TEST_DATABASE_URL", "postgresql://app:app@localhost:5432/inventory")

WORKED_EXAMPLE = {
    "nodes": [
        {"id": "W1", "kind": "WAREHOUSE", "x": 10, "y": 0},
        {"id": "W2", "kind": "WAREHOUSE", "x": 40, "y": 0},
        {"id": "S7", "kind": "STORE", "x": 5, "y": 0},
    ],
    "skus": [{"sku": s, "price": 1000} for s in ("A", "B", "C", "LAST")],
    "stock": [
        {"sku": "A", "node_id": "W1", "on_hand": 10},
        {"sku": "B", "node_id": "W1", "on_hand": 10},
        {"sku": "A", "node_id": "W2", "on_hand": 10},
        {"sku": "B", "node_id": "W2", "on_hand": 10},
        {"sku": "C", "node_id": "W2", "on_hand": 10},
        {"sku": "C", "node_id": "S7", "on_hand": 10},
        {"sku": "A", "node_id": "S7", "on_hand": 3, "safety_stock": 2},
        {"sku": "LAST", "node_id": "W1", "on_hand": 1},
    ],
}


@pytest_asyncio.fixture
async def pool():
    p = await db.create_pool(TEST_DSN, size=20)
    await db.migrate(p)
    async with p.acquire() as conn:
        await seed.load(conn, WORKED_EXAMPLE)
    yield p
    await p.close()


@pytest_asyncio.fixture
async def pool2(pool):
    """A second, independent pool: stands in for the second replica."""
    p = await db.create_pool(TEST_DSN, size=20)
    yield p
    await p.close()


async def stock_row(pool, sku):
    async with pool.acquire() as conn:
        return dict(await conn.fetchrow("SELECT sellable, reserved, sold FROM sku_stock WHERE sku = $1", sku))


@pytest.fixture
def anyio_backend():
    return "asyncio"
