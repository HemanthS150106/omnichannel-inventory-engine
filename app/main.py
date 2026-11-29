import asyncio
import logging
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, model_validator

from . import db, idempotency, reservations, seed
from .config import settings
from .errors import ApiError
from .payment import HttpPaymentClient
from .saga import Saga

log = logging.getLogger("app")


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


@app.exception_handler(ApiError)
async def api_error(_: Request, exc: ApiError):
    return JSONResponse(status_code=exc.status, content=exc.body())


def _respond(result: idempotency.Result) -> JSONResponse:
    return JSONResponse(status_code=result.code, content=result.body)


@app.get("/health")
async def health():
    async with app.state.pool.acquire() as conn:
        await conn.fetchval("SELECT 1")
    return {"ok": True, "replica": settings.replica_id}


@app.post("/reservations")
async def create_reservation(body: ReservationIn, idempotency_key: str | None = Header(None)):
    payload = body.model_dump(mode="json")

    async def work(conn):
        return idempotency.Result(201, await reservations.create(conn, payload["lines"], settings.reservation_ttl_s))

    return _respond(await idempotency.execute(app.state.pool, "reservations", idempotency_key, payload, work,
                                              settings.idempotency_wait_s))


@app.get("/reservations/{rid}")
async def get_reservation(rid: uuid.UUID):
    async with app.state.pool.acquire() as conn:
        return await reservations.get(conn, rid)


@app.post("/checkout")
async def checkout(body: CheckoutIn, idempotency_key: str | None = Header(None)):
    payload = body.model_dump(mode="json")
    return _respond(await app.state.saga.checkout(idempotency_key, payload, settings.idempotency_wait_s))


@app.get("/orders/{oid}")
async def get_order(oid: uuid.UUID):
    return await app.state.saga.view(oid)


@app.get("/orders/{oid}/allocation")
async def explain_allocation(oid: uuid.UUID):
    """Level 3: 'why this node' - the stored plan, its search stats and the greedy comparison."""
    async with app.state.pool.acquire() as conn:
        row = await conn.fetchrow("SELECT state, explanation FROM orders WHERE id = $1", oid)
    if row is None:
        return JSONResponse(status_code=404, content={"error": "NOT_FOUND"})
    return {"order_id": str(oid), "status": row["state"], "allocation": row["explanation"]}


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


@app.post("/admin/seed", status_code=204)
async def admin_seed(data: dict):
    async with app.state.pool.acquire() as conn:
        await seed.load(conn, data)
