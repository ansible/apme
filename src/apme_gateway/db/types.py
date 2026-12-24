"""Custom SQLAlchemy column types for Gateway persistence."""

from __future__ import annotations

from typing import Any

from sqlalchemy import Text
from sqlalchemy.types import TypeDecorator

from apme_gateway.db.token_crypto import decrypt_token, encrypt_token


class EncryptedText(TypeDecorator[str]):  # type: ignore[misc]
    """Text column transparently encrypted at rest (issue #628).

    Values are encrypted on bind and decrypted on load using the gateway
    token cipher (``apme_gateway.db.token_crypto``). Legacy plaintext rows
    pass through unchanged on read so existing deployments keep working;
    the startup migration and any row update re-encrypt them.

    Decryption deliberately happens once at the persistence boundary: every
    consumer receives a usable credential instead of having to remember to
    decrypt, and the only consumers of the plaintext are the outbound Galaxy
    request builders (proxy sync, scan injection). API serializers mask the
    token, so plaintext never reaches a REST response or log.

    Attributes:
        impl: Underlying SQLAlchemy ``Text`` type.
        cache_ok: The type is safe for SQL compilation caching (no
            dialect-dependent behavior).
    """

    impl = Text
    cache_ok = True

    def process_bind_param(self, value: str | None, dialect: Any) -> str | None:  # noqa: ARG002
        """Encrypt a value before it reaches the database.

        Args:
            value: Plaintext secret, or None/empty to store as-is.
            dialect: Ignored; encryption is dialect-independent.

        Returns:
            Ciphertext suitable for the underlying Text column.
        """
        if value is None:
            return None
        return encrypt_token(value)

    def process_result_value(self, value: str | None, dialect: Any) -> str | None:  # noqa: ARG002
        """Decrypt a value loaded from the database.

        Decryption failures (rotated-away or tampered ciphertext) propagate
        as ``TokenDecryptionError`` from the token cipher.

        Args:
            value: Raw column value (prefixed ciphertext or legacy plaintext).
            dialect: Ignored; decryption is dialect-independent.

        Returns:
            Plaintext secret.
        """
        if value is None:
            return None
        return decrypt_token(value)
