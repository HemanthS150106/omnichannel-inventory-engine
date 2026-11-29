"""Cart (a hold that follows the shopper's activity), roles, and the admin fulfilment view.
All through the real HTTP API on the test database with the worked-example stock."""
import asyncio

from app import reservations
from tests.conftest import ADMIN_CODE, signup, stock_row


async def available(api, sku):
    return {s["sku"]: s for s in (await api.get("/stock")).json()}[sku]["available"]


async def put(api, user, sku, qty):
    return await api.put(f"/cart/items/{sku}", headers=user, json={"qty": qty})


async def test_adding_to_cart_reduces_stock_for_everyone(api):
    alice, bob = await signup(api, "alice"), await signup(api, "bob")
    assert await available(api, "A") == 21
    r = await put(api, alice, "A", 15)
    assert r.status_code == 200 and r.json()["items"][0]["qty"] == 15
    assert 290 <= r.json()["seconds_left"] <= 300
    assert await available(api, "A") == 6                       # bob sees it at once
    assert (await put(api, bob, "A", 7)).status_code == 409      # only 6 left
    assert (await put(api, bob, "A", 6)).status_code == 200
    assert await available(api, "A") == 0


async def test_quantity_is_absolute_so_repeats_change_nothing(api):
    alice = await signup(api, "alice")
    for _ in range(3):
        assert (await put(api, alice, "B", 3)).status_code == 200
    assert (await stock_row(api._transport.app.state.pool, "B"))["reserved"] == 3
    await put(api, alice, "B", 1)
    assert (await stock_row(api._transport.app.state.pool, "B"))["reserved"] == 1
    cart = (await put(api, alice, "B", 0)).json()
    assert cart["items"] == [] and cart["cart_id"] is None
    assert (await stock_row(api._transport.app.state.pool, "B"))["reserved"] == 0


async def test_inactive_cart_rolls_back_after_timeout(api):
    pool = api._transport.app.state.pool
    alice = await signup(api, "alice")
    await put(api, alice, "LAST", 1)
    assert await available(api, "LAST") == 0
    async with pool.acquire() as conn:  # 5 minutes of inactivity, without waiting 5 minutes
        await conn.execute("UPDATE reservations SET expires_at = now() - interval '1 second' WHERE is_cart")
        assert await reservations.sweep_expired(conn) == 1
    assert await available(api, "LAST") == 1                     # back on sale for everyone
    assert (await api.get("/cart", headers=alice)).json()["items"] == []


async def test_activity_keeps_the_cart(api):
    pool = api._transport.app.state.pool
    alice = await signup(api, "alice")
    await put(api, alice, "A", 2)
    async with pool.acquire() as conn:
        await conn.execute("UPDATE reservations SET expires_at = now() + interval '5 seconds' WHERE is_cart")
    assert (await api.get("/cart", headers=alice)).json()["seconds_left"] <= 5
    touched = (await api.post("/cart/touch", headers=alice)).json()
    assert touched["seconds_left"] >= 290 and touched["items"][0]["qty"] == 2


async def test_expired_but_not_yet_swept_cart_is_released_once(api):
    pool = api._transport.app.state.pool
    alice = await signup(api, "alice")
    await put(api, alice, "A", 5)
    async with pool.acquire() as conn:
        await conn.execute("UPDATE reservations SET expires_at = now() - interval '1 second' WHERE is_cart")
    await put(api, alice, "A", 2)                                # old cart released, new one created
    assert (await stock_row(pool, "A"))["reserved"] == 2
    async with pool.acquire() as conn:
        assert await reservations.sweep_expired(conn) == 0       # nothing left for the sweeper
    assert (await stock_row(pool, "A"))["reserved"] == 2


async def test_many_shoppers_one_unit(api):
    users = [await signup(api, f"shopper{i}") for i in range(20)]
    rs = await asyncio.gather(*[put(api, u, "LAST", 1) for u in users])
    assert sorted(r.status_code for r in rs) == [200] + [409] * 19
    assert (await stock_row(api._transport.app.state.pool, "LAST"))["reserved"] == 1


async def test_same_user_two_tabs_never_drift(api):
    alice = await signup(api, "alice")
    await asyncio.gather(*[put(api, alice, "A", q) for q in range(1, 11)])
    cart = (await api.get("/cart", headers=alice)).json()
    assert len(cart["items"]) == 1
    assert (await stock_row(api._transport.app.state.pool, "A"))["reserved"] == cart["items"][0]["qty"]


async def test_checkout_the_cart(api):
    pool = api._transport.app.state.pool
    alice = await signup(api, "alice")
    await put(api, alice, "A", 1)
    cart = (await put(api, alice, "B", 2)).json()
    r = await api.post("/checkout", headers={**alice, "Idempotency-Key": "c1"},
                       json={"reservation_id": cart["cart_id"], "ship_to": {"x": 0, "y": 0}})
    body = r.json()
    assert r.status_code == 201 and body["status"] == "CONFIRMED"
    assert {i["sku"]: i["qty"] for i in body["items"]} == {"A": 1, "B": 2}
    assert (await api.get("/cart", headers=alice)).json()["items"] == []
    assert await stock_row(pool, "B") == {"sellable": 20, "reserved": 0, "sold": 2}
    assert (await put(api, alice, "C", 1)).json()["cart_id"] != cart["cart_id"]  # a fresh cart


async def test_admin_signup_needs_the_code_and_shoppers_cannot_see_admin_pages(api):
    bad = await api.post("/auth/register", json={"username": "eve", "password": "correct-horse",
                                                 "role": "ADMIN", "admin_code": "guess"})
    assert bad.status_code == 403
    shopper = await signup(api, "alice")
    assert (await api.get("/admin/orders", headers=shopper)).status_code == 403
    assert (await api.post("/admin/demo", headers=shopper)).status_code == 403
    admin = await signup(api, "boss", role="ADMIN", code=ADMIN_CODE)
    assert (await api.get("/me", headers=admin)).json()["role"] == "ADMIN"
    assert (await api.get("/admin/orders", headers=admin)).status_code == 200


async def order(api, user, key, lines, at):
    r = await api.post("/checkout", headers={**user, "Idempotency-Key": key},
                       json={"lines": lines, "ship_to": {"x": at[0], "y": at[1]}})
    assert r.status_code == 201, r.text
    return r.json()["order_id"]


async def test_admin_sees_which_warehouse_ships_and_why(api):
    alice = await signup(api, "alice")
    admin = await signup(api, "boss", role="ADMIN", code=ADMIN_CODE)
    abc = [{"sku": s, "qty": 1} for s in "ABC"]
    ab = [{"sku": s, "qty": 1} for s in "AB"]
    o1 = await order(api, alice, "o1", abc, (0, 0))    # only W2 has all three
    o2 = await order(api, alice, "o2", ab, (0, 0))     # W1 and W2 both have A+B: W1 is nearer
    o3 = await order(api, alice, "o3", ab, (35, 0))    # ... and from the east, W2 is nearer

    rows = {o["order_id"]: o for o in (await api.get("/admin/orders", headers=admin)).json()}
    assert [n["node_id"] for n in rows[o1]["fulfilment"]] == ["W2"]
    assert "only location that has enough of every item" in rows[o1]["why"]["summary"]
    assert [n["node_id"] for n in rows[o2]["fulfilment"]] == ["W1"]
    assert "2 locations have enough of every item; W1 is the nearest" in rows[o2]["why"]["summary"]
    assert [n["node_id"] for n in rows[o3]["fulfilment"]] == ["W2"]
    assert rows[o1]["username"] == "alice" and rows[o1]["fulfilment"][0]["distance_km"] == 40.0

    inv = {n["node_id"]: n for n in (await api.get("/admin/inventory", headers=admin)).json()}
    w2 = {s["sku"]: s for s in inv["W2"]["stock"]}
    assert w2["C"]["allocated"] == 1 and w2["A"]["allocated"] == 2  # o1 and o3
