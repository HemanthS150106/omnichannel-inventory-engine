"""Idempotency-Key handling for every write.

Contract: the first call with a key does the work; every later call with the same key and the same
body gets the exact same status code and body, even if it arrives while the first is still running.

How:
* The key row is INSERTed inside the transaction that does the work. Postgres makes a second INSERT
  of the same key wait until the first transaction commits or aborts. So a concurrent replay simply
  waits and then reads the committed response - no polling needed for short requests.
* If the first transaction aborts (crash, kill -9), the row disappears with it and the replay just
  does the work itself. A key can therefore never be stuck half-applied.
* Checkout cannot hold a transaction open across a payment call, so its key row is committed as
  IN_PROGRESS together with the order row. The saga (or the recovery worker after a crash) writes
  the final response. Replays poll until then.
"""
import asyncio
import hashlib
import json
from dataclasses import dataclass
from typing import Awaitable, Callable
from uuid import UUID

import asyncpg

from .errors import ApiError


class IdempotencyKeyMissing(ApiError):
    status = 400
    code = "IDEMPOTENCY_KEY_REQUIRED"


class IdempotencyKeyReused(ApiError):
    status = 422
    code = "IDEMPOTENCY_KEY_REUSED"


class StillInProgress(ApiError):
    status = 409
    code = "REQUEST_IN_PROGRESS"


@dataclass
class Result:
    code: int
    body: dict
    pending_order_id: UUID | None = None  # set => response not final yet, saga will complete it


def request_hash(body: dict) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


Work = Callable[[asyncpg.Connection], Awaitable[Result]]


async def execute(pool: asyncpg.Pool, scope: str, key: str | None, body: dict, work: Work,
                  wait_s: float = 30.0) -> Result:
    if not key:
        raise IdempotencyKeyMissing("Idempotency-Key header is required")
    h = request_hash(body)
    async with pool.acquire() as conn:
        async with conn.transaction():
            inserted = await conn.fetchval(
                """INSERT INTO idempotency_keys (scope, key, request_hash, status)
                   VALUES ($1, $2, $3, 'IN_PROGRESS')
                   ON CONFLICT DO NOTHING RETURNING 1""",
                scope, key, h,
            )
            if inserted:
                try:
                    async with conn.transaction():  # savepoint: an ApiError undoes the work, not the key row
                        result = await work(conn)
                except ApiError as e:
                    result = Result(e.status, e.body())
                if result.pending_order_id is None:
                    await conn.execute(
                        """UPDATE idempotency_keys SET status = 'DONE', response_code = $3, response_body = $4
                           WHERE scope = $1 AND key = $2""",
                        scope, key, result.code, result.body,
                    )
                else:
                    await conn.execute(
                        "UPDATE idempotency_keys SET order_id = $3 WHERE scope = $1 AND key = $2",
                        scope, key, result.pending_order_id,
                    )
                return result
    # Someone else owns this key: return their result (waiting if it is still running).
    return await wait_for(pool, scope, key, h, wait_s)


async def wait_for(pool: asyncpg.Pool, scope: str, key: str, h: str, wait_s: float) -> Result:
    deadline = asyncio.get_running_loop().time() + wait_s
    delay = 0.02
    while True:
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT request_hash, status, response_code, response_body, order_id "
                "FROM idempotency_keys WHERE scope = $1 AND key = $2",
                scope, key,
            )
        if row["request_hash"] != h:
            raise IdempotencyKeyReused("this Idempotency-Key was used with a different request body")
        if row["status"] == "DONE":
            return Result(row["response_code"], row["response_body"])
        if asyncio.get_running_loop().time() > deadline:
            raise StillInProgress("original request still running", order_id=str(row["order_id"]))
        await asyncio.sleep(delay)
        delay = min(delay * 2, 0.5)


async def complete(conn: asyncpg.Connection, order_id: UUID, code: int, body: dict) -> None:
    """Record the final response for the checkout that created `order_id` (no-op if already DONE)."""
    await conn.execute(
        """UPDATE idempotency_keys SET status = 'DONE', response_code = $2, response_body = $3
           WHERE order_id = $1 AND status = 'IN_PROGRESS'""",
        order_id, code, body,
    )
