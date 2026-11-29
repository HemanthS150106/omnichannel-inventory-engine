-- All times come from the database clock (now()) so replicas never disagree about expiry.

CREATE TABLE IF NOT EXISTS nodes (
    id    TEXT PRIMARY KEY,
    kind  TEXT NOT NULL CHECK (kind IN ('WAREHOUSE', 'STORE')),
    x     DOUBLE PRECISION NOT NULL,
    y     DOUBLE PRECISION NOT NULL
);

-- Online pool per SKU. sellable = sum over nodes of (on_hand - safety_stock).
-- The CHECK makes an oversell impossible to commit, whatever the code does.
CREATE TABLE IF NOT EXISTS sku_stock (
    sku       TEXT PRIMARY KEY,
    price     BIGINT NOT NULL CHECK (price >= 0),          -- minor units
    sellable  INT NOT NULL CHECK (sellable >= 0),
    reserved  INT NOT NULL DEFAULT 0 CHECK (reserved >= 0),
    sold      INT NOT NULL DEFAULT 0 CHECK (sold >= 0),
    CHECK (reserved + sold <= sellable)
);

-- Physical stock per node. allocated = units promised to online orders from this node.
CREATE TABLE IF NOT EXISTS node_stock (
    sku           TEXT NOT NULL REFERENCES sku_stock(sku),
    node_id       TEXT NOT NULL REFERENCES nodes(id),
    on_hand       INT NOT NULL CHECK (on_hand >= 0),
    safety_stock  INT NOT NULL DEFAULT 0 CHECK (safety_stock >= 0),
    allocated     INT NOT NULL DEFAULT 0 CHECK (allocated >= 0),
    PRIMARY KEY (sku, node_id),
    CHECK (allocated <= GREATEST(on_hand - safety_stock, 0))
);

CREATE TABLE IF NOT EXISTS reservations (
    id          UUID PRIMARY KEY,
    status      TEXT NOT NULL CHECK (status IN ('ACTIVE', 'CHECKED_OUT', 'EXPIRED', 'RELEASED', 'CONSUMED')),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at  TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS reservations_active_expiry
    ON reservations (expires_at) WHERE status = 'ACTIVE';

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

CREATE TABLE IF NOT EXISTS reservation_lines (
    reservation_id  UUID NOT NULL REFERENCES reservations(id),
    sku             TEXT NOT NULL REFERENCES sku_stock(sku),
    qty             INT NOT NULL CHECK (qty > 0),
    PRIMARY KEY (reservation_id, sku)
);
