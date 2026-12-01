"""Deterministic unit tests for security vault (keychain, OKX profiles, local web auth)."""

from __future__ import annotations

import os
import stat
import sys
import time
import types
from pathlib import Path

import pytest

from okx_agent.config import LIVE_TRADING_CONFIRM_PHRASE
from okx_agent.db import Database
from okx_agent.security import (
    DEFAULT_PAPER_PROFILE_ID,
    SESSION_COOKIE_NAME,
    EncryptedFileSecretStore,
    KeychainSecretStore,
    LocalAuthManager,
    MemorySecretStore,
    OKXProfileManager,
    ProfilePermissionTier,
    SecretStore,
    SecretStoreError,
    get_default_secret_store,
    is_allowed_local_origin,
    mask_secret,
    probe_keychain_status,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def db(tmp_path: Path) -> Database:
    return Database(tmp_path / "vault_test.db")


@pytest.fixture()
def secret_store() -> MemorySecretStore:
    return MemorySecretStore()


@pytest.fixture()
def profile_manager(db: Database, secret_store: MemorySecretStore) -> OKXProfileManager:
    return OKXProfileManager(db=db, secret_store=secret_store)


@pytest.fixture()
def auth_manager(db: Database) -> LocalAuthManager:
    return LocalAuthManager(db=db)


# ---------------------------------------------------------------------------
# 1. Keychain / SecretStore tests (never touches real macOS Keychain)
# ---------------------------------------------------------------------------


def test_memory_secret_store_crud() -> None:
    store = MemorySecretStore({"seed": "alpha"})
    assert isinstance(store, SecretStore)
    assert store.backend_name == "memory"
    assert store.is_hardware_backed is False
    assert store.get("seed") == "alpha"
    assert store.get("missing") == ""

    store.set("k1", "v1")
    assert store.get("k1") == "v1"
    assert store.keys() == ["k1", "seed"]

    # Setting empty string deletes the key.
    store.set("k1", "")
    assert store.get("k1") == ""

    # Deleting missing key is idempotent.
    store.delete("nonexistent")
    store.delete("seed")
    assert store.keys() == []


def test_keychain_secret_store_with_mocked_keyring(monkeypatch: pytest.MonkeyPatch) -> None:
    backing: dict[tuple[str, str], str] = {}

    class FakeKeyringError(Exception):
        pass

    class FakePasswordDeleteError(FakeKeyringError):
        pass

    class FakeMacBackend:
        name = "macOS Keychain"
        priority = 5.0

    FakeMacBackend.__module__ = "keyring.backends.macOS"

    fake_errors = types.ModuleType("keyring.errors")
    fake_errors.KeyringError = FakeKeyringError  # type: ignore[attr-defined]
    fake_errors.PasswordDeleteError = FakePasswordDeleteError  # type: ignore[attr-defined]

    fake_keyring = types.ModuleType("keyring")
    fake_keyring.errors = fake_errors  # type: ignore[attr-defined]
    fake_keyring.get_keyring = lambda: FakeMacBackend()  # type: ignore[attr-defined]

    def fake_get_password(service: str, key: str) -> str | None:
        return backing.get((service, key))

    def fake_set_password(service: str, key: str, value: str) -> None:
        backing[(service, key)] = value

    def fake_delete_password(service: str, key: str) -> None:
        if (service, key) not in backing:
            raise FakePasswordDeleteError("not found")
        del backing[(service, key)]

    fake_keyring.get_password = fake_get_password  # type: ignore[attr-defined]
    fake_keyring.set_password = fake_set_password  # type: ignore[attr-defined]
    fake_keyring.delete_password = fake_delete_password  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "keyring", fake_keyring)
    monkeypatch.setitem(sys.modules, "keyring.errors", fake_errors)

    store = KeychainSecretStore(service_name="test-service")
    assert store.backend_name == "macOS Keychain"
    assert store.is_hardware_backed is True
    assert store.probe_keychain_status() == {"available": True, "backend": "macOS Keychain"}
    assert probe_keychain_status() == {"available": True, "backend": "macOS Keychain"}

    assert store.get("api_key") == ""
    store.set("api_key", "super-secret-value")
    assert store.get("api_key") == "super-secret-value"
    assert backing[("test-service", "api_key")] == "super-secret-value"

    # Delete existing and delete missing (PasswordDeleteError swallowed cleanly).
    store.delete("api_key")
    assert store.get("api_key") == ""
    store.delete("api_key")

    # Generic KeyringError wrapped cleanly as SecretStoreError.
    def failing_set(service: str, key: str, value: str) -> None:
        raise FakeKeyringError("keychain locked")

    def failing_get(service: str, key: str) -> str | None:
        raise FakeKeyringError("keychain locked")

    def failing_delete(service: str, key: str) -> None:
        raise FakeKeyringError("keychain locked")

    fake_keyring.set_password = failing_set  # type: ignore[attr-defined]
    fake_keyring.get_password = failing_get  # type: ignore[attr-defined]
    fake_keyring.delete_password = failing_delete  # type: ignore[attr-defined]

    with pytest.raises(SecretStoreError, match="keychain locked"):
        store.set("k", "v")
    with pytest.raises(SecretStoreError, match="keychain locked"):
        store.get("k")
    with pytest.raises(SecretStoreError, match="keychain locked"):
        store.delete("k")


def test_probe_keychain_unavailable_and_default_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FailBackend:
        name = "fail Keyring"
        priority = 0

    FailBackend.__module__ = "keyring.backends.fail"

    fake_errors = types.ModuleType("keyring.errors")
    fake_errors.KeyringError = RuntimeError  # type: ignore[attr-defined]
    fake_keyring = types.ModuleType("keyring")
    fake_keyring.errors = fake_errors  # type: ignore[attr-defined]
    fake_keyring.get_keyring = lambda: FailBackend()  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "keyring", fake_keyring)
    monkeypatch.setitem(sys.modules, "keyring.errors", fake_errors)
    monkeypatch.delenv("OKX_AGENT_SECRET_STORE", raising=False)

    status = probe_keychain_status()
    assert status["available"] is False
    assert "Encrypted Local Vault" in status["backend"]

    default_store = get_default_secret_store(vault_dir=tmp_path)
    assert isinstance(default_store, EncryptedFileSecretStore)


def test_probe_keychain_sandbox_error_falls_back_to_encrypted_vault(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeKeyringError(Exception):
        pass

    class FakeMacBackend:
        name = "macOS Keyring"
        priority = 5.0

    FakeMacBackend.__module__ = "keyring.backends.macOS"

    fake_errors = types.ModuleType("keyring.errors")
    fake_errors.KeyringError = FakeKeyringError  # type: ignore[attr-defined]
    fake_keyring = types.ModuleType("keyring")
    fake_keyring.errors = fake_errors  # type: ignore[attr-defined]
    fake_keyring.get_keyring = lambda: FakeMacBackend()  # type: ignore[attr-defined]

    def _raise_minus_50(service: str, key: str) -> str | None:
        raise FakeKeyringError("Can't get password from keychain: (-50, 'Unknown Error')")

    fake_keyring.get_password = _raise_minus_50  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "keyring", fake_keyring)
    monkeypatch.setitem(sys.modules, "keyring.errors", fake_errors)
    monkeypatch.delenv("OKX_AGENT_SECRET_STORE", raising=False)

    status = probe_keychain_status()
    assert status == {
        "available": False,
        "backend": "Encrypted Local Vault (Keychain 不可用或受沙盒限制)",
    }

    store = get_default_secret_store(vault_dir=tmp_path)
    assert isinstance(store, EncryptedFileSecretStore)
    assert store.vault_dir == tmp_path


def test_encrypted_file_secret_store_persistence_ciphertext_and_permissions(
    tmp_path: Path,
) -> None:
    vault_dir = tmp_path / "vault_data"
    store = EncryptedFileSecretStore(vault_dir=vault_dir)
    assert isinstance(store, SecretStore)
    assert store.is_hardware_backed is False
    assert "Fernet" in store.backend_name
    assert store.get("missing") == ""

    # Delete on empty vault is a no-op.
    store.delete("missing")
    assert not (vault_dir / ".vault.enc").exists()

    # Store secrets and verify ciphertext is never plaintext on disk.
    store.set("profile:demo:api_key", "okx_secret_key_abcdef123456")
    store.set("llm:gemini_api_key", "AIzaSy-super-secret-token")

    key_file = vault_dir / ".vault.key"
    enc_file = vault_dir / ".vault.enc"
    assert key_file.exists()
    assert enc_file.exists()

    if os.name != "nt":
        key_mode = stat.S_IMODE(os.stat(key_file).st_mode)
        enc_mode = stat.S_IMODE(os.stat(enc_file).st_mode)
        assert key_mode == 0o600
        assert enc_mode == 0o600

    raw_enc = enc_file.read_bytes()
    assert b"okx_secret_key_abcdef123456" not in raw_enc
    assert b"AIzaSy-super-secret-token" not in raw_enc

    # Reload via a brand-new EncryptedFileSecretStore instance -> values persist!
    reloaded = EncryptedFileSecretStore(vault_dir=vault_dir)
    assert reloaded.get("profile:demo:api_key") == "okx_secret_key_abcdef123456"
    assert reloaded.get("llm:gemini_api_key") == "AIzaSy-super-secret-token"

    # Empty set and delete remove keys cleanly.
    reloaded.set("llm:gemini_api_key", "")
    assert reloaded.get("llm:gemini_api_key") == ""
    reloaded.delete("profile:demo:api_key")
    assert reloaded.get("profile:demo:api_key") == ""
    reloaded.delete("profile:demo:api_key")


def test_get_default_secret_store_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OKX_AGENT_SECRET_STORE", "memory")
    store = get_default_secret_store()
    assert isinstance(store, MemorySecretStore)


# ---------------------------------------------------------------------------
# 2. OKXProfileManager tests
# ---------------------------------------------------------------------------


def test_default_paper_profile_and_masking(profile_manager: OKXProfileManager) -> None:
    paper = profile_manager.ensure_default_paper_profile()
    assert paper.id == DEFAULT_PAPER_PROFILE_ID
    assert paper.trading_mode == "paper"
    assert paper.permission_tier == ProfilePermissionTier.PAPER
    assert paper.is_active is True
    assert paper.has_credentials is False
    assert paper.api_key_masked == ""

    active = profile_manager.get_active_profile()
    assert active.id == DEFAULT_PAPER_PROFILE_ID

    assert mask_secret("") == ""
    assert mask_secret("123456") == "12****"
    assert mask_secret("abcd1234wxyz") == "abcd...wxyz"


def test_profile_crud_zero_plaintext_secrets_in_db(
    db: Database,
    secret_store: MemorySecretStore,
    profile_manager: OKXProfileManager,
) -> None:
    demo = profile_manager.upsert_profile(
        profile_id="demo-main",
        name="OKX Demo Dojo",
        trading_mode="okx_demo",
        permission_tier=ProfilePermissionTier.DEMO,
        account_label="Demo Subaccount",
        base_url="https://www.okx.com/",
        api_key="okx_demo_key_12345678",
        api_secret="super_secret_demo_999",
        passphrase="demo_passphrase_xyz",
    )

    assert demo.id == "demo-main"
    assert demo.base_url == "https://www.okx.com"
    assert demo.has_credentials is True
    assert demo.api_key_masked == "okx_...5678"
    assert demo.is_active is False

    # Verify ZERO plaintext secrets in SQLite state.
    raw_json = db.get_state("okx_profiles_json") or ""
    assert "okx_demo_key_12345678" not in raw_json
    assert "super_secret_demo_999" not in raw_json
    assert "demo_passphrase_xyz" not in raw_json

    # Verify secrets live in SecretStore under exact required keys.
    assert secret_store.get("profile:demo-main:api_key") == "okx_demo_key_12345678"
    assert secret_store.get("profile:demo-main:api_secret") == "super_secret_demo_999"
    assert secret_store.get("profile:demo-main:passphrase") == "demo_passphrase_xyz"
    assert profile_manager.get_credentials("demo-main") == (
        "okx_demo_key_12345678",
        "super_secret_demo_999",
        "demo_passphrase_xyz",
    )

    # Update profile metadata with blank secret fields -> preserves existing secrets!
    updated = profile_manager.upsert_profile(
        profile_id="demo-main",
        name="OKX Demo Renamed",
        trading_mode="okx_demo",
        permission_tier="demo",
        account_label="Demo Subaccount #2",
        api_key="",
        api_secret="",
        passphrase="",
    )
    assert updated.name == "OKX Demo Renamed"
    assert updated.account_label == "Demo Subaccount #2"
    assert updated.has_credentials is True
    assert profile_manager.get_credentials("demo-main") == (
        "okx_demo_key_12345678",
        "super_secret_demo_999",
        "demo_passphrase_xyz",
    )

    # Activate demo profile.
    activated = profile_manager.activate_profile("demo-main")
    assert activated.is_active is True
    assert profile_manager.get_active_profile().id == "demo-main"

    # Delete active demo profile -> wipes secrets and reverts active to built-in paper.
    profile_manager.delete_profile("demo-main")
    assert profile_manager.get_profile("demo-main") is None
    assert profile_manager.get_credentials("demo-main") == ("", "", "")
    assert secret_store.keys() == []
    assert profile_manager.get_active_profile().id == DEFAULT_PAPER_PROFILE_ID


def test_profile_mode_tier_validation_and_live_guard(
    profile_manager: OKXProfileManager,
) -> None:
    # Invalid paper tiers.
    with pytest.raises(ValueError, match="does not allow"):
        profile_manager.upsert_profile(
            name="Bad Paper",
            trading_mode="paper",
            permission_tier="demo",
        )

    # Invalid demo tiers.
    with pytest.raises(ValueError, match="does not allow"):
        profile_manager.upsert_profile(
            name="Bad Demo Live",
            trading_mode="okx_demo",
            permission_tier="live_trade",
            allow_live_trading=LIVE_TRADING_CONFIRM_PHRASE,
        )

    # Invalid live tiers.
    with pytest.raises(ValueError, match="does not allow"):
        profile_manager.upsert_profile(
            name="Bad Live Demo",
            trading_mode="okx_live",
            permission_tier="demo",
        )

    # okx_live read_only does NOT require live trade phrase.
    ro = profile_manager.upsert_profile(
        profile_id="live-ro",
        name="Live Read-Only Observer",
        trading_mode="okx_live",
        permission_tier=ProfilePermissionTier.READ_ONLY,
        api_key="live_ro_key_12345",
        api_secret="live_ro_secret",
        passphrase="live_ro_pass",
    )
    assert ro.permission_tier == ProfilePermissionTier.READ_ONLY
    assert profile_manager.activate_profile("live-ro").is_active is True

    # okx_live live_trade REQUIRES LIVE_TRADING_CONFIRM_PHRASE on create & activate.
    with pytest.raises(ValueError, match=LIVE_TRADING_CONFIRM_PHRASE):
        profile_manager.upsert_profile(
            profile_id="live-sub",
            name="Live Subaccount",
            trading_mode="okx_live",
            permission_tier=ProfilePermissionTier.LIVE_TRADE,
            api_key="live_key_12345678",
            api_secret="live_secret",
            passphrase="live_pass",
            allow_live_trading="nope",
        )

    live = profile_manager.upsert_profile(
        profile_id="live-sub",
        name="Live Subaccount",
        trading_mode="okx_live",
        permission_tier=ProfilePermissionTier.LIVE_TRADE,
        api_key="live_key_12345678",
        api_secret="live_secret",
        passphrase="live_pass",
        allow_live_trading=LIVE_TRADING_CONFIRM_PHRASE,
    )
    assert live.permission_tier == ProfilePermissionTier.LIVE_TRADE

    with pytest.raises(ValueError, match=LIVE_TRADING_CONFIRM_PHRASE):
        profile_manager.activate_profile("live-sub")

    active_live = profile_manager.activate_profile(
        "live-sub",
        allow_live_trading=LIVE_TRADING_CONFIRM_PHRASE,
    )
    assert active_live.id == "live-sub"
    assert active_live.is_active is True


def test_cannot_delete_builtin_paper_or_activate_missing_creds(
    profile_manager: OKXProfileManager,
) -> None:
    profile_manager.ensure_default_paper_profile()

    with pytest.raises(ValueError, match="Cannot delete"):
        profile_manager.delete_profile(DEFAULT_PAPER_PROFILE_ID)

    with pytest.raises(ValueError, match="not found"):
        profile_manager.delete_profile("does-not-exist")

    # Profile without credentials cannot be activated.
    empty_demo = profile_manager.upsert_profile(
        profile_id="demo-empty",
        name="Demo No Creds",
        trading_mode="okx_demo",
        permission_tier="demo",
    )
    assert empty_demo.has_credentials is False
    with pytest.raises(ValueError, match="missing OKX API credentials"):
        profile_manager.activate_profile("demo-empty")


def test_llm_secret_helpers(
    profile_manager: OKXProfileManager,
    secret_store: MemorySecretStore,
) -> None:
    assert profile_manager.get_llm_secret("gemini_api_key") == ""
    profile_manager.set_llm_secret("gemini_api_key", "AIzaSy-test-key")
    profile_manager.set_llm_secret("openai_compat_api_key", "sk-test-key")

    assert profile_manager.get_llm_secret("gemini_api_key") == "AIzaSy-test-key"
    assert profile_manager.get_llm_secret("openai_compat_api_key") == "sk-test-key"
    assert secret_store.get("llm:gemini_api_key") == "AIzaSy-test-key"

    profile_manager.delete_llm_secret("gemini_api_key")
    assert profile_manager.get_llm_secret("gemini_api_key") == ""

    with pytest.raises(ValueError, match="Unsupported LLM secret"):
        profile_manager.set_llm_secret("unknown_provider", "abc")


# ---------------------------------------------------------------------------
# 3. LocalAuthManager & loopback origin guard tests
# ---------------------------------------------------------------------------


def test_pin_setup_verify_change_and_sessions(
    db: Database,
    auth_manager: LocalAuthManager,
) -> None:
    assert SESSION_COOKIE_NAME == "poketrade_session"
    assert auth_manager.is_pin_configured() is False
    assert auth_manager.verify_pin("1234") is False

    # Reject short or blank PIN.
    with pytest.raises(ValueError, match="at least 4"):
        auth_manager.setup_pin("123")
    with pytest.raises(ValueError, match="at least 4"):
        auth_manager.setup_pin("    ")

    session_1, csrf_1 = auth_manager.setup_pin("2580")
    assert auth_manager.is_pin_configured() is True
    assert auth_manager.verify_pin("2580") is True
    assert auth_manager.verify_pin("9999") is False

    # Plaintext PIN must never be stored in SQLite.
    stored_hash = db.get_state("auth_pin_hash") or ""
    stored_salt = db.get_state("auth_pin_salt") or ""
    assert len(stored_hash) == 64
    assert len(stored_salt) == 32
    assert "2580" not in stored_hash
    assert "2580" not in stored_salt

    # Session and CSRF validation.
    assert auth_manager.validate_session(session_1) is True
    assert auth_manager.validate_session("bogus") is False
    assert auth_manager.validate_session(None) is False
    assert auth_manager.get_csrf_for_session(session_1) == csrf_1
    assert auth_manager.get_csrf_for_session("bogus") == ""
    assert auth_manager.validate_csrf(session_1, csrf_1) is True
    assert auth_manager.validate_csrf(session_1, "wrong-csrf") is False
    assert auth_manager.validate_csrf(None, csrf_1) is False

    # Changing PIN requires valid current_pin and revokes prior sessions.
    with pytest.raises(ValueError, match="Current PIN"):
        auth_manager.setup_pin("7788", current_pin=None)
    with pytest.raises(ValueError, match="Current PIN"):
        auth_manager.setup_pin("7788", current_pin="0000")

    session_2, csrf_2 = auth_manager.setup_pin("7788", current_pin="2580")
    assert auth_manager.verify_pin("7788") is True
    assert auth_manager.verify_pin("2580") is False
    assert db.get_state("auth_pin_salt") != stored_salt
    assert auth_manager.validate_session(session_1) is False
    assert auth_manager.validate_session(session_2) is True
    assert auth_manager.validate_csrf(session_2, csrf_2) is True

    # Revoke session.
    auth_manager.revoke_session(session_2)
    assert auth_manager.validate_session(session_2) is False
    assert auth_manager.validate_csrf(session_2, csrf_2) is False
    assert auth_manager.get_csrf_for_session(session_2) == ""


def test_session_expiration(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    now = 1000.0
    monkeypatch.setattr(time, "monotonic", lambda: now)

    mgr = LocalAuthManager(db=db, session_ttl_seconds=10)
    token, csrf = mgr.create_session()
    assert mgr.validate_session(token) is True
    assert mgr.validate_csrf(token, csrf) is True

    now = 1011.0
    assert mgr.validate_session(token) is False
    assert mgr.validate_csrf(token, csrf) is False
    assert mgr.get_csrf_for_session(token) == ""


@pytest.mark.parametrize(
    ("origin", "host", "expected"),
    [
        ("http://127.0.0.1:8000", "127.0.0.1:8000", True),
        ("http://localhost:8000", "localhost:8000", True),
        ("https://localhost:8443", "localhost:8443", True),
        ("http://[::1]:8000", "[::1]:8000", True),
        (None, "127.0.0.1:8000", True),
        (None, "localhost", True),
        (None, "[::1]:8000", True),
        ("http://127.0.0.1:8000", None, True),
        # Blocked cross-origin & spoofing cases
        (None, None, False),
        ("", "", False),
        ("null", "127.0.0.1:8000", False),
        ("https://evil.com", "127.0.0.1:8000", False),
        ("http://127.0.0.1:8000", "evil.com", False),
        ("http://localhost.evil.com:8000", "127.0.0.1:8000", False),
        ("http://127.0.0.1.evil.com", "127.0.0.1:8000", False),
        ("http://localhost@evil.com", "127.0.0.1:8000", False),
        ("file:///etc/passwd", "127.0.0.1:8000", False),
        ("http://127.0.0.1:8000/extra", "127.0.0.1:8000", False),
        (None, "192.168.1.10:8000", False),
    ],
)
def test_is_allowed_local_origin(
    origin: str | None,
    host: str | None,
    expected: bool,
) -> None:
    assert is_allowed_local_origin(origin, host) is expected
