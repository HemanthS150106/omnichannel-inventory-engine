"""Flash-sale load: N concurrent checkouts through the load balancer, optional kill -9 of a replica
mid-run, then a replay of random idempotency keys that must return identical responses.

    python harness/load.py --n 5000 --concurrency 200 --kill app1 --kill-after 3

Behaves like real clients: --users accounts are registered and logged in first, and every request
is made by one of them (so many different users compete for the same stock). On a network error
(e.g. the replica it hit was killed) a client retries the SAME request with the SAME Idempotency-Key
and the SAME session. 10% of requests only reserve and then abandon the cart, so expiry is exercised.
"""
import argparse
import os
import asyncio
import json
import random
import subprocess
import time
from collections import Counter
from pathlib import Path

import asyncpg
import httpx

OUT = Path(__file__).parent / "out"
DSN = os.getenv("HARNESS_DSN", "postgresql://app:app@localhost:5432/inventory")


async def send(client, path, key, body, token=None, retries=8):
    delay = 0.3
    headers = {"Idempotency-Key": key} if key else {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    for attempt in range(retries):
        try:
            r = await client.post(path, json=body, headers=headers)
            if r.status_code in (502, 503, 504) or (r.status_code == 409 and r.json().get("error") == "REQUEST_IN_PROGRESS"):
                raise httpx.TransportError(f"retryable {r.status_code}")
            return r.status_code, r.json()
        except (httpx.TransportError, httpx.TimeoutException):
            await asyncio.sleep(delay)
            delay = min(delay * 2, 4)
    return -1, {"error": "CLIENT_GAVE_UP"}


async def make_users(client, run, n, concurrency):
    """Register + log in n users. Registration is retried like any write: a 409 USERNAME_TAKEN on a
    retry means the first attempt landed, so the client just logs in."""
    sem = asyncio.Semaphore(concurrency)
    password = f"pw-{run}-secret"

    async def one(i):
        creds = {"username": f"{run}-u{i}", "password": password}
        async with sem:
            code, body = await send(client, "/auth/register", None, creds)
            if code == 409 and body.get("error") == "USERNAME_TAKEN":
                code, body = await send(client, "/auth/login", None, creds)
        if code not in (200, 201):
            raise SystemExit(f"could not create user {creds['username']}: {code} {body}")
        return body["token"]

    return await asyncio.gather(*[one(i) for i in range(n)])


def make_requests(n, skus, rng, run, abandon, n_users):
    hot = skus[:10]  # flash sale: most demand on a few SKUs
    reqs = []
    for i in range(n):
        pool = hot if rng.random() < 0.6 else skus
        lines = [{"sku": s, "qty": rng.randint(1, 2)} for s in rng.sample(pool, rng.randint(1, 3))]
        ship = {"x": round(rng.uniform(0, 500), 1), "y": round(rng.uniform(0, 500), 1)}
        user = rng.randrange(n_users)
        if rng.random() < abandon:
            reqs.append(("/reservations", f"{run}-res-{i}", {"lines": lines}, user))
        else:
            reqs.append(("/checkout", f"{run}-chk-{i}", {"lines": lines, "ship_to": ship}, user))
    return reqs


def kill_later(target, after, restart_after):
    async def go():
        await asyncio.sleep(after)
        print(f"!! kill -9 {target}")
        try:
            subprocess.run(["docker", "compose", "kill", "-s", "SIGKILL", target], check=False)
        except FileNotFoundError:
            print("   (no docker CLI here - run the kill from the host, see harness/run.ps1)")
            return
        if restart_after:
            await asyncio.sleep(restart_after)
            print(f"!! restarting {target}")
            subprocess.run(["docker", "compose", "start", target], check=False)
    return asyncio.create_task(go())


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=os.getenv("HARNESS_BASE", "http://localhost:8080/api"))
    ap.add_argument("--n", type=int, default=5000)
    ap.add_argument("--concurrency", type=int, default=200)
    ap.add_argument("--replay", type=int, default=500)
    ap.add_argument("--abandon", type=float, default=0.10)
    ap.add_argument("--users", type=int, default=200, help="distinct logged-in shoppers")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--kill", default=None, help="compose service to kill -9 mid-run, e.g. app1")
    ap.add_argument("--kill-after", type=float, default=3.0)
    ap.add_argument("--restart-after", type=float, default=0.0, help="seconds after the kill; 0 = leave it dead")
    args = ap.parse_args()

    rng = random.Random(args.seed)
    run = f"run{int(time.time())}"
    dataset = json.loads((OUT / "dataset.json").read_text())
    skus = [s["sku"] for s in dataset["skus"]]
    reqs = make_requests(args.n, skus, rng, run, args.abandon, args.users)

    sem = asyncio.Semaphore(args.concurrency)
    results: dict[str, tuple] = {}
    limits = httpx.Limits(max_connections=args.concurrency, max_keepalive_connections=args.concurrency)
    async with httpx.AsyncClient(base_url=args.base, timeout=30, limits=limits) as client:
        t_users = time.perf_counter()
        tokens = await make_users(client, run, args.users, min(args.concurrency, 50))
        print(f"{args.users} users registered and logged in ({time.perf_counter() - t_users:.1f}s)")
        owner: dict[str, int] = {}

        async def one(path, key, body, user):
            owner[key] = user
            async with sem:
                results[key] = (path, body, *await send(client, path, key, body, tokens[user]))

        killer = kill_later(args.kill, args.kill_after, args.restart_after) if args.kill else None
        t0 = time.perf_counter()
        await asyncio.gather(*[one(*r) for r in reqs])
        elapsed = time.perf_counter() - t0
        if killer:
            await killer

        conn = await asyncpg.connect(DSN)
        orders_before = await conn.fetchval("SELECT count(*) FROM orders")

        # Replay: identical status and body, and no new orders.
        chk_keys = [k for k, v in results.items() if v[0] == "/checkout"]
        sample = rng.sample(chk_keys, min(args.replay, len(chk_keys)))
        mismatches = 0
        for key in sample:
            path, body, code, resp = results[key]
            code2, resp2 = await send(client, path, key, body, tokens[owner[key]])
            if (code2, resp2) != (code, resp):
                mismatches += 1
                if mismatches <= 5:
                    print(f"MISMATCH {key}: {code} -> {code2}")
        orders_after = await conn.fetchval("SELECT count(*) FROM orders")
        await conn.close()

    hist = Counter()
    for path, _, code, resp in results.values():
        hist[(path, code, resp.get("status") or resp.get("error"))] += 1
    print(f"\n{len(reqs)} requests in {elapsed:.1f}s ({len(reqs) / elapsed:.0f} req/s)")
    for (path, code, what), c in sorted(hist.items(), key=lambda x: (x[0][0], x[0][1])):
        print(f"  {path:14} {code:>4} {what:<22} {c}")
    per_user = Counter(owner[k] for k, v in results.items() if v[0] == "/checkout" and v[2] == 201)
    print(f"{len(per_user)} of {args.users} users got at least one confirmed order "
          f"(most by one user: {max(per_user.values(), default=0)})")
    print(f"replayed {len(sample)} keys: {mismatches} mismatches; orders {orders_before} -> {orders_after}")
    OUT.mkdir(exist_ok=True)
    (OUT / "results.json").write_text(json.dumps({k: list(v) for k, v in results.items()}))
    ok = mismatches == 0 and orders_before == orders_after and -1 not in {v[2] for v in results.values()}
    print("REPLAY OK" if ok else "REPLAY FAILED")
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    asyncio.run(main())
