// Thin fetch wrapper. All API calls go through nginx under /api, which balances them across the replicas.

export class ApiError extends Error {
  constructor(status, body) {
    // FastAPI validation errors (422) carry a list of {loc, msg}; our own errors carry a string.
    const detail = Array.isArray(body?.detail)
      ? body.detail.map((d) => `${d.loc?.[d.loc.length - 1] ?? ""}: ${d.msg}`).join("; ")
      : body?.detail;
    super(detail || body?.error || `HTTP ${status}`);
    this.status = status;
    this.body = body || {};
  }
}

export async function api(path, { method = "GET", body, token, idempotencyKey } = {}) {
  const headers = { "Content-Type": "application/json" };
  if (token) headers.Authorization = `Bearer ${token}`;
  if (idempotencyKey) headers["Idempotency-Key"] = idempotencyKey;
  const res = await fetch(`/api${path}`, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = { detail: text }; }
  if (!res.ok && res.status !== 202) throw new ApiError(res.status, data);
  return { status: res.status, data };
}

export const money = (minor) => `$${(minor / 100).toFixed(2)}`;

export const newKey = () => crypto.randomUUID();

export const STATUS_TEXT = {
  CONFIRMED: "Confirmed",
  PAYMENT_PENDING: "Processing payment",
  PAYMENT_UNKNOWN: "Confirming payment",
  PAID: "Paid, picking warehouse",
  PAYMENT_DECLINED: "Payment declined",
  PAYMENT_FAILED: "Payment failed",
  FAILED: "Failed, refunded",
};
export const FINAL = new Set(["CONFIRMED", "PAYMENT_DECLINED", "PAYMENT_FAILED", "FAILED"]);

// Delivery areas come from the loaded dataset (GET /areas): a name and map coordinates in km.
export const areaName = (areas, { x, y }) =>
  (areas || []).find((a) => a.x === x && a.y === y)?.name || `(${x}, ${y}) km`;

export const ICONS = {
  Footwear: "👟", Outerwear: "🧥", Tops: "👕", Bottoms: "👖", Sports: "🏃", Accessories: "🧣", Bags: "🎒",
};
