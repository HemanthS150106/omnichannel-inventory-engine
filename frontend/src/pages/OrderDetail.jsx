import { Link, useParams } from "react-router-dom";
import { FINAL, money, STATUS_TEXT } from "../api.js";
import { usePoll } from "../hooks.js";

const EXPLAIN = {
  CONFIRMED: "Payment received and your order is being packed.",
  PAYMENT_UNKNOWN: "The payment provider did not answer in time. Your items stay reserved while we confirm whether you were charged; this takes a few seconds.",
  PAYMENT_PENDING: "Charging your card…",
  PAID: "Payment received, choosing the warehouse…",
  PAYMENT_DECLINED: "Your card was declined. You were not charged and the items went back on sale.",
  PAYMENT_FAILED: "The payment did not go through. You were not charged and the items went back on sale.",
  FAILED: "We could not fulfil this order and refunded you.",
};

function Packages({ order }) {
  // One package per shipping location; a line can be split (e.g. 4 from one warehouse + 1 from another).
  const names = Object.fromEntries(order.items.map((i) => [i.sku, i.name]));
  const byNode = {};
  for (const a of order.allocations) (byNode[a.node_id] ||= { name: a.node_name || a.node_id, items: [] }).items.push(a);
  const packages = Object.values(byNode);
  return (
    <>
      <h2 style={{ marginTop: 18 }}>Ships in {packages.length} package{packages.length > 1 ? "s" : ""}</h2>
      {packages.map((p, i) => (
        <div key={p.name} className="package">
          <div className="package-head"><span>Package {i + 1} of {packages.length}</span><span className="muted small">from {p.name}</span></div>
          {p.items.map((a) => <div key={a.sku}>{a.qty}× {names[a.sku] || a.sku}</div>)}
        </div>
      ))}
    </>
  );
}

export default function OrderDetail() {
  const { id } = useParams();
  const [order, error] = usePoll(`/orders/${id}`, 1500);
  if (error) return <p className="error">{error.status === 404 ? "Order not found." : error.message}</p>;
  if (!order) return <p className="muted">Loading…</p>;
  const waiting = !FINAL.has(order.status);

  return (
    <div className="narrow">
      <Link to="/orders" className="muted">← My orders</Link>
      <section className="card">
        <div className="card-head">
          <h1>Order #{order.order_id.slice(0, 8)}</h1>
          <span className={`pill big ${order.status}`}>{waiting && <span className="spinner" />}{STATUS_TEXT[order.status]}</span>
        </div>
        <p>{EXPLAIN[order.status]}</p>
        <table className="table">
          <thead><tr><th>Item</th><th className="num">Qty</th><th className="num">Price</th></tr></thead>
          <tbody>
            {order.items.map((i) => (
              <tr key={i.sku}><td>{i.name}</td><td className="num">{i.qty}</td><td className="num">{money(i.price * i.qty)}</td></tr>
            ))}
          </tbody>
          <tfoot><tr><td>Total</td><td /><td className="num"><strong>{money(order.amount)}</strong></td></tr></tfoot>
        </table>
        {order.status === "CONFIRMED" && <Packages order={order} />}
      </section>
    </div>
  );
}
