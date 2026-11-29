import { Fragment, useMemo, useState } from "react";
import { usePoll } from "../../hooks.js";

/** Products page: online availability per product; click one to see which locations stock it. */
export default function AdminInventory() {
  const [pool] = usePoll("/stock", 2000);
  const [nodes] = usePoll("/admin/inventory", 5000);
  const [open, setOpen] = useState(null);
  const [query, setQuery] = useState("");

  const where = useMemo(() => {
    const m = {};
    for (const n of nodes || []) for (const s of n.stock) (m[s.sku] ||= []).push({ ...s, node: n });
    for (const k in m) m[k].sort((a, b) => b.free - a.free || a.node.node_id.localeCompare(b.node.node_id));
    return m;
  }, [nodes]);

  const rows = (pool || []).filter((p) => !query || `${p.name} ${p.sku} ${p.category}`.toLowerCase().includes(query.toLowerCase()));

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Products</h1>
          <p className="muted">Online availability per product (shared by all shoppers), and where each product is stocked.
            Click a product to see its warehouses and stores. Safety stock is never sold online. "Shards" is how many counter
            rows the product's stock is split over, so shoppers of the same hot product do not queue on one row.</p>
        </div>
      </div>
      <div className="toolbar">
        <input placeholder="Search products" value={query} onChange={(e) => setQuery(e.target.value)} />
        <span className="muted small">{rows.length} products</span>
      </div>
      <section className="card flush">
        <table className="table">
          <thead><tr><th>Product</th><th>Category</th><th className="num">Sellable</th><th className="num">In carts</th>
            <th className="num">Sold</th><th className="num">Available</th><th className="num">Shards</th><th className="bar-cell" /></tr></thead>
          <tbody>
            {rows.map((p) => (
              <Fragment key={p.sku}>
                <tr className="click" onClick={() => setOpen(open === p.sku ? null : p.sku)}>
                  <td><strong>{p.name}</strong> <span className="muted small">{p.sku}</span></td>
                  <td>{p.category}</td>
                  <td className="num">{p.sellable}</td>
                  <td className="num">{p.reserved}</td>
                  <td className="num">{p.sold}</td>
                  <td className="num"><strong>{p.available}</strong></td>
                  <td className="num">{p.shards}</td>
                  <td className="bar-cell"><div className="mini-bar"><span style={{ width: `${p.sellable ? 100 * p.available / p.sellable : 0}%` }} /></div></td>
                </tr>
                {open === p.sku && (
                  <tr className="detail"><td colSpan={8}>
                    <table className="table">
                      <thead><tr><th>Location</th><th>Type</th><th className="num">On hand</th><th className="num">Safety</th><th className="num">Shipped</th><th className="num">Free</th></tr></thead>
                      <tbody>
                        {(where[p.sku] || []).map((s) => (
                          <tr key={s.node.node_id}>
                            <td><span className={`node ${s.node.kind}`}>{s.node.node_id}</span>{s.node.name}</td>
                            <td>{s.node.kind === "STORE" ? "Store" : "Warehouse"}</td>
                            <td className="num">{s.on_hand}</td>
                            <td className="num">{s.safety_stock || "—"}</td>
                            <td className="num">{s.allocated}</td>
                            <td className="num"><strong>{s.free}</strong></td>
                          </tr>
                        ))}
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
