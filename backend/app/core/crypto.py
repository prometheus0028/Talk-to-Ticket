"""Token encryption at rest, canonical SHA-256 hashing, and CSPRNG helpers."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import Settings


class TokenEncryptionError(RuntimeError):
    """Raised when encrypted token material cannot be decrypted."""


def _derive_fernet_key(raw_key: str, *, allow_dev_fallback: bool) -> bytes:
    """Return a valid 32-byte URL-safe base64 Fernet key."""
    candidate = raw_key.strip()
    if candidate and not candidate.startswith("replace-with-"):
        return candidate.encode("utf-8")
    if not allow_dev_fallback:
        raise ValueError("A valid TOKEN_ENCRYPTION_KEY is required outside development/test.")
    # Deterministic dev-only fallback derived from a constant label so local restarts keep mock state readable.
    digest = hashlib.sha256(b"talk-to-ticket-local-dev-only-token-key").digest()
    return base64.urlsafe_b64encode(digest)


class TokenCipher:
    """Encrypts and decrypts sensitive OAuth/API tokens at rest using Fernet."""

    def __init__(self, settings: Settings) -> None:
        key = _derive_fernet_key(
            settings.token_encryption_key,
            allow_dev_fallback=not settings.is_production,
        )
        self._fernet = Fernet(key)

    def encrypt(self, plaintext: str) -> str:
        """Encrypt plaintext UTF-8 secret to ASCII ciphertext token."""
        if not plaintext:
            return ""
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")

    def decrypt(self, ciphertext: str) -> str:
        """Decrypt ciphertext token back to plaintext UTF-8 secret."""
        if not ciphertext:
            return ""
        try:
            return self._fernet.decrypt(ciphertext.encode("ascii")).decode("utf-8")
        except (InvalidToken, ValueError) as exc:
            raise TokenEncryptionError("Stored credential could not be decrypted.") from exc


def canonical_json(payload: Any) -> str:
    """Serialize data deterministically for content hashing."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_hex(data: str | bytes) -> str:
    """Return lowercase SHA-256 hex digest."""
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def hash_canonical(payload: Any) -> str:
    """Return SHA-256 hex digest of canonical JSON representation."""
    return sha256_hex(canonical_json(payload))


def generate_random_token(nbytes: int = 32) -> str:
    """Generate a URL-safe cryptographically random token."""
    return secrets.token_urlsafe(nbytes)
