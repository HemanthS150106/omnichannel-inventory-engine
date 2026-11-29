import { Fragment, useState } from "react";
import { areaName, money, STATUS_TEXT } from "../../api.js";
import { usePoll } from "../../hooks.js";


function Why({ o }) {
  const w = o.why;
  if (!w) return <p className="muted">{o.failure || "Not allocated (the order did not complete)."}</p>;
  return (
    <div className="why">
      <p className="why-summary">{w.summary}</p>
      {w.single_location_candidates?.length > 0 && (
        <p className="muted small">Locations that could ship the whole order alone:{" "}
          {w.single_location_candidates.map((c) => `${c.node_id} (${Math.round(c.distance_km * 10) / 10} km)`).join(", ")}</p>
      )}
      {w.nodes.map((n) => (
        <div key={n.node_id} className="why-node chosen">
          <strong>{n.node_id}</strong> · {Math.round(n.distance_km * 10) / 10} km · ships {n.ships.map((s) => `${s.qty}× ${s.sku}`).join(", ")}
        </div>
      ))}
      {w.rejected_closer_nodes.map((n) => (
        <div key={n.node_id} className="why-node rejected">
          <strong>{n.node_id}</strong> · {Math.round(n.distance_km * 10) / 10} km · {n.reason}
        </div>
      ))}
      <p className="muted small">Nearest-per-item would have used {w.vs_greedy.greedy_shipments} shipment(s);
        this plan uses {w.vs_greedy.chosen_shipments}. {o.optimal ? "Proven optimal." : "Best plan found within the search budget."}</p>
    </div>
  );
}

export default function AdminOrders() {
  const [orders, error] = usePoll("/admin/orders?limit=100", 3000);
  const [areas] = usePoll("/areas", 60000);
  const [open, setOpen] = useState(null);

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Orders</h1>
          <p className="muted">Every customer's orders and the warehouse or store each one ships from. Rule: one location
            with everything wins; if several have everything, the nearest; otherwise the fewest shipments, then the shortest distance.
            Click an order to see why.</p>
        </div>
      </div>
      {error && <p className="error">{error.message}</p>}
      <section className="card flush">
        <table className="table">
          <thead><tr><th>Placed</th><th>Customer</th><th>Items</th><th>Deliver to</th><th>Ships from</th><th>Status</th><th className="num">Total</th></tr></thead>
          <tbody>
            {(orders || []).map((o) => (
              <Fragment key={o.order_id}>
                <tr className="click" onClick={() => setOpen(open === o.order_id ? null : o.order_id)}>
                  <td className="nowrap">{new Date(o.created_at).toLocaleTimeString()}</td>
                  <td>{o.username || "—"}</td>
                  <td className="items">{o.items.map((i) => <div key={i.sku}>{i.qty}× {i.name}</div>)}</td>
                  <td>{areaName(areas, o.ship_to)}</td>
                  <td>
                    {o.fulfilment.length === 0 && <span className="muted">—</span>}
                    {o.fulfilment.map((n) => (
                      <div key={n.node_id} className="ship-from">
                        <span className={`node ${n.kind}`}>{n.node_id}</span>
                        <span className="muted small">{n.name || (n.kind === "STORE" ? "store" : "warehouse")} · {n.distance_km} km
                          {o.fulfilment.length > 1 && ` · ${n.items.map((i) => `${i.qty}× ${i.sku}`).join(", ")}`}</span>
                      </div>
                    ))}
                  </td>
                  <td><span className={`pill ${o.status}`}>{STATUS_TEXT[o.status] || o.status}</span></td>
                  <td className="num">{money(o.amount)}</td>
                </tr>
                {open === o.order_id && (
                  <tr className="detail"><td colSpan={7}><Why o={o} /></td></tr>
                )}
              </Fragment>
            ))}
            {orders && orders.length === 0 && <tr><td colSpan={7} className="muted">No orders yet.</td></tr>}
          </tbody>
        </table>
      </section>
    </>
  );
}
