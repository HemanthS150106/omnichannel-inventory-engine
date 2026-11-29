"""Tests run against a real Postgres (the hard parts are about locking, so a fake DB would prove nothing).

Start one with:  docker compose up -d postgres
Tests use their own database (inventory_test), created on first run, so the running replicas'
background sweepers and recovery loops never touch test data.
"""
import os

import dataclasses

import asyncpg
import httpx
import pytest
import pytest_asyncio

from app import auth, db, seed

TEST_DSN = os.getenv("TEST_DATABASE_URL", "postgresql://app:app@localhost:5432/inventory_test")
_created = False


async def ensure_test_db():
    global _created
    if _created:
        return
    name = TEST_DSN.rsplit("/", 1)[1]
    conn = await asyncpg.connect(TEST_DSN.rsplit("/", 1)[0] + "/postgres")
    try:
        if not await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", name):
            await conn.execute(f'CREATE DATABASE "{name}"')
    finally:
        await conn.close()
    _created = True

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


@pytest.fixture(params=[1, 8], ids=["1-shard", "8-shards"])
def max_shards(request):
    """Every database test runs twice: one counter row per SKU, and each SKU over up to 8 shards."""
    return request.param


@pytest_asyncio.fixture
async def pool(max_shards):
    await ensure_test_db()
    p = await db.create_pool(TEST_DSN, size=20)
    await db.migrate(p)
    async with p.acquire() as conn:
        await conn.execute("TRUNCATE sessions, users CASCADE")
        await seed.load(conn, WORKED_EXAMPLE, max_shards=max_shards)
    yield p
    await p.close()


async def assert_shards_consistent(pool):
    """Every shard's counters equal what the reservations recorded on it."""
    async with pool.acquire() as conn:
        bad = await conn.fetch(
            """SELECT s.sku, s.shard, s.reserved, s.sold,
                      coalesce(sum(x.qty) FILTER (WHERE r.status IN ('ACTIVE', 'CHECKED_OUT')), 0) AS held,
                      coalesce(sum(x.qty) FILTER (WHERE r.status = 'CONSUMED'), 0) AS consumed
               FROM sku_shard s
               LEFT JOIN reservation_shards x ON x.sku = s.sku AND x.shard = s.shard
               LEFT JOIN reservations r ON r.id = x.reservation_id
               GROUP BY s.sku, s.shard
               HAVING s.reserved <> coalesce(sum(x.qty) FILTER (WHERE r.status IN ('ACTIVE', 'CHECKED_OUT')), 0)
                   OR s.sold <> coalesce(sum(x.qty) FILTER (WHERE r.status = 'CONSUMED'), 0)"""
        )
        lines = await conn.fetch(
            """SELECT l.reservation_id, l.sku, l.qty, coalesce(sum(x.qty), 0) AS on_shards
               FROM reservation_lines l JOIN reservations r ON r.id = l.reservation_id
               LEFT JOIN reservation_shards x ON x.reservation_id = l.reservation_id AND x.sku = l.sku
               WHERE r.status IN ('ACTIVE', 'CHECKED_OUT', 'CONSUMED')
               GROUP BY l.reservation_id, l.sku, l.qty HAVING l.qty <> coalesce(sum(x.qty), 0)"""
        )
    assert not bad, [dict(r) for r in bad]
    assert not lines, [dict(r) for r in lines]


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


ADMIN_CODE = "test-admin-code"


@pytest.fixture(autouse=True)
def fast_hashing(monkeypatch):
    monkeypatch.setattr(auth, "ITERATIONS", 1_000)  # real default is 200k; tests only need correctness


@pytest_asyncio.fixture
async def api(pool, monkeypatch):
    """The real FastAPI app, in-process, on the test database, with a fake payment provider."""
    from app import main
    from app.saga import Saga
    from tests.fakes import FakePayments
    monkeypatch.setattr(main, "settings", dataclasses.replace(main.settings, admin_signup_code=ADMIN_CODE))
    main.app.state.pool = pool
    main.app.state.saga = Saga(pool, FakePayments(), "test-replica", lease_s=15, budget=20_000)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test") as c:
        yield c


async def signup(api, name, password="correct-horse", role="USER", code=None):
    r = await api.post("/auth/register", json={"username": name, "password": password, "role": role,
                                               "admin_code": code})
    assert r.status_code == 201, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}
