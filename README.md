# Omnichannel Inventory Reservation & Allocation Engine (Aptos P1)

Reserves, pays for and allocates every order across 5 warehouses and 200 stores. It runs on two replicas,
never oversells, survives `kill -9` mid-checkout, and ships orders in as few shipments as possible.

- **Design (1–2 pages):** [DESIGN.md](DESIGN.md)
- **Architecture and diagrams:** [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- **Harness:** [harness/README.md](harness/README.md)

## Run it

Requires Docker (Docker Desktop on Windows/macOS).

```powershell
docker compose up -d --build
```

This starts Postgres, the payment mock, `app1`, `app2` and nginx on **http://localhost:8080**. nginx serves the
React shop on `/` and load-balances the API under `/api/` across both replicas. A fresh database is loaded with
the demo shop at the problem's scale: **5 warehouses, 200 store backrooms (20 in each of 10 cities), 50 scarce
products, about 1,000 sellable units**, with stores keeping safety stock (`harness/make_demo_shop.py`).

### Using the shop

1. Open **http://localhost:8080** and **create an account**. Pick *Shopper*, or *Admin* with the admin sign-up
   code (`ADMIN_SIGNUP_CODE`, `admin-dev-code` in `docker-compose.yml`).
2. **Several accounts on one laptop:** every account you log in to is remembered on this device, and each
   browser tab uses its own. Open a new tab and pick "Continue as …" or log in as someone else, or use the
   account menu (top right) to switch the current tab. Alice, Bob and an admin can be open side by side.

| Page | Who | What it does |
|---|---|---|
| **Shop** | shopper | 50 products with live stock (`12 left`, `Sold out`), search and categories. Stock is shared by all shoppers: *Add to cart* takes it at once, so everyone else sees it go down within 2 s. |
| **Cart** | shopper | Change quantities, choose a delivery city, place the order. Shows how long the items stay held. |
| **My orders** / order page | shopper | Status of each order and its **packages** (e.g. "Package 1 of 2 from North warehouse: 4× Wool overcoat"). An order whose payment is unknown shows "Confirming payment" and settles on its own. |
| **Orders** | admin | Every customer's orders and **which warehouse or store ships each part**, how far away, and why (click a row). |
| **Products** | admin | Availability per product (sellable, in carts, sold, counter shards); click one to see every location that stocks it. |
| **Locations** | admin | The 5 warehouses and 200 stores, searchable; click one to see its stock (on hand, safety, shipped, free). |
| **Demo data** | admin | Reset to the demo shop, with a list of scenarios to try. |

**Cart holds and rollback.** A cart holds its stock for 5 minutes from the shopper's **last activity**
(`RESERVATION_TTL_SECONDS`). Changing the cart, or using the page, restarts the timer. If the shopper goes
idle for 5 minutes, the server releases the cart and the stock is back on sale for everyone. Removing an item
returns it at once.

**Which warehouse ships an order.** Fewest shipments first, then shortest distance:
- if one location has enough of every item, the order ships from it alone (shoes + bottle + yoga mat to Lakeside
  ship from the Central warehouse, the only place with all three, though nearer locations have some of them);
- if several locations have everything, the nearest wins (shoes + bottle to Westbrook: West warehouse, not Central);
- if none has enough of everything, the order is split into as few packages as possible, then the shortest total
  distance. A single line can be split: **5 wool overcoats, with 4 at the North warehouse and 1 at the East
  warehouse, ship as 2 packages (4 + 1)**;
- store safety stock is never used: a Lakeside store with 3 pairs of shoes and safety 2 can sell only 1.

### Frontend development

```powershell
cd frontend; npm install; npm run dev     # http://localhost:5173, proxies /api to the running stack
```

### API

Served under `/api` through nginx (or directly on a replica at `localhost:8081` / `8082` without the prefix).
Booking endpoints need `Authorization: Bearer <token>` from register or login. `/reservations` and
`/checkout` also need an `Idempotency-Key`, scoped per user.

| Method | Path | Notes |
|---|---|---|
| POST | `/auth/register` | `{"username","password","role":"USER"\|"ADMIN","admin_code"}` → 201 with a session `token`. 409 name taken, 403 wrong admin code |
| POST | `/auth/login` | → 200 with `token` (valid 24 h, `SESSION_TTL_SECONDS`) and `role`. 401 on a wrong name or password |
| POST | `/auth/logout` · GET `/me` | end this session · who am I |
| GET | `/stock` | **public**: per product `available`, `reserved` (in carts), `sold`, `shards` |
| GET | `/areas` | **public**: delivery cities with map coordinates |
| GET | `/cart` | my cart: items, total, `seconds_left` (from the database clock) |
| PUT | `/cart/items/{sku}` | `{"qty": 3}` sets the quantity (0 removes). Absolute, so repeating it changes nothing. 409 if not enough stock |
| POST | `/cart/touch` | activity ping: keep my cart for another 5 minutes |
| DELETE | `/cart` | empty my cart (stock returned at once) |
| POST | `/checkout` | `{"reservation_id": <cart_id>, "ship_to": {"x","y"}}` or `{"lines": […]}`. 201 CONFIRMED · 402 declined/failed · 202 PAYMENT_UNKNOWN · 409 OUT_OF_STOCK · 410 cart expired |
| GET | `/orders`, `/orders/{id}` | my orders (another user's order is 404) |
| POST | `/reservations` | `{"lines":[…]}`: a one-off hold (used by the harness) |
| GET | `/admin/orders` | admin: every order with customer, items, ship-from locations, distances and the reason |
| GET | `/admin/inventory` | admin: every warehouse/store with its stock per product |
| POST | `/admin/demo`, `/admin/seed` | admin: reset to the demo shop, or load a dataset (keeps accounts) |

```powershell
$t = (curl.exe -s -X POST localhost:8080/api/auth/register -H "Content-Type: application/json" -d '{\"username\":\"carol\",\"password\":\"correct-horse\"}' | ConvertFrom-Json).token
curl.exe -s -X PUT localhost:8080/api/cart/items/FW-001 -H "Content-Type: application/json" -H "Authorization: Bearer $t" -d '{\"qty\":2}'
```

## Tests

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements-dev.txt
docker compose up -d postgres
.venv\Scripts\python -m pytest -q
```

There are 112 test runs: every database test runs twice, with one stock counter per SKU and with 8 shards. All run against real Postgres in a separate `inventory_test` database. They target the risky parts:

- **Oversell:** the last-unit race across two connection pools, and 200 concurrent multi-SKU carts.
- **Idempotency:** 10 concurrent replays, error replay, key reuse with a different body, a crash midway.
- **Saga:** decline undo, timeout keeps the hold, two checkouts of the same reservation, safety stock.
- **Recovery:** a crash after payment, a crash mid-charge (provider did and did not see it), unknown→charged
  and unknown→not charged, a provider that stays unreachable, a stale replica after takeover, two recovery loops at once.
- **Allocation:** the worked examples, brute-force optimality on 400 random instances, the search budget.
- **Accounts (through the real HTTP API):** two users racing for the last unit, a 30-user flash sale on 21 units
  (exactly 21 confirmed), the same idempotency key from two users (two orders, no leaked response), a user
  trying to read or check out another user's hold or order (404), logout, expired sessions, a session issued on
  one replica accepted by the other, and only token hashes stored.
- **Sharded counters and splitting:** 130 shoppers on a 100-unit SKU over 8 shards (exactly 100 held), 300
  mixed-size carts near sell-out (no deadlock, no drift), an order bigger than any shard, expiry returning units
  to the shards they came from, the last-unit race on a sharded table, and 4 + 1 shipping as 2 packages. After
  each, every shard's counters must equal what reservations recorded on it.
- **Cart and roles:** adding to a cart lowers stock for everyone at once; quantities are absolute (repeats are
  no-ops); an idle cart rolls back and activity keeps it; an expired-but-unswept cart is released exactly once;
  20 shoppers racing for one unit (one wins); one user's two tabs never drift; checking out a cart; admin
  sign-up needs the code and shoppers get 403 on admin pages; the admin view ships A+B+C from W2 (the only
  location with everything) and A+B from W1 or W2 by distance.

## Harness (live system, chaos)

```powershell
.\harness\run.ps1        # seed → 200 users log in → 5,000 checkouts with app1 kill -9'd → check → wait 6 min → check --settled → bench
```

Or step by step from the host (`python harness/datagen.py`, `load.py`, `check.py`, `alloc_bench.py`).

Last run:

| Check | Result |
|---|---|
| 200 logged-in users, 5,000 requests, 50 SKUs over 300 counter shards, 1,200 units, `app1` killed 5 s into the checkouts | all invariants hold, 0 oversell, every shard's counters match its recorded holds |
| Ownership | every order belongs to the same user as its reservation; 188 distinct users have orders |
| 500 replayed idempotency keys (each with its owner's session) | 0 mismatches, order count unchanged (512) |
| 6 minutes after the run | 0 reserved, 0 open sagas (417 confirmed, 1,090 units sold) |
| Split-shipment rate on 1,000 orders | greedy 97.5% → **59.3%** (all proven optimal) |

### Hot SKU: sharded counters (Level 3)

```powershell
docker compose run --rm harness python harness/hot_sku_bench.py
```

One flash-sale SKU, 64 concurrent shoppers on two replicas, the real reservation transaction (idempotency row,
reservation, hold, lines), 10 s per setting:

| shards per SKU | holds/s | p50 | p99 | gain |
|---|---|---|---|---|
| 1 (one row) | 139 | 11 ms | 3,838 ms | ×1.00 |
| 4 | 403 | 28 ms | 1,827 ms | ×2.90 |
| **8 (default, `STOCK_SHARDS`)** | **445** | 65 ms | 1,490 ms | **×3.20** |
| 16 | 470 | 117 ms | 465 ms | ×3.38 |

The counters were exact in every run (the SKU's reserved total equals the number of successful holds). Absolute
numbers are from Docker Desktop on a laptop; the ratio is the point.

## Known limits

- **Throughput measured from the Windows host is capped by Docker Desktop's port forwarding**, at about 40–75 req/s
  even for `/health`, against about 600 req/s inside the network. `run.ps1` therefore runs the load inside the
  compose network (`harness` service), where 5,000 checkouts take about 40 s with one replica killed.
- Shards are sized once when data is loaded and never rebalanced; near sell-out, an order bigger than any one
  shard takes the slower all-shards path.
- One uvicorn process per replica, a single Postgres (no HA), node stock static after seeding (no POS feed).
- The payment mock keeps its ledger in memory. Restarting it mid-run loses the money check (not the stock check).
- The admin sign-up code is a shared secret in `docker-compose.yml`; there is no admin invitation flow.
- Delivery addresses are a few named areas with map coordinates, not real geocoding.
- A shopper who keeps the tab active keeps their cart held indefinitely (activity is the hold), and there is no
  per-user purchase cap, so one account can hold as much of a flash-sale SKU as is free.
- Accounts are minimal: username and password only. No email verification, password reset, login rate
  limiting or lockout, and expired session rows are not cleaned up.

## With another week

1. Rebalance shards as a SKU sells down, and measure sharding end to end through HTTP on the flash-sale set.
2. Live node-stock updates from stores (POS sales, transfers) feeding `node_stock` and `sellable`.
3. Re-plan allocation when a store cancels a pick, and add backorder/split-line policies.
4. Postgres HA (Patroni or a managed service), and a metrics dashboard (sagas by state, unknown age, lock waits).
5. Expire old idempotency keys and sessions, replace the shared admin sign-up code with invitations, and
   rate-limit logins.
6. Per-user purchase limits for flash sales (lock the user's row, count their active holds of that SKU), so one
   account cannot hoard stock.
