"""SQLite-backed user accounts and multi-session login tokens.

Passwords are hashed with PBKDF2-HMAC-SHA256 and a random per-user salt.
Session tokens are opaque random strings; only their SHA-256 digest is stored.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from time import time
from typing import Literal
from uuid import UUID, uuid4

from pydantic import Field, StrictStr, ValidationError

from backend.contracts import ContractModel
from backend.storage.connection import LocalDatabase, StorageError

_PBKDF2_ITERATIONS = 200_000
_SESSION_TTL_SECONDS = 7 * 24 * 3600
# Repeated wrong passwords lock that username briefly (in memory, per process).
_MAX_FAILURES = 5
_LOCK_SECONDS = 60.0


class AuthError(ValueError):
    """Safe authentication failure; never echoes passwords or tokens."""


class AuthLockedError(AuthError):
    """Too many failed attempts for this username; retry after the lock expires."""


class UserRecord(ContractModel):
    user_id: UUID
    username: StrictStr = Field(min_length=1, max_length=64)
    created_at: float = Field(ge=0, strict=True)


class SessionRecord(ContractModel):
    session_id: UUID
    user_id: UUID
    username: StrictStr
    expires_at: float = Field(ge=0, strict=True)
    created_at: float = Field(default=0.0, ge=0, strict=True)
    last_login_at: float = Field(default=0.0, ge=0, strict=True)


class WorkspaceState(ContractModel):
    """Per-account workspace choices restored at sign-in. Never prompt/answer text."""

    mode: Literal["local_only", "ask_before_cloud", "auto_cloud", "cloud_only"] = "local_only"
    sensitivity_scope: Literal["unspecified", "non_sensitive", "confidential"] = "unspecified"
    task_hint: (
        Literal["qa", "summarise", "extract", "classify", "reason", "format", "code"] | None
    ) = None
    last_conversation_id: UUID | None = None


def _hash_password(password: str, salt: bytes | None = None) -> str:
    actual_salt = salt if salt is not None else secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), actual_salt, _PBKDF2_ITERATIONS
    )
    return f"pbkdf2_sha256${_PBKDF2_ITERATIONS}${actual_salt.hex()}${digest.hex()}"


def _verify_password(password: str, stored: str) -> bool:
    try:
        scheme, iters_str, salt_hex, digest_hex = stored.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        iterations = int(iters_str)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
    except (ValueError, TypeError):
        return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(actual, expected)


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


class AuthStore:
    def __init__(self, database: LocalDatabase, *, session_ttl: int = _SESSION_TTL_SECONDS) -> None:
        self._database = database
        self._session_ttl = session_ttl
        self._failures: dict[str, tuple[int, float]] = {}

    def register(self, username: str, password: str) -> UserRecord:
        clean = username.strip()
        if not clean or len(clean) > 64 or len(password) < 8 or len(password) > 256:
            raise AuthError("Invalid username or password")
        user_id = uuid4()
        now = time()
        pw_hash = _hash_password(password)
        try:
            with self._database.write() as conn:
                conn.execute(
                    "INSERT INTO users (user_id, username, password_hash, created_at) "
                    "VALUES (?, ?, ?, ?)",
                    (str(user_id), clean, pw_hash, now),
                )
        except StorageError as exc:
            raise AuthError("Could not register user") from exc
        return UserRecord(user_id=user_id, username=clean, created_at=now)

    def login(self, username: str, password: str) -> tuple[str, SessionRecord]:
        clean = username.strip()
        if not clean or not password:
            raise AuthError("Invalid credentials")
        key = clean.casefold()
        failures, locked_until = self._failures.get(key, (0, 0.0))
        if locked_until > time():
            raise AuthLockedError("Too many attempts")
        with self._database.connect() as conn:
            row = conn.execute(
                "SELECT user_id, username, password_hash, created_at FROM users WHERE username = ?",
                (clean,),
            ).fetchone()
        if row is None or not _verify_password(password, str(row[2])):
            failures += 1
            if len(self._failures) > 1024:
                self._failures.clear()
            self._failures[key] = (
                (0, time() + _LOCK_SECONDS) if failures >= _MAX_FAILURES else (failures, 0.0)
            )
            raise AuthError("Invalid credentials")
        self._failures.pop(key, None)
        user_id = UUID(str(row[0]))
        actual_username = str(row[1])
        user_created_at = float(row[3])
        session_id = uuid4()
        token = secrets.token_urlsafe(32)
        now = time()
        expires_at = now + self._session_ttl
        with self._database.write() as conn:
            conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
            conn.execute(
                "INSERT INTO sessions (session_id, user_id, token_hash, expires_at, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (str(session_id), str(user_id), _hash_token(token), expires_at, now),
            )
        return token, SessionRecord(
            session_id=session_id,
            user_id=user_id,
            username=actual_username,
            expires_at=expires_at,
            created_at=user_created_at,
            last_login_at=now,
        )

    def authenticate(self, token: str) -> SessionRecord | None:
        if not token or not token.isascii():
            return None
        now = time()
        with self._database.connect() as conn:
            row = conn.execute(
                "SELECT s.session_id, s.user_id, u.username, s.expires_at, u.created_at, s.created_at "
                "FROM sessions s JOIN users u ON u.user_id = s.user_id "
                "WHERE s.token_hash = ? AND s.expires_at > ?",
                (_hash_token(token), now),
            ).fetchone()
        if row is None:
            return None
        return SessionRecord(
            session_id=UUID(str(row[0])),
            user_id=UUID(str(row[1])),
            username=str(row[2]),
            expires_at=float(row[3]),
            created_at=float(row[4]),
            last_login_at=float(row[5]),
        )

    def logout(self, token: str) -> int:
        if not token or not token.isascii():
            return 0
        with self._database.write() as conn:
            cursor = conn.execute(
                "DELETE FROM sessions WHERE token_hash = ?", (_hash_token(token),)
            )
            return int(cursor.rowcount or 0)

    def change_password(self, user_id: UUID, current_password: str, new_password: str) -> None:
        if len(new_password) < 8 or len(new_password) > 256:
            raise AuthError("New password must be 8-256 characters")
        with self._database.connect() as conn:
            row = conn.execute(
                "SELECT password_hash FROM users WHERE user_id = ?", (str(user_id),)
            ).fetchone()
        if row is None or not _verify_password(current_password, str(row[0])):
            raise AuthError("Current password is incorrect")
        new_hash = _hash_password(new_password)
        with self._database.write() as conn:
            conn.execute(
                "UPDATE users SET password_hash = ? WHERE user_id = ?",
                (new_hash, str(user_id)),
            )

    def user_count(self) -> int:
        with self._database.connect() as conn:
            row = conn.execute("SELECT COUNT(*) FROM users").fetchone()
        return int(row[0]) if row else 0

    def load_state(self, user_id: UUID) -> WorkspaceState:
        with self._database.connect() as conn:
            row = conn.execute(
                "SELECT state_json FROM user_state WHERE user_id = ?", (str(user_id),)
            ).fetchone()
        if row is None:
            return WorkspaceState()
        try:
            return WorkspaceState.model_validate(json.loads(str(row[0])))
        except (ValueError, ValidationError):
            # A corrupt or older row falls back to safe defaults (local only).
            return WorkspaceState()

    def save_state(self, user_id: UUID, state: WorkspaceState) -> WorkspaceState:
        validated = WorkspaceState.model_validate(state.model_dump(warnings=False))
        with self._database.write() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO user_state (user_id, state_json, updated_at) "
                "VALUES (?, ?, ?)",
                (str(user_id), validated.model_dump_json(), time()),
            )
        return validated

    def owner_id(self) -> UUID | None:
        """The first account created on this device administers the others."""
        with self._database.connect() as conn:
            row = conn.execute(
                "SELECT user_id FROM users ORDER BY created_at, user_id LIMIT 1"
            ).fetchone()
        return UUID(str(row[0])) if row else None
