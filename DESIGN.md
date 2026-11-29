# Design — Omnichannel Inventory Reservation & Allocation (P1)

Diagrams (component, ER, state machines, sequences) are in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).
They match what was built.

## 1. The hard core

1. **Zero oversell on two replicas without a global lock.**
2. **Payment timeout is a third outcome**, not success or failure.
3. **Allocation is set-cover-like**: nearest-node-per-line splits shipments.
4. **Saga recovery after `kill -9`**: what is persisted, and who resumes it.

## 2. Assumptions

- One Postgres instance is the source of truth. App replicas are stateless and interchangeable.
- Time means the **database clock** (`now()`). Replicas never compare their own clocks.
- Reservations hold stock in a **per-SKU online pool**, not at a node. Nodes are picked after payment,
  when the whole basket and destination are known. `sellable = Σ(on_hand − safety_stock)` over nodes, so a
  reserved quantity can always be covered by some set of nodes.
- Distance = straight-line km between a node and the ship-to point. It is good enough to rank plans.
- The payment provider is idempotent by key and supports **void by key** ("if you have not charged
  this key, never charge it"). Most real providers offer an equivalent (cancel/void an authorisation).
- Money is integer minor units.

## 3. Components

`nginx` serves the React shop (shoppers and admins) and round-robins `/api` to `app1` and `app2` (FastAPI +
asyncpg, one process each). Each replica serves the API and runs two background loops: the **expiry sweeper** and the **saga recovery loop**. Both loops run on
both replicas at once and coordinate only through Postgres (`FOR UPDATE SKIP LOCKED`, leases). The
payment provider is a mock in `harness/`. Everything starts with `docker compose up`.

## 4. Data model (abridged)

| Table | Key columns | Guard |
|---|---|---|
| `sku_catalog` / `sku_shard` | sku, price, sellable / (sku, shard), sellable, reserved, sold | `CHECK (reserved + sold <= sellable)` per shard |
| `reservation_shards` | (reservation, sku, shard), qty | which shard each hold took |
| `node_stock` | (sku, node), on_hand, safety_stock, allocated | `CHECK (allocated <= on_hand - safety_stock)` |
| `reservations` / `reservation_lines` | status, expires_at / sku, qty | status CAS |
| `orders` | state, payment_key, lease_owner, lease_until, next_attempt_at, explanation | `reservation_id UNIQUE` |
| `order_allocations` | (order, sku, node), qty | FK to node_stock |
| `idempotency_keys` | (scope, key), request_hash, status, response | PK |
| `saga_log` | every transition, with the replica that made it | append-only audit |
| `users` / `sessions` | username, PBKDF2 hash / SHA-256 of token, expires_at | `reservations.user_id`, `orders.user_id` FK |

The two `CHECK`s mean that even a code bug cannot **commit** an oversell or touch safety stock.

## 5. Consistency model

- **Oversell.** A hold is a conditional `UPDATE sku_shard SET reserved = reserved + q WHERE … AND
  sellable − reserved − sold >= q` on **one shard row of that SKU**, and a cart's SKUs are locked in sorted order,
  so there are no deadlocks. Carts for different SKUs never wait on each other. That is the "no global lock"
  answer. Reads are plain `READ COMMITTED`. Correctness rests on the conditional update and the per-shard
  `CHECK`, not on isolation level: a SKU's total is the sum of shards that each never oversell.
- **Hot SKUs (Level 3): sharded counters.** A SKU's sellable units are split over up to 8 shard rows
  (`STOCK_SHARDS`, at least 4 units per shard, so the last unit stays one row). A hold first takes any shard with
  enough stock that is not locked right now (`FOR UPDATE SKIP LOCKED`, random order). If all are busy, it queues
  on **one** random shard. Only when no single shard has enough (the SKU is nearly sold out) does it lock all of
  the SKU's shards, in shard order, and take from several. `reservation_shards` records which shards a hold
  took, so release and sale change exactly those. One subtlety: Postgres keeps a row lock when an `UPDATE`
  waits for a row that then no longer matches. Kept, that stray lock deadlocked shoppers in testing, so each
  opportunistic attempt runs in a savepoint that is rolled back when it takes nothing.
  **Measured** (`harness/hot_sku_bench.py`, one SKU, 64 shoppers on two replicas): 139 holds/s with one row,
  **445 holds/s with 8 shards (×3.2)**, p99 3.8 s → 1.5 s; full table in the README. The gain is shoppers no
  longer queueing on one row lock for the length of each other's transactions. The cost: availability is a sum
  over shards, and an order bigger than any one shard takes the slower path. Every test runs with 1 and 8 shards.
- **Expiry.** The sweeper flips `ACTIVE` holds past `expires_at` to `EXPIRED` and returns stock in the
  same transaction. Checkout flips `ACTIVE → CHECKED_OUT` only if not expired. Both are compare-and-set on
  `status = 'ACTIVE'`, so exactly one wins.
- **Saga.** `PAYMENT_PENDING → PAID → CONFIRMED`, with the failure exits `PAYMENT_DECLINED`,
  `PAYMENT_UNKNOWN → PAYMENT_FAILED`, `FAILED`. Every transition is `UPDATE … WHERE state = old AND
  lease_owner = me`, so a step cannot apply twice and a replica that lost its lease cannot act.
  **Allocate and confirm share one transaction**: reserved→sold, node `allocated += q`, allocation rows,
  reservation `CONSUMED`, order `CONFIRMED`, idempotency response. There is no half-allocated state to undo.
- **Undo is exact.** A decline or not-charged result releases exactly that reservation's lines, in the same
  transaction as the state change. Release is itself a CAS (`CHECKED_OUT → RELEASED`), so it is safe to repeat.
- **Idempotency.** The key row is inserted **inside** the transaction that does the work. A concurrent
  replay's `INSERT` blocks on the unique index until the first commits, then reads the stored response. If
  the first crashes, its key rolls back with the work. Checkout can't hold a transaction over a payment
  call, so its key commits as `IN_PROGRESS` together with the order row, and the saga (or recovery) writes
  the final response. A replay with a different body gets 422.

**Users.** Shoppers register and log in (`/auth/*`) and book with a bearer token. Stock stays a shared pool
that knows nothing about users, so many users competing for one unit is exactly the shard race above,
and the oversell guarantees do not change. What users add:
- **Ownership.** Every reservation and order carries `user_id`. Reading or checking out someone else's
  booking returns 404, not 403, so ids reveal nothing. Checkout of a reservation is a CAS that also matches
  `user_id`.
- **Idempotency scope is per user** (`checkout:<user>`). Without that, two users who happened to send the
  same key would collide, and the second would be handed the first user's stored order.
- **Sessions live in Postgres** (only a hash of the token), so any replica accepts them. Killing the
  replica that logged a user in does not log them out. Password hashing (PBKDF2, 200k rounds) runs off the
  event loop so it never stalls checkouts.
- Stock levels (`/stock`) stay public.
- **Roles.** `users.role` is `USER` or `ADMIN`. Admin sign-up needs a deployment secret
  (`ADMIN_SIGNUP_CODE`). Admin endpoints (all orders with their ship-from locations, per-node inventory,
  data reset) return 403 to shoppers.

**Cart = a hold that follows activity.** A cart is a reservation the shopper keeps editing
(`is_cart`, one live cart per user by a partial unique index). `PUT /cart/items/{sku} {qty}` sets an
absolute quantity and holds or returns only the difference, with the same conditional shard update, so
other shoppers see availability drop immediately. Every change, and an activity ping from the page (at most
every 30 s), sets `expires_at = now() + 5 min`. An idle shopper sends nothing, so 5 minutes later the
ordinary expiry sweeper returns the stock. A user's own cart operations lock that user's row (never a
global lock), in the order user → reservation → SKU shards, the same direction checkout and the sweeper use.
Checkout of a cart is the existing reservation checkout.

## 6. Payment "unknown"

A timeout or connection error maps to `UNKNOWN`, never `DECLINED`. The order goes to `PAYMENT_UNKNOWN`
and stock **stays held**. The client gets **202** with the order id. The recovery loop then calls
**void-or-confirm**: `POST /charges/{key}/void`. Its answer is final:
- `CHARGED` → continue to allocation.
- `VOIDED` → release and `PAYMENT_FAILED`. A late-arriving charge with that key is now refused, which closes
  the in-flight race.
- Unreachable → exponential backoff, 1 s to 30 s, stock still held.

A query-only design (`GET /charges/{key}`) has a hole: "not found" might mean "not arrived yet". Void closes it.

## 7. Allocation (set cover) and its cost

The objective is lexicographic `(shipments, total distance)`. In words: if one location has enough of every
item it ships the whole order; if several do, the nearest; otherwise the fewest shipments, then the shortest
distance. A line can be split across locations: with 4 units at W1 and 1 at W2, an order of 5 ships as two
packages (4 + 1). The stored explanation says which case applied, in plain words, for the admin Orders page.

**Branch-and-bound over node sets.** The greedy plan is the starting incumbent. The search branches on the uncovered SKU with the fewest
candidate nodes, tries nodes nearest first, and prunes when `(|S|+1, dist(S) + nearest candidate) ≥
incumbent`. A visited-set memo avoids re-exploring. **Cost bound:** at most `ALLOCATION_NODE_BUDGET`
(20 000) set expansions. When the budget runs out it returns the best plan so far, marked `optimal: false`.
The solver runs inside the allocation transaction while it holds row locks on only that order's SKUs.

Measured with `harness/alloc_bench.py` on 1 000 orders over 205 nodes:

| | split-shipment rate | avg shipments |
|---|---|---|
| greedy (nearest per line) — baseline | 97.5 % | 3.21 |
| branch-and-bound | **59.3 %** | **1.62** |

All 1 000 plans were proven optimal, solving in about 1 ms at p50 and under 7 ms at p99. Unit tests also check the solver
against brute force on 400 random instances.

## 8. Saga recovery after `kill -9`

**Persisted:** the `orders` row (state, payment key, amount, ship-to, lease owner and expiry, next
attempt), the reservation, its lines and the shards they hold, the idempotency row, and `saga_log`. Nothing lives only in memory.
**Who resumes:** whichever replica's recovery loop first finds the order with `lease_until <= now()`
(`FOR UPDATE SKIP LOCKED`, then it takes the lease). A resumed `PAYMENT_PENDING` is treated as unknown and
resolved by void-or-confirm. It is **never re-charged blindly**. A resumed `PAID` goes straight to
allocate+confirm. A `CHECKED_OUT` reservation always has an order (they are created in one transaction), so
no hold can leak. Leases last 15 s, and `PAYMENT_UNKNOWN` resolves in seconds, so 6 minutes after a kill nothing is reserved.

## 9. Failure modes

| Failure | Effect | Handling |
|---|---|---|
| Two shoppers race for the last unit | one conditional update succeeds | other gets 409 `OUT_OF_STOCK` |
| Flash sale on one SKU | holds queue on one row | sharded counters spread them (×3.2 measured) |
| Shard drained while a hold waits on it | stray row lock kept | savepoint rollback releases it; next shard or all-shards path |
| Cart abandoned | hold expires | sweeper returns stock, no API call |
| Payment declined | — | release hold, 402 `PAYMENT_DECLINED` |
| Payment timeout | outcome unknown | `PAYMENT_UNKNOWN`, hold kept, void-or-confirm |
| Provider unreachable during reconcile | still unknown | backoff 1–30 s, hold kept |
| Replica killed at any step | saga stops | lease expires, other replica resumes |
| Slow replica wakes after takeover | stale actor | CAS on `lease_owner` fails; it does nothing |
| Client retries / double-clicks | duplicate request | same key → same response, one order |
| Same reservation, two keys | double checkout | `reservation_id UNIQUE` + status CAS → second gets 410 |
| Two users send the same key | key collision | keys scoped per user → two independent orders |
| User B uses user A's reservation id | stealing a hold | CAS matches `user_id` → 404 |
| Session token stolen from a DB copy | impersonation | only SHA-256 of tokens is stored |
| Allocation finds no cover after payment | should not happen | refund, then release, `FAILED` |
| Deadlock between transactions | aborted tx | sorted lock order. If it still happens, the request fails cleanly and recovery retries |
| nginx routes to a dead replica | connect fails | 1 s connect timeout, request goes to the other replica |

## 10. Results (live harness, two replicas, `app1` killed mid-run)

200 logged-in users sending 5 000 concurrent requests on 50 SKUs (1 200 units over 300 counter shards):
**all invariants hold** (`sold + reserved + available = initial` per SKU, every shard's counters equal its
recorded holds, node allocations match, nothing below safety stock, every confirmed order charged the right
amount, every failed order not charged, every order owned by the user who reserved it). **500 replayed keys: 0 mismatches, 0 new
orders.** After 6 minutes: **0 reserved, 0 open sagas.**

## 11. Deliberately left out

- **Shard rebalancing.** Shards are sized once at seeding. Near sell-out a SKU's last units may sit in
  different shards, and orders larger than one shard then take the slower all-shards path.
- **Store/POS sales** decrementing `on_hand` live. Node stock is static after seeding.
- Account extras (email verification, password reset, login rate limiting, an admin invitation flow) and
  per-user purchase limits for flash sales. Multi-currency, real geo-routing, partial-line backorders, key and session TTL cleanup.
- A Postgres HA setup. The database is a single point of failure in this deployment.
