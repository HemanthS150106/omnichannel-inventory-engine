"""Split-shipment benchmark: greedy (nearest node per line) vs the branch-and-bound allocator on the
same order set, using the generated dataset's node stock. Prints the greedy baseline first.

    python harness/alloc_bench.py --orders 1000
"""
import argparse
import json
import random
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.allocation import Infeasible, greedy, solve  # noqa: E402

OUT = Path(__file__).parent / "out"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--orders", type=int, default=1000)
    ap.add_argument("--seed", type=int, default=3)
    ap.add_argument("--budget", type=int, default=20_000)
    args = ap.parse_args()

    data = json.loads((OUT / "dataset.json").read_text())
    node_xy = {n["id"]: (n["x"], n["y"]) for n in data["nodes"]}
    avail = {(r["sku"], r["node_id"]): r["on_hand"] - r["safety_stock"]
             for r in data["stock"] if r["on_hand"] > r["safety_stock"]}
    skus = sorted({s for s, _ in avail})
    rng = random.Random(args.seed)

    n = g_split = b_split = g_ship = b_ship = optimal = 0
    times = []
    while n < args.orders:
        lines = [(s, rng.randint(1, 2)) for s in rng.sample(skus, rng.randint(2, 4))]
        ship = (rng.uniform(0, 500), rng.uniform(0, 500))
        try:
            g = greedy(lines, node_xy, avail, ship)
            t = time.perf_counter()
            b = solve(lines, node_xy, avail, ship, args.budget)
            times.append((time.perf_counter() - t) * 1000)
        except Infeasible:
            continue
        n += 1
        g_split += g.shipments > 1
        b_split += b.shipments > 1
        g_ship += g.shipments
        b_ship += b.shipments
        optimal += b.explanation["optimal"]
        assert (b.shipments, b.distance) <= (g.shipments, g.distance + 1e-9)

    times.sort()
    print(f"orders: {n}")
    print(f"GREEDY BASELINE  split-shipment rate {g_split / n:.1%}  avg shipments {g_ship / n:.2f}")
    print(f"BRANCH-AND-BOUND split-shipment rate {b_split / n:.1%}  avg shipments {b_ship / n:.2f}")
    print(f"proven optimal {optimal}/{n}; solve time p50 {statistics.median(times):.2f} ms, "
          f"p99 {times[int(0.99 * (n - 1))]:.2f} ms, max {times[-1]:.2f} ms (budget {args.budget})")
    print("STRICTLY BELOW BASELINE" if b_split < g_split else "NOT BELOW BASELINE")


if __name__ == "__main__":
    main()
