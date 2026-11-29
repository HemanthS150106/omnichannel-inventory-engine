# Architecture — Omnichannel Inventory Reservation & Allocation Engine (P1)

Written before implementation and kept in sync with what was built. Diagrams are Mermaid (render on GitHub).

## 1. The hard core

| # | Problem | Chosen approach |
|---|---|---|
| 1 | Zero oversell across 2 replicas, no global lock | One conditional `UPDATE` on one shard row of the SKU (row lock only there) + per-shard DB `CHECK` as a backstop |
| 2 | Payment timeout = unknown | Explicit `PAYMENT_UNKNOWN` state, stock stays held, resolved by provider **void-or-confirm** by idempotency key |
| 3 | Allocation is set-cover-like | Branch-and-bound over node sets, objective (shipments, distance), greedy as incumbent, expansion budget |
| 4 | Saga recovery after `kill -9` | Saga state in `orders` row + lease; every replica runs a recovery loop that takes over expired leases |
| L3 | Hot SKU in a flash sale | Each SKU's online stock split over up to 8 counter shards; a hold locks one free shard (measured ×3.2) |

## 2. Component diagram

```mermaid
flowchart LR
    client([React shop: shoppers + admins<br/>Web / Mobile / Store clients])
    harness([harness/: load, chaos, invariant checker])
    lb[nginx :8080<br/>static React app<br/>/api round-robin]

    subgraph R1[app replica 1]
        api1[HTTP API<br/>FastAPI]
        sw1[expiry sweeper<br/>every 1s]
        rc1[saga recovery<br/>every 1s]
    end
    subgraph R2[app replica 2]
        api2[HTTP API<br/>FastAPI]
        sw2[expiry sweeper]
        rc2[saga recovery]
    end

    pg[(Postgres 16<br/>single source of truth)]
    pay[[payment-mock<br/>15% decline, 5% timeout]]

    client --> lb
    harness --> lb
    lb --> api1 & api2
    api1 & sw1 & rc1 --> pg
    api2 & sw2 & rc2 --> pg
    api1 & rc1 -- charge / void / refund<br/>keyed by order id --> pay
    api2 & rc2 --> pay
    harness -. reads directly to check invariants .-> pg
```

Replicas are stateless; all coordination happens through Postgres row locks, `FOR UPDATE SKIP LOCKED`
and compare-and-set updates. Time is always the **database clock** (`now()`), never the replica clock.

## 3. Data model

```mermaid
erDiagram
    NODES ||--o{ NODE_STOCK : holds
    SKU_CATALOG ||--o{ NODE_STOCK : "split across"
    SKU_CATALOG ||--|{ SKU_SHARD : "online pool in shards"
    RESERVATIONS ||--o{ RESERVATION_SHARDS : "held on"
    RESERVATIONS ||--|{ RESERVATION_LINES : contains
    RESERVATIONS ||--o| ORDERS : "checked out as"
    ORDERS ||--o{ ORDER_ALLOCATIONS : "ships from"
    ORDERS ||--o{ SAGA_LOG : audit
    IDEMPOTENCY_KEYS }o--o| ORDERS : "pending result for"
    USERS ||--o{ SESSIONS : "logged in as"
    USERS ||--o{ RESERVATIONS : makes
    USERS ||--o{ ORDERS : places

    USERS { uuid id PK
            text username UK "lower-case"
            text password_hash "pbkdf2_sha256" }
    SESSIONS { text token_hash PK "sha256 of bearer token"
               uuid user_id FK
               timestamptz expires_at }

    NODES { text id PK
            text kind "WAREHOUSE|STORE"
            float x
            float y }
    SKU_CATALOG { text sku PK
                  text name
                  text category
                  bigint price "minor units"
                  int sellable "sum(on_hand - safety)" }
    SKU_SHARD { text sku PK
                int shard PK
                int sellable "share of the SKU's sellable"
                int reserved
                int sold "CHECK reserved+sold <= sellable" }
    RESERVATION_SHARDS { uuid reservation_id PK
                         text sku PK
                         int shard PK
                         int qty }
    NODE_STOCK { text sku PK
                 text node_id PK
                 int on_hand
                 int safety_stock
                 int allocated "CHECK allocated <= on_hand - safety" }
    RESERVATIONS { uuid id PK
                   text status "ACTIVE|CHECKED_OUT|EXPIRED|RELEASED|CONSUMED"
                   timestamptz expires_at }
    RESERVATION_LINES { uuid reservation_id PK
                        text sku PK
                        int qty }
    ORDERS { uuid id PK
             uuid reservation_id UK
             text state
             text payment_key UK
             bigint amount
             text lease_owner
             timestamptz lease_until
             timestamptz next_attempt_at
             jsonb explanation }
    ORDER_ALLOCATIONS { uuid order_id PK
                        text sku PK
                        text node_id PK
                        int qty }
    IDEMPOTENCY_KEYS { text scope PK
                       text key PK
                       text request_hash
                       text status "IN_PROGRESS|DONE"
                       int response_code
                       jsonb response_body
                       uuid order_id }
    SAGA_LOG { bigint id PK
               uuid order_id
               text from_state
               text to_state
               text replica }
```

**Two levels of stock.** A reservation holds units in the per-SKU online pool, which is split into shard rows
(`sku_shard.reserved`; the `sku_stock` view sums them per SKU). Shards exist only so shoppers of one hot SKU
lock different rows.
The node is chosen only after payment, when the whole basket and destination are known. Because
`sellable` equals the sum of every node's `on_hand − safety_stock`, any reserved quantity can always be
covered by some set of nodes, so allocation never fails for lack of stock.

**Users own bookings, not stock.** `reservations.user_id` and `orders.user_id` record who booked. The stock
tables have no user column, so many users competing for one unit is the same shard race. Idempotency
scopes are per user (`reservations:<user>`, `checkout:<user>`). Sessions are rows in Postgres, so a token from
one replica works on the other, and a user stays logged in when a replica is killed.

Invariants:
- per SKU: `sold + reserved + available = sellable` (initial)
- every order belongs to the same user as its reservation
- per node: `allocated ≤ on_hand − safety_stock` (never touches safety stock)
- `sum(node allocated) = sku sold`

## 4. Reservation lifecycle

```mermaid
stateDiagram-v2
    [*] --> ACTIVE: add to cart / POST /reservations<br/>(conditional UPDATE on a shard of each SKU)
    ACTIVE --> ACTIVE: cart change or activity ping<br/>expires_at = now() + 5 min
    ACTIVE --> EXPIRED: sweeper, 5 min idle (expires_at <= now())<br/>stock returned in same tx
    ACTIVE --> RELEASED: cart emptied by the shopper
    ACTIVE --> CHECKED_OUT: POST /checkout<br/>(only if not expired)
    CHECKED_OUT --> CONSUMED: allocation + confirm
    CHECKED_OUT --> RELEASED: payment declined / not charged<br/>stock returned in same tx
    EXPIRED --> [*]
    CONSUMED --> [*]
    RELEASED --> [*]
```

`ACTIVE → EXPIRED` and `ACTIVE → CHECKED_OUT` are both compare-and-set on `status = 'ACTIVE'`,
so the sweeper and a checkout can never both win.

## 5. Checkout saga state machine

```mermaid
stateDiagram-v2
    [*] --> PAYMENT_PENDING: reservation confirmed + order row<br/>+ idempotency row (one tx)
    PAYMENT_PENDING --> PAID: charge = CHARGED
    PAYMENT_PENDING --> PAYMENT_DECLINED: charge = DECLINED<br/>undo: release hold
    PAYMENT_PENDING --> PAYMENT_UNKNOWN: timeout / crash during charge<br/>stock stays held
    PAYMENT_UNKNOWN --> PAID: void-or-confirm = CHARGED
    PAYMENT_UNKNOWN --> PAYMENT_FAILED: void-or-confirm = VOIDED<br/>undo: release hold
    PAYMENT_UNKNOWN --> PAYMENT_UNKNOWN: provider unreachable<br/>backoff 1s..30s
    PAID --> CONFIRMED: allocate + confirm (one tx)<br/>reserved → sold, node allocated
    PAID --> FAILED: no cover exists (should not happen)<br/>undo: refund, release hold
    CONFIRMED --> [*]
    PAYMENT_DECLINED --> [*]
    PAYMENT_FAILED --> [*]
    FAILED --> [*]
```

Every transition is `UPDATE orders SET state = new WHERE id = ? AND state = old AND lease_owner = me`.
A step can never be applied twice, and a replica that lost its lease cannot act.

## 6. Checkout sequence (happy path and unknown)

```mermaid
sequenceDiagram
    autonumber
    participant C as Client
    participant A as Replica
    participant DB as Postgres
    participant P as Payment

    C->>A: POST /checkout (Bearer token, Idempotency-Key k)
    A->>DB: session token hash → user u (any replica can check it)
    A->>DB: BEGIN; INSERT idempotency(checkout:u, k) ; reservation ACTIVE→CHECKED_OUT ;<br/>INSERT order PAYMENT_PENDING (lease=me) ; COMMIT
    A->>P: POST /charges {key=order_id}
    alt charged
        P-->>A: 200 CHARGED
        A->>DB: PAYMENT_PENDING→PAID
        A->>DB: BEGIN; lock node_stock rows of these SKUs ; solve allocation ;<br/>node allocated += q ; reserved→sold ; PAID→CONFIRMED ; idempotency(k)=201 ; COMMIT
        A-->>C: 201 CONFIRMED
    else declined
        P-->>A: 402
        A->>DB: BEGIN; →PAYMENT_DECLINED ; release hold ; idempotency(k)=402 ; COMMIT
        A-->>C: 402 PAYMENT_DECLINED
    else timeout
        A->>DB: →PAYMENT_UNKNOWN (lease released, retry in 1s) ; idempotency(k)=202
        A-->>C: 202 PAYMENT_UNKNOWN (poll GET /orders/{id})
    end
```

## 7. Idempotent replay while the first call is still running

```mermaid
sequenceDiagram
    participant C1 as Call 1 (replica 1)
    participant C2 as Retry (replica 2)
    participant DB as Postgres

    C1->>DB: BEGIN; INSERT idempotency(k-77) …
    C2->>DB: INSERT idempotency(k-77) ON CONFLICT DO NOTHING
    Note over C2,DB: blocks on the unique index<br/>until call 1 commits
    C1->>DB: … COMMIT
    DB-->>C2: conflict (row exists)
    loop until status = DONE
        C2->>DB: SELECT status, response
    end
    C2-->>C2: return the SAME status code and body
```

If call 1 crashes before commit, its key row rolls back with the work, and the retry simply does the
work itself. A key is never stuck half-applied.

## 8. Crash recovery (`kill -9` after payment, before allocation)

```mermaid
sequenceDiagram
    participant R1 as Replica 1
    participant DB as Postgres
    participant R2 as Replica 2 (recovery loop)
    participant P as Payment

    R1->>DB: order PAYMENT_PENDING → PAID (lease_until = now()+15s)
    Note over R1: kill -9
    loop every 1s
        R2->>DB: SELECT open orders WHERE lease_until <= now()<br/>FOR UPDATE SKIP LOCKED ; take lease
    end
    alt state = PAID
        R2->>DB: allocate + confirm (one tx) ; idempotency → 201
    else state = PAYMENT_PENDING (died during charge)
        R2->>P: POST /charges/{key}/void
        P-->>R2: CHARGED → continue to allocation<br/>VOIDED → release hold (late charge now refused)
    end
```

A `CHECKED_OUT` reservation always has an order row (same transaction), and every open order is
eventually picked up by a recovery loop. So no stock stays reserved forever.

## 9. Allocation: why greedy is wrong, and the search

```mermaid
flowchart LR
    subgraph order[Order: 1×A, 1×B, 1×C]
    end
    S7["S7 · 5 km<br/>C"]
    W1["W1 · 10 km<br/>A, B"]
    W2["W2 · 40 km<br/>A, B, C"]
    order -- "greedy (nearest per line):<br/>W1 + S7 = 2 shipments ✗" --> W1
    order -.-> S7
    order == "branch-and-bound:<br/>W2 = 1 shipment ✓" ==> W2
```

Search over node **sets**, minimising `(shipments, total distance)` lexicographically:

1. Incumbent = greedy plan (always have an answer).
2. Pick the uncovered SKU with the fewest candidate nodes (most constrained). Branch on each node that
   stocks it, nearest first.
3. Prune if `(|S| + 1, dist(S) + nearest candidate) ≥ incumbent`.
4. Stop after `ALLOCATION_NODE_BUDGET` expansions (default 20 000) and return the best plan so far,
   flagged `optimal: false`. Worst-case cost is bounded by the budget, not by 2^nodes.

## 10. Deployment

```mermaid
flowchart TB
    subgraph compose[docker compose up]
        pg[(postgres:16-alpine)]
        pay[payment-mock]
        a1[app1]
        a2[app2]
        lb[nginx :8080<br/>React shop on /<br/>API on /api]
    end
    lb --> a1 & a2
    a1 & a2 --> pg
    a1 & a2 --> pay
```

`docker kill -s KILL <app1>` during a load run is the chaos test. `app2` continues serving and its
recovery loop finishes `app1`'s sagas.
