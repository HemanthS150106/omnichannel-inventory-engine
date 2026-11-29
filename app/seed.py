"""Load a dataset (nodes, SKUs, per-node stock, delivery areas). Used by tests, the harness and the demo."""
import asyncpg

from . import stock

RESET_SQL = """
TRUNCATE saga_log, order_allocations, orders, idempotency_keys, reservation_shards, reservation_lines,
         reservations, node_stock, sku_shard, sku_catalog, nodes, delivery_areas CASCADE;
"""


async def load(conn: asyncpg.Connection, data: dict, max_shards: int = 1) -> None:
    """data = {nodes: [{id, kind, x, y, name?}], skus: [{sku, price, name?, category?}],
               stock: [{sku, node_id, on_hand, safety_stock}], areas?: [{id, name, x, y}]}
    Each SKU's sellable units are split over up to `max_shards` counter rows."""
    async with conn.transaction():
        await conn.execute(RESET_SQL)
        await conn.executemany(
            "INSERT INTO nodes (id, kind, x, y, name) VALUES ($1, $2, $3, $4, $5)",
            [(n["id"], n["kind"], float(n["x"]), float(n["y"]), n.get("name")) for n in data["nodes"]],
        )
        sellable: dict[str, int] = {s["sku"]: 0 for s in data["skus"]}
        for row in data["stock"]:
            sellable[row["sku"]] += max(row["on_hand"] - row.get("safety_stock", 0), 0)
        await conn.executemany(
            "INSERT INTO sku_catalog (sku, price, sellable, name, category) VALUES ($1, $2, $3, $4, $5)",
            [(s["sku"], int(s.get("price", 1000)), sellable[s["sku"]], s.get("name") or s["sku"], s.get("category"))
             for s in data["skus"]],
        )
        shards = []
        for sku, total in sellable.items():
            for i, units in enumerate(stock.split(total, stock.shard_count(total, max_shards))):
                shards.append((sku, i, units))
        await conn.executemany("INSERT INTO sku_shard (sku, shard, sellable) VALUES ($1, $2, $3)", shards)
        await conn.executemany(
            "INSERT INTO node_stock (sku, node_id, on_hand, safety_stock) VALUES ($1, $2, $3, $4)",
            [(r["sku"], r["node_id"], r["on_hand"], r.get("safety_stock", 0)) for r in data["stock"]],
        )
        await conn.executemany(
            "INSERT INTO delivery_areas (id, name, x, y) VALUES ($1, $2, $3, $4)",
            [(a["id"], a["name"], float(a["x"]), float(a["y"])) for a in data.get("areas", [])],
        )
