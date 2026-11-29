-- All times come from the database clock (now()) so replicas never disagree about expiry.
-- Applied by every replica at start-up under an advisory lock; every statement is idempotent.

-- One-time migration from the single-row-per-SKU layout (sku_stock table) to sharded counters.
-- sku_stock becomes sku_catalog (product facts), its counters move to shard 0 of sku_shard, and
-- holds still open get their shard recorded, so nothing in flight is lost.
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
               WHERE c.relname = 'sku_stock' AND c.relkind = 'r' AND n.nspname = current_schema()) THEN
        ALTER TABLE sku_stock RENAME TO sku_catalog;
        CREATE TABLE sku_shard (
            sku       TEXT NOT NULL REFERENCES sku_catalog(sku),
            shard     INT NOT NULL,
            sellable  INT NOT NULL CHECK (sellable >= 0),
            reserved  INT NOT NULL DEFAULT 0 CHECK (reserved >= 0),
            sold      INT NOT NULL DEFAULT 0 CHECK (sold >= 0),
            PRIMARY KEY (sku, shard),
            CHECK (reserved + sold <= sellable)
        );
        INSERT INTO sku_shard (sku, shard, sellable, reserved, sold)
            SELECT sku, 0, sellable, reserved, sold FROM sku_catalog;
        ALTER TABLE sku_catalog DROP COLUMN reserved, DROP COLUMN sold;
        CREATE TABLE reservation_shards (
            reservation_id  UUID NOT NULL REFERENCES reservations(id),
            sku             TEXT NOT NULL,
            shard           INT NOT NULL,
            qty             INT NOT NULL CHECK (qty > 0),
            PRIMARY KEY (reservation_id, sku, shard),
            FOREIGN KEY (sku, shard) REFERENCES sku_shard(sku, shard)
        );
        INSERT INTO reservation_shards (reservation_id, sku, shard, qty)
            SELECT l.reservation_id, l.sku, 0, l.qty
            FROM reservation_lines l JOIN reservations r ON r.id = l.reservation_id
            WHERE r.status IN ('ACTIVE', 'CHECKED_OUT');
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS nodes (
    id    TEXT PRIMARY KEY,
    kind  TEXT NOT NULL CHECK (kind IN ('WAREHOUSE', 'STORE')),
    x     DOUBLE PRECISION NOT NULL,
    y     DOUBLE PRECISION NOT NULL
);
ALTER TABLE nodes ADD COLUMN IF NOT EXISTS name TEXT;     -- e.g. "Riverton store 3"

-- Product facts. sellable = sum over nodes of (on_hand - safety_stock), fixed at seeding.
CREATE TABLE IF NOT EXISTS sku_catalog (
    sku       TEXT PRIMARY KEY,
    price     BIGINT NOT NULL CHECK (price >= 0),          -- minor units
    sellable  INT NOT NULL CHECK (sellable >= 0)
);
ALTER TABLE sku_catalog ADD COLUMN IF NOT EXISTS name TEXT;
ALTER TABLE sku_catalog ADD COLUMN IF NOT EXISTS category TEXT;

-- The online pool, split into shards (hot-SKU handling). A SKU's sellable units are divided over
-- 1..STOCK_SHARDS rows. A hold takes one row lock on ONE shard, so concurrent shoppers of the same
-- hot SKU usually lock different rows instead of queueing on one. The CHECK on every shard makes
-- an oversell impossible to commit: the SKU total is the sum of shards that each never oversell.
CREATE TABLE IF NOT EXISTS sku_shard (
    sku       TEXT NOT NULL REFERENCES sku_catalog(sku),
    shard     INT NOT NULL,
    sellable  INT NOT NULL CHECK (sellable >= 0),
    reserved  INT NOT NULL DEFAULT 0 CHECK (reserved >= 0),
    sold      INT NOT NULL DEFAULT 0 CHECK (sold >= 0),
    PRIMARY KEY (sku, shard),
    CHECK (reserved + sold <= sellable)
);

-- Per-SKU totals, read by the API, the UI and the invariant checker. Writes go to sku_shard.
CREATE OR REPLACE VIEW sku_stock AS
    SELECT c.sku, c.price, c.sellable,
           coalesce(sum(s.reserved), 0)::int AS reserved,
           coalesce(sum(s.sold), 0)::int AS sold,
           c.name, c.category,
           count(s.shard)::int AS shards
    FROM sku_catalog c LEFT JOIN sku_shard s ON s.sku = c.sku
    GROUP BY c.sku;

-- Physical stock per node. allocated = units promised to online orders from this node.
CREATE TABLE IF NOT EXISTS node_stock (
    sku           TEXT NOT NULL REFERENCES sku_catalog(sku),
    node_id       TEXT NOT NULL REFERENCES nodes(id),
    on_hand       INT NOT NULL CHECK (on_hand >= 0),
    safety_stock  INT NOT NULL DEFAULT 0 CHECK (safety_stock >= 0),
    allocated     INT NOT NULL DEFAULT 0 CHECK (allocated >= 0),
    PRIMARY KEY (sku, node_id),
    CHECK (allocated <= GREATEST(on_hand - safety_stock, 0))
);

-- Accounts. Passwords are PBKDF2-SHA256 with a per-user salt; only a hash of each session token is
-- stored, so a copy of this table cannot be used to log in. Sessions live in Postgres (not in a
-- replica's memory), so a user stays logged in when the replica that logged them in is killed.
CREATE TABLE IF NOT EXISTS users (
    id             UUID PRIMARY KEY,
    username       TEXT NOT NULL UNIQUE CHECK (username ~ '^[a-z0-9_.-]{3,32}$'),
    password_hash  TEXT NOT NULL,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- Roles: shoppers book; admins see every order, where it ships from, and per-node stock.
ALTER TABLE users ADD COLUMN IF NOT EXISTS role TEXT NOT NULL DEFAULT 'USER';
DO $$ BEGIN
    ALTER TABLE users ADD CONSTRAINT users_role_check CHECK (role IN ('USER', 'ADMIN'));
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

CREATE TABLE IF NOT EXISTS sessions (
    token_hash  TEXT PRIMARY KEY,
    user_id     UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at  TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS reservations (
    id          UUID PRIMARY KEY,
    status      TEXT NOT NULL CHECK (status IN ('ACTIVE', 'CHECKED_OUT', 'EXPIRED', 'RELEASED', 'CONSUMED')),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at  TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS reservations_active_expiry
    ON reservations (expires_at) WHERE status = 'ACTIVE';
-- Every booking belongs to the user who made it. Stock itself is shared and knows nothing of users.
ALTER TABLE reservations ADD COLUMN IF NOT EXISTS user_id UUID REFERENCES users(id);
-- A cart is a reservation the shopper keeps changing. At most one live cart per user; every change
-- (or activity ping) pushes expires_at 5 minutes out, so stock goes back on sale only after 5 minutes
-- of inactivity. The sweeper expires carts exactly like any other reservation.
ALTER TABLE reservations ADD COLUMN IF NOT EXISTS is_cart BOOLEAN NOT NULL DEFAULT false;
CREATE UNIQUE INDEX IF NOT EXISTS one_active_cart_per_user
    ON reservations (user_id) WHERE is_cart AND status = 'ACTIVE';

CREATE TABLE IF NOT EXISTS reservation_lines (
    reservation_id  UUID NOT NULL REFERENCES reservations(id),
    sku             TEXT NOT NULL REFERENCES sku_catalog(sku),
    qty             INT NOT NULL CHECK (qty > 0),
    PRIMARY KEY (reservation_id, sku)
);

-- Which shard(s) each held line took, so release and sale touch exactly those shards.
-- For a line, sum(qty) over its shards = reservation_lines.qty.
CREATE TABLE IF NOT EXISTS reservation_shards (
    reservation_id  UUID NOT NULL REFERENCES reservations(id),
    sku             TEXT NOT NULL,
    shard           INT NOT NULL,
    qty             INT NOT NULL CHECK (qty > 0),
    PRIMARY KEY (reservation_id, sku, shard),
    FOREIGN KEY (sku, shard) REFERENCES sku_shard(sku, shard)
);

-- One row per (endpoint, Idempotency-Key). The row is inserted in the same transaction that does the
-- work, so a crash can never leave a key half-applied. A concurrent replay blocks on the unique index
-- until the first transaction commits, then reads the stored response.
CREATE TABLE IF NOT EXISTS idempotency_keys (
    scope          TEXT NOT NULL,
    key            TEXT NOT NULL,
    request_hash   TEXT NOT NULL,
    status         TEXT NOT NULL CHECK (status IN ('IN_PROGRESS', 'DONE')),
    response_code  INT,
    response_body  JSONB,
    order_id       UUID,          -- set while a checkout saga is still running
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (scope, key)
);
CREATE INDEX IF NOT EXISTS idempotency_by_order ON idempotency_keys (order_id) WHERE order_id IS NOT NULL;

-- The saga's persisted state. Everything needed to resume after kill -9 lives in this row.
CREATE TABLE IF NOT EXISTS orders (
    id               UUID PRIMARY KEY,
    reservation_id   UUID NOT NULL UNIQUE REFERENCES reservations(id),
    state            TEXT NOT NULL CHECK (state IN (
                        'PAYMENT_PENDING', 'PAYMENT_UNKNOWN', 'PAID', 'CONFIRMED',
                        'PAYMENT_DECLINED', 'PAYMENT_FAILED', 'FAILED')),
    payment_key      TEXT NOT NULL UNIQUE,        -- provider idempotency key = order id
    amount           BIGINT NOT NULL,             -- minor units
    ship_x           DOUBLE PRECISION NOT NULL,
    ship_y           DOUBLE PRECISION NOT NULL,
    lease_owner      TEXT,
    lease_until      TIMESTAMPTZ NOT NULL DEFAULT now(),
    attempts         INT NOT NULL DEFAULT 0,
    next_attempt_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    explanation      JSONB,
    failure          TEXT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS orders_open ON orders (next_attempt_at)
    WHERE state IN ('PAYMENT_PENDING', 'PAYMENT_UNKNOWN', 'PAID');
ALTER TABLE orders ADD COLUMN IF NOT EXISTS user_id UUID REFERENCES users(id);
CREATE INDEX IF NOT EXISTS orders_by_user ON orders (user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS order_allocations (
    order_id  UUID NOT NULL REFERENCES orders(id),
    sku       TEXT NOT NULL,
    node_id   TEXT NOT NULL,
    qty       INT NOT NULL CHECK (qty > 0),
    PRIMARY KEY (order_id, sku, node_id),
    FOREIGN KEY (sku, node_id) REFERENCES node_stock(sku, node_id)
);

-- Append-only audit of every saga transition (who did what, when). Useful when explaining a crash.
CREATE TABLE IF NOT EXISTS saga_log (
    id          BIGSERIAL PRIMARY KEY,
    order_id    UUID NOT NULL,
    from_state  TEXT,
    to_state    TEXT NOT NULL,
    replica     TEXT NOT NULL,
    detail      TEXT,
    at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Named delivery areas for the shop's checkout (map coordinates in km), loaded with the dataset.
CREATE TABLE IF NOT EXISTS delivery_areas (
    id    TEXT PRIMARY KEY,
    name  TEXT NOT NULL,
    x     DOUBLE PRECISION NOT NULL,
    y     DOUBLE PRECISION NOT NULL
);
