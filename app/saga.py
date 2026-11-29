r"""Checkout saga: confirm reservation -> charge payment -> allocate nodes -> confirm order.

Persisted state (orders.state) and what each failure undoes:

    PAYMENT_PENDING --charged--> PAID --allocate+confirm (one tx)--> CONFIRMED
          |  \--declined--> PAYMENT_DECLINED   (undo: release reservation)
          \--timeout-----> PAYMENT_UNKNOWN     (undo nothing yet: stock stays held)

Every transition is a compare-and-set on (state, lease_owner), so a step can never be applied twice,
and a replica that lost its lease cannot act. Allocation and confirmation share one transaction,
so there is no "allocated but not confirmed" state to compensate.
"""
import uuid

import asyncpg

from . import allocation, idempotency, reservations, stock
from .errors import NotFound, ReservationNotActive
from .payment import CHARGED, DECLINED, NOT_CHARGED

TERMINAL = {"CONFIRMED", "PAYMENT_DECLINED", "PAYMENT_FAILED", "FAILED"}
HTTP_STATUS = {
    "CONFIRMED": 201,
    "PAYMENT_DECLINED": 402,
    "PAYMENT_FAILED": 402,
    "FAILED": 409,
    "PAYMENT_UNKNOWN": 202,
    "PAYMENT_PENDING": 202,
    "PAID": 202,
}


class Saga:
    def __init__(self, pool: asyncpg.Pool, payments, replica_id: str, lease_s: int, budget: int):
        self.pool = pool
        self.payments = payments
        self.me = replica_id
        self.lease_s = lease_s
        self.budget = budget

    async def checkout(self, key: str | None, payload: dict, wait_s: float = 30.0,
                       user_id: uuid.UUID | None = None) -> idempotency.Result:
        """POST /checkout: idempotent start, then drive the saga in-request.

        Idempotency keys are scoped per user: two users who happen to send the same key get two
        independent orders, and one can never be handed the other's stored response."""
        scope = "checkout" if user_id is None else f"checkout:{user_id}"
        first = await idempotency.execute(self.pool, scope, key, payload,
                                          lambda conn: self.start(conn, payload, user_id), wait_s)
        if first.pending_order_id is None:
            return first  # a replay, or a failure before the saga started (409/410)
        result = await self.drive(first.pending_order_id, fresh=True)
        if result is None:  # lost the lease mid-way; whoever owns it now will write the answer
            result = await idempotency.wait_for(self.pool, scope, key, idempotency.request_hash(payload), wait_s)
        return result

    # ---- step 0: confirm reservation and persist the saga (runs inside the idempotency transaction)

    async def start(self, conn: asyncpg.Connection, body: dict, user_id: uuid.UUID | None = None) -> idempotency.Result:
        ship = body.get("ship_to") or {"x": 0.0, "y": 0.0}
        if body.get("reservation_id"):
            rid = uuid.UUID(body["reservation_id"])
            # Only the user who made the reservation can check it out; anyone else sees 404.
            ok = await conn.fetchval(
                """UPDATE reservations SET status = 'CHECKED_OUT'
                   WHERE id = $1 AND status = 'ACTIVE' AND expires_at > now()
                     AND user_id IS NOT DISTINCT FROM $2 RETURNING 1""",
                rid, user_id,
            )
            if not ok:
                status = await conn.fetchval(
                    "SELECT status FROM reservations WHERE id = $1 AND user_id IS NOT DISTINCT FROM $2", rid, user_id
                )
                if status is None:
                    raise NotFound("reservation not found")
                raise ReservationNotActive(f"reservation is {status}", reservation_status=status)
        else:
            # Checkout without a prior reservation: reserve and check out in one step.
            norm = reservations.normalise_lines(body["lines"])
            rid = uuid.uuid4()
            await conn.execute(
                "INSERT INTO reservations (id, status, expires_at, user_id) VALUES ($1, 'CHECKED_OUT', now(), $2)",
                rid, user_id,
            )
            await reservations.hold(conn, rid, norm)
            await conn.executemany(
                "INSERT INTO reservation_lines (reservation_id, sku, qty) VALUES ($1, $2, $3)",
                [(rid, s, q) for s, q in norm],
            )
        amount = await conn.fetchval(
            """SELECT sum(l.qty * s.price)::bigint FROM reservation_lines l JOIN sku_catalog s USING (sku)
               WHERE l.reservation_id = $1""",
            rid,
        )
        oid = uuid.uuid4()
        await conn.execute(
            """INSERT INTO orders (id, reservation_id, state, payment_key, amount, ship_x, ship_y,
                                   lease_owner, lease_until, user_id)
               VALUES ($1, $2, 'PAYMENT_PENDING', $3, $4, $5, $6, $7, now() + make_interval(secs => $8), $9)""",
            oid, rid, str(oid), amount, float(ship["x"]), float(ship["y"]), self.me, float(self.lease_s), user_id,
        )
        await self._log(conn, oid, None, "PAYMENT_PENDING")
        return idempotency.Result(202, {}, pending_order_id=oid)

    # ---- the driver: run steps until the order is terminal or must wait

    async def drive(self, oid: uuid.UUID, fresh: bool = False) -> idempotency.Result | None:
        """Advance the saga as far as it can go now.

        fresh=True: we are the HTTP request that just created the order, so no charge was attempted.
        fresh=False: we are resuming (recovery). A PAYMENT_PENDING order may or may not have reached
        the provider, so it is treated exactly like a timeout: resolve, never blindly re-charge.
        Returns the response for this order, or None if another replica owns the saga.
        """
        for _ in range(10):
            o = await self._load(oid)
            state = o["state"]
            if state in TERMINAL:
                return await self._result(oid)
            if o["lease_owner"] != self.me:
                return await self._result(oid) if state == "PAYMENT_UNKNOWN" else None
            if state == "PAYMENT_PENDING":
                if fresh:
                    fresh = False
                    outcome = await self.payments.charge(o["payment_key"], o["amount"])
                    if outcome == CHARGED:
                        await self._cas(oid, state, "PAID")
                    elif outcome == DECLINED:
                        await self._finish_failed(oid, state, "PAYMENT_DECLINED", "payment declined")
                    else:
                        await self._mark_unknown(oid, state, answer_client=True)
                else:
                    await self._mark_unknown(oid, state, answer_client=False)
            elif state == "PAYMENT_UNKNOWN":
                await self._reconcile(o)
            elif state == "PAID":
                await self._allocate_and_confirm(oid)
        return await self._result(oid)

    async def recover_once(self, batch: int = 20) -> int:
        """Run by every replica every second. Picks up sagas whose lease has expired (owner crashed,
        or released on purpose for PAYMENT_UNKNOWN) and drives them. SKIP LOCKED + the lease mean
        each saga is resumed by exactly one replica."""
        async with self.pool.acquire() as conn, conn.transaction():
            rows = await conn.fetch(
                """SELECT id, state, lease_owner FROM orders
                   WHERE state IN ('PAYMENT_PENDING', 'PAYMENT_UNKNOWN', 'PAID')
                     AND lease_until <= now() AND next_attempt_at <= now()
                   ORDER BY next_attempt_at LIMIT $1
                   FOR UPDATE SKIP LOCKED""",
                batch,
            )
            for r in rows:
                await conn.execute(
                    """UPDATE orders SET lease_owner = $2, lease_until = now() + make_interval(secs => $3)
                       WHERE id = $1""",
                    r["id"], self.me, float(self.lease_s),
                )
                await self._log(conn, r["id"], r["state"], r["state"],
                                f"lease taken over from {r['lease_owner'] or 'nobody'}")
        for r in rows:
            await self.drive(r["id"], fresh=False)
        return len(rows)

    # ---- steps

    async def _mark_unknown(self, oid, frm, answer_client: bool):
        """Stock stays held; the order waits for reconciliation. The in-request path answers the
        client 202 now and hands the order to the recovery loop; the recovery path keeps the lease
        and reconciles straight away."""
        async with self.pool.acquire() as conn, conn.transaction():
            if await self._cas(oid, frm, "PAYMENT_UNKNOWN", conn=conn, release_lease=answer_client,
                               detail="payment outcome unknown; stock stays held"):
                await conn.execute(
                    "UPDATE orders SET next_attempt_at = now() + interval '1 second' WHERE id = $1", oid
                )
                if answer_client:
                    await idempotency.complete(conn, oid, 202, await self._view(conn, oid))

    async def _reconcile(self, o):
        """Turn PAYMENT_UNKNOWN into a definite answer with the provider's void-or-confirm call."""
        oid = o["id"]
        answer = await self.payments.resolve(o["payment_key"])
        if answer == CHARGED:
            await self._cas(oid, "PAYMENT_UNKNOWN", "PAID", detail="reconciled: charged")
        elif answer == NOT_CHARGED:
            await self._finish_failed(oid, "PAYMENT_UNKNOWN", "PAYMENT_FAILED", "reconciled: not charged")
        else:
            await self._backoff(oid, "provider still unknown")

    async def _backoff(self, oid, why):
        """Give the saga back with an exponential delay (1 s .. 30 s); any replica may retry it."""
        async with self.pool.acquire() as conn, conn.transaction():
            await conn.execute(
                """UPDATE orders SET attempts = attempts + 1, lease_owner = NULL, lease_until = now(),
                          next_attempt_at = now() + make_interval(secs => least(30, power(2, attempts))::float)
                   WHERE id = $1 AND lease_owner = $2""",
                oid, self.me,
            )
            await self._log(conn, oid, None, "BACKOFF", why)

    async def _finish_failed(self, oid, frm, to, reason):
        """Terminal failure: undo exactly what was done (the hold), in the same transaction."""
        async with self.pool.acquire() as conn, conn.transaction():
            if not await self._cas(oid, frm, to, conn=conn, release_lease=True, detail=reason, failure=reason):
                return
            rid = await conn.fetchval("SELECT reservation_id FROM orders WHERE id = $1", oid)
            await reservations.release(conn, rid, "CHECKED_OUT", "RELEASED")
            await idempotency.complete(conn, oid, HTTP_STATUS[to], await self._view(conn, oid))

    async def _allocate_and_confirm(self, oid):
        try:
            await self._allocate_tx(oid)
        except allocation.Infeasible as e:
            # Cannot happen while a SKU's sellable == sum of node sellable (the pool guarantees a cover
            # exists), but if node stock was changed underneath us: refund, then release.
            o = await self._load(oid)
            if await self.payments.refund(o["payment_key"]):
                await self._finish_failed(oid, "PAID", "FAILED", f"allocation impossible, refunded: {e}")
            else:
                await self._backoff(oid, "allocation impossible and refund failed; will retry")

    async def _allocate_tx(self, oid):
        async with self.pool.acquire() as conn, conn.transaction():
            o = await conn.fetchrow("SELECT * FROM orders WHERE id = $1 FOR UPDATE", oid)
            if o["state"] != "PAID" or o["lease_owner"] != self.me:
                return
            rid = o["reservation_id"]
            lines = await reservations.lines_of(conn, rid)
            skus = [s for s, _ in lines]
            await conn.execute(
                "UPDATE reservations SET status = 'CONSUMED' WHERE id = $1 AND status = 'CHECKED_OUT'", rid
            )
            # Row locks on just these SKUs' node rows (sorted => no deadlocks), never the whole table.
            rows = await conn.fetch(
                """SELECT ns.sku, ns.node_id, ns.on_hand - ns.safety_stock - ns.allocated AS free, n.x, n.y
                   FROM node_stock ns JOIN nodes n ON n.id = ns.node_id
                   WHERE ns.sku = ANY($1) ORDER BY ns.sku, ns.node_id
                   FOR UPDATE OF ns""",
                skus,
            )
            avail = {(r["sku"], r["node_id"]): r["free"] for r in rows if r["free"] > 0}
            node_xy = {r["node_id"]: (r["x"], r["y"]) for r in rows}
            plan = allocation.solve(lines, node_xy, avail, (o["ship_x"], o["ship_y"]), self.budget)
            for sku, node, qty in sorted(plan.assignments):
                await conn.execute(
                    "UPDATE node_stock SET allocated = allocated + $3 WHERE sku = $1 AND node_id = $2",
                    sku, node, qty,
                )
                await conn.execute(
                    "INSERT INTO order_allocations (order_id, sku, node_id, qty) VALUES ($1, $2, $3, $4)",
                    oid, sku, node, qty,
                )
            await stock.sell_all(conn, rid)  # reserved -> sold on exactly the shards the hold took
            await self._cas(oid, "PAID", "CONFIRMED", conn=conn, release_lease=True,
                            explanation=plan.as_dict(), detail=f"{plan.shipments} shipment(s)")
            await idempotency.complete(conn, oid, 201, await self._view(conn, oid))

    # ---- helpers

    async def _cas(self, oid, frm, to, conn=None, release_lease=False, detail=None, failure=None,
                   explanation=None) -> bool:
        if conn is None:
            async with self.pool.acquire() as c, c.transaction():
                return await self._cas(oid, frm, to, c, release_lease, detail, failure, explanation)
        ok = await conn.fetchval(
            """UPDATE orders SET state = $3, updated_at = now(),
                      lease_owner = CASE WHEN $5 THEN NULL ELSE lease_owner END,
                      lease_until = CASE WHEN $5 THEN now() ELSE now() + make_interval(secs => $6) END,
                      failure = COALESCE($7, failure),
                      explanation = COALESCE($8, explanation)
               WHERE id = $1 AND state = $2 AND lease_owner = $4
               RETURNING 1""",
            oid, frm, to, self.me, release_lease, float(self.lease_s), failure, explanation,
        )
        if ok:
            await self._log(conn, oid, frm, to, detail)
        return bool(ok)

    async def _log(self, conn, oid, frm, to, detail=None):
        await conn.execute(
            "INSERT INTO saga_log (order_id, from_state, to_state, replica, detail) VALUES ($1, $2, $3, $4, $5)",
            oid, frm, to, self.me, detail,
        )

    async def _load(self, oid):
        async with self.pool.acquire() as conn:
            return await conn.fetchrow("SELECT * FROM orders WHERE id = $1", oid)

    async def _result(self, oid) -> idempotency.Result:
        async with self.pool.acquire() as conn:
            view = await self._view(conn, oid)
        return idempotency.Result(HTTP_STATUS[view["status"]], view)

    @staticmethod
    async def _view(conn, oid) -> dict:
        o = await conn.fetchrow("SELECT * FROM orders WHERE id = $1", oid)
        if o is None:
            raise NotFound("order not found")
        allocs = await conn.fetch(
            """SELECT a.sku, a.node_id, n.name AS node_name, a.qty FROM order_allocations a
               JOIN nodes n ON n.id = a.node_id WHERE a.order_id = $1 ORDER BY a.node_id, a.sku""",
            oid,
        )
        items = await conn.fetch(
            """SELECT l.sku, coalesce(s.name, l.sku) AS name, l.qty, s.price
               FROM reservation_lines l JOIN sku_catalog s ON s.sku = l.sku
               WHERE l.reservation_id = $1 ORDER BY l.sku""",
            o["reservation_id"],
        )
        return {
            "order_id": str(o["id"]),
            "reservation_id": str(o["reservation_id"]),
            "status": o["state"],
            "amount": o["amount"],
            "items": [dict(i) for i in items],
            "allocations": [dict(a) for a in allocs],
            "shipments": len({a["node_id"] for a in allocs}),
            "failure": o["failure"],
        }

    async def view(self, oid) -> dict:
        async with self.pool.acquire() as conn:
            return await self._view(conn, oid)
