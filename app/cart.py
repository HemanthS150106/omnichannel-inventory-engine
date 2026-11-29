"""Shopping cart = one live reservation per user that the shopper can keep changing.

* Adding to the cart takes the stock immediately (the same conditional per-SKU UPDATE as any hold),
  so every other shopper sees "available" drop at once.
* Every change, and every activity ping from the shop page, pushes the cart's expiry 5 minutes out.
  After 5 minutes with no activity the expiry sweeper releases the cart and the stock goes back on
  sale for everyone (roll back). Expiry is judged on the database clock.
* Setting a quantity is absolute ("make it 3"), so repeating the same request changes nothing:
  it is idempotent without an Idempotency-Key.
* A user's own cart operations are serialised by locking that user's row - never a global lock.
  Lock order is always user -> reservation -> SKU rows, the same direction checkout and the sweeper
  use, so they cannot deadlock.
"""
import uuid

import asyncpg

from . import reservations, stock
from .errors import UnknownSku


async def _live_cart(conn: asyncpg.Connection, user_id: uuid.UUID, lock: bool = False):
    row = await conn.fetchrow(
        f"""SELECT id, expires_at > now() AS live FROM reservations
            WHERE user_id = $1 AND is_cart AND status = 'ACTIVE' {'FOR UPDATE' if lock else ''}""",
        user_id,
    )
    if row is None:
        return None
    if not row["live"]:
        # Past its deadline but the sweeper has not got to it yet: release it now, exactly once.
        if lock:
            await reservations.release(conn, row["id"], "ACTIVE", "EXPIRED")
        return None
    return row["id"]


async def view(conn: asyncpg.Connection, user_id: uuid.UUID) -> dict:
    rid = await _live_cart(conn, user_id)
    if rid is None:
        return {"cart_id": None, "items": [], "total": 0, "seconds_left": None}
    head = await conn.fetchrow(
        """SELECT expires_at, greatest(0, extract(epoch FROM expires_at - now()))::float AS secs
           FROM reservations WHERE id = $1""",
        rid,
    )
    items = await conn.fetch(
        """SELECT l.sku, coalesce(s.name, l.sku) AS name, s.price, l.qty, l.qty * s.price AS subtotal
           FROM reservation_lines l JOIN sku_catalog s USING (sku)
           WHERE l.reservation_id = $1 ORDER BY l.sku""",
        rid,
    )
    return {
        "cart_id": str(rid),
        "items": [dict(i) for i in items],
        "total": sum(i["subtotal"] for i in items),
        "expires_at": head["expires_at"].isoformat(),
        "seconds_left": round(head["secs"]),  # from the database clock, so the browser's clock does not matter
    }


async def set_quantity(conn: asyncpg.Connection, user_id: uuid.UUID, sku: str, qty: int, ttl_s: int) -> dict:
    """Make the cart hold exactly `qty` of `sku` (0 removes it). Raises OutOfStock / UnknownSku."""
    async with conn.transaction():
        await conn.execute("SELECT 1 FROM users WHERE id = $1 FOR UPDATE", user_id)
        if not await conn.fetchval("SELECT 1 FROM sku_catalog WHERE sku = $1", sku):
            raise UnknownSku(f"unknown sku {sku}", sku=sku)
        rid = await _live_cart(conn, user_id, lock=True)
        if rid is None:
            if qty == 0:
                return await view(conn, user_id)
            rid = uuid.uuid4()
            await conn.execute(
                """INSERT INTO reservations (id, status, expires_at, user_id, is_cart)
                   VALUES ($1, 'ACTIVE', now() + make_interval(secs => $2), $3, true)""",
                rid, float(ttl_s), user_id,
            )
        current = await conn.fetchval(
            "SELECT qty FROM reservation_lines WHERE reservation_id = $1 AND sku = $2", rid, sku
        ) or 0
        delta = qty - current
        if delta > 0:
            await stock.take(conn, rid, sku, delta)        # OutOfStock rolls the whole change back
        elif delta < 0:
            await stock.give_back(conn, rid, sku, -delta)
        if qty == 0:
            await conn.execute("DELETE FROM reservation_lines WHERE reservation_id = $1 AND sku = $2", rid, sku)
        else:
            await conn.execute(
                """INSERT INTO reservation_lines (reservation_id, sku, qty) VALUES ($1, $2, $3)
                   ON CONFLICT (reservation_id, sku) DO UPDATE SET qty = EXCLUDED.qty""",
                rid, sku, qty,
            )
        if await conn.fetchval("SELECT 1 FROM reservation_lines WHERE reservation_id = $1 LIMIT 1", rid):
            await conn.execute(
                "UPDATE reservations SET expires_at = now() + make_interval(secs => $2) WHERE id = $1",
                rid, float(ttl_s),
            )
        else:
            await conn.execute("UPDATE reservations SET status = 'RELEASED' WHERE id = $1", rid)  # emptied
        return await view(conn, user_id)


async def touch(conn: asyncpg.Connection, user_id: uuid.UUID, ttl_s: int) -> dict:
    """The shopper is active: keep their cart for another `ttl_s`. An already-expired cart stays expired."""
    await conn.execute(
        """UPDATE reservations SET expires_at = now() + make_interval(secs => $2)
           WHERE user_id = $1 AND is_cart AND status = 'ACTIVE' AND expires_at > now()""",
        user_id, float(ttl_s),
    )
    return await view(conn, user_id)


async def clear(conn: asyncpg.Connection, user_id: uuid.UUID) -> dict:
    async with conn.transaction():
        await conn.execute("SELECT 1 FROM users WHERE id = $1 FOR UPDATE", user_id)
        rid = await _live_cart(conn, user_id, lock=True)
        if rid is not None:
            await reservations.release(conn, rid, "ACTIVE", "RELEASED")
    return await view(conn, user_id)
