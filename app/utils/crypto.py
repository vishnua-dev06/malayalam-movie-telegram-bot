"""Token encryption helpers — Fernet symmetric encryption for clone bot tokens.

The key comes from TOKEN_ENCRYPTION_KEY in the environment. Encrypted values
go in bot_instances.bot_token_encrypted; plaintext never touches the database
or logs.
"""

from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken

from app.core.logging import get_logger

logger = get_logger(__name__)


def generate_key() -> str:
    """Generate a new Fernet key (run once, store in env)."""
    return Fernet.generate_key().decode()


def _fernet(key: str) -> Fernet:
    return Fernet(key.encode())


def encrypt_token(plaintext_token: str, key: str) -> str:
    return _fernet(key).encrypt(plaintext_token.encode()).decode()


def decrypt_token(encrypted_token: str, key: str) -> str | None:
    """Decrypt a token; returns None on tamper/bad-key rather than raising."""
    try:
        return _fernet(key).decrypt(encrypted_token.encode()).decode()
    except InvalidToken:
        logger.error("Token decryption failed: invalid key or corrupted data")
        return None
