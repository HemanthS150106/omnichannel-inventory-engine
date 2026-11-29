"""Generate the demo shop (app/demo_data.json) at the problem's scale: 5 warehouses, 200 store
backrooms, 50 scarce SKUs with about 1,200 sellable units, stores keeping safety stock.

It is deterministic (fixed seed), and a few products are placed on purpose so the worked examples
can be tried in the shop:
  * "Limited-edition rain jacket": 1 unit in the whole network (last-unit race).
  * "Wool overcoat": 4 at the North warehouse, 1 at the East warehouse, nowhere else. Ordering 5
    ships as 2 packages.
  * "Trail running shoes" + "Insulated water bottle" + "Yoga mat": only the Central warehouse
    stocks all three, while nearer locations each have only some of them (fewest shipments).

    python harness/make_demo_shop.py
"""
import json
import random
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "app" / "demo_data.json"

CITIES = [  # name, x, y (km on one map)
    ("Northport", 120, 520), ("Riverton", 300, 480), ("Eastmere", 520, 450), ("Lakeside", 80, 300),
    ("Central City", 300, 300), ("Hillcrest", 500, 280), ("Westbrook", 60, 90), ("Southvale", 260, 80),
    ("Bayview", 470, 100), ("Pinehurst", 380, 180),
]
WAREHOUSES = [
    ("W1", "North warehouse", 200, 480), ("W2", "East warehouse", 500, 360),
    ("W3", "Central warehouse", 300, 260), ("W4", "West warehouse", 90, 180),
    ("W5", "South warehouse", 360, 90),
]
PRODUCTS = [  # sku, name, category, price (minor units)
    ("FW-001", "Trail running shoes", "Footwear", 4999), ("FW-002", "Leather ankle boots", "Footwear", 8999),
    ("FW-003", "Canvas sneakers", "Footwear", 3499), ("FW-004", "Suede loafers", "Footwear", 6999),
    ("FW-005", "Hiking sandals", "Footwear", 3999), ("FW-006", "Rain boots", "Footwear", 4499),
    ("FW-007", "Court trainers", "Footwear", 5999),
    ("OW-001", "Limited-edition rain jacket", "Outerwear", 14999), ("OW-002", "Wool overcoat", "Outerwear", 19999),
    ("OW-003", "Puffer jacket", "Outerwear", 12999), ("OW-004", "Denim jacket", "Outerwear", 7999),
    ("OW-005", "Fleece zip-up", "Outerwear", 4999), ("OW-006", "Trench coat", "Outerwear", 16999),
    ("OW-007", "Windbreaker", "Outerwear", 5999),
    ("TP-001", "Organic cotton tee", "Tops", 1999), ("TP-002", "Linen shirt", "Tops", 3999),
    ("TP-003", "Merino crew sweater", "Tops", 6999), ("TP-004", "Striped breton top", "Tops", 2999),
    ("TP-005", "Oxford shirt", "Tops", 4499), ("TP-006", "Hooded sweatshirt", "Tops", 4999),
    ("TP-007", "Cable-knit cardigan", "Tops", 7499), ("TP-008", "Silk blouse", "Tops", 8999),
    ("BT-001", "Slim selvedge jeans", "Bottoms", 6999), ("BT-002", "Chino trousers", "Bottoms", 4999),
    ("BT-003", "Pleated midi skirt", "Bottoms", 5499), ("BT-004", "Cargo shorts", "Bottoms", 3499),
    ("BT-005", "Wide-leg trousers", "Bottoms", 5999), ("BT-006", "Corduroy pants", "Bottoms", 5499),
    ("SP-001", "Yoga mat", "Sports", 2999), ("SP-002", "Running tights", "Sports", 3999),
    ("SP-003", "Insulated water bottle", "Sports", 1999), ("SP-004", "Training shorts", "Sports", 2499),
    ("SP-005", "Sports bra", "Sports", 2999), ("SP-006", "Rechargeable headlamp", "Sports", 2499),
    ("SP-007", "Camping stove", "Sports", 8999),
    ("AC-001", "Wool beanie", "Accessories", 1499), ("AC-002", "Leather belt", "Accessories", 2999),
    ("AC-003", "Aviator sunglasses", "Accessories", 7999), ("AC-004", "Cashmere scarf", "Accessories", 8999),
    ("AC-005", "Canvas cap", "Accessories", 1799), ("AC-006", "Steel watch", "Accessories", 15999),
    ("AC-007", "Touchscreen gloves", "Accessories", 1999),
    ("BG-001", "Leather backpack", "Bags", 12999), ("BG-002", "Canvas tote", "Bags", 2499),
    ("BG-003", "Weekender duffel", "Bags", 9999), ("BG-004", "Crossbody bag", "Bags", 6999),
    ("BG-005", "Laptop sleeve", "Bags", 3499), ("BG-006", "Hip pack", "Bags", 2999),
    ("BG-007", "Roll-top daypack", "Bags", 7999), ("BG-008", "Travel wallet", "Bags", 2499),
]
SPECIAL = {"OW-001", "OW-002", "FW-001", "SP-003", "SP-001"}


def generate(seed: int = 2027) -> dict:
    rng = random.Random(seed)
    nodes = [{"id": i, "kind": "WAREHOUSE", "name": n, "x": x, "y": y} for i, n, x, y in WAREHOUSES]
    stores = []
    for ci, (city, cx, cy) in enumerate(CITIES):
        for k in range(20):
            sid = f"S{ci * 20 + k + 1:03d}"
            stores.append({"id": sid, "kind": "STORE", "name": f"{city} store {k + 1}",
                           "x": round(cx + rng.uniform(-12, 12), 1), "y": round(cy + rng.uniform(-12, 12), 1)})
    nodes += stores

    stock = []
    for sku, *_ in PRODUCTS:
        if sku in SPECIAL:
            continue
        for w in rng.sample([w[0] for w in WAREHOUSES], rng.randint(2, 3)):
            stock.append({"sku": sku, "node_id": w, "on_hand": rng.randint(3, 8), "safety_stock": 0})
        for st in rng.sample(stores, rng.randint(4, 10)):
            safety = rng.randint(1, 2)
            stock.append({"sku": sku, "node_id": st["id"], "on_hand": safety + rng.randint(0, 2),
                          "safety_stock": safety})

    def put(sku, node, on_hand, safety=0):
        stock.append({"sku": sku, "node_id": node, "on_hand": on_hand, "safety_stock": safety})

    put("OW-001", "W3", 1)                                   # the last unit
    put("OW-002", "W1", 4)                                   # 4 + 1: an order of 5 ships as 2 packages
    put("OW-002", "W2", 1)
    for sku in ("FW-001", "SP-003", "SP-001"):               # only W3 has all three ...
        put(sku, "W3", 10)
    put("FW-001", "W4", 8)                                   # ... nearer nodes have only some of them
    put("SP-003", "W4", 8)
    put("SP-001", "W5", 8)
    put("FW-001", "S061", 3, 2)                              # a Lakeside store: 3 on hand, safety 2
    put("SP-001", "S062", 6, 1)
    put("SP-003", "S081", 6, 1)                              # Central City store

    skus = [{"sku": s, "name": n, "category": c, "price": p} for s, n, c, p in PRODUCTS]
    areas = [{"id": c.lower().replace(" ", "-"), "name": c, "x": x, "y": y} for c, x, y in CITIES]
    return {"nodes": nodes, "skus": skus, "stock": stock, "areas": areas}


if __name__ == "__main__":
    data = generate()
    OUT.write_text(json.dumps(data, indent=1))
    units = sum(max(r["on_hand"] - r["safety_stock"], 0) for r in data["stock"])
    wh = sum(1 for n in data["nodes"] if n["kind"] == "WAREHOUSE")
    print(f"{wh} warehouses, {len(data['nodes']) - wh} stores, {len(data['skus'])} SKUs, "
          f"{units} sellable units, {len(data['areas'])} delivery areas -> {OUT}")
