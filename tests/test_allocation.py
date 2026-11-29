import itertools
import random

from app.allocation import Infeasible, distance, greedy, solve

import pytest

# Worked example "Fewest shipments": W1 (10 km) has A,B; S7 (5 km) has C; W2 (40 km) has A,B,C.
NODES = {"W1": (10, 0), "S7": (5, 0), "W2": (40, 0)}
AVAIL = {("A", "W1"): 5, ("B", "W1"): 5, ("C", "S7"): 5, ("A", "W2"): 5, ("B", "W2"): 5, ("C", "W2"): 5}
LINES = [("A", 1), ("B", 1), ("C", 1)]


def test_worked_example_greedy_splits_but_solver_ships_once():
    g = greedy(LINES, NODES, AVAIL, (0, 0))
    assert g.shipments == 2  # W1 + S7: the wrong answer from the problem statement
    p = solve(LINES, NODES, AVAIL, (0, 0))
    assert p.shipments == 1 and {n for _, n, _ in p.assignments} == {"W2"}
    assert p.explanation["optimal"] is True
    rejected = {r["node_id"] for r in p.explanation["explanation"]["rejected_closer_nodes"]}
    assert rejected == {"W1", "S7"}


def test_tie_on_shipments_is_broken_by_distance():
    nodes = {"near": (1, 0), "far": (50, 0)}
    avail = {("A", "near"): 1, ("A", "far"): 1}
    p = solve([("A", 1)], nodes, avail, (0, 0))
    assert p.assignments == [("A", "near", 1)]


def test_safety_stock_limited_node_forces_another_node():
    # S7 has only 1 sellable A (3 on hand, safety 2): a request for 2 goes to W1 in ONE shipment,
    # not S7 + W1 (which greedy would do because S7 is nearest).
    nodes = {"S7": (0, 0), "W1": (10, 0)}
    avail = {("A", "S7"): 1, ("A", "W1"): 10}
    assert greedy([("A", 2)], nodes, avail, (0, 0)).shipments == 2
    p = solve([("A", 2)], nodes, avail, (0, 0))
    assert p.assignments == [("A", "W1", 2)]


def test_infeasible_is_reported():
    with pytest.raises(Infeasible):
        solve([("A", 99)], NODES, AVAIL, (0, 0))


def brute_force(lines, nodes, avail, ship_to):
    """Exact optimum by trying every node subset (only for tiny instances)."""
    best = None
    for k in range(1, len(nodes) + 1):
        for subset in itertools.combinations(sorted(nodes), k):
            if all(sum(avail.get((s, n), 0) for n in subset) >= q for s, q in lines):
                d = sum(distance(nodes[n], ship_to) for n in subset)
                # only count subsets where every node is actually needed (else a smaller k covers it)
                if best is None or (k, d) < best:
                    best = (k, d)
        if best:
            return best
    return None


def random_instance(rng, n_nodes=7, n_skus=5):
    nodes = {f"N{i}": (rng.uniform(0, 100), rng.uniform(0, 100)) for i in range(n_nodes)}
    skus = [f"S{i}" for i in range(n_skus)]
    avail = {}
    for n in nodes:
        for s in skus:
            if rng.random() < 0.4:
                avail[(s, n)] = rng.randint(1, 4)
    lines = [(s, rng.randint(1, 3)) for s in rng.sample(skus, rng.randint(1, 4))]
    return lines, nodes, avail, (rng.uniform(0, 100), rng.uniform(0, 100))


def test_matches_brute_force_and_never_loses_to_greedy():
    rng = random.Random(42)
    checked = 0
    for _ in range(400):
        lines, nodes, avail, ship = random_instance(rng)
        opt = brute_force(lines, nodes, avail, ship)
        if opt is None:
            continue
        p = solve(lines, nodes, avail, ship)
        g = greedy(lines, nodes, avail, ship)
        assert p.shipments == opt[0]
        assert abs(p.distance - opt[1]) < 1e-6
        assert (p.shipments, p.distance) <= (g.shipments, g.distance + 1e-9)
        # the plan is a real allocation: right quantities, never more than a node has
        for sku, qty in lines:
            assert sum(q for s, _, q in p.assignments if s == sku) == qty
        for (sku, n), have in avail.items():
            assert sum(q for s, nn, q in p.assignments if s == sku and nn == n) <= have
        checked += 1
    assert checked > 100


def test_budget_bounds_the_search_and_still_returns_a_valid_plan():
    rng = random.Random(1)
    lines, nodes, avail, ship = random_instance(rng, n_nodes=60, n_skus=12)
    while brute_force(lines[:1], nodes, avail, ship) is None:
        lines, nodes, avail, ship = random_instance(rng, n_nodes=60, n_skus=12)
    try:
        p = solve(lines, nodes, avail, ship, budget=5)
    except Infeasible:
        return
    assert p.explanation["expansions"] <= 5
    for sku, qty in lines:
        assert sum(q for s, _, q in p.assignments if s == sku) == qty
