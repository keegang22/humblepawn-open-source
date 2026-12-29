"""MultiFernet encrypted storage vault for logged-in user BYOK API keys."""

from __future__ import annotations

import os
import stat
from collections.abc import Sequence
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from dotenv import dotenv_values

from backend.app.paths import ENV_FILE

DEFAULT_BACKEND_ENV_PATH = ENV_FILE
ENV_VAR_NAME = "BYOK_ENCRYPTION_KEYS"

# Windows owner-only ACL note (equivalent to POSIX chmod 0600):
#   icacls backend\.env /inheritance:r /grant:r "%USERNAME%:(R,W)"
WINDOWS_ACL_HELP = (
    'icacls backend\\.env /inheritance:r /grant:r "%USERNAME%:(R,W)"'
)


def _restrict_env_file_permissions(env_path: Path) -> None:
    """Restrict .env permissions to owner read/write (0600) on POSIX systems."""
    if os.name == "posix" and env_path.exists():
        os.chmod(env_path, stat.S_IRUSR | stat.S_IWUSR)


def _parse_key_list(raw: str | None) -> list[bytes]:
    if not raw:
        return []
    keys: list[bytes] = []
    for part in raw.split(","):
        cleaned = part.strip().strip('"').strip("'")
        if cleaned:
            keys.append(cleaned.encode("utf-8"))
    return keys


def _append_env_var(env_path: Path, var_name: str, value: str) -> None:
    env_path.parent.mkdir(parents=True, exist_ok=True)
    existing = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
    prefix = "" if (not existing or existing.endswith("\n")) else "\n"
    with open(env_path, "a", encoding="utf-8", opener=lambda path, flags: os.open(path, flags, 0o600)) as handle:
        handle.write(f"{prefix}{var_name}={value}\n")
    _restrict_env_file_permissions(env_path)


def load_or_create_fernet_keys(
    *,
    env_path: Path | str | None = None,
    auto_generate_local: bool = True,
) -> list[bytes]:
    """Load comma-separated BYOK_ENCRYPTION_KEYS from env or backend/.env.

    If absent during local development and auto_generate_local is True, generates
    a fresh Fernet key, appends it to the .env file, and restricts file permissions.
    """
    env_raw = os.getenv(ENV_VAR_NAME)
    keys = _parse_key_list(env_raw)
    if keys:
        return keys

    resolved_env = Path(env_path) if env_path is not None else DEFAULT_BACKEND_ENV_PATH
    if resolved_env.exists():
        values = dotenv_values(resolved_env)
        file_keys = _parse_key_list(values.get(ENV_VAR_NAME))
        if file_keys:
            return file_keys

    if not auto_generate_local:
        raise RuntimeError(
            f"{ENV_VAR_NAME} is not configured and local auto-generation is disabled."
        )

    fresh_key = Fernet.generate_key().decode("ascii")
    _append_env_var(resolved_env, ENV_VAR_NAME, fresh_key)
    return [fresh_key.encode("ascii")]


def mask_key_last4(plaintext_key: str) -> str:
    """Return only the last 4 characters of a key for safe UI display."""
    cleaned = plaintext_key.strip()
    if len(cleaned) <= 4:
        return "*" * len(cleaned)
    return cleaned[-4:]


class KeyVault:
    """Authenticated MultiFernet wrapper supporting transparent key rotation."""

    def __init__(
        self,
        keys: Sequence[str | bytes] | None = None,
        *,
        env_path: Path | str | None = None,
        auto_generate_local: bool = True,
    ) -> None:
        raw_keys: list[bytes]
        if keys is not None:
            raw_keys = [
                k.encode("utf-8") if isinstance(k, str) else bytes(k)
                for k in keys
                if (k.strip() if isinstance(k, str) else k)
            ]
        else:
            raw_keys = load_or_create_fernet_keys(
                env_path=env_path,
                auto_generate_local=auto_generate_local,
            )

        if not raw_keys:
            raise ValueError("KeyVault requires at least one valid Fernet key.")

        fernets = [Fernet(k) for k in raw_keys]
        self._multi = MultiFernet(fernets)
        self._key_count = len(fernets)

    @property
    def key_count(self) -> int:
        return self._key_count

    def encrypt(self, plaintext: str) -> str:
        """Encrypt a plaintext API key into an authenticated Fernet token string."""
        cleaned = plaintext.strip()
        if not cleaned:
            raise ValueError("API key must not be empty.")
        token = self._multi.encrypt(cleaned.encode("utf-8"))
        return token.decode("ascii")

    def decrypt(self, ciphertext: str) -> str:
        """Decrypt a stored Fernet token strictly in memory."""
        try:
            raw = self._multi.decrypt(ciphertext.encode("ascii"))
        except (InvalidToken, ValueError) as exc:
            raise ValueError("Failed to decrypt stored API key.") from exc
        return raw.decode("utf-8")

    def rotate(self, ciphertext: str) -> str:
        """Re-encrypt an existing token under the newest (first) key in MultiFernet."""
        try:
            rotated = self._multi.rotate(ciphertext.encode("ascii"))
        except (InvalidToken, ValueError) as exc:
            raise ValueError("Failed to rotate stored API key.") from exc
        return rotated.decode("ascii")
