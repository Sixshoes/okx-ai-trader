"""Security vault package: OS Keychain secret store, OKX profiles, and local web auth."""

from okx_agent.security.keychain import (
    DEFAULT_SERVICE_NAME,
    EncryptedFileSecretStore,
    KeychainSecretStore,
    MemorySecretStore,
    SecretStore,
    SecretStoreError,
    get_default_secret_store,
    probe_keychain_status,
)
from okx_agent.security.profiles import (
    DEFAULT_PAPER_PROFILE_ID,
    LLM_SECRET_NAMES,
    OKXProfile,
    OKXProfileManager,
    ProfilePermissionTier,
    mask_secret,
)
from okx_agent.security.web_auth import (
    MIN_PIN_LENGTH,
    SESSION_COOKIE_NAME,
    LocalAuthManager,
    is_allowed_local_origin,
)

__all__ = [
    "DEFAULT_PAPER_PROFILE_ID",
    "DEFAULT_SERVICE_NAME",
    "EncryptedFileSecretStore",
    "KeychainSecretStore",
    "LLM_SECRET_NAMES",
    "LocalAuthManager",
    "MIN_PIN_LENGTH",
    "MemorySecretStore",
    "OKXProfile",
    "OKXProfileManager",
    "ProfilePermissionTier",
    "SESSION_COOKIE_NAME",
    "SecretStore",
    "SecretStoreError",
    "get_default_secret_store",
    "is_allowed_local_origin",
    "mask_secret",
    "probe_keychain_status",
]
