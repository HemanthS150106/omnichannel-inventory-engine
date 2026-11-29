"""Client for the payment provider. Every call is keyed by the order's payment_key, so retrying any
call is safe: the provider returns the original outcome instead of charging twice.

Outcomes are deliberately three-valued. A timeout or connection error is UNKNOWN, never DECLINED:
the provider may have charged the card.
"""
import httpx

CHARGED, DECLINED, UNKNOWN = "CHARGED", "DECLINED", "UNKNOWN"
NOT_CHARGED = "NOT_CHARGED"


class HttpPaymentClient:
    def __init__(self, base_url: str, timeout_s: float):
        self._http = httpx.AsyncClient(base_url=base_url, timeout=timeout_s)

    async def charge(self, key: str, amount: int) -> str:
        try:
            r = await self._http.post("/charges", json={"key": key, "amount": amount})
        except httpx.HTTPError:
            return UNKNOWN
        if r.status_code == 200 and r.json().get("status") == "CHARGED":
            return CHARGED
        if r.status_code == 402:
            return DECLINED
        return UNKNOWN

    async def resolve(self, key: str) -> str:
        """Turn UNKNOWN into a definite answer: void-or-confirm.

        POST /charges/{key}/void tells the provider "if you have not charged this key, never do".
        Its answer is final: VOIDED (or DECLINED) => NOT_CHARGED, CHARGED => CHARGED.
        This closes the race where our original charge request is still in flight.
        """
        try:
            r = await self._http.post(f"/charges/{key}/void")
        except httpx.HTTPError:
            return UNKNOWN
        if r.status_code != 200:
            return UNKNOWN
        status = r.json().get("status")
        if status == CHARGED:
            return CHARGED
        if status in ("VOIDED", DECLINED):
            return NOT_CHARGED
        return UNKNOWN

    async def refund(self, key: str) -> bool:
        try:
            r = await self._http.post(f"/charges/{key}/refund")
        except httpx.HTTPError:
            return False
        return r.status_code == 200

    async def close(self):
        await self._http.aclose()
