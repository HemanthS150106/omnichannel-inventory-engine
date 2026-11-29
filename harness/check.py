"""Invariant checker. Reads Postgres and the payment mock's ledger directly and recomputes everything
from the raw rows (orders, allocations, reservation lines), not from the counters it is checking.

    python harness/check.py                 # invariants that must hold at ANY moment
    python harness/check.py --settled       # plus: nothing reserved, no saga open (run 6 min after load)
"""
import argparse
import os
import asyncio
import json
import sys
from collections import defaultdict
from pathlib import Path

import asyncpg
import httpx

OUT = Path(__file__).parent / "out"
DSN = os.getenv("HARNESS_DSN", "postgresql://app:app@localhost:5432/inventory")


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--settled", action="store_true")
    ap.add_argument("--payment", default=os.getenv("HARNESS_PAYMENT", "http://localhost:9000"))
    args = ap.parse_args()

    data = json.loads((OUT / "dataset.json").read_text())
    initial = defaultdict(int)
    node_init = {}
    for r in data["stock"]:
        initial[r["sku"]] += max(r["on_hand"] - r["safety_stock"], 0)
        node_init[(r["sku"], r["node_id"])] = (r["on_hand"], r["safety_stock"])

    conn = await asyncpg.connect(DSN)
    async with conn.transaction(isolation="repeatable_read", readonly=True):  # one consistent snapshot
        skus = {r["sku"]: r for r in await conn.fetch("SELECT * FROM sku_stock")}
        nodes = {(r["sku"], r["node_id"]): r for r in await conn.fetch("SELECT * FROM node_stock")}
        allocs = await conn.fetch(
            "SELECT a.*, o.state FROM order_allocations a JOIN orders o ON o.id = a.order_id")
        held = await conn.fetch(
            """SELECT l.sku, sum(l.qty)::int q FROM reservation_lines l JOIN reservations r ON r.id = l.reservation_id
               WHERE r.status IN ('ACTIVE', 'CHECKED_OUT') GROUP BY l.sku""")
        orders = await conn.fetch("SELECT id, state, amount, payment_key FROM orders")
        order_lines = await conn.fetch(
            """SELECT o.id, l.sku, l.qty FROM orders o JOIN reservation_lines l ON l.reservation_id = o.reservation_id
               WHERE o.state = 'CONFIRMED'""")
        open_res = await conn.fetchval(
            "SELECT count(*) FROM reservations WHERE status IN ('ACTIVE', 'CHECKED_OUT')")
    await conn.close()
    ledger = {r["key"]: r for r in httpx.get(f"{args.payment}/ledger", timeout=30).json()}

    errors = []
    sold_by_sku, alloc_by_node, alloc_by_order = defaultdict(int), defaultdict(int), defaultdict(int)
    for a in allocs:
        if a["state"] != "CONFIRMED":
            errors.append(f"allocation on non-confirmed order {a['order_id']}")
        sold_by_sku[a["sku"]] += a["qty"]
        alloc_by_node[(a["sku"], a["node_id"])] += a["qty"]
        alloc_by_order[(a["order_id"], a["sku"])] += a["qty"]
    held_by_sku = {r["sku"]: r["q"] for r in held}

    for sku, init in initial.items():
        s = skus[sku]
        available = s["sellable"] - s["reserved"] - s["sold"]
        if s["sellable"] != init:
            errors.append(f"{sku}: sellable changed {init} -> {s['sellable']}")
        if s["sold"] != sold_by_sku[sku]:
            errors.append(f"{sku}: sold counter {s['sold']} != allocations {sold_by_sku[sku]}")
        if s["reserved"] != held_by_sku.get(sku, 0):
            errors.append(f"{sku}: reserved counter {s['reserved']} != open holds {held_by_sku.get(sku, 0)}")
        if available < 0 or sold_by_sku[sku] + held_by_sku.get(sku, 0) + available != init:
            errors.append(f"{sku}: OVERSELL sold+reserved+available != initial ({init})")
        if args.settled and s["reserved"]:
            errors.append(f"{sku}: still {s['reserved']} reserved after settling")

    for key, (on_hand, safety) in node_init.items():
        n = nodes[key]
        if n["allocated"] != alloc_by_node[key]:
            errors.append(f"{key}: node allocated {n['allocated']} != allocations {alloc_by_node[key]}")
        if n["allocated"] > on_hand - safety:
            errors.append(f"{key}: BELOW SAFETY STOCK allocated {n['allocated']} > {on_hand}-{safety}")

    for r in order_lines:
        if alloc_by_order[(r["id"], r["sku"])] != r["qty"]:
            errors.append(f"order {r['id']} {r['sku']}: allocated {alloc_by_order[(r['id'], r['sku'])]} != {r['qty']}")

    # Money: confirmed <=> charged; released orders were never left charged.
    states = defaultdict(int)
    for o in orders:
        states[o["state"]] += 1
        rec = ledger.get(o["payment_key"])
        charged = rec is not None and rec["status"] == "CHARGED"
        if o["state"] == "CONFIRMED" and not (charged and rec["amount"] == o["amount"]):
            errors.append(f"order {o['id']} CONFIRMED but provider says {rec and rec['status']}")
        if o["state"] in ("PAYMENT_DECLINED", "PAYMENT_FAILED", "FAILED") and charged:
            errors.append(f"order {o['id']} {o['state']} but card is CHARGED (not refunded)")
    open_sagas = sum(states[s] for s in ("PAYMENT_PENDING", "PAYMENT_UNKNOWN", "PAID"))
    if args.settled and (open_sagas or open_res):
        errors.append(f"not settled: {open_sagas} open sagas, {open_res} open reservations")

    total = sum(initial.values())
    print(f"SKUs {len(initial)}, nodes rows {len(node_init)}, initial units {total}, "
          f"sold {sum(sold_by_sku.values())}, reserved {sum(s['reserved'] for s in skus.values())}")
    print("orders by state:", dict(sorted(states.items())))
    if errors:
        print(f"\nINVARIANTS BROKEN ({len(errors)}):")
        for e in errors[:50]:
            print("  -", e)
        sys.exit(1)
    print("ALL INVARIANTS HOLD" + (" (settled)" if args.settled else ""))


if __name__ == "__main__":
    asyncio.run(main())
