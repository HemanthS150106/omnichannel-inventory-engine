"""Mock payment provider.

POST /charges {key, amount}
    15% DECLINED (402), 5% "timeout": the outcome is decided and recorded (charged or not, 50/50),
    then the response is delayed past the client's timeout, so the caller cannot know. Rest CHARGED.
    Same key again => same recorded outcome (provider-side idempotency).
POST /charges/{key}/void   -> final answer. If nothing recorded for key: record VOIDED (a late charge
                              with that key will then be refused). Otherwise return what is recorded.
POST /charges/{key}/refund -> CHARGED becomes REFUNDED.
GET  /charges/{key}        -> recorded status, 404 if none.
GET  /ledger               -> all records (for the invariant checker: money must add up).
"""
import asyncio
import os
import random

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel

DECLINE_RATE = float(os.getenv("DECLINE_RATE", "0.15"))
TIMEOUT_RATE = float(os.getenv("TIMEOUT_RATE", "0.05"))
TIMEOUT_DELAY_S = float(os.getenv("TIMEOUT_DELAY_SECONDS", "5"))
rng = random.Random(int(os.getenv("SEED", "7")))

app = FastAPI(title="payment mock")
records: dict[str, dict] = {}
lock = asyncio.Lock()


class Charge(BaseModel):
    key: str
    amount: int


def _reply(rec: dict) -> JSONResponse:
    code = {"CHARGED": 200, "DECLINED": 402, "VOIDED": 409, "REFUNDED": 200}[rec["status"]]
    return JSONResponse(status_code=code, content=rec)


@app.post("/charges")
async def charge(c: Charge):
    async with lock:
        if c.key in records:
            return _reply(records[c.key])
        roll = rng.random()
        slow = DECLINE_RATE <= roll < DECLINE_RATE + TIMEOUT_RATE
        if roll < DECLINE_RATE:
            status = "DECLINED"
        elif slow:
            status = "CHARGED" if rng.random() < 0.5 else "DECLINED"
        else:
            status = "CHARGED"
        rec = records[c.key] = {"key": c.key, "amount": c.amount, "status": status, "slow": slow}
    if slow:
        await asyncio.sleep(TIMEOUT_DELAY_S)
    return _reply(rec)


@app.post("/charges/{key}/void")
async def void(key: str):
    async with lock:
        rec = records.setdefault(key, {"key": key, "amount": 0, "status": "VOIDED", "slow": False})
        return {"key": key, "status": rec["status"]}


@app.post("/charges/{key}/refund")
async def refund(key: str):
    async with lock:
        rec = records.get(key)
        if rec is None or rec["status"] not in ("CHARGED", "REFUNDED"):
            return JSONResponse(status_code=409, content={"key": key, "status": rec and rec["status"]})
        rec["status"] = "REFUNDED"
        return rec


@app.get("/charges/{key}")
async def get(key: str):
    rec = records.get(key)
    return rec or JSONResponse(status_code=404, content={"key": key, "status": "NOT_FOUND"})


@app.get("/ledger")
async def ledger():
    return list(records.values())


@app.get("/health")
async def health():
    return {"ok": True}
