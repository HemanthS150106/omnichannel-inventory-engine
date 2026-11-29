import asyncio
import uuid

import pytest

from app import reservations
from app.errors import OutOfStock
from tests.conftest import stock_row


async def test_hold_then_expire_returns_stock(pool):
    # Worked example "Hold and expiry", with a 1 s TTL instead of 5 min.
    async with pool.acquire() as conn:
        r = await reservations.create(conn, [{"sku": "A", "qty": 3}], ttl_s=1)
    s = await stock_row(pool, "A")
    assert s["reserved"] == 3 and s["sellable"] - s["reserved"] - s["sold"] == 18  # 10+10+1 sellable

    # Expiry is judged by the database clock, not ours, so poll (bounded) instead of one fixed sleep.
    swept = 0
    async with pool.acquire() as conn:
        for _ in range(50):
            await asyncio.sleep(0.1)
            swept += await reservations.sweep_expired(conn)
            if swept:
                break
        assert swept == 1
        assert (await reservations.get(conn, uuid.UUID(r["reservation_id"])))["status"] == "EXPIRED"
    assert (await stock_row(pool, "A"))["reserved"] == 0


async def test_not_expired_yet_is_left_alone(pool):
    async with pool.acquire() as conn:
        await reservations.create(conn, [{"sku": "A", "qty": 3}], ttl_s=60)
        assert await reservations.sweep_expired(conn) == 0
    assert (await stock_row(pool, "A"))["reserved"] == 3


async def test_last_unit_race_across_two_replicas(pool, pool2):
    # Two "replicas" (independent pools) fight for the last unit many times over.
    async def attempt(p):
        async with p.acquire() as conn:
            try:
                await reservations.create(conn, [{"sku": "LAST", "qty": 1}], ttl_s=60)
                return "ok"
            except OutOfStock:
                return "oos"

    results = await asyncio.gather(*[attempt(pool if i % 2 else pool2) for i in range(40)])
    assert results.count("ok") == 1
    assert (await stock_row(pool, "LAST"))["reserved"] == 1


async def test_multi_sku_cart_is_all_or_nothing(pool):
    async with pool.acquire() as conn:
        with pytest.raises(OutOfStock):
            await reservations.create(conn, [{"sku": "A", "qty": 1}, {"sku": "LAST", "qty": 2}], ttl_s=60)
    assert (await stock_row(pool, "A"))["reserved"] == 0


async def test_heavy_concurrency_never_oversells(pool, pool2):
    # 200 concurrent carts of 1-3 units of A (21 sellable). Reserved must never exceed sellable.
    async def attempt(i):
        p = pool if i % 2 else pool2
        async with p.acquire() as conn:
            try:
                await reservations.create(conn, [{"sku": "A", "qty": 1 + i % 3}, {"sku": "B", "qty": 1}], ttl_s=60)
                return 1 + i % 3
            except OutOfStock:
                return 0

    got = sum(await asyncio.gather(*[attempt(i) for i in range(200)]))
    s = await stock_row(pool, "A")
    assert s["reserved"] == got <= s["sellable"]


async def test_release_is_idempotent(pool):
    async with pool.acquire() as conn:
        r = await reservations.create(conn, [{"sku": "A", "qty": 2}], ttl_s=60)
        rid = uuid.UUID(r["reservation_id"])
        assert await reservations.release(conn, rid, "ACTIVE", "RELEASED")
        assert not await reservations.release(conn, rid, "ACTIVE", "RELEASED")
    assert (await stock_row(pool, "A"))["reserved"] == 0
