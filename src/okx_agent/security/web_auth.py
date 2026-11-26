"""Local PIN authentication, session/CSRF management, and loopback origin guard."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

from okx_agent.db import Database

SESSION_COOKIE_NAME = "poketrade_session"
MIN_PIN_LENGTH = 4
PBKDF2_ITERATIONS = 200_000
PIN_HASH_STATE_KEY = "auth_pin_hash"
PIN_SALT_STATE_KEY = "auth_pin_salt"

_ALLOWED_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


@dataclass
class _SessionRecord:
    csrf_token: str
    created_at: float
    expires_at: float


def _is_valid_local_host(host: str) -> bool:
    cleaned = host.strip()
    if not cleaned:
        return False
    # Reject whitespace or scheme injection inside Host header.
    if any(ch.isspace() for ch in cleaned) or "://" in cleaned or "/" in cleaned:
        return False
    try:
        parsed = urlsplit(f"http://{cleaned}")
        _ = parsed.port  # Validates numeric port if present.
    except ValueError:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    if parsed.path or parsed.query or parsed.fragment:
        return False
    hostname = (parsed.hostname or "").lower()
    return hostname in _ALLOWED_LOCAL_HOSTS


def _is_valid_local_origin(origin: str) -> bool:
    cleaned = origin.strip()
    if not cleaned or cleaned.lower() == "null":
        return False
    if any(ch.isspace() for ch in cleaned):
        return False
    try:
        parsed = urlsplit(cleaned)
        _ = parsed.port  # Validates numeric port if present.
    except ValueError:
        return False
    if parsed.scheme.lower() not in {"http", "https"}:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        return False
    hostname = (parsed.hostname or "").lower()
    return hostname in _ALLOWED_LOCAL_HOSTS


def is_allowed_local_origin(origin: str | None, host: str | None) -> bool:
    """Strictly allow only loopback (`127.0.0.1`, `localhost`, `[::1]`) origins and hosts."""
    has_origin = origin is not None and origin != ""
    has_host = host is not None and host != ""

    if not has_origin and not has_host:
        return False
    if has_host and not _is_valid_local_host(host):  # type: ignore[arg-type]
        return False
    if has_origin and not _is_valid_local_origin(origin):  # type: ignore[arg-type]
        return False
    return True


class LocalAuthManager:
    """Salted PBKDF2-HMAC-SHA256 local PIN lock + session/CSRF manager."""

    def __init__(self, db: Database, *, session_ttl_seconds: int = 86_400) -> None:
        self.db = db
        self.session_ttl_seconds = max(1, int(session_ttl_seconds))
        self._lock = threading.RLock()
        self._sessions: dict[str, _SessionRecord] = {}

    @staticmethod
    def _derive_pin_hash(pin: str, salt_hex: str) -> str:
        salt = bytes.fromhex(salt_hex)
        dk = hashlib.pbkdf2_hmac(
            "sha256",
            pin.encode("utf-8"),
            salt,
            PBKDF2_ITERATIONS,
        )
        return dk.hex()

    def _prune_expired_locked(self, now: float) -> None:
        expired = [tok for tok, rec in self._sessions.items() if rec.expires_at <= now]
        for tok in expired:
            self._sessions.pop(tok, None)

    def is_pin_configured(self) -> bool:
        pin_hash = self.db.get_state(PIN_HASH_STATE_KEY)
        pin_salt = self.db.get_state(PIN_SALT_STATE_KEY)
        return bool(pin_hash and pin_salt)

    def setup_pin(
        self,
        new_pin: str,
        current_pin: str | None = None,
    ) -> tuple[str, str]:
        if not isinstance(new_pin, str) or len(new_pin) < MIN_PIN_LENGTH or not new_pin.strip():
            raise ValueError(f"PIN must be at least {MIN_PIN_LENGTH} characters.")

        if self.is_pin_configured():
            if not current_pin or not self.verify_pin(current_pin):
                raise ValueError("Current PIN is invalid.")

        salt_hex = secrets.token_bytes(16).hex()
        hash_hex = self._derive_pin_hash(new_pin, salt_hex)
        self.db.set_state(PIN_SALT_STATE_KEY, salt_hex)
        self.db.set_state(PIN_HASH_STATE_KEY, hash_hex)

        with self._lock:
            self._sessions.clear()
        return self.create_session()

    def verify_pin(self, pin: str) -> bool:
        if not isinstance(pin, str) or not pin:
            return False
        stored_hash = self.db.get_state(PIN_HASH_STATE_KEY)
        stored_salt = self.db.get_state(PIN_SALT_STATE_KEY)
        if not stored_hash or not stored_salt:
            return False
        try:
            computed = self._derive_pin_hash(pin, stored_salt)
        except ValueError:
            return False
        return hmac.compare_digest(computed, stored_hash)

    def create_session(self) -> tuple[str, str]:
        now = time.monotonic()
        session_token = secrets.token_urlsafe(32)
        csrf_token = secrets.token_urlsafe(32)
        with self._lock:
            self._prune_expired_locked(now)
            self._sessions[session_token] = _SessionRecord(
                csrf_token=csrf_token,
                created_at=now,
                expires_at=now + self.session_ttl_seconds,
            )
        return session_token, csrf_token

    def validate_session(self, session_token: str | None) -> bool:
        if not session_token:
            return False
        now = time.monotonic()
        with self._lock:
            rec = self._sessions.get(session_token)
            if rec is None:
                return False
            if rec.expires_at <= now:
                self._sessions.pop(session_token, None)
                return False
            return True

    def validate_csrf(
        self,
        session_token: str | None,
        csrf_header: str | None,
    ) -> bool:
        if not session_token or not csrf_header:
            return False
        now = time.monotonic()
        with self._lock:
            rec = self._sessions.get(session_token)
            if rec is None:
                return False
            if rec.expires_at <= now:
                self._sessions.pop(session_token, None)
                return False
            return hmac.compare_digest(rec.csrf_token, csrf_header)

    def revoke_session(self, session_token: str | None) -> None:
        if not session_token:
            return
        with self._lock:
            self._sessions.pop(session_token, None)

    def get_csrf_for_session(self, session_token: str | None) -> str:
        if not session_token:
            return ""
        now = time.monotonic()
        with self._lock:
            rec = self._sessions.get(session_token)
            if rec is None:
                return ""
            if rec.expires_at <= now:
                self._sessions.pop(session_token, None)
                return ""
            return rec.csrf_token
