import os
import socket
import uuid
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Settings:
    database_url: str = os.getenv("DATABASE_URL", "postgresql://app:app@localhost:5432/inventory")
    payment_url: str = os.getenv("PAYMENT_URL", "http://localhost:9000")
    reservation_ttl_s: int = int(os.getenv("RESERVATION_TTL_SECONDS", "300"))
    payment_timeout_s: float = float(os.getenv("PAYMENT_TIMEOUT_SECONDS", "2.0"))
    sweep_interval_s: float = float(os.getenv("SWEEP_INTERVAL_SECONDS", "1.0"))
    # A saga lease must comfortably exceed the time one step can take (payment timeout + DB work).
    saga_lease_s: int = int(os.getenv("SAGA_LEASE_SECONDS", "15"))
    recovery_interval_s: float = float(os.getenv("RECOVERY_INTERVAL_SECONDS", "1.0"))
    idempotency_wait_s: float = float(os.getenv("IDEMPOTENCY_WAIT_SECONDS", "30"))
    allocation_budget: int = int(os.getenv("ALLOCATION_NODE_BUDGET", "20000"))
    session_ttl_s: int = int(os.getenv("SESSION_TTL_SECONDS", "86400"))
    # Anyone who knows this code can create an admin account. Empty = admin sign-up disabled.
    admin_signup_code: str = os.getenv("ADMIN_SIGNUP_CODE", "")
    # Hot-SKU handling: each SKU's online stock is split over up to this many counter rows.
    stock_shards: int = int(os.getenv("STOCK_SHARDS", "8"))
    background: bool = os.getenv("BACKGROUND_WORKERS", "1") == "1"
    # Unique per process: used as the saga lease owner.
    replica_id: str = field(default_factory=lambda: f"{socket.gethostname()}-{uuid.uuid4().hex[:6]}")


settings = Settings()
