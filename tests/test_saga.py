import asyncio

import pytest

from app import reservations
from app.payment import DECLINED
from app.saga import Saga
from tests.conftest import stock_row
from tests.fakes import FakePayments


def make_saga(pool, payments, replica="r1"):
    return Saga(pool, payments, replica, lease_s=15, budget=20_000)


async def reserve(pool, lines, ttl=60):
    async with pool.acquire() as conn:
        return (await reservations.create(conn, lines, ttl))["reservation_id"]


async def test_happy_path_moves_reserved_to_sold(pool):
    saga = make_saga(pool, FakePayments())
    rid = await reserve(pool, [{"sku": "A", "qty": 2}])
    res = await saga.checkout("k1", {"reservation_id": rid, "ship_to": {"x": 0, "y": 0}})
    assert res.code == 201 and res.body["status"] == "CONFIRMED"
    assert sum(a["qty"] for a in res.body["allocations"]) == 2
    assert await stock_row(pool, "A") == {"sellable": 21, "reserved": 0, "sold": 2}


async def test_decline_undoes_exactly_the_hold(pool):
    before = await stock_row(pool, "A")
    saga = make_saga(pool, FakePayments(default=DECLINED))
    rid = await reserve(pool, [{"sku": "A", "qty": 3}])
    res = await saga.checkout("k2", {"reservation_id": rid})
    assert res.code == 402 and res.body["status"] == "PAYMENT_DECLINED"
    assert res.body["allocations"] == []
    assert await stock_row(pool, "A") == before
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT status FROM reservations WHERE id = $1::uuid", rid) == "RELEASED"
        assert await conn.fetchval("SELECT sum(allocated) FROM node_stock WHERE sku = 'A'") == 0


async def test_timeout_keeps_stock_held_and_reports_unknown(pool):
    fake = FakePayments()
    fake.script = ["TIMEOUT_CHARGED"]
    saga = make_saga(pool, fake)
    rid = await reserve(pool, [{"sku": "A", "qty": 1}])
    res = await saga.checkout("k3", {"reservation_id": rid})
    assert res.code == 202 and res.body["status"] == "PAYMENT_UNKNOWN"
    assert (await stock_row(pool, "A"))["reserved"] == 1  # neither released nor sold


async def test_last_unit_checkout_race_across_replicas(pool, pool2):
    s1, s2 = make_saga(pool, FakePayments(), "r1"), make_saga(pool2, FakePayments(), "r2")
    body = {"lines": [{"sku": "LAST", "qty": 1}]}
    r1, r2 = await asyncio.gather(s1.checkout("a", body), s2.checkout("b", body))
    assert sorted([r1.code, r2.code]) == [201, 409]
    loser = r1 if r1.code == 409 else r2
    assert loser.body["error"] == "OUT_OF_STOCK"
    assert await stock_row(pool, "LAST") == {"sellable": 1, "reserved": 0, "sold": 1}


async def test_replay_while_first_call_is_running_returns_same_order(pool, pool2):
    slow = FakePayments(delay_s=0.3)
    s1, s2 = make_saga(pool, slow, "r1"), make_saga(pool2, slow, "r2")
    body = {"lines": [{"sku": "A", "qty": 1}]}
    results = await asyncio.gather(*[(s1 if i % 2 else s2).checkout("k-77", body) for i in range(6)])
    assert {r.code for r in results} == {201}
    assert len({r.body["order_id"] for r in results}) == 1
    assert slow.charge_calls == 1
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM orders") == 1


async def test_expired_reservation_cannot_be_checked_out(pool):
    rid = await reserve(pool, [{"sku": "A", "qty": 1}], ttl=0)
    res = await make_saga(pool, FakePayments()).checkout("k4", {"reservation_id": rid})
    assert res.code == 410


async def test_same_reservation_cannot_make_two_orders(pool):
    saga = make_saga(pool, FakePayments())
    rid = await reserve(pool, [{"sku": "A", "qty": 1}])
    a, b = await asyncio.gather(saga.checkout("x", {"reservation_id": rid}),
                                saga.checkout("y", {"reservation_id": rid}))
    assert sorted([a.code, b.code]) == [201, 410]


async def test_safety_stock_is_never_used(pool):
    # S7 holds 3 A with safety 2: only 1 sellable there, even when S7 is the nearest node.
    saga = make_saga(pool, FakePayments())
    res = await saga.checkout("k5", {"lines": [{"sku": "A", "qty": 2}], "ship_to": {"x": 5, "y": 0}})
    assert res.code == 201
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT allocated FROM node_stock WHERE sku='A' AND node_id='S7'") <= 1


async def test_checkout_uses_one_shipment_and_explains_it(pool):
    saga = make_saga(pool, FakePayments())
    body = {"lines": [{"sku": s, "qty": 1} for s in "ABC"], "ship_to": {"x": 0, "y": 0}}
    res = await saga.checkout("k6", body)
    assert res.code == 201 and res.body["shipments"] == 1
    assert {a["node_id"] for a in res.body["allocations"]} == {"W2"}
    async with pool.acquire() as conn:
        exp = await conn.fetchval("SELECT explanation FROM orders WHERE id = $1::uuid", res.body["order_id"])
    assert exp["explanation"]["vs_greedy"]["greedy_shipments"] == 2
