"""Accounts: different users book the same shared stock through the real HTTP API.

The app runs in-process (httpx ASGI transport) on the test database with a fake payment provider,
so these tests exercise the actual endpoints, auth dependency and ownership checks.
"""
import asyncio

from app import auth
from tests.conftest import signup, stock_row


def h(user, key=None):
    return {**user, "Idempotency-Key": key} if key else user


async def test_register_login_me_logout(api):
    alice = await signup(api, "Alice")
    me = (await api.get("/me", headers=alice)).json()
    assert me["username"] == "alice"  # usernames are case-insensitive

    assert (await api.post("/auth/register", json={"username": "ALICE", "password": "whatever-123"})).status_code == 409
    assert (await api.post("/auth/login", json={"username": "alice", "password": "wrong-pass"})).status_code == 401
    assert (await api.post("/auth/login", json={"username": "nobody", "password": "wrong-pass"})).status_code == 401
    assert (await api.post("/auth/register", json={"username": "bob", "password": "short"})).status_code == 422

    r = await api.post("/auth/login", json={"username": "alice", "password": "correct-horse"})
    second = {"Authorization": f"Bearer {r.json()['token']}"}
    assert (await api.post("/auth/logout", headers=alice)).status_code == 204
    assert (await api.get("/me", headers=alice)).status_code == 401   # that session is gone
    assert (await api.get("/me", headers=second)).status_code == 200  # other sessions are not


async def test_booking_requires_login_but_stock_is_public(api):
    assert (await api.post("/reservations", headers={"Idempotency-Key": "k"},
                           json={"lines": [{"sku": "A", "qty": 1}]})).status_code == 401
    assert (await api.post("/checkout", headers={"Idempotency-Key": "k", "Authorization": "Bearer junk"},
                           json={"lines": [{"sku": "A", "qty": 1}]})).status_code == 401
    stock = {s["sku"]: s for s in (await api.get("/stock")).json()}
    assert stock["A"]["available"] == 21 and stock["LAST"]["available"] == 1


async def test_two_users_race_for_the_last_unit(api):
    alice, bob = await signup(api, "alice"), await signup(api, "bob")
    body = {"lines": [{"sku": "LAST", "qty": 1}]}
    ra, rb = await asyncio.gather(api.post("/reservations", headers=h(alice, "a1"), json=body),
                                  api.post("/reservations", headers=h(bob, "b1"), json=body))
    assert sorted([ra.status_code, rb.status_code]) == [201, 409]
    stock = {s["sku"]: s for s in (await api.get("/stock")).json()}
    assert stock["LAST"]["available"] == 0 and stock["LAST"]["reserved"] == 1


async def test_many_users_flash_sale_never_oversells(api):
    users = [await signup(api, f"shopper{i}") for i in range(30)]
    body = {"lines": [{"sku": "A", "qty": 1}], "ship_to": {"x": 0, "y": 0}}
    rs = await asyncio.gather(*[api.post("/checkout", headers=h(u, "same-key"), json=body) for u in users])
    codes = [r.status_code for r in rs]
    assert codes.count(201) == 21 and codes.count(409) == 9  # 21 sellable A, 30 shoppers
    assert await stock_row(api._transport.app.state.pool, "A") == {"sellable": 21, "reserved": 0, "sold": 21}


async def test_same_idempotency_key_from_two_users_is_two_orders(api):
    alice, bob = await signup(api, "alice"), await signup(api, "bob")
    body = {"lines": [{"sku": "B", "qty": 1}]}
    ra = await api.post("/checkout", headers=h(alice, "k-77"), json=body)
    rb = await api.post("/checkout", headers=h(bob, "k-77"), json=body)
    assert ra.status_code == rb.status_code == 201
    assert ra.json()["order_id"] != rb.json()["order_id"]          # not a replay of alice's order
    again = await api.post("/checkout", headers=h(alice, "k-77"), json=body)
    assert again.json() == ra.json()                                # but alice's own retry is
    assert (await stock_row(api._transport.app.state.pool, "B"))["sold"] == 2


async def test_users_cannot_see_or_use_each_others_bookings(api):
    alice, bob = await signup(api, "alice"), await signup(api, "bob")
    res = (await api.post("/reservations", headers=h(alice, "r1"), json={"lines": [{"sku": "A", "qty": 2}]})).json()
    rid = res["reservation_id"]

    assert (await api.get(f"/reservations/{rid}", headers=bob)).status_code == 404
    steal = await api.post("/checkout", headers=h(bob, "steal"), json={"reservation_id": rid})
    assert steal.status_code == 404                                   # bob cannot check out alice's hold
    assert [r["reservation_id"] for r in (await api.get("/reservations", headers=alice)).json()] == [rid]
    assert (await api.get("/reservations", headers=bob)).json() == []

    order = (await api.post("/checkout", headers=h(alice, "c1"), json={"reservation_id": rid})).json()
    assert order["status"] == "CONFIRMED"
    oid = order["order_id"]
    assert (await api.get(f"/orders/{oid}", headers=bob)).status_code == 404
    assert (await api.get(f"/orders/{oid}/allocation", headers=bob)).status_code == 404
    assert (await api.get(f"/orders/{oid}/allocation", headers=alice)).status_code == 200
    assert [o["id"] for o in (await api.get("/orders", headers=alice)).json()] == [oid]
    assert (await api.get("/orders", headers=bob)).json() == []


async def test_session_works_on_any_replica(pool, pool2):
    # Sessions live in Postgres, so a token issued via one replica is valid on the other.
    async with pool.acquire() as conn:
        await auth.register(conn, "carol", "correct-horse")
        token = (await auth.login(conn, "carol", "correct-horse", 60))["token"]
    async with pool2.acquire() as conn:
        assert (await auth.user_for_token(conn, token))["username"] == "carol"
        assert await auth.user_for_token(conn, "forged-token") is None
        stored = await conn.fetchval("SELECT token_hash FROM sessions")
    assert token not in stored  # only a hash is stored


async def test_expired_session_is_rejected(pool):
    async with pool.acquire() as conn:
        await auth.register(conn, "dave", "correct-horse")
        token = (await auth.login(conn, "dave", "correct-horse", 60))["token"]
        await conn.execute("UPDATE sessions SET expires_at = now() - interval '1 second'")
        assert await auth.user_for_token(conn, token) is None
