"""Choose fulfilment nodes for an order. Pure functions: no I/O, easy to test.

Objective (lexicographic): fewest shipments (distinct nodes), then shortest total distance.
"""
import math
from dataclasses import dataclass, field


@dataclass
class Plan:
    assignments: list[tuple[str, str, int]]  # (sku, node_id, qty)
    shipments: int
    distance: float
    method: str
    explanation: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "method": self.method,
            "shipments": self.shipments,
            "distance_km": round(self.distance, 3),
            "assignments": [{"sku": s, "node_id": n, "qty": q} for s, n, q in self.assignments],
            **self.explanation,
        }


class Infeasible(Exception):
    pass


def distance(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _score(assignments, node_xy, ship_to) -> tuple[int, float]:
    nodes = {n for _, n, _ in assignments}
    return len(nodes), sum(distance(node_xy[n], ship_to) for n in nodes)


def greedy(lines, node_xy, avail, ship_to) -> Plan:
    """Baseline: for each line, take from the nearest node with stock (splitting if needed)."""
    by_dist = sorted(node_xy, key=lambda n: (distance(node_xy[n], ship_to), n))
    left = dict(avail)
    out = []
    for sku, qty in lines:
        need = qty
        for n in by_dist:
            take = min(need, left.get((sku, n), 0))
            if take > 0:
                out.append((sku, n, take))
                left[(sku, n)] -= take
                need -= take
            if need == 0:
                break
        if need:
            raise Infeasible(f"not enough node stock for {sku}")
    shipments, dist = _score(out, node_xy, ship_to)
    return Plan(out, shipments, dist, "greedy_nearest")


def _assign(lines, nodes, avail, node_xy, ship_to):
    """Given a node set that covers every line, split each line over it, nearest node first."""
    order = sorted(nodes, key=lambda n: (distance(node_xy[n], ship_to), n))
    out = []
    for sku, qty in lines:
        need = qty
        for n in order:
            take = min(need, avail.get((sku, n), 0))
            if take > 0:
                out.append((sku, n, take))
                need -= take
            if need == 0:
                break
    return out


def branch_and_bound(lines, node_xy, avail, ship_to, budget: int = 20_000):
    """Search node sets for the lexicographic minimum (shipments, distance).

    * Start from the greedy plan as the incumbent, so we always have an answer.
    * Branch on the most constrained uncovered SKU (fewest nodes that still have it); each branch
      adds one node that stocks it, nearest first.
    * Prune when the partial set cannot beat the incumbent: one more node is needed, so
      (|S| + 1, dist(S) + nearest remaining candidate) must still be lexicographically better.
    * Stop after `budget` node expansions; then the best plan found so far is returned and the
      result says it is not proven optimal. Cost: O(budget) set evaluations, each O(lines).
    """
    dist = {n: distance(xy, ship_to) for n, xy in node_xy.items()}
    holders: dict[str, list[str]] = {}
    for (sku, n), q in avail.items():
        if q > 0:
            holders.setdefault(sku, []).append(n)
    for sku in holders:
        holders[sku].sort(key=lambda n: (dist[n], n))

    incumbent = greedy(lines, node_xy, avail, ship_to)
    best_set = frozenset(n for _, n, _ in incumbent.assignments)
    best = (incumbent.shipments, incumbent.distance)
    expansions = 0
    seen: set[frozenset] = set()
    exhausted = True

    def recurse(chosen: frozenset, need: dict[str, int], d: float):
        nonlocal best, best_set, expansions, exhausted
        uncovered = [s for s, q in need.items() if q > 0]
        if not uncovered:
            if (len(chosen), d) < best:
                best, best_set = (len(chosen), d), chosen
            return
        # Most constrained SKU: fewest candidate nodes outside the current set.
        sku = min(uncovered, key=lambda s: (len([n for n in holders.get(s, []) if n not in chosen]), s))
        cands = [n for n in holders.get(sku, []) if n not in chosen]
        if not cands:
            return
        if (len(chosen) + 1, d + dist[cands[0]]) >= best:
            return  # even the cheapest extension cannot win
        for n in cands:
            if expansions >= budget:
                exhausted = False
                return
            nxt = chosen | {n}
            if nxt in seen:
                continue
            seen.add(nxt)
            expansions += 1
            if (len(nxt), d + dist[n]) >= best:
                break  # candidates are sorted by distance: the rest are no better at this depth
            recurse(nxt, {s: q - avail.get((s, n), 0) for s, q in need.items()}, d + dist[n])

    recurse(frozenset(), {s: q for s, q in lines}, 0.0)
    assignments = _assign(lines, best_set, avail, node_xy, ship_to)
    shipments, total = _score(assignments, node_xy, ship_to)
    return Plan(assignments, shipments, total, "branch_and_bound",
                {"optimal": exhausted, "expansions": expansions,
                 "greedy_baseline": {"shipments": incumbent.shipments,
                                     "distance_km": round(incumbent.distance, 3)}}), incumbent


def explain(plan: Plan, greedy_plan: Plan, lines, node_xy, avail, ship_to) -> dict:
    """'Why this node': per chosen node what it ships; per nearer node, why it was not used."""
    dist = {n: distance(xy, ship_to) for n, xy in node_xy.items()}
    chosen = {n for _, n, _ in plan.assignments}
    far = max((dist[n] for n in chosen), default=0.0)
    needed = {s for s, _ in lines}
    nodes = []
    for n in sorted(chosen, key=lambda n: (dist[n], n)):
        ships = [{"sku": s, "qty": q} for s, nn, q in plan.assignments if nn == n]
        nodes.append({"node_id": n, "distance_km": round(dist[n], 3), "ships": ships,
                      "reason": f"covers {len(ships)} of {len(lines)} line(s)"})
    # Locations that could ship the whole order on their own, nearest first.
    full = sorted((n for n in node_xy if all(avail.get((s, n), 0) >= q for s, q in lines)),
                  key=lambda n: (dist[n], n))
    rejected = []
    for n in sorted(node_xy, key=lambda n: (dist[n], n)):
        if n in chosen or dist[n] >= far:
            continue
        has = sorted(s for s in needed if avail.get((s, n), 0) > 0)
        if has:
            missing = sorted(needed - {s for s in has if avail[(s, n)] >= dict(lines)[s]})
            why = (f"closer, but does not have enough {', '.join(missing)}, so using it means an extra shipment"
                   if missing else "closer, but no plan using it has fewer shipments or less distance")
            rejected.append({"node_id": n, "distance_km": round(dist[n], 3), "has": has, "reason": why})
    if plan.shipments == 1 and full:
        n = next(iter(chosen))
        if len(full) == 1:
            summary = f"{n} is the only location that has enough of every item, so the whole order ships from it."
        else:
            others = ", ".join(f"{m} ({round(dist[m], 1)} km)" for m in full if m != n)
            summary = (f"{len(full)} locations have enough of every item; {n} is the nearest "
                       f"({round(dist[n], 1)} km), ahead of {others}.")
    else:
        summary = (f"No single location has enough of everything, so the order is split into {plan.shipments} shipments: "
                   f"the fewest possible, then the shortest total distance.")
    return {"summary": summary, "single_location_candidates": [
                {"node_id": m, "distance_km": round(dist[m], 3)} for m in full],
            "nodes": nodes, "rejected_closer_nodes": rejected,
            "vs_greedy": {"greedy_shipments": greedy_plan.shipments, "chosen_shipments": plan.shipments,
                          "greedy_distance_km": round(greedy_plan.distance, 3),
                          "chosen_distance_km": round(plan.distance, 3)}}


def solve(lines, node_xy, avail, ship_to, budget: int = 20_000) -> Plan:
    for sku, qty in lines:
        if sum(q for (s, _), q in avail.items() if s == sku) < qty:
            raise Infeasible(f"not enough node stock for {sku}")
    plan, greedy_plan = branch_and_bound(lines, node_xy, avail, ship_to, budget)
    plan.explanation["explanation"] = explain(plan, greedy_plan, lines, node_xy, avail, ship_to)
    return plan
