import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { ICONS, money } from "../api.js";
import { useCart } from "../cart.jsx";
import { mmss, useCountdown, usePoll } from "../hooks.js";

function Stepper({ value, max, onChange, busy }) {
  return (
    <div className="stepper">
      <button onClick={() => onChange(value - 1)} disabled={busy} aria-label="one less">−</button>
      <span>{value}</span>
      <button onClick={() => onChange(value + 1)} disabled={busy || max <= 0} aria-label="one more">+</button>
    </div>
  );
}

function Product({ p }) {
  const { qtyOf, setQty, error } = useCart();
  const [busy, setBusy] = useState(false);
  const inCart = qtyOf(p.sku);
  const change = async (q) => { setBusy(true); await setQty(p.sku, Math.max(0, q)); setBusy(false); };
  const stockClass = p.available === 0 ? "out" : p.available <= 3 ? "low" : "ok";

  return (
    <div className="product">
      <div className="product-img">{ICONS[p.category] || "📦"}</div>
      <div className="product-body">
        <div className="product-name">{p.name}</div>
        <div className="muted small">{p.category ? `${p.category} · ` : ""}SKU {p.sku}</div>
        <div className="product-row">
          <span className="price">{money(p.price)}</span>
          <span className={`stock ${stockClass}`}>
            {p.available === 0 ? "Sold out" : `${p.available} left`}
          </span>
        </div>
        {(p.reserved > 0 || p.sold > 0) && <div className="muted small">{p.reserved} in shoppers' carts · {p.sold} sold</div>}
        {inCart === 0
          ? <button className="primary wide" disabled={busy || p.available === 0} onClick={() => change(1)}>
              {p.available === 0 ? "Sold out" : "Add to cart"}
            </button>
          : <div className="in-cart"><span>In your cart</span><Stepper value={inCart} max={p.available} onChange={change} busy={busy} /></div>}
        {error?.sku === p.sku && <p className="error small">{error.text}</p>}
      </div>
    </div>
  );
}

export default function Shop() {
  const [stock, error] = usePoll("/stock", 2000);
  const { cart, count } = useCart();
  const left = useCountdown(cart.seconds_left);
  const [query, setQuery] = useState("");
  const [category, setCategory] = useState("All");
  const [inStockOnly, setInStockOnly] = useState(false);

  const categories = useMemo(() => ["All", ...new Set((stock || []).map((p) => p.category).filter(Boolean))], [stock]);
  const shown = (stock || []).filter((p) =>
    (category === "All" || p.category === category)
    && (!inStockOnly || p.available > 0)
    && (!query || `${p.name} ${p.sku}`.toLowerCase().includes(query.toLowerCase())));
  const units = (stock || []).reduce((n, p) => n + p.available, 0);

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Shop</h1>
          <p className="muted">{stock ? `${stock.length} products · ${units} units available right now. ` : ""}
            Stock is live and shared by every shopper: adding to your cart holds the item for you, so others see it go down straight away.</p>
        </div>
      </div>
      {count > 0 && (
        <div className="notice">
          <span><strong>{count} item{count > 1 ? "s" : ""}</strong> held for you · <strong>{mmss(left)}</strong> left.
            The timer restarts whenever you are active; after 5 idle minutes the items go back on sale.</span>
          <Link to="/cart" className="button primary">Go to cart</Link>
        </div>
      )}
      <div className="filters">
        <input className="search" placeholder="Search products or SKU" value={query} onChange={(e) => setQuery(e.target.value)} />
        <div className="chips">
          {categories.map((c) => (
            <button key={c} className={`chip ${c === category ? "on" : ""}`} onClick={() => setCategory(c)}>
              {c !== "All" && <span>{ICONS[c]}</span>} {c}
            </button>
          ))}
        </div>
        <label className="check"><input type="checkbox" checked={inStockOnly} onChange={(e) => setInStockOnly(e.target.checked)} /> In stock only</label>
      </div>
      {error && <p className="error">Could not load stock: {error.message}</p>}
      <div className="grid">
        {shown.map((p) => <Product key={p.sku} p={p} />)}
      </div>
      {stock && shown.length === 0 && <p className="muted center">No products match.</p>}
    </>
  );
}
