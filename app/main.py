import asyncio
import logging
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import db, idempotency, reservations, seed
from .config import settings
from .errors import ApiError

log = logging.getLogger("app")


class Line(BaseModel):
    sku: str
    qty: int = Field(gt=0)


class ReservationIn(BaseModel):
    lines: list[Line] = Field(min_length=1)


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
    app.state.pool = await db.create_pool(settings.database_url)
    await db.migrate(app.state.pool)
    tasks = []
    if settings.background:
        async def sweep():
            async with app.state.pool.acquire() as conn:
                while await reservations.sweep_expired(conn):
                    pass
        tasks.append(asyncio.create_task(_loop("sweeper", settings.sweep_interval_s, sweep)))
    yield
    for t in tasks:
        t.cancel()
    await app.state.pool.close()


app = FastAPI(title="Inventory reservation & allocation", lifespan=lifespan)


@app.exception_handler(ApiError)
async def api_error(_: Request, exc: ApiError):
    return JSONResponse(status_code=exc.status, content=exc.body())


@app.get("/health")
async def health():
    async with app.state.pool.acquire() as conn:
        await conn.fetchval("SELECT 1")
    return {"ok": True, "replica": settings.replica_id}


def _respond(result: idempotency.Result) -> JSONResponse:
    return JSONResponse(status_code=result.code, content=result.body)


@app.post("/reservations")
async def create_reservation(body: ReservationIn, idempotency_key: str | None = Header(None)):
    payload = body.model_dump()

    async def work(conn):
        return idempotency.Result(201, await reservations.create(conn, payload["lines"], settings.reservation_ttl_s))

    return _respond(await idempotency.execute(app.state.pool, "reservations", idempotency_key, payload, work,
                                              settings.idempotency_wait_s))


@app.get("/reservations/{rid}")
async def get_reservation(rid: uuid.UUID):
    async with app.state.pool.acquire() as conn:
        return await reservations.get(conn, rid)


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
