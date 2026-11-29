"""Reservations: hold stock in the per-SKU online pool for a limited time.

Zero oversell comes from one conditional UPDATE per SKU. It row-locks only that SKU, so two carts
for different SKUs never wait for each other (no global lock). SKUs are always touched in sorted
order so two carts that share SKUs cannot deadlock.
"""
import uuid
from collections import defaultdict

import asyncpg

from .errors import NotFound, OutOfStock, UnknownSku


def normalise_lines(lines: list[dict]) -> list[tuple[str, int]]:
    """Merge duplicate SKUs and sort by SKU (the global lock order)."""
    merged: dict[str, int] = defaultdict(int)
    for line in lines:
        merged[line["sku"]] += int(line["qty"])
    return sorted(merged.items())


async def hold(conn: asyncpg.Connection, lines: list[tuple[str, int]]) -> None:
    """Add `lines` to the reserved counters. Must run inside a transaction; raises on shortage."""
    for sku, qty in lines:
        ok = await conn.fetchval(
            """UPDATE sku_stock SET reserved = reserved + $2
               WHERE sku = $1 AND sellable - reserved - sold >= $2
               RETURNING 1""",
            sku, qty,
        )
        if ok is None:
            exists = await conn.fetchval("SELECT 1 FROM sku_stock WHERE sku = $1", sku)
            if not exists:
                raise UnknownSku(f"unknown sku {sku}", sku=sku)
            raise OutOfStock(f"not enough stock for {sku}", sku=sku)


async def unhold(conn: asyncpg.Connection, lines: list[tuple[str, int]]) -> None:
    for sku, qty in sorted(lines):
        await conn.execute("UPDATE sku_stock SET reserved = reserved - $2 WHERE sku = $1", sku, qty)


async def create(conn: asyncpg.Connection, lines: list[dict], ttl_s: int) -> dict:
    norm = normalise_lines(lines)
    rid = uuid.uuid4()
    async with conn.transaction():
        await hold(conn, norm)
        expires_at = await conn.fetchval(
            """INSERT INTO reservations (id, status, expires_at)
               VALUES ($1, 'ACTIVE', now() + make_interval(secs => $2))
               RETURNING expires_at""",
            rid, float(ttl_s),
        )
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


async def get(conn: asyncpg.Connection, rid: uuid.UUID) -> dict:
    row = await conn.fetchrow("SELECT id, status, expires_at FROM reservations WHERE id = $1", rid)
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
        await unhold(conn, await lines_of(conn, rid))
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
        totals = await conn.fetch(
            """SELECT sku, sum(qty)::int AS qty FROM reservation_lines
               WHERE reservation_id = ANY($1) GROUP BY sku ORDER BY sku""",
            id_list,
        )
        await unhold(conn, [(r["sku"], r["qty"]) for r in totals])
        return len(id_list)
