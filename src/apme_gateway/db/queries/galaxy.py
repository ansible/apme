"""Gateway database queries: galaxy domain."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from apme_gateway.db.models import (
    GalaxyServer,
)
from apme_gateway.db.token_crypto import (
    TokenDecryptionError,
    decrypt_token,
    encrypted_with_primary_key,
    is_encrypted,
    resolve_token_cipher_for_startup,
)

logger = logging.getLogger("apme_gateway.db.queries")


async def list_galaxy_servers(
    db: AsyncSession,
    *,
    skip_undecryptable_tokens: bool = False,
) -> list[GalaxyServer]:
    """Return all globally configured Galaxy servers ordered by name.

    Args:
        db: Async database session.
        skip_undecryptable_tokens: When True, rows whose stored token cannot
            be decrypted with the active keys are logged and skipped instead
            of aborting the whole listing. Background consumers (proxy sync,
            scan injection) set this so one broken row cannot drop every
            Galaxy server.

    Returns:
        List of GalaxyServer rows.

    Raises:
        TokenDecryptionError: When a row cannot be decrypted and
            ``skip_undecryptable_tokens`` is False. The message names the
            affected server IDs so operators know which row to delete or
            re-create.
    """
    first_error: TokenDecryptionError | None = None
    try:
        result = await db.execute(select(GalaxyServer).order_by(GalaxyServer.name))
        return list(result.scalars().all())
    except TokenDecryptionError as exc:
        first_error = exc
    # Per-row recovery: reload one row at a time and skip broken ones so
    # operators can keep using the rest while the broken row is fixed.
    # (Row processing happens inside db.execute with the async driver, so
    # the guard above must cover the execute call itself.)
    ids = list((await db.execute(select(GalaxyServer.id).order_by(GalaxyServer.name))).scalars())
    servers: list[GalaxyServer] = []
    broken: list[int] = []
    for server_id in ids:
        try:
            server = await db.get(GalaxyServer, server_id)
        except TokenDecryptionError as exc:
            broken.append(server_id)
            if first_error is None:
                first_error = exc
            if skip_undecryptable_tokens:
                logger.error(
                    "Skipping Galaxy server %d: stored token cannot be decrypted with the active key",
                    server_id,
                )
            continue
        if server is not None:
            servers.append(server)
    if broken and not skip_undecryptable_tokens:
        msg = (
            f"Galaxy server(s) {', '.join(str(server_id) for server_id in broken)} have stored "
            "tokens that cannot be decrypted with the active key"
        )
        raise TokenDecryptionError(msg) from first_error
    return servers


async def get_galaxy_server(db: AsyncSession, server_id: int) -> GalaxyServer | None:
    """Fetch a single Galaxy server by ID.

    Args:
        db: Async database session.
        server_id: Primary key.

    Returns:
        GalaxyServer or None if not found.

    Raises:
        TokenDecryptionError: When the stored token cannot be decrypted;
            the message names the server ID.
    """
    try:
        server: GalaxyServer | None = await db.get(GalaxyServer, server_id)
    except TokenDecryptionError as exc:
        msg = f"Galaxy server {server_id} has a stored token that cannot be decrypted with the active key"
        raise TokenDecryptionError(msg) from exc
    return server


async def create_galaxy_server(
    db: AsyncSession,
    *,
    name: str,
    url: str,
    token: str = "",
    auth_url: str = "",
    validate_certs: bool | None = None,
) -> GalaxyServer:
    """Insert a new Galaxy server definition.

    Args:
        db: Async database session.
        name: Short label.
        url: Base API URL.
        token: API token (may be empty).
        auth_url: SSO endpoint (may be empty).
        validate_certs: TLS policy, or None to inherit the proxy deployment default.

    Returns:
        The newly created GalaxyServer row.
    """
    now = datetime.now(tz=UTC).isoformat()
    server = GalaxyServer(
        name=name,
        url=url,
        token=token,
        auth_url=auth_url,
        validate_certs=validate_certs,
        created_at=now,
        updated_at=now,
    )
    db.add(server)
    await db.commit()
    await db.refresh(server)
    return server


async def update_galaxy_server(
    db: AsyncSession,
    server_id: int,
    **fields: str | bool | None,
) -> GalaxyServer | None:
    """Update mutable fields on a Galaxy server.

    Args:
        db: Async database session.
        server_id: Primary key.
        **fields: Column values to update (name, url, token, auth_url, validate_certs).

    Returns:
        Updated GalaxyServer or None if not found.
    """
    # Lock the row: the legacy-token repair below reads the raw column and then
    # marks it dirty, so a concurrent PATCH must not be able to commit between
    # the read and this request's flush (which would restore the old token).
    server: GalaxyServer | None = await db.get(GalaxyServer, server_id, with_for_update=True)
    if server is None:
        return None
    allowed = {"name", "url", "token", "auth_url", "validate_certs"}
    for key, value in fields.items():
        if key in allowed:
            setattr(server, key, value)
    # Always run the repair: resending the current legacy plaintext token is a
    # no-op for SQLAlchemy's dirty tracking, so an omitted/same-value token
    # would otherwise stay plaintext until the next restart.
    await _reencrypt_legacy_token(db, server)
    server.updated_at = datetime.now(tz=UTC).isoformat()
    await db.commit()
    await db.refresh(server)
    return server


async def _reencrypt_legacy_token(db: AsyncSession, server: GalaxyServer) -> None:
    """Flag a legacy plaintext token for re-encryption on the next flush.

    Reads the raw stored value (bypassing the type decorator) so only
    genuinely unencrypted rows are touched: SQLAlchemy emits UPDATEs only
    for dirty columns, so a PATCH of ``name`` alone would otherwise leave
    a legacy plaintext token in place.

    Args:
        db: Active async database session.
        server: Loaded GalaxyServer row.
    """
    from sqlalchemy import text as sql_text
    from sqlalchemy.orm.attributes import flag_modified

    raw = (
        await db.execute(sql_text("SELECT token FROM galaxy_servers WHERE id = :id"), {"id": server.id})
    ).scalar_one_or_none()
    if raw and not is_encrypted(raw):
        flag_modified(server, "token")


async def delete_galaxy_server(db: AsyncSession, server_id: int) -> bool:
    """Delete a Galaxy server by ID.

    Deletes by primary key without loading the row, so a stored token
    that can no longer be decrypted (rotated-away key) does not prevent
    operators from removing the broken row through the API.

    Args:
        db: Async database session.
        server_id: Primary key.

    Returns:
        True if a row was deleted, False if not found.
    """
    from sqlalchemy import delete as sql_delete

    result = await db.execute(sql_delete(GalaxyServer).where(GalaxyServer.id == server_id))
    await db.commit()
    return bool(result.rowcount)


async def reencrypt_plaintext_galaxy_tokens(db: AsyncSession, *, batch_size: int = 100) -> int:
    """Re-encrypt Galaxy tokens not protected by the primary key (issue #628).

    Detects candidates from the raw stored values (bind params on the
    column would be encrypted by the type decorator) and covers three
    cases:

    * legacy plaintext rows written before application-layer encryption,
      including pathological values that merely start with the prefix;
    * ciphertext encrypted under a rotation secondary key, so the old
      key can be retired;
    * well-formed ciphertext no active key can decrypt, which is logged
      and skipped (the operator must restore the key or delete the row).

    Rows are locked (``SELECT ... FOR UPDATE``) while rewritten so a
    concurrent API update cannot be lost, and committed in batches.

    Args:
        db: Active async database session.
        batch_size: Number of rows re-encrypted per commit.

    Returns:
        Number of rows actually re-encrypted.

    Raises:
        TokenDecryptionError: When encrypted rows exist but none can be
            decrypted with the active keys.

    Key configuration errors (``ValueError``) also propagate: a new key is
    never generated over existing ciphertext.
    """
    from sqlalchemy import text as sql_text
    from sqlalchemy.orm.attributes import flag_modified

    rows = list((await db.execute(sql_text("SELECT id, token FROM galaxy_servers WHERE token <> ''"))).all())
    ciphertext_count = sum(1 for _, raw in rows if is_encrypted(raw))
    # Key resolution touches the filesystem (and may sleep while another
    # process finishes writing a key file); run it in a worker thread so the
    # event loop is never blocked. The policy defers key creation on an
    # empty, unconfigured database and refuses to replace a lost key when
    # ciphertext already exists.
    await asyncio.to_thread(
        resolve_token_cipher_for_startup,
        has_stored_tokens=bool(rows),
        has_stored_ciphertext=bool(ciphertext_count),
    )

    targets: list[int] = []
    decryptable = 0
    for row_id, raw in rows:
        if is_encrypted(raw):
            if encrypted_with_primary_key(raw):
                decryptable += 1
                continue
            try:
                decrypt_token(raw)
            except TokenDecryptionError:
                logger.error(
                    "Galaxy server %d has a token no active key can decrypt; "
                    "skipping re-encryption (restore the key or delete the row)",
                    row_id,
                )
                continue
            decryptable += 1
        targets.append(row_id)
    if ciphertext_count and decryptable == 0:
        msg = (
            f"None of the {ciphertext_count} encrypted Galaxy token(s) can be decrypted "
            "with the active key(s). Restore the original key instead of starting with an "
            "unusable key configuration."
        )
        raise TokenDecryptionError(msg)
    migrated = 0
    for start in range(0, len(targets), batch_size):
        batch = targets[start : start + batch_size]
        servers: list[GalaxyServer] = []
        for server_id in batch:
            try:
                server = await db.get(GalaxyServer, server_id, with_for_update=True)
            except TokenDecryptionError:
                logger.error(
                    "Galaxy server %d turned undecryptable during re-encryption; skipping",
                    server_id,
                )
                continue
            if server is not None:
                servers.append(server)
        for server in servers:
            flag_modified(server, "token")
        await db.commit()
        migrated += len(servers)
    return migrated
