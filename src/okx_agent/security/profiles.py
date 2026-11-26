"""Multi-slot OKX API profile manager with Keychain-only secret storage."""

from __future__ import annotations

import json
import re
import uuid
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from okx_agent.config import LIVE_TRADING_CONFIRM_PHRASE
from okx_agent.db import Database
from okx_agent.models import utc_now_iso
from okx_agent.security.keychain import SecretStore

DEFAULT_PAPER_PROFILE_ID = "paper-default"
PROFILES_STATE_KEY = "okx_profiles_json"
ACTIVE_PROFILE_STATE_KEY = "active_okx_profile_id"
LLM_SECRET_NAMES: tuple[str, ...] = ("gemini_api_key", "openai_compat_api_key")

_ALLOWED_TIERS_BY_MODE: dict[str, set[str]] = {
    "paper": {"paper"},
    "okx_demo": {"demo", "read_only"},
    "okx_live": {"read_only", "live_trade"},
}

_SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")


def mask_secret(value: str) -> str:
    """Return a masked display string for an API key without exposing the full value."""
    cleaned = (value or "").strip()
    if not cleaned:
        return ""
    if len(cleaned) <= 8:
        return f"{cleaned[:2]}****"
    return f"{cleaned[:4]}...{cleaned[-4:]}"


class ProfilePermissionTier(str, Enum):
    """Permission tier enforced for each OKX key slot."""

    PAPER = "paper"
    DEMO = "demo"
    READ_ONLY = "read_only"
    LIVE_TRADE = "live_trade"


class OKXProfile(BaseModel):
    """Public metadata for an OKX connection slot (never contains plaintext secrets)."""

    id: str
    name: str
    trading_mode: Literal["paper", "okx_demo", "okx_live"]
    permission_tier: ProfilePermissionTier
    account_label: str = ""
    base_url: str = "https://www.okx.com"
    api_key_masked: str = ""
    has_credentials: bool = False
    is_active: bool = False
    created_at: str = Field(default_factory=utc_now_iso)

    @field_validator("base_url")
    @classmethod
    def _strip_trailing_slash(cls, v: str) -> str:
        return (v or "https://www.okx.com").strip().rstrip("/") or "https://www.okx.com"


class OKXProfileManager:
    """Manages multiple OKX API key profiles with strict separation of metadata and secrets."""

    def __init__(self, db: Database, secret_store: SecretStore) -> None:
        self.db = db
        self.secret_store = secret_store

    # --- Secret key naming ---

    @staticmethod
    def _profile_secret_key(profile_id: str, field: str) -> str:
        return f"profile:{profile_id}:{field}"

    @staticmethod
    def _llm_secret_key(name: str) -> str:
        normalized = (name or "").strip().lower()
        if normalized not in LLM_SECRET_NAMES:
            raise ValueError(
                f"Unsupported LLM secret '{name}'. Allowed: {', '.join(LLM_SECRET_NAMES)}."
            )
        return f"llm:{normalized}"

    # --- Cloud LLM secrets in SecretStore ---

    def get_llm_secret(self, name: str) -> str:
        return self.secret_store.get(self._llm_secret_key(name))

    def set_llm_secret(self, name: str, value: str) -> None:
        key = self._llm_secret_key(name)
        cleaned = (value or "").strip()
        if not cleaned:
            self.secret_store.delete(key)
        else:
            self.secret_store.set(key, cleaned)

    def delete_llm_secret(self, name: str) -> None:
        self.secret_store.delete(self._llm_secret_key(name))

    # --- Validation helpers ---

    @staticmethod
    def _coerce_tier(permission_tier: ProfilePermissionTier | str) -> ProfilePermissionTier:
        if isinstance(permission_tier, ProfilePermissionTier):
            return permission_tier
        try:
            return ProfilePermissionTier(str(permission_tier).strip().lower())
        except ValueError as exc:
            allowed = ", ".join(t.value for t in ProfilePermissionTier)
            raise ValueError(
                f"Invalid permission_tier '{permission_tier}'. Allowed: {allowed}."
            ) from exc

    @staticmethod
    def _validate_mode_and_tier(
        trading_mode: str,
        tier: ProfilePermissionTier,
        *,
        allow_live_trading: str = "",
    ) -> None:
        allowed = _ALLOWED_TIERS_BY_MODE.get(trading_mode)
        if allowed is None:
            raise ValueError(
                f"Invalid trading_mode '{trading_mode}'. Allowed: paper, okx_demo, okx_live."
            )
        if tier.value not in allowed:
            allowed_str = ", ".join(sorted(allowed))
            raise ValueError(
                f"trading_mode='{trading_mode}' does not allow permission_tier='{tier.value}'. "
                f"Allowed tiers: {allowed_str}."
            )
        if tier == ProfilePermissionTier.LIVE_TRADE:
            if allow_live_trading != LIVE_TRADING_CONFIRM_PHRASE:
                raise ValueError(
                    "LIVE trade profile requires explicit confirmation: "
                    f"allow_live_trading='{LIVE_TRADING_CONFIRM_PHRASE}'."
                )

    # --- Internal persistence (metadata only, ZERO secrets) ---

    def _load_raw_records(self) -> list[dict[str, Any]]:
        raw = self.db.get_state(PROFILES_STATE_KEY)
        if not raw:
            return []
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return []
        if not isinstance(data, list):
            return []
        return [item for item in data if isinstance(item, dict) and item.get("id")]

    def _save_raw_records(self, records: list[dict[str, Any]]) -> None:
        sanitized: list[dict[str, Any]] = []
        for rec in records:
            sanitized.append(
                {
                    "id": str(rec["id"]),
                    "name": str(rec["name"]),
                    "trading_mode": str(rec["trading_mode"]),
                    "permission_tier": str(rec["permission_tier"]),
                    "account_label": str(rec.get("account_label", "")),
                    "base_url": str(rec.get("base_url", "https://www.okx.com")).rstrip("/")
                    or "https://www.okx.com",
                    "created_at": str(rec.get("created_at") or utc_now_iso()),
                }
            )
        self.db.set_state(PROFILES_STATE_KEY, json.dumps(sanitized, ensure_ascii=False))

    def _hydrate(self, record: dict[str, Any], active_id: str) -> OKXProfile:
        pid = str(record["id"])
        trading_mode = str(record["trading_mode"])
        if trading_mode == "paper":
            api_key_masked = ""
            has_credentials = False
        else:
            api_key, api_secret, passphrase = self.get_credentials(pid)
            api_key_masked = mask_secret(api_key)
            has_credentials = bool(api_key and api_secret and passphrase)

        return OKXProfile(
            id=pid,
            name=str(record["name"]),
            trading_mode=trading_mode,  # type: ignore[arg-type]
            permission_tier=ProfilePermissionTier(str(record["permission_tier"])),
            account_label=str(record.get("account_label", "")),
            base_url=str(record.get("base_url", "https://www.okx.com")),
            api_key_masked=api_key_masked,
            has_credentials=has_credentials,
            is_active=(pid == active_id),
            created_at=str(record.get("created_at") or utc_now_iso()),
        )

    # --- Public Profile API ---

    def ensure_default_paper_profile(self) -> OKXProfile:
        records = self._load_raw_records()
        paper_rec = next((r for r in records if r.get("id") == DEFAULT_PAPER_PROFILE_ID), None)
        if paper_rec is None:
            paper_rec = {
                "id": DEFAULT_PAPER_PROFILE_ID,
                "name": "Paper Training",
                "trading_mode": "paper",
                "permission_tier": ProfilePermissionTier.PAPER.value,
                "account_label": "Local Paper Ledger",
                "base_url": "https://www.okx.com",
                "created_at": utc_now_iso(),
            }
            records.insert(0, paper_rec)
            self._save_raw_records(records)

        active_id = self.db.get_state(ACTIVE_PROFILE_STATE_KEY) or ""
        valid_ids = {str(r["id"]) for r in records}
        if active_id not in valid_ids:
            active_id = DEFAULT_PAPER_PROFILE_ID
            self.db.set_state(ACTIVE_PROFILE_STATE_KEY, active_id)

        return self._hydrate(paper_rec, active_id)

    def list_profiles(self) -> list[OKXProfile]:
        self.ensure_default_paper_profile()
        records = self._load_raw_records()
        active_id = self.db.get_state(ACTIVE_PROFILE_STATE_KEY) or DEFAULT_PAPER_PROFILE_ID
        return [self._hydrate(rec, active_id) for rec in records]

    def get_profile(self, profile_id: str) -> OKXProfile | None:
        self.ensure_default_paper_profile()
        records = self._load_raw_records()
        active_id = self.db.get_state(ACTIVE_PROFILE_STATE_KEY) or DEFAULT_PAPER_PROFILE_ID
        for rec in records:
            if str(rec["id"]) == profile_id:
                return self._hydrate(rec, active_id)
        return None

    def get_active_profile(self) -> OKXProfile:
        self.ensure_default_paper_profile()
        active_id = self.db.get_state(ACTIVE_PROFILE_STATE_KEY) or DEFAULT_PAPER_PROFILE_ID
        profile = self.get_profile(active_id)
        if profile is None:
            self.db.set_state(ACTIVE_PROFILE_STATE_KEY, DEFAULT_PAPER_PROFILE_ID)
            return self.ensure_default_paper_profile()
        return profile

    def get_credentials(self, profile_id: str) -> tuple[str, str, str]:
        api_key = self.secret_store.get(self._profile_secret_key(profile_id, "api_key"))
        api_secret = self.secret_store.get(self._profile_secret_key(profile_id, "api_secret"))
        passphrase = self.secret_store.get(self._profile_secret_key(profile_id, "passphrase"))
        return api_key, api_secret, passphrase

    def upsert_profile(
        self,
        *,
        name: str,
        trading_mode: Literal["paper", "okx_demo", "okx_live"],
        permission_tier: ProfilePermissionTier | str,
        profile_id: str | None = None,
        account_label: str = "",
        base_url: str = "https://www.okx.com",
        api_key: str = "",
        api_secret: str = "",
        passphrase: str = "",
        allow_live_trading: str = "",
    ) -> OKXProfile:
        self.ensure_default_paper_profile()

        cleaned_name = (name or "").strip()
        if not cleaned_name:
            raise ValueError("Profile name cannot be empty.")

        tier = self._coerce_tier(permission_tier)
        self._validate_mode_and_tier(
            trading_mode,
            tier,
            allow_live_trading=allow_live_trading,
        )

        if profile_id is not None and profile_id.strip():
            pid = profile_id.strip()
            if not _SAFE_ID_RE.match(pid):
                raise ValueError(
                    "Invalid profile_id. Use 1-64 alphanumeric characters, '-' or '_'."
                )
        else:
            pid = f"{trading_mode.replace('_', '-')}-{uuid.uuid4().hex[:8]}"

        if pid == DEFAULT_PAPER_PROFILE_ID and trading_mode != "paper":
            raise ValueError("Built-in paper profile cannot be changed to a non-paper mode.")

        records = self._load_raw_records()
        existing_idx = next((i for i, r in enumerate(records) if str(r["id"]) == pid), None)
        created_at = (
            str(records[existing_idx].get("created_at") or utc_now_iso())
            if existing_idx is not None
            else utc_now_iso()
        )

        cleaned_base_url = (base_url or "https://www.okx.com").strip().rstrip("/") or "https://www.okx.com"
        record = {
            "id": pid,
            "name": cleaned_name,
            "trading_mode": trading_mode,
            "permission_tier": tier.value,
            "account_label": (account_label or "").strip(),
            "base_url": cleaned_base_url,
            "created_at": created_at,
        }

        if trading_mode != "paper":
            # Preserve existing secrets whenever blank values are passed on update.
            if (api_key or "").strip():
                self.secret_store.set(self._profile_secret_key(pid, "api_key"), api_key.strip())
            if (api_secret or "").strip():
                self.secret_store.set(self._profile_secret_key(pid, "api_secret"), api_secret.strip())
            if (passphrase or "").strip():
                self.secret_store.set(self._profile_secret_key(pid, "passphrase"), passphrase.strip())

        if existing_idx is not None:
            records[existing_idx] = record
        else:
            records.append(record)
        self._save_raw_records(records)

        active_id = self.db.get_state(ACTIVE_PROFILE_STATE_KEY) or DEFAULT_PAPER_PROFILE_ID
        return self._hydrate(record, active_id)

    def activate_profile(
        self,
        profile_id: str,
        allow_live_trading: str = "",
    ) -> OKXProfile:
        self.ensure_default_paper_profile()
        profile = self.get_profile(profile_id)
        if profile is None:
            raise ValueError(f"Profile '{profile_id}' not found.")

        self._validate_mode_and_tier(
            profile.trading_mode,
            profile.permission_tier,
            allow_live_trading=allow_live_trading,
        )

        if profile.trading_mode != "paper" and not profile.has_credentials:
            raise ValueError(
                f"Profile '{profile.name}' ({profile.id}) is missing OKX API credentials in Keychain."
            )

        self.db.set_state(ACTIVE_PROFILE_STATE_KEY, profile.id)
        updated = self.get_profile(profile.id)
        assert updated is not None
        return updated

    def delete_profile(self, profile_id: str) -> None:
        self.ensure_default_paper_profile()
        if profile_id == DEFAULT_PAPER_PROFILE_ID:
            raise ValueError("Cannot delete the built-in paper profile.")

        records = self._load_raw_records()
        remaining = [r for r in records if str(r["id"]) != profile_id]
        if len(remaining) == len(records):
            raise ValueError(f"Profile '{profile_id}' not found.")

        # Wipe secrets from SecretStore.
        for field in ("api_key", "api_secret", "passphrase"):
            self.secret_store.delete(self._profile_secret_key(profile_id, field))

        self._save_raw_records(remaining)

        active_id = self.db.get_state(ACTIVE_PROFILE_STATE_KEY) or DEFAULT_PAPER_PROFILE_ID
        if active_id == profile_id:
            self.db.set_state(ACTIVE_PROFILE_STATE_KEY, DEFAULT_PAPER_PROFILE_ID)
