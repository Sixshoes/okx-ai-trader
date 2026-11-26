"""OS Keychain-backed secret vault, encrypted local fallback vault, and in-memory test double."""

from __future__ import annotations

import json
import os
import threading
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

DEFAULT_SERVICE_NAME = "poketrade-okx-agent"
_FALLBACK_BACKEND_LABEL = "Encrypted Local Vault (Keychain 不可用或受沙盒限制)"


class SecretStoreError(RuntimeError):
    """Raised when the underlying secret store cannot complete an operation."""


class SecretStore(ABC):
    """Abstract interface for storing sensitive API credentials outside SQLite/.env."""

    @abstractmethod
    def get(self, key: str) -> str:
        """Return secret value for `key`, or empty string if absent."""

    @abstractmethod
    def set(self, key: str, value: str) -> None:
        """Persist `value` for `key`. Passing empty string deletes the key."""

    @abstractmethod
    def delete(self, key: str) -> None:
        """Remove `key` from the store if present (idempotent)."""

    @property
    @abstractmethod
    def backend_name(self) -> str:
        """Human-readable identifier of the secret store backend."""

    @property
    @abstractmethod
    def is_hardware_backed(self) -> bool:
        """True when backed by an OS-managed secure keychain/vault."""


def _inspect_keyring_backend() -> tuple[bool, str]:
    """Inspect active `keyring` backend metadata."""
    try:
        import keyring
        from keyring.errors import KeyringError
    except Exception:
        return False, "unavailable (keyring not installed)"

    try:
        backend = keyring.get_keyring()
    except (KeyringError, Exception) as exc:
        return False, f"unavailable ({exc})"

    cls = type(backend)
    module_name = (cls.__module__ or "").lower()
    class_name = cls.__name__
    friendly = getattr(backend, "name", "") or f"{cls.__module__}.{class_name}"

    if "fail" in module_name or "null" in module_name:
        return False, str(friendly)

    try:
        priority = float(getattr(backend, "priority", 0))
    except (TypeError, ValueError):
        priority = 0.0

    if priority <= 0:
        return False, str(friendly)

    return True, str(friendly)


def probe_keychain_status(service_name: str = DEFAULT_SERVICE_NAME) -> dict[str, Any]:
    """Probe real OS Keychain readability without crashing in sandboxed/headless environments."""
    available, backend = _inspect_keyring_backend()
    if not available:
        return {
            "available": False,
            "backend": _FALLBACK_BACKEND_LABEL,
        }
    try:
        import keyring

        keyring.get_password(service_name, "__poketrade_probe__")
    except Exception:
        return {
            "available": False,
            "backend": _FALLBACK_BACKEND_LABEL,
        }
    return {
        "available": True,
        "backend": backend,
    }


class KeychainSecretStore(SecretStore):
    """Secret store backed by OS Keychain (macOS Keychain via `keyring`)."""

    def __init__(self, service_name: str = DEFAULT_SERVICE_NAME) -> None:
        self.service_name = service_name

    def _import_keyring(self):
        try:
            import keyring
            from keyring.errors import KeyringError, PasswordDeleteError
        except Exception as exc:
            raise SecretStoreError(f"keyring package is not available: {exc}") from exc
        return keyring, KeyringError, PasswordDeleteError

    def get(self, key: str) -> str:
        keyring, KeyringError, _ = self._import_keyring()
        try:
            value = keyring.get_password(self.service_name, key)
            return value if value is not None else ""
        except KeyringError as exc:
            raise SecretStoreError(
                f"Failed to read secret '{key}' from keychain ({self.service_name}): {exc}"
            ) from exc

    def set(self, key: str, value: str) -> None:
        if not value:
            self.delete(key)
            return
        keyring, KeyringError, _ = self._import_keyring()
        try:
            keyring.set_password(self.service_name, key, value)
        except KeyringError as exc:
            raise SecretStoreError(
                f"Failed to store secret '{key}' in keychain ({self.service_name}): {exc}"
            ) from exc

    def delete(self, key: str) -> None:
        keyring, KeyringError, PasswordDeleteError = self._import_keyring()
        try:
            keyring.delete_password(self.service_name, key)
        except PasswordDeleteError:
            return
        except KeyringError as exc:
            raise SecretStoreError(
                f"Failed to delete secret '{key}' from keychain ({self.service_name}): {exc}"
            ) from exc

    @property
    def backend_name(self) -> str:
        _, backend = _inspect_keyring_backend()
        return backend

    @property
    def is_hardware_backed(self) -> bool:
        return probe_keychain_status(self.service_name)["available"]

    def probe_keychain_status(self) -> dict[str, Any]:
        return probe_keychain_status(self.service_name)


class EncryptedFileSecretStore(SecretStore):
    """Encrypted local fallback vault (AES-128 Fernet with 0600 file permissions)."""

    def __init__(self, vault_dir: str | Path = Path("data")) -> None:
        self.vault_dir = Path(vault_dir)
        self.key_path = self.vault_dir / ".vault.key"
        self.data_path = self.vault_dir / ".vault.enc"
        self._lock = threading.RLock()

    @staticmethod
    def _write_secure_bytes(path: Path, payload: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, payload)
        finally:
            os.close(fd)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    def _get_fernet(self):
        try:
            from cryptography.fernet import Fernet
        except Exception as exc:
            raise SecretStoreError(f"cryptography package is not available: {exc}") from exc

        if self.key_path.exists():
            key = self.key_path.read_bytes().strip()
        else:
            key = Fernet.generate_key()
            self._write_secure_bytes(self.key_path, key)
        return Fernet(key)

    def _load_locked(self) -> dict[str, str]:
        if not self.data_path.exists():
            return {}
        raw = self.data_path.read_bytes().strip()
        if not raw:
            return {}
        fernet = self._get_fernet()
        try:
            decrypted = fernet.decrypt(raw)
            parsed = json.loads(decrypted.decode("utf-8"))
        except Exception as exc:
            raise SecretStoreError(f"Failed to decrypt local secret vault: {exc}") from exc
        if not isinstance(parsed, dict):
            return {}
        return {str(k): str(v) for k, v in parsed.items() if v}

    def _save_locked(self, data: dict[str, str]) -> None:
        fernet = self._get_fernet()
        serialized = json.dumps(data, ensure_ascii=False).encode("utf-8")
        encrypted = fernet.encrypt(serialized)
        self._write_secure_bytes(self.data_path, encrypted)

    def get(self, key: str) -> str:
        with self._lock:
            return self._load_locked().get(key, "")

    def set(self, key: str, value: str) -> None:
        with self._lock:
            if not value:
                self.delete(key)
                return
            data = self._load_locked()
            data[key] = value
            self._save_locked(data)

    def delete(self, key: str) -> None:
        with self._lock:
            if not self.data_path.exists():
                return
            data = self._load_locked()
            if key in data:
                data.pop(key, None)
                self._save_locked(data)

    @property
    def backend_name(self) -> str:
        return "Encrypted Local Vault (AES-128 Fernet, 0600)"

    @property
    def is_hardware_backed(self) -> bool:
        return False


class MemorySecretStore(SecretStore):
    """Deterministic in-memory secret store for unit tests (never touches OS Keychain)."""

    def __init__(self, initial: dict[str, str] | None = None) -> None:
        self._lock = threading.RLock()
        self._data: dict[str, str] = {
            k: v for k, v in (initial or {}).items() if v
        }

    def get(self, key: str) -> str:
        with self._lock:
            return self._data.get(key, "")

    def set(self, key: str, value: str) -> None:
        with self._lock:
            if not value:
                self._data.pop(key, None)
            else:
                self._data[key] = value

    def delete(self, key: str) -> None:
        with self._lock:
            self._data.pop(key, None)

    def keys(self) -> list[str]:
        with self._lock:
            return sorted(self._data.keys())

    def clear(self) -> None:
        with self._lock:
            self._data.clear()

    @property
    def backend_name(self) -> str:
        return "memory"

    @property
    def is_hardware_backed(self) -> bool:
        return False


def get_default_secret_store(
    service_name: str = DEFAULT_SERVICE_NAME,
    vault_dir: str | Path = Path("data"),
) -> SecretStore:
    """Return OS Keychain when readable, else EncryptedFileSecretStore (or Memory via env)."""
    if os.getenv("OKX_AGENT_SECRET_STORE", "").strip().lower() == "memory":
        return MemorySecretStore()
    status = probe_keychain_status(service_name)
    if status["available"]:
        return KeychainSecretStore(service_name=service_name)
    return EncryptedFileSecretStore(vault_dir=vault_dir)
