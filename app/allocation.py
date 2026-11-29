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


def solve(lines, node_xy, avail, ship_to, budget: int = 20_000) -> Plan:
    return greedy(lines, node_xy, avail, ship_to)
