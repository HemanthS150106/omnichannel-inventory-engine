import { Link } from "react-router-dom";
import { money, STATUS_TEXT } from "../api.js";
import { usePoll } from "../hooks.js";

export default function Orders() {
  const [orders] = usePoll("/orders?limit=50", 3000);
  return (
    <>
      <div className="page-head"><h1>My orders</h1></div>
      {orders && orders.length === 0 && (
        <div className="empty"><p className="muted">No orders yet.</p><Link to="/shop" className="button primary">Start shopping</Link></div>
      )}
      {orders && orders.length > 0 && (
        <section className="card">
          <table className="table">
            <thead><tr><th>Order</th><th>Placed</th><th>Status</th><th className="num">Total</th></tr></thead>
            <tbody>
              {orders.map((o) => (
                <tr key={o.id}>
                  <td><Link to={`/orders/${o.id}`}>#{o.id.slice(0, 8)}</Link></td>
                  <td>{new Date(o.updated_at).toLocaleString()}</td>
                  <td><span className={`pill ${o.state}`}>{STATUS_TEXT[o.state] || o.state}</span></td>
                  <td className="num">{money(o.amount)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
    </>
  );
}
