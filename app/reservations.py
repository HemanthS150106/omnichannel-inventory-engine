"""Reservations: hold stock in the online pool for a limited time.

Zero oversell comes from conditional updates on the SKU's shard rows (see stock.py). A hold locks
only rows of the SKUs in the cart, so carts for different SKUs never wait for each other (no global
lock), and shards let even shoppers of the same hot SKU proceed in parallel. SKUs are always touched
in sorted order so two carts that share SKUs cannot deadlock.
"""
import uuid
from collections import defaultdict

import asyncpg

from . import stock
from .errors import NotFound


def normalise_lines(lines: list[dict]) -> list[tuple[str, int]]:
    """Merge duplicate SKUs and sort by SKU (the global lock order)."""
    merged: dict[str, int] = defaultdict(int)
    for line in lines:
        merged[line["sku"]] += int(line["qty"])
    return sorted(merged.items())


async def hold(conn: asyncpg.Connection, rid: uuid.UUID, lines: list[tuple[str, int]]) -> None:
    """Hold `lines` (sorted) for reservation `rid`. Must run inside a transaction; raises on shortage,
    which rolls the whole hold back."""
    for sku, qty in lines:
        await stock.take(conn, rid, sku, qty)


async def create(conn: asyncpg.Connection, lines: list[dict], ttl_s: int, user_id: uuid.UUID | None = None) -> dict:
    norm = normalise_lines(lines)
    rid = uuid.uuid4()
    async with conn.transaction():
        expires_at = await conn.fetchval(
            """INSERT INTO reservations (id, status, expires_at, user_id)
               VALUES ($1, 'ACTIVE', now() + make_interval(secs => $2), $3)
               RETURNING expires_at""",
            rid, float(ttl_s), user_id,
        )
        await hold(conn, rid, norm)
        await conn.executemany(
            "INSERT INTO reservation_lines (reservation_id, sku, qty) VALUES ($1, $2, $3)",
            [(rid, sku, qty) for sku, qty in norm],
        )
    return {
        "reservation_id": str(rid),
        "status": "ACTIVE",
        "expires_at": expires_at.isoformat(),
        "lines": [{"sku": s, "qty": q} for s, q in norm],
    }


async def get(conn: asyncpg.Connection, rid: uuid.UUID, user_id: uuid.UUID | None = None) -> dict:
    """user_id given => only that user's reservation is visible (someone else's looks like 404)."""
    row = await conn.fetchrow(
        "SELECT id, status, expires_at FROM reservations WHERE id = $1 AND ($2::uuid IS NULL OR user_id = $2)",
        rid, user_id,
    )
    if row is None:
        raise NotFound("reservation not found")
    lines = await lines_of(conn, rid)
    return {
        "reservation_id": str(row["id"]),
        "status": row["status"],
        "expires_at": row["expires_at"].isoformat(),
        "lines": [{"sku": s, "qty": q} for s, q in lines],
    }


async def lines_of(conn: asyncpg.Connection, rid: uuid.UUID) -> list[tuple[str, int]]:
    rows = await conn.fetch(
        "SELECT sku, qty FROM reservation_lines WHERE reservation_id = $1 ORDER BY sku", rid
    )
    return [(r["sku"], r["qty"]) for r in rows]


async def release(conn: asyncpg.Connection, rid: uuid.UUID, from_status: str, to_status: str) -> bool:
    """Move a reservation from one status to another and give its stock back, atomically.

    Returns False if the reservation was not in `from_status` (someone else already handled it),
    which makes release safe to call twice.
    """
    async with conn.transaction():
        moved = await conn.fetchval(
            "UPDATE reservations SET status = $3 WHERE id = $1 AND status = $2 RETURNING 1",
            rid, from_status, to_status,
        )
        if not moved:
            return False
        await stock.release_all(conn, [rid])
        return True


async def sweep_expired(conn: asyncpg.Connection, batch: int = 200) -> int:
    """Expire ACTIVE reservations past their deadline. Safe to run on every replica at once:
    SKIP LOCKED means each expired row is handled by exactly one sweeper."""
    async with conn.transaction():
        ids = await conn.fetch(
            """SELECT id FROM reservations
               WHERE status = 'ACTIVE' AND expires_at <= now()
               ORDER BY expires_at LIMIT $1
               FOR UPDATE SKIP LOCKED""",
            batch,
        )
        if not ids:
            return 0
        id_list = [r["id"] for r in ids]
        await conn.execute("UPDATE reservations SET status = 'EXPIRED' WHERE id = ANY($1)", id_list)
        await stock.release_all(conn, id_list)
        return len(id_list)
