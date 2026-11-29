import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { useApi } from "./hooks.js";

/*
 * The cart is a stock hold on the server. Adding an item takes it out of "available" for every
 * shopper immediately. The hold lasts 5 minutes from the shopper's last activity: any cart change
 * renews it, and so does activity on the page (pinged at most every 30 s). After 5 idle minutes
 * the server releases it and the stock goes back on sale.
 */
const CartContext = createContext(null);
const PING_EVERY_MS = 30_000;

export function CartProvider({ children }) {
  const call = useApi();
  const [cart, setCart] = useState({ items: [], total: 0, seconds_left: null, cart_id: null });
  const [error, setError] = useState(null);
  const lastPing = useRef(0);
  const hasItems = cart.items.length > 0;

  const reload = useCallback(async () => {
    try { setCart((await call("/cart")).data); } catch { /* shown by pages that need it */ }
  }, [call]);

  useEffect(() => { reload(); const t = setInterval(reload, 3000); return () => clearInterval(t); }, [reload]);

  // Activity keeps the hold alive. No activity -> no pings -> the server releases the cart after 5 min.
  useEffect(() => {
    if (!hasItems) return undefined;
    const onActivity = () => {
      if (Date.now() - lastPing.current < PING_EVERY_MS) return;
      lastPing.current = Date.now();
      call("/cart/touch", { method: "POST" }).then((r) => setCart(r.data)).catch(() => {});
    };
    const events = ["pointerdown", "keydown", "scroll", "mousemove"];
    events.forEach((e) => window.addEventListener(e, onActivity, { passive: true }));
    return () => events.forEach((e) => window.removeEventListener(e, onActivity));
  }, [hasItems, call]);

  const setQty = useCallback(async (sku, qty) => {
    setError(null);
    try {
      const r = await call(`/cart/items/${encodeURIComponent(sku)}`, { method: "PUT", body: { qty } });
      lastPing.current = Date.now();
      setCart(r.data);
      return true;
    } catch (e) {
      setError(e.body?.error === "OUT_OF_STOCK" ? { sku, text: "Not enough stock left for that." } : { sku, text: e.message });
      return false;
    }
  }, [call]);

  const clear = useCallback(async () => { setCart((await call("/cart", { method: "DELETE" })).data); }, [call]);

  const qtyOf = useCallback((sku) => cart.items.find((i) => i.sku === sku)?.qty || 0, [cart]);
  const count = cart.items.reduce((n, i) => n + i.qty, 0);

  const value = useMemo(() => ({ cart, count, qtyOf, setQty, clear, reload, error, setError }),
    [cart, count, qtyOf, setQty, clear, reload, error]);
  return <CartContext.Provider value={value}>{children}</CartContext.Provider>;
}

export const useCart = () => useContext(CartContext);
