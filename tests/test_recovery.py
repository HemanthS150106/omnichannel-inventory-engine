"""Crash and payment-unknown scenarios. A "crash" = a replica stops driving a saga midway; we then
expire its lease (what wall-clock time would do) and let another replica's recovery loop resume it."""
import asyncio
import uuid

from app import idempotency
from app.payment import CHARGED, UNKNOWN
from app.saga import Saga
from tests.conftest import stock_row
from tests.fakes import FakePayments

BODY = {"lines": [{"sku": "A", "qty": 2}]}


def saga(pool, payments, replica):
    return Saga(pool, payments, replica, lease_s=15, budget=20_000)


async def start_only(s: Saga, key="k", body=BODY) -> uuid.UUID:
    """Run step 0 (reservation confirmed + saga persisted) and then 'die'."""
    res = await idempotency.execute(s.pool, "checkout", key, body, lambda c: s.start(c, body))
    return res.pending_order_id


async def expire_leases(pool):
    async with pool.acquire() as conn:
        await conn.execute("UPDATE orders SET lease_until = now() - interval '1 second', next_attempt_at = now()")


async def order_state(pool, oid):
    async with pool.acquire() as conn:
        return await conn.fetchval("SELECT state FROM orders WHERE id = $1", oid)


async def test_crash_after_payment_before_allocation_is_finished_by_other_replica(pool, pool2):
    payments = FakePayments()
    r1 = saga(pool, payments, "r1")
    oid = await start_only(r1)
    assert await payments.charge(str(oid), 2000) == CHARGED
    assert await r1._cas(oid, "PAYMENT_PENDING", "PAID")  # r1 is kill -9'd right here

    await expire_leases(pool)
    r2 = saga(pool2, payments, "r2")
    assert await r2.recover_once() == 1
    assert await order_state(pool, oid) == "CONFIRMED"
    assert await stock_row(pool, "A") == {"sellable": 21, "reserved": 0, "sold": 2}
    # The client's retry gets the final answer, and nothing was charged twice.
    replay = await r2.checkout("k", BODY)
    assert replay.code == 201 and replay.body["order_id"] == str(oid)
    assert payments.charge_calls == 1


async def test_crash_during_charge_that_did_reach_provider(pool, pool2):
    payments = FakePayments()
    oid = await start_only(saga(pool, payments, "r1"))
    payments.truth[str(oid)] = CHARGED  # provider charged, r1 died before recording it
    await expire_leases(pool)
    await saga(pool2, payments, "r2").recover_once()
    assert await order_state(pool, oid) == "CONFIRMED"
    assert payments.charge_calls == 0  # recovery resolves; it never re-charges


async def test_crash_before_charge_reached_provider_releases_stock(pool, pool2):
    payments = FakePayments()
    oid = await start_only(saga(pool, payments, "r1"))
    await expire_leases(pool)
    await saga(pool2, payments, "r2").recover_once()
    assert await order_state(pool, oid) == "PAYMENT_FAILED"
    assert payments.truth[str(oid)] == "VOIDED"  # a late charge with this key would now be refused
    assert (await stock_row(pool, "A"))["reserved"] == 0


async def test_unknown_then_reconciled_as_charged(pool):
    payments = FakePayments()
    payments.script = ["TIMEOUT_CHARGED"]
    s = saga(pool, payments, "r1")
    first = await s.checkout("k", BODY)
    assert first.body["status"] == "PAYMENT_UNKNOWN"
    await expire_leases(pool)
    await s.recover_once()
    assert await order_state(pool, uuid.UUID(first.body["order_id"])) == "CONFIRMED"
    assert await stock_row(pool, "A") == {"sellable": 21, "reserved": 0, "sold": 2}


async def test_unknown_then_reconciled_as_not_charged(pool):
    payments = FakePayments()
    payments.script = ["TIMEOUT_NOT_CHARGED"]
    s = saga(pool, payments, "r1")
    first = await s.checkout("k", BODY)
    await expire_leases(pool)
    await s.recover_once()
    assert await order_state(pool, uuid.UUID(first.body["order_id"])) == "PAYMENT_FAILED"
    assert (await stock_row(pool, "A"))["reserved"] == 0


async def test_provider_still_unknown_backs_off_and_keeps_stock(pool):
    payments = FakePayments()
    payments.script = ["TIMEOUT_CHARGED"]
    payments.void_answers = [UNKNOWN]
    s = saga(pool, payments, "r1")
    first = await s.checkout("k", BODY)
    oid = uuid.UUID(first.body["order_id"])
    await expire_leases(pool)
    await s.recover_once()
    async with pool.acquire() as conn:
        o = await conn.fetchrow("SELECT state, attempts, lease_owner, next_attempt_at > now() AS later "
                                "FROM orders WHERE id = $1", oid)
    assert (o["state"], o["attempts"], o["lease_owner"], o["later"]) == ("PAYMENT_UNKNOWN", 1, None, True)
    assert (await stock_row(pool, "A"))["reserved"] == 2
    await expire_leases(pool)
    await s.recover_once()  # provider answers this time
    assert await order_state(pool, oid) == "CONFIRMED"


async def test_zombie_replica_cannot_act_after_losing_its_lease(pool, pool2):
    payments = FakePayments()
    r1 = saga(pool, payments, "r1")
    oid = await start_only(r1)
    await expire_leases(pool)
    r2 = saga(pool2, payments, "r2")
    await r2.recover_once()                     # r2 resolves it (provider never saw a charge)
    assert await r1.drive(oid, fresh=True) is not None  # r1 wakes up: terminal state, it does nothing
    assert payments.charge_calls == 0
    assert await order_state(pool, oid) == "PAYMENT_FAILED"


async def test_two_recovery_loops_never_double_process(pool, pool2):
    payments = FakePayments()
    r1 = saga(pool, payments, "r1")
    oids = [await start_only(r1, key=f"k{i}", body={"lines": [{"sku": "B", "qty": 1}]}) for i in range(10)]
    for oid in oids:
        payments.truth[str(oid)] = CHARGED
    await expire_leases(pool)
    a, b = saga(pool, payments, "ra"), saga(pool2, payments, "rb")
    await asyncio.gather(a.recover_once(), b.recover_once(), a.recover_once(), b.recover_once())
    async with pool.acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM orders WHERE state = 'CONFIRMED'") == 10
        assert await conn.fetchval(
            "SELECT count(*) FROM saga_log WHERE to_state = 'CONFIRMED'") == 10  # exactly once each
    assert await stock_row(pool, "B") == {"sellable": 20, "reserved": 0, "sold": 10}
