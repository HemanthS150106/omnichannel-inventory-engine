"""Generate the flash-sale dataset and load it into the running system.

5 warehouses + 200 stores, 50 scarce SKUs, about 1,200 sellable units in total. Stores keep safety
stock that online orders may not use. Deterministic for a given --seed.

    python harness/datagen.py --seed 1 --base http://localhost:8080
"""
import argparse
import os
import json
import random
from pathlib import Path

import httpx

OUT = Path(__file__).parent / "out"


def generate(seed: int, n_skus: int = 50, target_units: int = 1200) -> dict:
    rng = random.Random(seed)
    warehouses = [{"id": f"W{i}", "kind": "WAREHOUSE", "x": x, "y": y}
                  for i, (x, y) in enumerate([(50, 50), (450, 60), (250, 250), (60, 440), (430, 430)], 1)]
    stores = [{"id": f"S{i:03d}", "kind": "STORE", "x": round(rng.uniform(0, 500), 1),
               "y": round(rng.uniform(0, 500), 1)} for i in range(1, 201)]
    skus = [{"sku": f"SKU{i:02d}", "price": rng.choice([1999, 2999, 4999, 7999])} for i in range(1, n_skus + 1)]
    stock = []
    per_sku = target_units // n_skus
    for s in skus:
        left = per_sku
        for w in rng.sample(warehouses, rng.randint(1, 3)):     # a few warehouses carry it
            q = min(left, rng.randint(3, 8))
            if q > 0:
                stock.append({"sku": s["sku"], "node_id": w["id"], "on_hand": q, "safety_stock": 0})
                left -= q
        for st in rng.sample(stores, 40):                       # many stores, 1-3 sellable each
            if left <= 0:
                break
            sellable = min(left, rng.randint(1, 3))
            safety = rng.randint(1, 2)
            stock.append({"sku": s["sku"], "node_id": st["id"], "on_hand": sellable + safety,
                          "safety_stock": safety})
            left -= sellable
    return {"nodes": warehouses + stores, "skus": skus, "stock": stock}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--base", default=os.getenv("HARNESS_BASE", "http://localhost:8080/api"))
    ap.add_argument("--admin-code", default=os.getenv("ADMIN_SIGNUP_CODE", "admin-dev-code"))
    args = ap.parse_args()
    data = generate(args.seed)
    OUT.mkdir(exist_ok=True)
    (OUT / "dataset.json").write_text(json.dumps(data))
    # Seeding is an admin action: create (or reuse) the harness's admin account first.
    creds = {"username": "harness-admin", "password": f"harness-{args.admin_code}"}
    r = httpx.post(f"{args.base}/auth/register", json={**creds, "role": "ADMIN", "admin_code": args.admin_code},
                   timeout=60)
    if r.status_code == 409:
        r = httpx.post(f"{args.base}/auth/login", json=creds, timeout=60)
    r.raise_for_status()
    token = r.json()["token"]
    r = httpx.post(f"{args.base}/admin/seed", json=data, timeout=60, headers={"Authorization": f"Bearer {token}"})
    r.raise_for_status()
    units = sum(max(s["on_hand"] - s["safety_stock"], 0) for s in data["stock"])
    print(f"seeded {len(data['nodes'])} nodes, {len(data['skus'])} SKUs, {units} sellable units "
          f"-> harness/out/dataset.json")


if __name__ == "__main__":
    main()
