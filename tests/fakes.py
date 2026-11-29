"""In-process fake payment provider with scripted outcomes (the HTTP mock lives in harness/)."""
import asyncio

from app.payment import CHARGED, DECLINED, NOT_CHARGED, UNKNOWN


class FakePayments:
    def __init__(self, default: str = CHARGED, delay_s: float = 0.0):
        self.default = default
        self.delay_s = delay_s
        self.script: list[str] = []       # outcomes for the next charge() calls, in order
        self.truth: dict[str, str] = {}   # what the provider really did per key
        self.charge_calls = 0
        self.refunds: list[str] = []
        self.void_answers: list[str] = []  # scripted answers for resolve(); default: the truth

    async def charge(self, key: str, amount: int) -> str:
        self.charge_calls += 1
        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        if key in self.truth:
            return self.truth[key] if self.truth[key] != "VOIDED" else UNKNOWN
        outcome = self.script.pop(0) if self.script else self.default
        if outcome == "TIMEOUT_CHARGED":
            self.truth[key] = CHARGED
            return UNKNOWN
        if outcome == "TIMEOUT_NOT_CHARGED":
            self.truth[key] = DECLINED
            return UNKNOWN
        self.truth[key] = outcome
        return outcome

    async def resolve(self, key: str) -> str:
        if self.void_answers:
            return self.void_answers.pop(0)
        truth = self.truth.setdefault(key, "VOIDED")
        return CHARGED if truth == CHARGED else NOT_CHARGED

    async def refund(self, key: str) -> bool:
        self.refunds.append(key)
        return True

    async def close(self):
        pass
