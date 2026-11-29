# Design — Omnichannel Inventory Reservation & Allocation (P1)

Full diagrams (ER, state machines, sequences) are in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## 1. Assumptions

- One Postgres is the source of truth; app replicas are stateless. Time is always the **database clock**.
- Holds come from a **per-SKU online pool**; the node is picked after payment, when basket and destination
  are known. `sellable = Σ(on_hand − safety_stock)` over nodes, so any held quantity can be covered.
- Distance is straight-line km. Money is integer minor units.
- The payment provider is idempotent by key and supports **void by key** (cancel an authorisation).

## 2. Components

```
 browser (React shop: shoppers, admins)      harness (load, kill -9, invariant checker)
                 \                              /
                  nginx :8080  — static app on /, /api round-robin
                   /                         \
        app1 (FastAPI)                     app2 (FastAPI)        each: API + expiry sweeper
                   \                         /                         + saga recovery loop
                    Postgres 16 (all state)      payment mock (15% decline, 5% timeout)
```

Both replicas run both background loops; they coordinate only through Postgres (`FOR UPDATE SKIP LOCKED`,
leases, compare-and-set). Nothing lives in a replica's memory, so either can be `kill -9`'d.

## 3. Data model

| Table | Holds | Guard |
|---|---|---|
| `sku_catalog`, `sku_shard` | product; its online pool split into 1–8 shard rows (sellable, reserved, sold) | `CHECK (reserved + sold <= sellable)` per shard |
| `node_stock` | per (sku, node): on_hand, safety_stock, allocated | `CHECK (allocated <= on_hand − safety_stock)` |
| `reservations`, `reservation_lines`, `reservation_shards` | a hold (or cart), its lines, and which shards it took | status compare-and-set |
| `orders`, `order_allocations`, `saga_log` | saga state + lease, chosen nodes, audit of every transition | `reservation_id UNIQUE` |
| `idempotency_keys` | (scope, key) → request hash, status, stored response | primary key |
| `users`, `sessions` | accounts (role USER/ADMIN), hashed session tokens | bookings carry `user_id` |

The two `CHECK`s mean even a code bug cannot **commit** an oversell or sell safety stock.

## 4. Keeping data consistent

- **Zero oversell, no global lock.** A hold is one conditional `UPDATE … SET reserved = reserved + q WHERE
  sellable − reserved − sold >= q` on **one shard row** of the SKU. Only rows of the SKUs in the cart are locked,
  in sorted order (no deadlocks). Correctness rests on the conditional update + `CHECK`, not isolation level.
- **Hot SKUs (Level 3).** A SKU's units are split over up to 8 shards. A hold takes a free shard (`SKIP
  LOCKED`), else waits on **one** random shard, else (nearly sold out) locks all shards in order and takes
  from several. Each attempt runs in a savepoint: Postgres keeps a lock on a row that stopped matching, and
  that stray lock deadlocked in testing. Measured on one SKU: **139 → 445 holds/s with 8 shards (×3.2)**.
- **Expiry.** Holds live 5 min from the shopper's last activity; the sweeper flips `ACTIVE → EXPIRED` and
  returns stock in the same transaction. Checkout's `ACTIVE → CHECKED_OUT` is a CAS too, so exactly one wins.
- **Saga.** `PAYMENT_PENDING → PAID → CONFIRMED`; exits `PAYMENT_DECLINED`, `PAYMENT_UNKNOWN → PAYMENT_FAILED`,
  `FAILED`. Every step is `UPDATE … WHERE state = old AND lease_owner = me`, so it applies once and a replica
  that lost its lease cannot act. Allocate + reserved→sold + confirm is **one transaction**; undo on failure
  releases exactly that reservation's shards, in the same transaction as the state change.
- **Idempotency.** The key row is inserted **inside** the transaction doing the work: a concurrent replay
  blocks on the unique index, then returns the stored response; a crash rolls the key back with the work.
  Checkout commits its key as `IN_PROGRESS` with the order; the saga writes the final answer. Keys are per user.

## 5. The hard parts

- **Payment unknown.** A timeout is `PAYMENT_UNKNOWN`, never declined: stock stays held, the client gets 202.
  Recovery calls **void-or-confirm** (`POST /charges/{key}/void`): `CHARGED` → allocate; `VOIDED` → release and
  fail (a late charge is now refused); unreachable → back off 1–30 s. A query alone can't tell "not charged"
  from "not arrived yet"; void closes that race.
- **Allocation (set cover).** Minimise `(shipments, distance)`: one location with everything wins; among
  several, the nearest; otherwise fewest packages (a line may split, e.g. 4 + 1). Branch-and-bound over node
  sets, greedy as the first incumbent, most-constrained SKU first, pruned when it cannot beat the best.
  **Cost bound:** 20 000 set expansions, then the best plan so far (`optimal: false`). On 1 000 orders over
  205 nodes: split-shipment rate **97.5 % (greedy) → 59.3 %**, all proven optimal, p99 < 7 ms.
- **Recovery after `kill -9`.** Persisted: the order row (state, payment key, amount, ship-to, lease), the
  reservation, its lines and shards, the idempotency row. Every replica's recovery loop takes orders whose
  lease expired (`SKIP LOCKED`). A resumed `PAYMENT_PENDING` is resolved by void-or-confirm, **never re-charged**;
  a resumed `PAID` is allocated. Order and hold are created in one transaction, so no hold can leak.

## 6. What can fail, and what happens

| Failure | Handling |
|---|---|
| Two shoppers, last unit, two replicas | one conditional update wins; the other gets 409 `OUT_OF_STOCK` |
| Cart abandoned / payment declined | sweeper or saga returns exactly the held units |
| Payment timeout, provider down | `PAYMENT_UNKNOWN`, hold kept, void-or-confirm with backoff |
| Replica killed mid-saga; slow replica wakes up | lease expires, other replica resumes; stale replica's CAS fails |
| Client retries, double-clicks, two users reuse a key | same key → same response; keys scoped per user |
| User B uses user A's reservation id | CAS matches `user_id` → 404 |
| nginx sends to a dead replica | 1 s connect timeout, request goes to the other replica |

**Verified live:** 200 users, 5 000 concurrent requests, `app1` killed mid-run: all invariants hold (per SKU,
per shard, per node, money vs provider ledger); 500 replayed keys identical; 0 reserved after 6 minutes.

## 7. Left out on purpose

- Shard rebalancing as a SKU sells down; store/POS sales changing `on_hand` live.
- Per-user purchase caps, password reset, login rate limiting, admin invitations (sign-up uses a shared code).
- Real geocoding (delivery cities are map points), multi-currency, backorders, Postgres HA.
