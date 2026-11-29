import asyncio

import pytest

from app import idempotency, reservations
from app.idempotency import IdempotencyKeyMissing, IdempotencyKeyReused, Result
from tests.conftest import stock_row

BODY = {"lines": [{"sku": "A", "qty": 2}]}


def reserve_work(body):
    async def work(conn):
        await asyncio.sleep(0.2)  # widen the window so replays really overlap the first call
        return Result(201, await reservations.create(conn, body["lines"], 60))
    return work


async def test_concurrent_replays_get_identical_response_and_one_effect(pool, pool2):
    calls = [
        idempotency.execute(pool if i % 2 else pool2, "reservations", "k-77", BODY, reserve_work(BODY))
        for i in range(10)
    ]
    results = await asyncio.gather(*calls)
    assert {r.code for r in results} == {201}
    assert len({r.body["reservation_id"] for r in results}) == 1
    assert (await stock_row(pool, "A"))["reserved"] == 2  # held once, not ten times


async def test_error_results_are_replayed_too(pool):
    body = {"lines": [{"sku": "LAST", "qty": 5}]}
    first = await idempotency.execute(pool, "reservations", "k-oos", body, reserve_work(body))
    assert first.code == 409
    # Stock appears afterwards - the replay must still return the original 409.
    async with pool.acquire() as conn:
        await conn.execute("UPDATE sku_catalog SET sellable = 100 WHERE sku = 'LAST'")
        await conn.execute("UPDATE sku_shard SET sellable = 100 WHERE sku = 'LAST'")
    again = await idempotency.execute(pool, "reservations", "k-oos", body, reserve_work(body))
    assert (again.code, again.body) == (first.code, first.body)


async def test_same_key_different_body_is_rejected(pool):
    await idempotency.execute(pool, "reservations", "k-1", BODY, reserve_work(BODY))
    other = {"lines": [{"sku": "A", "qty": 3}]}
    with pytest.raises(IdempotencyKeyReused):
        await idempotency.execute(pool, "reservations", "k-1", other, reserve_work(other))


async def test_missing_key_is_rejected(pool):
    with pytest.raises(IdempotencyKeyMissing):
        await idempotency.execute(pool, "reservations", None, BODY, reserve_work(BODY))


async def test_crash_inside_work_leaves_no_key_behind(pool):
    async def boom(conn):
        await reservations.create(conn, BODY["lines"], 60)
        raise RuntimeError("simulated crash")

    with pytest.raises(RuntimeError):
        await idempotency.execute(pool, "reservations", "k-crash", BODY, boom)
    assert (await stock_row(pool, "A"))["reserved"] == 0
    retry = await idempotency.execute(pool, "reservations", "k-crash", BODY, reserve_work(BODY))
    assert retry.code == 201
