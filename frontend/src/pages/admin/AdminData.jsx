import { useState } from "react";
import { useApi } from "../../hooks.js";

export default function AdminData() {
  const call = useApi();
  const [msg, setMsg] = useState("");
  const [busy, setBusy] = useState(false);
  const [armed, setArmed] = useState(false);

  const reset = async () => {
    if (!armed) { setArmed(true); return; }
    setArmed(false); setBusy(true); setMsg("");
    try { await call("/admin/demo", { method: "POST" }); setMsg("Demo shop restored."); }
    catch (e) { setMsg(e.message); }
    finally { setBusy(false); }
  };

  return (
    <div className="narrow">
      <section className="card">
        <h1>Demo data</h1>
        <p>The demo shop is at the problem's scale: <strong>5 warehouses, 200 store backrooms (20 in each of 10 cities),
          50 scarce products, about 1,000 sellable units</strong>. Stores keep 1–2 units of safety stock that online orders cannot use.</p>
        <p>Things to try:</p>
        <ul>
          <li><strong>Two packages:</strong> 5× Wool overcoat. The North warehouse has 4 and the East warehouse has 1, so it ships as 4 + 1.</li>
          <li><strong>One package:</strong> Trail running shoes + Insulated water bottle + Yoga mat to Lakeside or Westbrook. Only the
            Central warehouse has all three, so it ships everything even though nearer locations have some of them.</li>
          <li><strong>Nearest wins:</strong> shoes + bottle to Westbrook ship from the West warehouse (nearer than Central, which also has both).</li>
          <li><strong>Safety stock:</strong> a Lakeside store has 3 pairs of the shoes but keeps 2 back, so 2 pairs to Lakeside come from a warehouse.</li>
          <li><strong>Last unit:</strong> there is exactly 1 Limited-edition rain jacket. Put it in one shopper's cart and every other shopper sees it sold out.</li>
        </ul>
        {armed && <p className="error">This deletes every order and cart and restores the demo stock. Accounts are kept.</p>}
        <button className="primary" onClick={reset} disabled={busy}>
          {busy ? "Resetting…" : armed ? "Yes, reset the shop" : "Reset to demo shop"}
        </button>
        {armed && <button className="link" style={{ marginLeft: 14 }} onClick={() => setArmed(false)}>Cancel</button>}
        {msg && <p>{msg}</p>}
      </section>
    </div>
  );
}
