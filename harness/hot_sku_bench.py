"""Hot-SKU benchmark (Level 3): throughput of holds on ONE flash-sale SKU, unsharded vs sharded.

Runs the real reservation path - idempotency row + reservation + hold + lines, one transaction, the
same code POST /reservations runs - from two connection pools (two "replicas") with many concurrent
shoppers, all buying the same SKU. Uses its own database (inventory_bench), so it never touches the
running shop.

    docker compose run --rm harness python harness/hot_sku_bench.py
"""
import argparse
import asyncio
import os
import statistics
import sys
import time
import uuid
from pathlib import Path

import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import db, idempotency, reservations, seed  # noqa: E402
from app.errors import OutOfStock  # noqa: E402

BASE_DSN = os.getenv("HARNESS_DSN", "postgresql://app:app@localhost:5432/inventory")
BENCH_DSN = BASE_DSN.rsplit("/", 1)[0] + "/inventory_bench"
UNITS = 5_000_000


async def ensure_db():
    conn = await asyncpg.connect(BASE_DSN.rsplit("/", 1)[0] + "/postgres")
    try:
        if not await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = 'inventory_bench'"):
            await conn.execute('CREATE DATABASE "inventory_bench"')
    finally:
        await conn.close()


async def run(shards: int, workers: int, seconds: float, pools) -> dict:
    async with pools[0].acquire() as conn:
        await seed.load(conn, {
            "nodes": [{"id": "W1", "kind": "WAREHOUSE", "x": 0, "y": 0}],
            "skus": [{"sku": "HOT", "price": 1000}],
            "stock": [{"sku": "HOT", "node_id": "W1", "on_hand": UNITS}],
        }, max_shards=shards)
        await conn.execute("TRUNCATE idempotency_keys")
    body = {"lines": [{"sku": "HOT", "qty": 1}]}

    async def work(conn):
        return idempotency.Result(201, await reservations.create(conn, body["lines"], 300))

    latencies: list[float] = []
    ok = 0
    stop = time.perf_counter() + seconds

    async def shopper(i):
        nonlocal ok
        pool = pools[i % 2]
        while time.perf_counter() < stop:
            t = time.perf_counter()
            try:
                res = await idempotency.execute(pool, "reservations:bench", uuid.uuid4().hex, body, work)
                if res.code == 201:
                    ok += 1
            except OutOfStock:
                pass
            latencies.append(time.perf_counter() - t)

    t0 = time.perf_counter()
    await asyncio.gather(*[shopper(i) for i in range(workers)])
    elapsed = time.perf_counter() - t0

    async with pools[0].acquire() as conn:
        reserved = await conn.fetchval("SELECT reserved FROM sku_stock WHERE sku = 'HOT'")
        per_shard = await conn.fetch("SELECT shard, reserved FROM sku_shard WHERE sku = 'HOT' ORDER BY shard")
    assert reserved == ok, f"counter {reserved} != successful holds {ok}"
    lat = sorted(latencies)
    return {"shards": len(per_shard), "holds": ok, "per_s": ok / elapsed,
            "p50_ms": 1000 * statistics.median(lat), "p99_ms": 1000 * lat[int(len(lat) * 0.99) - 1],
            "spread": [r["reserved"] for r in per_shard]}


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--shards", default="1,4,8,16")
    ap.add_argument("--workers", type=int, default=64, help="concurrent shoppers, split over 2 replicas")
    ap.add_argument("--seconds", type=float, default=10)
    args = ap.parse_args()

    await ensure_db()
    pools = [await db.create_pool(BENCH_DSN, size=args.workers // 2 + 2) for _ in range(2)]
    await db.migrate(pools[0])
    print(f"one hot SKU, {args.workers} concurrent shoppers on 2 replicas, {args.seconds:.0f} s per run\n")
    print(f"{'shards':>6} {'holds/s':>9} {'p50 ms':>8} {'p99 ms':>8}  gain")
    base = None
    for n in [int(x) for x in args.shards.split(",")]:
        r = await run(n, args.workers, args.seconds, pools)
        base = base or r["per_s"]
        print(f"{r['shards']:>6} {r['per_s']:>9.0f} {r['p50_ms']:>8.1f} {r['p99_ms']:>8.1f}  x{r['per_s'] / base:.2f}"
              f"   (units per shard: {min(r['spread'])}-{max(r['spread'])})")
    for p in pools:
        await p.close()
    print("\ncounters exact in every run (SKU reserved == successful holds)")


if __name__ == "__main__":
    asyncio.run(main())
