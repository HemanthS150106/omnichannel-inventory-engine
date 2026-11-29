import { useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { money, newKey } from "../api.js";
import { useCart } from "../cart.jsx";
import { mmss, useApi, useCountdown, usePoll } from "../hooks.js";

// One Idempotency-Key per cart: if "Place order" is clicked twice, or retried after a network
// error, the server returns the same order instead of charging twice.
function keyFor(cartId) {
  const k = `checkoutKey:${cartId}`;
  let v = sessionStorage.getItem(k);
  if (!v) { v = newKey(); sessionStorage.setItem(k, v); }
  return v;
}

export default function Cart() {
  const { cart, setQty, clear, reload, error } = useCart();
  const call = useApi();
  const navigate = useNavigate();
  const left = useCountdown(cart.seconds_left);
  const [areas] = usePoll("/areas", 60000);
  const [area, setArea] = useState(() => sessionStorage.getItem("area") || "");
  useEffect(() => {
    if (areas?.length && !areas.some((a) => a.id === area)) setArea(areas[0].id);
  }, [areas, area]);
  useEffect(() => { if (area) sessionStorage.setItem("area", area); }, [area]);
  const [placing, setPlacing] = useState(false);
  const [problem, setProblem] = useState("");

  const place = async () => {
    setPlacing(true); setProblem("");
    const a = (areas || []).find((d) => d.id === area) || { x: 0, y: 0 };
    try {
      const { data } = await call("/checkout", {
        method: "POST", idempotencyKey: keyFor(cart.cart_id),
        body: { reservation_id: cart.cart_id, ship_to: { x: a.x, y: a.y } },
      });
      await reload();
      navigate(`/orders/${data.order_id}`);
    } catch (e) {
      if (e.status === 402) { await reload(); navigate(`/orders/${e.body.order_id}`); return; }
      if (e.status === 410) setProblem("Your cart expired after 5 minutes without activity, so the items went back on sale. Add them again.");
      else setProblem(e.message);
      await reload();
    } finally { setPlacing(false); }
  };

  if (!cart.items.length) {
    return (
      <div className="empty">
        <h1>Your cart is empty</h1>
        <p className="muted">Items you add are held for 5 minutes from your last activity.</p>
        {problem && <p className="error">{problem}</p>}
        <Link to="/shop" className="button primary">Browse the shop</Link>
      </div>
    );
  }

  return (
    <div className="two-col">
      <section className="card">
        <div className="card-head">
          <h1>Your cart</h1>
          <button className="link danger" onClick={clear}>Empty cart</button>
        </div>
        <div className="notice slim">Held for you for <strong>{mmss(left)}</strong>. Changing your cart or using the page restarts the 5-minute timer.</div>
        <table className="table">
          <thead><tr><th>Item</th><th className="num">Price</th><th className="num">Qty</th><th className="num">Subtotal</th><th /></tr></thead>
          <tbody>
            {cart.items.map((i) => (
              <tr key={i.sku}>
                <td><strong>{i.name}</strong><div className="muted small">SKU {i.sku}</div>
                  {error?.sku === i.sku && <div className="error small">{error.text}</div>}</td>
                <td className="num">{money(i.price)}</td>
                <td className="num">
                  <div className="stepper small">
                    <button onClick={() => setQty(i.sku, i.qty - 1)}>−</button><span>{i.qty}</span>
                    <button onClick={() => setQty(i.sku, i.qty + 1)}>+</button>
                  </div>
                </td>
                <td className="num">{money(i.subtotal)}</td>
                <td className="num"><button className="link danger" onClick={() => setQty(i.sku, 0)}>Remove</button></td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>

      <aside className="card summary">
        <h2>Checkout</h2>
        <label>Deliver to
          <select value={area} onChange={(e) => setArea(e.target.value)}>
            {(areas || []).map((d) => <option key={d.id} value={d.id}>{d.name}</option>)}
          </select>
        </label>
        <div className="sum-row"><span>Total</span><strong>{money(cart.total)}</strong></div>
        <p className="muted small">We ship from a single warehouse or store whenever one has everything in your order, choosing the
          nearest. Otherwise we use as few packages as possible.</p>
        {problem && <p className="error">{problem}</p>}
        <button className="primary wide" onClick={place} disabled={placing}>{placing ? "Placing order…" : "Place order"}</button>
      </aside>
    </div>
  );
}
