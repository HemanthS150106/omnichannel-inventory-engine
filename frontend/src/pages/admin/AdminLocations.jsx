import { Fragment, useState } from "react";
import { usePoll } from "../../hooks.js";

/** Locations page: every warehouse and store backroom, its position, and its stock. */
export default function AdminLocations() {
  const [nodes] = usePoll("/admin/inventory", 5000);
  const [kind, setKind] = useState("ALL");
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState(null);

  const all = nodes || [];
  const rows = all.filter((n) => (kind === "ALL" || n.kind === kind)
    && (!query || `${n.node_id} ${n.name}`.toLowerCase().includes(query.toLowerCase())));
  const sum = (n, k) => n.stock.reduce((t, s) => t + s[k], 0);
  const warehouses = all.filter((n) => n.kind === "WAREHOUSE").length;

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Locations</h1>
          <p className="muted">{warehouses} warehouses and {all.length - warehouses} store backrooms. Click one to see its stock.
            Positions are map coordinates in km; distances to the customer decide between locations that can ship an order.</p>
        </div>
      </div>
      <div className="toolbar">
        <input placeholder="Search by id or name" value={query} onChange={(e) => setQuery(e.target.value)} />
        <select value={kind} onChange={(e) => setKind(e.target.value)}>
          <option value="ALL">Warehouses and stores</option>
          <option value="WAREHOUSE">Warehouses only</option>
          <option value="STORE">Stores only</option>
        </select>
        <span className="muted small">{rows.length} shown</span>
      </div>
      <section className="card flush">
        <table className="table">
          <thead><tr><th>Location</th><th>Type</th><th>Position</th><th className="num">Products</th>
            <th className="num">On hand</th><th className="num">Safety</th><th className="num">Shipped</th><th className="num">Free</th></tr></thead>
          <tbody>
            {rows.map((n) => (
              <Fragment key={n.node_id}>
                <tr className="click" onClick={() => setOpen(open === n.node_id ? null : n.node_id)}>
                  <td><span className={`node ${n.kind}`}>{n.node_id}</span>{n.name}</td>
                  <td>{n.kind === "STORE" ? "Store" : "Warehouse"}</td>
                  <td className="muted">({n.x}, {n.y})</td>
                  <td className="num">{n.stock.length}</td>
                  <td className="num">{sum(n, "on_hand")}</td>
                  <td className="num">{sum(n, "safety_stock") || "—"}</td>
                  <td className="num">{sum(n, "allocated")}</td>
                  <td className="num"><strong>{sum(n, "free")}</strong></td>
                </tr>
                {open === n.node_id && (
                  <tr className="detail"><td colSpan={8}>
                    <table className="table">
                      <thead><tr><th>Product</th><th className="num">On hand</th><th className="num">Safety</th><th className="num">Shipped</th><th className="num">Free</th></tr></thead>
                      <tbody>
                        {n.stock.map((s) => (
                          <tr key={s.sku}>
                            <td>{s.name} <span className="muted small">{s.sku}</span></td>
                            <td className="num">{s.on_hand}</td>
                            <td className="num">{s.safety_stock || "—"}</td>
                            <td className="num">{s.allocated}</td>
                            <td className="num"><strong>{s.free}</strong></td>
                          </tr>
                        ))}
                        {n.stock.length === 0 && <tr><td colSpan={5} className="muted">No stock.</td></tr>}
                      </tbody>
                    </table>
                  </td></tr>
                )}
              </Fragment>
            ))}
          </tbody>
        </table>
      </section>
    </>
  );
}
