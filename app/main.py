import asyncio
import json
import logging
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, model_validator

from . import auth, cart, db, idempotency, reservations, seed
from .config import settings
from .errors import ApiError, Forbidden, NotFound, Unauthorized
from .payment import HttpPaymentClient
from .saga import Saga

log = logging.getLogger("app")
DEMO_DATA = json.loads((Path(__file__).parent / "demo_data.json").read_text())


class Credentials(BaseModel):
    username: str = Field(min_length=3, max_length=32)
    password: str = Field(min_length=1, max_length=128)


class RegisterIn(Credentials):
    role: Literal["USER", "ADMIN"] = "USER"
    admin_code: str | None = None


class CartItemIn(BaseModel):
    qty: int = Field(ge=0, le=100)


class Line(BaseModel):
    sku: str
    qty: int = Field(gt=0)


class Point(BaseModel):
    x: float = 0.0
    y: float = 0.0


class ReservationIn(BaseModel):
    lines: list[Line] = Field(min_length=1)


class CheckoutIn(BaseModel):
    reservation_id: uuid.UUID | None = None
    lines: list[Line] | None = None
    ship_to: Point = Point()

    @model_validator(mode="after")
    def one_source(self):
        if (self.reservation_id is None) == (not self.lines):
            raise ValueError("give exactly one of reservation_id or lines")
        return self


async def _loop(name: str, interval: float, fn):
    while True:
        try:
            await fn()
        except asyncio.CancelledError:
            raise
        except Exception:  # a background loop must never die
            log.exception("%s failed", name)
        await asyncio.sleep(interval)


@asynccontextmanager
async def lifespan(app: FastAPI):
    pool = app.state.pool = await db.create_pool(settings.database_url, size=40)
    await db.migrate(pool)
    await db.seed_if_empty(pool, DEMO_DATA, settings.stock_shards)  # so a fresh `docker compose up` has a shop to browse
    payments = HttpPaymentClient(settings.payment_url, settings.payment_timeout_s)
    app.state.saga = Saga(pool, payments, settings.replica_id, settings.saga_lease_s, settings.allocation_budget)
    tasks = []
    if settings.background:
        async def sweep():
            async with pool.acquire() as conn:
                while await reservations.sweep_expired(conn):
                    pass
        tasks.append(asyncio.create_task(_loop("sweeper", settings.sweep_interval_s, sweep)))

        async def recover():
            while await app.state.saga.recover_once():
                pass
        tasks.append(asyncio.create_task(_loop("saga-recovery", settings.recovery_interval_s, recover)))
    yield
    for t in tasks:
        t.cancel()
    await payments.close()
    await pool.close()


app = FastAPI(title="Inventory reservation & allocation", lifespan=lifespan)


@app.middleware("http")
async def tag_replica(request: Request, call_next):
    """Say which replica answered, so a client (or the test UI) can see load balancing and failover."""
    response = await call_next(request)
    response.headers["X-Replica"] = settings.replica_id
    return response


@app.exception_handler(ApiError)
async def api_error(_: Request, exc: ApiError):
    return JSONResponse(status_code=exc.status, content=exc.body())


def _bearer(authorization: str | None) -> str | None:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip() or None
    return None


async def current_user(authorization: str | None = Header(None)) -> dict:
    """Every booking endpoint needs a logged-in user: `Authorization: Bearer <token>` from /auth/login."""
    token = _bearer(authorization)
    if not token:
        raise Unauthorized("log in first: send Authorization: Bearer <token> from POST /auth/login")
    async with app.state.pool.acquire() as conn:
        user = await auth.user_for_token(conn, token)
    if user is None:
        raise Unauthorized("session expired or logged out; log in again")
    return user


CurrentUser = Annotated[dict, Depends(current_user)]


async def current_admin(user: CurrentUser) -> dict:
    if user["role"] != "ADMIN":
        raise Forbidden("admin account required")
    return user


CurrentAdmin = Annotated[dict, Depends(current_admin)]


def _respond(result: idempotency.Result) -> JSONResponse:
    return JSONResponse(status_code=result.code, content=result.body)


async def _own_order(conn, oid: uuid.UUID, user: dict) -> None:
    """Another user's order is indistinguishable from a missing one."""
    if not await conn.fetchval("SELECT 1 FROM orders WHERE id = $1 AND user_id = $2", oid, user["id"]):
        raise NotFound("order not found")


@app.get("/health")
async def health():
    async with app.state.pool.acquire() as conn:
        await conn.fetchval("SELECT 1")
    return {"ok": True, "replica": settings.replica_id}


# ---- accounts

@app.post("/auth/register", status_code=201)
async def register(body: RegisterIn):
    """Create an account and log it in. role=ADMIN needs the deployment's admin sign-up code.
    A retry after a lost response gets 409 USERNAME_TAKEN; the client then simply logs in."""
    async with app.state.pool.acquire() as conn:
        await auth.register(conn, body.username, body.password, body.role, body.admin_code,
                            settings.admin_signup_code)
        return await auth.login(conn, body.username, body.password, settings.session_ttl_s)


@app.post("/auth/login")
async def login(body: Credentials):
    async with app.state.pool.acquire() as conn:
        return await auth.login(conn, body.username, body.password, settings.session_ttl_s)


@app.post("/auth/logout", status_code=204)
async def logout(user: CurrentUser, authorization: str | None = Header(None)):
    async with app.state.pool.acquire() as conn:
        await auth.logout(conn, _bearer(authorization))


@app.get("/me")
async def me(user: CurrentUser):
    async with app.state.pool.acquire() as conn:
        counts = await conn.fetch(
            "SELECT state, count(*)::int AS n FROM orders WHERE user_id = $1 GROUP BY state", user["id"]
        )
        holds = await conn.fetchval(
            "SELECT count(*)::int FROM reservations WHERE user_id = $1 AND status = 'ACTIVE' AND expires_at > now()",
            user["id"],
        )
    return {"user_id": str(user["id"]), "username": user["username"], "role": user["role"],
            "active_reservations": holds,
            "orders_by_state": {r["state"]: r["n"] for r in counts}}


# ---- cart: a hold the shopper keeps changing; released after RESERVATION_TTL_SECONDS of inactivity

@app.get("/cart")
async def get_cart(user: CurrentUser):
    async with app.state.pool.acquire() as conn:
        return await cart.view(conn, user["id"])


@app.put("/cart/items/{sku}")
async def set_cart_item(sku: str, body: CartItemIn, user: CurrentUser):
    """Set the quantity of one product in the cart (0 removes it). Absolute, so safe to repeat."""
    async with app.state.pool.acquire() as conn:
        return await cart.set_quantity(conn, user["id"], sku, body.qty, settings.reservation_ttl_s)


@app.post("/cart/touch")
async def touch_cart(user: CurrentUser):
    """Activity ping from the shop: keeps the cart held while the shopper is active."""
    async with app.state.pool.acquire() as conn:
        return await cart.touch(conn, user["id"], settings.reservation_ttl_s)


@app.delete("/cart")
async def clear_cart(user: CurrentUser):
    async with app.state.pool.acquire() as conn:
        return await cart.clear(conn, user["id"])


# ---- bookings (always on behalf of the logged-in user)

@app.post("/reservations")
async def create_reservation(body: ReservationIn, user: CurrentUser, idempotency_key: str | None = Header(None)):
    payload = body.model_dump(mode="json")

    async def work(conn):
        return idempotency.Result(
            201, await reservations.create(conn, payload["lines"], settings.reservation_ttl_s, user["id"])
        )

    # Keys are scoped per user: two users' identical keys never collide or see each other's response.
    return _respond(await idempotency.execute(app.state.pool, f"reservations:{user['id']}", idempotency_key,
                                              payload, work, settings.idempotency_wait_s))


@app.get("/reservations")
async def my_reservations(user: CurrentUser, limit: int = 25):
    """The logged-in user's active (unexpired, not yet checked out) holds."""
    async with app.state.pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT r.id, r.status, r.expires_at,
                      coalesce(json_agg(json_build_object('sku', l.sku, 'qty', l.qty) ORDER BY l.sku), '[]')::text
                        AS lines
               FROM reservations r JOIN reservation_lines l ON l.reservation_id = r.id
               WHERE r.user_id = $1 AND r.status = 'ACTIVE' AND r.expires_at > now()
               GROUP BY r.id ORDER BY r.created_at DESC LIMIT $2""",
            user["id"], min(limit, 200),
        )
    return [{"reservation_id": str(r["id"]), "status": r["status"], "expires_at": r["expires_at"].isoformat(),
             "lines": json.loads(r["lines"])} for r in rows]


@app.get("/reservations/{rid}")
async def get_reservation(rid: uuid.UUID, user: CurrentUser):
    async with app.state.pool.acquire() as conn:
        return await reservations.get(conn, rid, user["id"])


@app.post("/checkout")
async def checkout(body: CheckoutIn, user: CurrentUser, idempotency_key: str | None = Header(None)):
    payload = body.model_dump(mode="json")
    return _respond(await app.state.saga.checkout(idempotency_key, payload, settings.idempotency_wait_s,
                                                  user_id=user["id"]))


@app.get("/orders")
async def my_orders(user: CurrentUser, limit: int = 25):
    """The logged-in user's orders, newest first."""
    async with app.state.pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT o.id, o.state, o.amount, o.failure, o.updated_at,
                      (SELECT count(DISTINCT node_id) FROM order_allocations a WHERE a.order_id = o.id) AS shipments
               FROM orders o WHERE o.user_id = $1 ORDER BY o.created_at DESC LIMIT $2""",
            user["id"], min(limit, 200),
        )
    return [{**dict(r), "id": str(r["id"]), "updated_at": r["updated_at"].isoformat()} for r in rows]


@app.get("/orders/{oid}")
async def get_order(oid: uuid.UUID, user: CurrentUser):
    async with app.state.pool.acquire() as conn:
        await _own_order(conn, oid, user)
    return await app.state.saga.view(oid)


@app.get("/orders/{oid}/allocation")
async def explain_allocation(oid: uuid.UUID, user: CurrentUser):
    """Level 3: 'why this node' - the stored plan, its search stats and the greedy comparison."""
    async with app.state.pool.acquire() as conn:
        await _own_order(conn, oid, user)
        row = await conn.fetchrow("SELECT state, explanation FROM orders WHERE id = $1", oid)
    return {"order_id": str(oid), "status": row["state"], "allocation": row["explanation"]}


# ---- stock (public: anyone can see what is left)

@app.get("/stock")
async def all_stock():
    """Every SKU's pool counters. Public, so shoppers can see what is left before logging in."""
    async with app.state.pool.acquire() as conn:
        rows = await conn.fetch(
            """SELECT sku, coalesce(name, sku) AS name, category, price, sellable, reserved, sold, shards
               FROM sku_stock ORDER BY category NULLS LAST, name"""
        )
    return [{**dict(r), "available": r["sellable"] - r["reserved"] - r["sold"]} for r in rows]


@app.get("/stock/{sku}")
async def stock(sku: str):
    async with app.state.pool.acquire() as conn:
        row = await conn.fetchrow("SELECT sku, sellable, reserved, sold FROM sku_stock WHERE sku = $1", sku)
        nodes = await conn.fetch(
            "SELECT node_id, on_hand, safety_stock, allocated FROM node_stock WHERE sku = $1 ORDER BY node_id", sku
        )
    if row is None:
        return JSONResponse(status_code=404, content={"error": "NOT_FOUND"})
    return {
        **dict(row),
        "available": row["sellable"] - row["reserved"] - row["sold"],
        "nodes": [dict(n) for n in nodes],
    }


@app.get("/areas")
async def delivery_areas():
    """Named delivery areas (map coordinates in km) for the checkout page. Public."""
    async with app.state.pool.acquire() as conn:
        rows = await conn.fetch("SELECT id, name, x, y FROM delivery_areas ORDER BY name")
    return [dict(r) for r in rows]


# ---- admin

@app.post("/admin/seed", status_code=204)
async def admin_seed(data: dict, admin: CurrentAdmin):
    """Load a dataset. Resets stock and all bookings; accounts are kept."""
    async with app.state.pool.acquire() as conn:
        await seed.load(conn, data, settings.stock_shards)


@app.post("/admin/demo", status_code=204)
async def admin_demo(admin: CurrentAdmin):
    """Reset to the demo shop (the problem's worked examples plus a few more products)."""
    async with app.state.pool.acquire() as conn:
        await seed.load(conn, DEMO_DATA, settings.stock_shards)


@app.get("/admin/orders")
async def admin_orders(admin: CurrentAdmin, limit: int = 100):
    """Every order: who placed it, what, which warehouse/store ships each item, how far, and why."""
    async with app.state.pool.acquire() as conn:
        orders = await conn.fetch(
            """SELECT o.id, o.state, o.amount, o.ship_x, o.ship_y, o.failure, o.explanation, o.created_at,
                      u.username
               FROM orders o LEFT JOIN users u ON u.id = o.user_id
               ORDER BY o.created_at DESC LIMIT $1""",
            min(limit, 500),
        )
        ids = [o["id"] for o in orders]
        items = await conn.fetch(
            """SELECT o.id AS order_id, l.sku, coalesce(s.name, l.sku) AS name, l.qty
               FROM orders o JOIN reservation_lines l ON l.reservation_id = o.reservation_id
               JOIN sku_catalog s ON s.sku = l.sku WHERE o.id = ANY($1) ORDER BY l.sku""",
            ids,
        )
        allocs = await conn.fetch(
            """SELECT a.order_id, a.node_id, n.kind, n.name AS node_name, n.x, n.y, a.sku, coalesce(s.name, a.sku) AS name, a.qty
               FROM order_allocations a JOIN nodes n ON n.id = a.node_id JOIN sku_catalog s ON s.sku = a.sku
               WHERE a.order_id = ANY($1) ORDER BY a.node_id, a.sku""",
            ids,
        )
    by_order: dict = {i: {"items": [], "nodes": {}} for i in ids}
    for it in items:
        by_order[it["order_id"]]["items"].append({"sku": it["sku"], "name": it["name"], "qty": it["qty"]})
    ship = {o["id"]: (o["ship_x"], o["ship_y"]) for o in orders}
    for a in allocs:
        sx, sy = ship[a["order_id"]]
        node = by_order[a["order_id"]]["nodes"].setdefault(a["node_id"], {
            "node_id": a["node_id"], "kind": a["kind"], "name": a["node_name"],
            "distance_km": round(((a["x"] - sx) ** 2 + (a["y"] - sy) ** 2) ** 0.5, 1), "items": []})
        node["items"].append({"sku": a["sku"], "name": a["name"], "qty": a["qty"]})
    out = []
    for o in orders:
        plan = o["explanation"] or {}
        out.append({
            "order_id": str(o["id"]), "username": o["username"], "status": o["state"], "amount": o["amount"],
            "created_at": o["created_at"].isoformat(), "ship_to": {"x": o["ship_x"], "y": o["ship_y"]},
            "items": by_order[o["id"]]["items"],
            "fulfilment": sorted(by_order[o["id"]]["nodes"].values(), key=lambda n: n["distance_km"]),
            "failure": o["failure"],
            "why": plan.get("explanation"),
            "optimal": plan.get("optimal"),
        })
    return out


@app.get("/admin/inventory")
async def admin_inventory(admin: CurrentAdmin):
    """Per warehouse/store: location and stock per product (on hand, safety, allocated, free)."""
    async with app.state.pool.acquire() as conn:
        nodes = await conn.fetch("SELECT id, kind, name, x, y FROM nodes ORDER BY kind DESC, id")
        rows = await conn.fetch(
            """SELECT ns.node_id, ns.sku, coalesce(s.name, ns.sku) AS name, ns.on_hand, ns.safety_stock,
                      ns.allocated, greatest(ns.on_hand - ns.safety_stock - ns.allocated, 0) AS free
               FROM node_stock ns JOIN sku_catalog s ON s.sku = ns.sku ORDER BY ns.node_id, ns.sku"""
        )
    stock: dict = {}
    for r in rows:
        stock.setdefault(r["node_id"], []).append({k: r[k] for k in r.keys() if k != "node_id"})
    return [{"node_id": n["id"], "kind": n["kind"], "name": n["name"], "x": n["x"], "y": n["y"],
             "stock": stock.get(n["id"], [])}
            for n in nodes]
