"""Accounts and sessions.

* Passwords: PBKDF2-SHA256, per-user random salt, iteration count stored with the hash. Hashing is
  CPU-heavy on purpose, so it runs in a worker thread and never stalls the replica's event loop.
* Sessions: an opaque random bearer token. Only its SHA-256 is stored, in Postgres, so any replica
  can check it and a user stays logged in when the replica that logged them in dies.
* Unknown username and wrong password give the same error, after the same amount of hashing work.
"""
import asyncio
import hashlib
import hmac
import os
import re
import secrets
import uuid

import asyncpg

from .errors import BadCredentials, Forbidden, InvalidSignup, UsernameTaken

ITERATIONS = 200_000
USERNAME = re.compile(r"^[a-z0-9_.-]{3,32}$")
MIN_PASSWORD = 8
_dummy_hash: str | None = None


def hash_password(password: str, iterations: int | None = None) -> str:
    it = iterations or ITERATIONS
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, it)
    return f"pbkdf2_sha256${it}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    _, it, salt, dk = stored.split("$")
    got = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(it))
    return hmac.compare_digest(got.hex(), dk)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def normalise_username(username: str) -> str:
    return username.strip().lower()


async def register(conn: asyncpg.Connection, username: str, password: str, role: str = "USER",
                   admin_code: str | None = None, expected_admin_code: str = "") -> dict:
    """Shoppers sign up freely. An admin account needs the deployment's admin sign-up code."""
    name = normalise_username(username)
    if role not in ("USER", "ADMIN"):
        raise InvalidSignup("role must be USER or ADMIN")
    if role == "ADMIN" and not (expected_admin_code and admin_code
                                and hmac.compare_digest(admin_code, expected_admin_code)):
        raise Forbidden("wrong admin sign-up code")
    if not USERNAME.match(name):
        raise InvalidSignup("username must be 3-32 characters: letters, digits, '_', '.', '-'")
    if len(password) < MIN_PASSWORD:
        raise InvalidSignup(f"password must be at least {MIN_PASSWORD} characters")
    pw_hash = await asyncio.to_thread(hash_password, password)
    uid = await conn.fetchval(
        """INSERT INTO users (id, username, password_hash, role) VALUES ($1, $2, $3, $4)
           ON CONFLICT (username) DO NOTHING RETURNING id""",
        uuid.uuid4(), name, pw_hash, role,
    )
    if uid is None:
        raise UsernameTaken(f"username {name} is taken")
    return {"user_id": str(uid), "username": name, "role": role}


async def login(conn: asyncpg.Connection, username: str, password: str, ttl_s: int) -> dict:
    global _dummy_hash
    name = normalise_username(username)
    row = await conn.fetchrow("SELECT id, username, password_hash, role FROM users WHERE username = $1", name)
    if row is None:
        # Same hashing cost as a real check, so response time does not reveal which usernames exist.
        _dummy_hash = _dummy_hash or hash_password("not-a-real-password")
        await asyncio.to_thread(verify_password, password, _dummy_hash)
        raise BadCredentials("wrong username or password")
    if not await asyncio.to_thread(verify_password, password, row["password_hash"]):
        raise BadCredentials("wrong username or password")
    token = secrets.token_urlsafe(32)
    expires_at = await conn.fetchval(
        """INSERT INTO sessions (token_hash, user_id, expires_at)
           VALUES ($1, $2, now() + make_interval(secs => $3)) RETURNING expires_at""",
        token_hash(token), row["id"], float(ttl_s),
    )
    return {"token": token, "user_id": str(row["id"]), "username": row["username"], "role": row["role"],
            "expires_at": expires_at.isoformat()}


async def user_for_token(conn: asyncpg.Connection, token: str) -> dict | None:
    row = await conn.fetchrow(
        """SELECT u.id, u.username, u.role FROM sessions s JOIN users u ON u.id = s.user_id
           WHERE s.token_hash = $1 AND s.expires_at > now()""",
        token_hash(token),
    )
    return {"id": row["id"], "username": row["username"], "role": row["role"]} if row else None


async def logout(conn: asyncpg.Connection, token: str) -> None:
    await conn.execute("DELETE FROM sessions WHERE token_hash = $1", token_hash(token))
