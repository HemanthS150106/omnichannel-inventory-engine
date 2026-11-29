"""Sharded stock counters (hot-SKU handling) and splitting one line across locations."""
import asyncio
import uuid

import pytest

from app import allocation, reservations, seed, stock
from app.errors import OutOfStock
from app.saga import Saga
from tests.conftest import assert_shards_consistent, stock_row
from tests.fakes import FakePayments


def dataset(sku_stock: dict[str, list[tuple[str, int]]]):
    nodes = [{"id": "W1", "kind": "WAREHOUSE", "x": 10, "y": 0}, {"id": "W2", "kind": "WAREHOUSE", "x": 40, "y": 0}]
    return {"nodes": nodes, "skus": [{"sku": s, "price": 1000} for s in sku_stock],
            "stock": [{"sku": s, "node_id": n, "on_hand": q} for s, rows in sku_stock.items() for n, q in rows]}


async def reseed(pool, data, shards):
    async with pool.acquire() as conn:
        await seed.load(conn, data, max_shards=shards)


async def shards_of(pool, sku):
    async with pool.acquire() as conn:
        return [dict(r) for r in await conn.fetch(
            "SELECT shard, sellable, reserved, sold FROM sku_shard WHERE sku = $1 ORDER BY shard", sku)]


def test_shard_sizing():
    assert stock.shard_count(1, 8) == 1          # the last unit stays one row
    assert stock.shard_count(21, 8) == 5         # at least 4 units per shard
    assert stock.shard_count(1000, 8) == 8
    assert stock.split(21, 5) == [5, 4, 4, 4, 4] and sum(stock.split(1000, 8)) == 1000


def test_four_plus_one_ships_as_two_packages():
    # W1 has 4, W2 has 1, the shopper wants 5: no single location can ship it, so 2 packages.
    plan = allocation.solve([("X", 5)], {"W1": (10, 0), "W2": (40, 0)}, {("X", "W1"): 4, ("X", "W2"): 1}, (0, 0))
    assert plan.shipments == 2 and sorted(plan.assignments) == [("X", "W1", 4), ("X", "W2", 1)]
    assert "split into 2 shipments" in plan.explanation["explanation"]["summary"]


async def test_four_plus_one_end_to_end(pool, max_shards):
    await reseed(pool, dataset({"X": [("W1", 4), ("W2", 1)]}), max_shards)
    saga = Saga(pool, FakePayments(), "r1", lease_s=15, budget=20_000)
    res = await saga.checkout("k", {"lines": [{"sku": "X", "qty": 5}], "ship_to": {"x": 0, "y": 0}})
    assert res.code == 201 and res.body["shipments"] == 2
    assert {(a["node_id"], a["qty"]) for a in res.body["allocations"]} == {("W1", 4), ("W2", 1)}
    assert await stock_row(pool, "X") == {"sellable": 5, "reserved": 0, "sold": 5}
    await assert_shards_consistent(pool)


async def test_hot_sku_spreads_over_shards_and_never_oversells(pool, pool2):
    await reseed(pool, dataset({"HOT": [("W1", 60), ("W2", 40)]}), 8)
    assert len(await shards_of(pool, "HOT")) == 8

    async def one(i):
        async with (pool if i % 2 else pool2).acquire() as conn:
            try:
                await reservations.create(conn, [{"sku": "HOT", "qty": 1}], ttl_s=60)
                return 1
            except OutOfStock:
                return 0

    got = sum(await asyncio.gather(*[one(i) for i in range(130)]))
    assert got == 100                                       # exactly the stock, from 130 shoppers
    shards = await shards_of(pool, "HOT")
    assert all(s["reserved"] == s["sellable"] for s in shards)  # every shard drained, none over
    await assert_shards_consistent(pool)


async def test_order_bigger_than_any_shard_takes_from_several(pool):
    await reseed(pool, dataset({"F": [("W1", 8)]}), 2)          # two shards of 4
    async with pool.acquire() as conn:
        r = await reservations.create(conn, [{"sku": "F", "qty": 6}], ttl_s=60)
        rows = await conn.fetch("SELECT shard, qty FROM reservation_shards WHERE sku = 'F' ORDER BY shard")
        assert sorted(x["qty"] for x in rows) == [2, 4]
        with pytest.raises(OutOfStock):
            await reservations.create(conn, [{"sku": "F", "qty": 3}], ttl_s=60)
        await reservations.create(conn, [{"sku": "F", "qty": 2}], ttl_s=60)
        await assert_shards_consistent(pool)
        assert await reservations.release(conn, uuid.UUID(r["reservation_id"]), "ACTIVE", "EXPIRED")
    shards = await shards_of(pool, "F")
    assert sum(s["reserved"] for s in shards) == 2              # only the second hold remains
    await assert_shards_consistent(pool)


async def test_expiry_returns_units_to_the_shards_they_came_from(pool):
    await reseed(pool, dataset({"HOT": [("W1", 40)]}), 8)
    async with pool.acquire() as conn:
        for _ in range(10):
            await reservations.create(conn, [{"sku": "HOT", "qty": 3}], ttl_s=60)
        await conn.execute("UPDATE reservations SET expires_at = now() - interval '1 second'")
        assert await reservations.sweep_expired(conn) == 10
    assert all(s["reserved"] == 0 for s in await shards_of(pool, "HOT"))
    await assert_shards_consistent(pool)


async def test_last_unit_race_is_still_exact(pool, pool2):
    await reseed(pool, dataset({"ONE": [("W1", 1)]}), 8)
    assert len(await shards_of(pool, "ONE")) == 1

    async def one(p):
        async with p.acquire() as conn:
            try:
                await reservations.create(conn, [{"sku": "ONE", "qty": 1}], ttl_s=60)
                return 1
            except OutOfStock:
                return 0

    assert sum(await asyncio.gather(*[one(pool if i % 2 else pool2) for i in range(40)])) == 1


async def test_mixed_sizes_near_sellout_no_deadlock(pool, pool2):
    # 300 shoppers, 1-3 units each, on 60 units over 8 shards: forces the busy and slow paths
    # (shards draining under contention). Any deadlock would surface as an exception here.
    await reseed(pool, dataset({"HOT": [("W1", 60)]}), 8)

    async def one(i):
        async with (pool if i % 2 else pool2).acquire() as conn:
            try:
                await reservations.create(conn, [{"sku": "HOT", "qty": 1 + i % 3}], ttl_s=60)
                return 1 + i % 3
            except OutOfStock:
                return 0

    got = sum(await asyncio.gather(*[one(i) for i in range(300)]))
    s = await stock_row(pool, "HOT")
    assert s["reserved"] == got and 58 <= got <= 60   # sold out (to within one cart that did not fit)
    await assert_shards_consistent(pool)
