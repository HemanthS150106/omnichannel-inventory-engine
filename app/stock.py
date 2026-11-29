"""The online stock pool, sharded per SKU (Level 3: hot-SKU handling).

Without shards a SKU is one counter row, and every hold of that SKU takes that row's lock until its
transaction commits, so a flash-sale SKU serialises all its shoppers. Here a SKU's sellable units
are split over several shard rows:

* take():  fast path - lock ONE shard that has enough units and that no other transaction is using
           right now (FOR UPDATE SKIP LOCKED, random order), and add to its `reserved`. Concurrent
           shoppers of the same SKU land on different shards and do not wait for each other.
           Busy path - every shard with enough units is locked right now (heavy contention): wait
           on ONE random such shard, so waiting shoppers queue on different shards in parallel.
           Slow path - no single shard has enough (the SKU is nearly sold out and its units are
           spread thin): lock all of the SKU's shards in shard order and take from several of them.
           Correct, just slower; it only happens at the very end of a SKU's stock.
* Which shard(s) a hold took is recorded in reservation_shards, so releasing or selling it changes
  exactly those shards and every shard's counters stay exact.
* Zero oversell does not depend on any of this being clever: each shard row has
  CHECK (reserved + sold <= sellable), and the SKU's total is the sum of its shards.

Lock order everywhere: SKUs in sorted order, and within a SKU shards in shard order (the fast path
never waits, so it cannot take part in a deadlock).
"""
import uuid

import asyncpg

from .errors import OutOfStock, UnknownSku

MIN_UNITS_PER_SHARD = 4


def shard_count(sellable: int, max_shards: int) -> int:
    """Shard a SKU only as far as it has stock for: tiny SKUs stay one row (nothing to spread)."""
    return max(1, min(max_shards, sellable // MIN_UNITS_PER_SHARD))


def split(sellable: int, shards: int) -> list[int]:
    base, extra = divmod(sellable, shards)
    return [base + (1 if i < extra else 0) for i in range(shards)]


async def _record(conn, rid: uuid.UUID, sku: str, shard: int, qty: int) -> None:
    await conn.execute(
        """INSERT INTO reservation_shards (reservation_id, sku, shard, qty) VALUES ($1, $2, $3, $4)
           ON CONFLICT (reservation_id, sku, shard) DO UPDATE SET qty = reservation_shards.qty + EXCLUDED.qty""",
        rid, sku, shard, qty,
    )


class _Missed(Exception):
    pass


async def _attempt(conn, sql: str, *args):
    """Run one opportunistic shard UPDATE inside a savepoint; undo it if it took nothing.

    Postgres keeps the row lock when an UPDATE waits for a row and then finds it no longer matches
    (the shard was drained meanwhile). Kept, such a stray lock on shard i while queueing for shard j
    deadlocks with another shopper doing the opposite. Rolling back to the savepoint releases every
    row lock taken inside it, so a failed attempt leaves nothing locked."""
    try:
        async with conn.transaction():
            shard = await conn.fetchval(sql, *args)
            if shard is None:
                raise _Missed
            return shard
    except _Missed:
        return None


async def take(conn: asyncpg.Connection, rid: uuid.UUID, sku: str, qty: int) -> None:
    """Hold `qty` of `sku` for reservation `rid`. Must run inside a transaction. Raises on shortage."""
    shard = await _attempt(
        conn,
        """WITH pick AS (
               SELECT shard FROM sku_shard
               WHERE sku = $1 AND sellable - reserved - sold >= $2
               ORDER BY random() LIMIT 1
               FOR UPDATE SKIP LOCKED)
           UPDATE sku_shard s SET reserved = s.reserved + $2
           FROM pick WHERE s.sku = $1 AND s.shard = pick.shard
           RETURNING s.shard""",
        sku, qty,
    )
    if shard is not None:
        await _record(conn, rid, sku, shard, qty)
        return

    # Every shard with enough units is busy right now: queue on ONE of them (random), not on all, so
    # waiting shoppers spread over the shards instead of all serialising behind a full lock.
    candidates = await conn.fetch(
        "SELECT shard FROM sku_shard WHERE sku = $1 AND sellable - reserved - sold >= $2 ORDER BY random() LIMIT 2",
        sku, qty,
    )
    for c in candidates:
        shard = await _attempt(
            conn,
            """UPDATE sku_shard SET reserved = reserved + $3
               WHERE sku = $1 AND shard = $2 AND sellable - reserved - sold >= $3 RETURNING shard""",
            sku, c["shard"], qty,
        )
        if shard is not None:
            await _record(conn, rid, sku, shard, qty)
            return

    # Nearly sold out, or no single shard has enough: lock all of the SKU's shards (in shard order)
    # and take from several. Always correct; only used when the cheap paths cannot work.
    rows = await conn.fetch(
        """SELECT shard, sellable - reserved - sold AS free FROM sku_shard
           WHERE sku = $1 ORDER BY shard FOR UPDATE""",
        sku,
    )
    if not rows:
        raise UnknownSku(f"unknown sku {sku}", sku=sku)
    if sum(r["free"] for r in rows) < qty:
        raise OutOfStock(f"not enough stock for {sku}", sku=sku)
    need = qty
    for r in sorted(rows, key=lambda r: (-r["free"], r["shard"])):  # fewest shards touched
        part = min(need, r["free"])
        if part <= 0:
            break
        await conn.execute(
            "UPDATE sku_shard SET reserved = reserved + $3 WHERE sku = $1 AND shard = $2", sku, r["shard"], part
        )
        await _record(conn, rid, sku, r["shard"], part)
        need -= part
        if need == 0:
            break


async def give_back(conn: asyncpg.Connection, rid: uuid.UUID, sku: str, qty: int) -> None:
    """Return `qty` units of one line of a still-open hold (a cart quantity went down)."""
    rows = await conn.fetch(
        """SELECT shard, qty FROM reservation_shards WHERE reservation_id = $1 AND sku = $2
           ORDER BY shard FOR UPDATE""",
        rid, sku,
    )
    need = qty
    for r in rows:
        part = min(need, r["qty"])
        await conn.execute(
            "UPDATE sku_shard SET reserved = reserved - $3 WHERE sku = $1 AND shard = $2", sku, r["shard"], part
        )
        if part == r["qty"]:
            await conn.execute(
                "DELETE FROM reservation_shards WHERE reservation_id = $1 AND sku = $2 AND shard = $3",
                rid, sku, r["shard"],
            )
        else:
            await conn.execute(
                "UPDATE reservation_shards SET qty = qty - $4 WHERE reservation_id = $1 AND sku = $2 AND shard = $3",
                rid, sku, r["shard"], part,
            )
        need -= part
        if need == 0:
            return
    assert need == 0, f"reservation {rid} held less {sku} than it is giving back"


async def _per_shard(conn, rids: list[uuid.UUID]):
    return await conn.fetch(
        """SELECT sku, shard, sum(qty)::int AS qty FROM reservation_shards
           WHERE reservation_id = ANY($1) GROUP BY sku, shard ORDER BY sku, shard""",
        rids,
    )


async def release_all(conn: asyncpg.Connection, rids: list[uuid.UUID]) -> None:
    """Hold over (expired, declined, emptied): reserved goes back to available on the same shards.
    The caller has already moved the reservations out of an open status, exactly once (CAS)."""
    for r in await _per_shard(conn, rids):
        await conn.execute(
            "UPDATE sku_shard SET reserved = reserved - $3 WHERE sku = $1 AND shard = $2", r["sku"], r["shard"], r["qty"]
        )


async def sell_all(conn: asyncpg.Connection, rid: uuid.UUID) -> None:
    """Order confirmed: the held units become sold, on the same shards."""
    for r in await _per_shard(conn, [rid]):
        await conn.execute(
            "UPDATE sku_shard SET reserved = reserved - $3, sold = sold + $3 WHERE sku = $1 AND shard = $2",
            r["sku"], r["shard"], r["qty"],
        )
