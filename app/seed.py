"""Load a dataset (nodes, SKUs, per-node stock). Used by tests and the harness."""
import asyncpg

RESET_SQL = """
TRUNCATE saga_log, order_allocations, orders, idempotency_keys, reservation_lines, reservations,
         node_stock, sku_stock, nodes CASCADE;
"""


async def load(conn: asyncpg.Connection, data: dict) -> None:
    """data = {nodes: [{id, kind, x, y}], skus: [{sku, price}],
               stock: [{sku, node_id, on_hand, safety_stock}]}"""
    async with conn.transaction():
        await conn.execute(RESET_SQL)
        await conn.executemany(
            "INSERT INTO nodes (id, kind, x, y) VALUES ($1, $2, $3, $4)",
            [(n["id"], n["kind"], float(n["x"]), float(n["y"])) for n in data["nodes"]],
        )
        sellable: dict[str, int] = {s["sku"]: 0 for s in data["skus"]}
        for row in data["stock"]:
            sellable[row["sku"]] += max(row["on_hand"] - row.get("safety_stock", 0), 0)
        await conn.executemany(
            "INSERT INTO sku_stock (sku, price, sellable) VALUES ($1, $2, $3)",
            [(s["sku"], int(s.get("price", 1000)), sellable[s["sku"]]) for s in data["skus"]],
        )
        await conn.executemany(
            "INSERT INTO node_stock (sku, node_id, on_hand, safety_stock) VALUES ($1, $2, $3, $4)",
            [(r["sku"], r["node_id"], r["on_hand"], r.get("safety_stock", 0)) for r in data["stock"]],
        )
