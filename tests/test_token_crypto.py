"""Unit tests for at-rest Galaxy token encryption (issue #628)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import cast

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import text

from apme_gateway.db import get_session, init_db, reset_db
from apme_gateway.db.queries import (
    create_galaxy_server,
    delete_galaxy_server,
    get_galaxy_server,
    list_galaxy_servers,
    reencrypt_plaintext_galaxy_tokens,
    update_galaxy_server,
)
from apme_gateway.db.token_crypto import (
    CIPHER_PREFIX,
    TokenDecryptionError,
    decrypt_token,
    encrypt_token,
    encrypted_with_primary_key,
    is_encrypted,
    reset_token_cipher_cache,
    resolve_token_cipher_for_startup,
)

pytestmark = pytest.mark.usefixtures("gateway_db")

_TEST_KEY = "bF7ioDA6OXtrvwiESwiFiWzUqOrSHGGYC30BQVtv7-A="
_ROTATION_KEY = "sS9wYQ3vZxDv0Gx14rB8n3yVWh4wpzWFEqoWmLzZxKU="


@pytest.fixture  # type: ignore[untyped-decorator]
def controlled_cipher(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Run a test with an explicit key configuration.

    Args:
        monkeypatch: Pytest monkeypatch utility.

    Yields:
        None: Cipher cache is reset around the test.
    """
    monkeypatch.setenv("APME_GATEWAY_TOKEN_KEY", _TEST_KEY)
    reset_token_cipher_cache()
    yield
    monkeypatch.setenv("APME_GATEWAY_TOKEN_KEY", _TEST_KEY)
    reset_token_cipher_cache()


# ── Cipher primitives ────────────────────────────────────────────────


def test_encrypt_roundtrip(controlled_cipher: None) -> None:
    """Encrypt/decrypt returns the original plaintext.

    Args:
        controlled_cipher: Fixed-key cipher fixture.
    """
    secret = "galaxy-api-token-123"
    stored = encrypt_token(secret)
    assert stored.startswith(CIPHER_PREFIX)
    assert secret not in stored
    assert decrypt_token(stored) == secret


def test_encrypt_empty_passthrough(controlled_cipher: None) -> None:
    """Empty secrets stay empty (public Galaxy servers use no token).

    Args:
        controlled_cipher: Fixed-key cipher fixture.
    """
    assert encrypt_token("") == ""
    assert decrypt_token("") == ""


def test_decrypt_legacy_plaintext_passthrough(controlled_cipher: None) -> None:
    """Pre-encryption rows pass through decryption unchanged.

    Args:
        controlled_cipher: Fixed-key cipher fixture.
    """
    assert decrypt_token("legacy-plaintext-token") == "legacy-plaintext-token"


def test_rotation_secondary_key_decrypts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Rows encrypted with the old key still decrypt after rotation.

    Args:
        monkeypatch: Pytest monkeypatch utility.
    """
    monkeypatch.setenv("APME_GATEWAY_TOKEN_KEY", _TEST_KEY)
    reset_token_cipher_cache()
    stored = encrypt_token("old-secret")

    # Rotate: new primary first, old key retained for decryption.
    monkeypatch.setenv("APME_GATEWAY_TOKEN_KEY", f"{_ROTATION_KEY},{_TEST_KEY}")
    reset_token_cipher_cache()
    assert decrypt_token(stored) == "old-secret"

    # New writes use the new primary.
    fresh = encrypt_token("new-secret")
    monkeypatch.setenv("APME_GATEWAY_TOKEN_KEY", _ROTATION_KEY)
    reset_token_cipher_cache()
    assert decrypt_token(fresh) == "new-secret"


def test_wrong_key_raises(controlled_cipher: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """Ciphertext without a matching key fails loudly, not silently.

    Args:
        controlled_cipher: Fixed-key cipher fixture.
        monkeypatch: Pytest monkeypatch utility.
    """
    stored = encrypt_token("secret")
    monkeypatch.setenv("APME_GATEWAY_TOKEN_KEY", _ROTATION_KEY)
    reset_token_cipher_cache()
    with pytest.raises(TokenDecryptionError):
        decrypt_token(stored)


# ── ORM persistence ──────────────────────────────────────────────────


async def test_galaxy_token_encrypted_at_rest(controlled_cipher: None) -> None:
    """Tokens written via queries are ciphertext in the table.

    Args:
        controlled_cipher: Fixed-key cipher fixture.
    """
    async with get_session() as db:
        await create_galaxy_server(db, name="hub", url="https://hub.example.com", token="plaintext-secret")

    async with get_session() as db:
        raw = (await db.execute(text("SELECT token FROM galaxy_servers WHERE name = 'hub'"))).scalar_one()
    assert raw.startswith(CIPHER_PREFIX)
    assert "plaintext-secret" not in raw

    async with get_session() as db:
        servers = await list_galaxy_servers(db)
    assert servers[0].token == "plaintext-secret"


async def test_startup_migration_reencrypts_plaintext_rows(controlled_cipher: None) -> None:
    """Legacy plaintext rows are re-encrypted by the migration pass.

    Args:
        controlled_cipher: Fixed-key cipher fixture.
    """
    async with get_session() as db:
        await db.execute(
            text(
                "INSERT INTO galaxy_servers (name, url, token, auth_url, created_at, updated_at) "
                "VALUES ('legacy', 'https://old.example.com', 'legacy-secret', '', '2024-01-01', '2024-01-01')"
            )
        )
        await db.commit()

        migrated = await reencrypt_plaintext_galaxy_tokens(db)
        assert migrated == 1

        raw = (await db.execute(text("SELECT token FROM galaxy_servers WHERE name = 'legacy'"))).scalar_one()
        assert raw.startswith(CIPHER_PREFIX)
        assert "legacy-secret" not in raw

        servers = await list_galaxy_servers(db)
        assert servers[0].token == "legacy-secret"

        # Idempotent: a second pass finds nothing left to migrate.
        assert await reencrypt_plaintext_galaxy_tokens(db) == 0


async def test_init_db_runs_migration(controlled_cipher: None) -> None:
    """init_db re-encrypts plaintext rows left by an older deployment.

    Args:
        controlled_cipher: Fixed-key cipher fixture.
    """
    from apme_gateway.db import close_db
    from tests.gateway_db import ensure_worker_database

    url = await ensure_worker_database()
    await close_db()
    await init_db(url)
    await reset_db()
    async with get_session() as db:
        await db.execute(
            text(
                "INSERT INTO galaxy_servers (name, url, token, auth_url, created_at, updated_at) "
                "VALUES ('pre-upgrade', 'https://old.example.com', 'old-plaintext', '', '2024-01-01', '2024-01-01')"
            )
        )
        await db.commit()

    # Re-running init_db (as on gateway restart) migrates the row.
    await init_db(url)
    async with get_session() as db:
        raw = (await db.execute(text("SELECT token FROM galaxy_servers WHERE name = 'pre-upgrade'"))).scalar_one()
        assert raw.startswith(CIPHER_PREFIX)


def test_key_file_autogeneration(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A missing key file is created with restrictive permissions.

    Args:
        monkeypatch: Pytest monkeypatch utility.
        tmp_path: Per-test temporary directory.
    """
    import os

    key_file = tmp_path / "token.key"
    monkeypatch.delenv("APME_GATEWAY_TOKEN_KEY", raising=False)
    monkeypatch.setenv("APME_GATEWAY_TOKEN_KEY_FILE", str(key_file))
    reset_token_cipher_cache()

    stored = encrypt_token("file-keyed-secret")
    assert key_file.exists()
    assert oct(os.stat(key_file).st_mode & 0o777) == "0o600"
    assert len(key_file.read_text().strip().splitlines()) == 1

    # A fresh process resolves the same key and decrypts the value.
    reset_token_cipher_cache()
    assert decrypt_token(stored) == "file-keyed-secret"


def test_env_key_malformed_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """A malformed key fails configuration validation eagerly.

    Args:
        monkeypatch: Pytest monkeypatch utility.
    """
    monkeypatch.setenv("APME_GATEWAY_TOKEN_KEY", "not-a-valid-key")
    reset_token_cipher_cache()
    with pytest.raises(ValueError, match="Invalid Fernet key"):
        encrypt_token("secret")


def test_generated_keys_are_valid_fernet(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Auto-generated key files hold valid Fernet keys.

    Args:
        monkeypatch: Pytest monkeypatch utility.
        tmp_path: Per-test temporary directory.
    """
    key_file = tmp_path / "token.key"
    monkeypatch.delenv("APME_GATEWAY_TOKEN_KEY", raising=False)
    monkeypatch.setenv("APME_GATEWAY_TOKEN_KEY_FILE", str(key_file))
    reset_token_cipher_cache()
    encrypt_token("probe")

    raw = key_file.read_text().strip()
    Fernet(raw.encode("ascii"))  # raises if malformed


# ── Startup key policy (issue #628 review) ───────────────────────────


def _clear_key_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Point key configuration at an empty temporary directory.

    Args:
        monkeypatch: Pytest monkeypatch utility.
        tmp_path: Per-test temporary directory.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("APME_GATEWAY_TOKEN_KEY", raising=False)
    monkeypatch.delenv("APME_GATEWAY_TOKEN_KEY_FILE", raising=False)
    reset_token_cipher_cache()


def test_startup_defers_key_creation_for_empty_unconfigured_db(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """An empty database without key configuration keeps booting.

    Args:
        monkeypatch: Pytest monkeypatch utility.
        tmp_path: Per-test temporary directory.
    """
    _clear_key_config(monkeypatch, tmp_path)
    assert resolve_token_cipher_for_startup(has_stored_tokens=False, has_stored_ciphertext=False) is False
    assert not (tmp_path / "apme-gateway-token.key").exists()


def test_startup_refuses_to_replace_key_when_ciphertext_exists(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A missing key beside encrypted rows is an error, never a new key.

    Args:
        monkeypatch: Pytest monkeypatch utility.
        tmp_path: Per-test temporary directory.
    """
    _clear_key_config(monkeypatch, tmp_path)
    with pytest.raises(ValueError, match="No token encryption key found"):
        resolve_token_cipher_for_startup(has_stored_tokens=True, has_stored_ciphertext=True)
    assert not (tmp_path / "apme-gateway-token.key").exists()


def test_startup_generates_key_for_plaintext_rows(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Legacy plaintext rows still get a key so they can be encrypted.

    Args:
        monkeypatch: Pytest monkeypatch utility.
        tmp_path: Per-test temporary directory.
    """
    _clear_key_config(monkeypatch, tmp_path)
    assert resolve_token_cipher_for_startup(has_stored_tokens=True, has_stored_ciphertext=False) is True
    assert (tmp_path / "apme-gateway-token.key").exists()


# ── Prefix-collision discrimination (issue #628 review) ─────────────


def test_prefix_without_fernet_body_is_plaintext(controlled_cipher: None) -> None:
    """A legacy value that merely starts with the prefix stays plaintext.

    Args:
        controlled_cipher: Fixed-key cipher fixture.
    """
    legacy = "enc:v1:legacy-value-with-no-fernet-body"
    assert not is_encrypted(legacy)
    assert decrypt_token(legacy) == legacy
    # Re-encrypting it stores real ciphertext instead of passing it through.
    assert is_encrypted(encrypt_token(legacy))


def test_is_encrypted_rejects_malformed_bodies(controlled_cipher: None) -> None:
    """Only prefix + well-formed Fernet body counts as ciphertext.

    Args:
        controlled_cipher: Fixed-key cipher fixture.
    """
    assert is_encrypted(encrypt_token("secret"))
    assert not is_encrypted("plain-token")
    assert not is_encrypted("enc:v1:")
    assert not is_encrypted("enc:v1:short")
    assert not is_encrypted("enc:v1:gAAA-not-base64-valid!!")


def test_encrypt_does_not_trust_ciphertext_shaped_input(controlled_cipher: None) -> None:
    """A token that merely looks like ciphertext is encrypted as plaintext.

    Args:
        controlled_cipher: Fixed-key cipher fixture.
    """
    opaque_token = encrypt_token("galaxy-api-token-123")
    stored = encrypt_token(opaque_token)
    assert stored != opaque_token
    assert decrypt_token(stored) == opaque_token


async def test_create_with_ciphertext_shaped_token_roundtrips(controlled_cipher: None) -> None:
    """POSTing a ciphertext-shaped token stores an encryptable value.

    Args:
        controlled_cipher: Fixed-key cipher fixture.
    """
    opaque_token = encrypt_token("galaxy-api-token-123")
    async with get_session() as db:
        server = await create_galaxy_server(db, name="opaque", url="https://hub.example.com", token=opaque_token)
        server_id = server.id

    async with get_session() as db:
        loaded = await get_galaxy_server(db, server_id)
    assert loaded is not None
    assert loaded.token == opaque_token


def test_encrypt_non_string_raises(controlled_cipher: None) -> None:
    """Non-string token values fail loudly instead of corrupting rows.

    Args:
        controlled_cipher: Fixed-key cipher fixture.
    """
    with pytest.raises(TypeError, match="must be str"):
        encrypt_token(b"bytes-secret")  # type: ignore[arg-type]


def test_unicode_roundtrip(controlled_cipher: None) -> None:
    """Non-ASCII secrets survive the encrypt/decrypt cycle.

    Args:
        controlled_cipher: Fixed-key cipher fixture.
    """
    secret = "tökén-🔑-secret"
    assert decrypt_token(encrypt_token(secret)) == secret


def test_encrypted_with_primary_key_rotation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Secondary-key ciphertext is reported as needing re-encryption.

    Args:
        monkeypatch: Pytest monkeypatch utility.
    """
    monkeypatch.setenv("APME_GATEWAY_TOKEN_KEY", _TEST_KEY)
    reset_token_cipher_cache()
    old = encrypt_token("old-secret")
    assert encrypted_with_primary_key(old)

    monkeypatch.setenv("APME_GATEWAY_TOKEN_KEY", f"{_ROTATION_KEY},{_TEST_KEY}")
    reset_token_cipher_cache()
    assert not encrypted_with_primary_key(old)
    assert encrypted_with_primary_key(encrypt_token("new-secret"))
    assert not encrypted_with_primary_key("legacy-plaintext")


# ── Key-file hardening ──────────────────────────────────────────────


def test_env_key_whitespace_only_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """A whitespace-only key env fails configuration validation eagerly.

    Args:
        monkeypatch: Pytest monkeypatch utility.
    """
    monkeypatch.setenv("APME_GATEWAY_TOKEN_KEY", " , ")
    reset_token_cipher_cache()
    with pytest.raises(ValueError, match="at least one Fernet key"):
        encrypt_token("secret")


def test_key_file_empty_raises(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """An existing but permanently empty key file fails loudly.

    Args:
        monkeypatch: Pytest monkeypatch utility.
        tmp_path: Per-test temporary directory.
    """
    key_file = tmp_path / "token.key"
    key_file.write_text("")
    monkeypatch.delenv("APME_GATEWAY_TOKEN_KEY", raising=False)
    monkeypatch.setenv("APME_GATEWAY_TOKEN_KEY_FILE", str(key_file))
    reset_token_cipher_cache()
    with pytest.raises(ValueError, match="is empty"):
        encrypt_token("secret")


def test_key_file_unwritable_location_raises(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A key location that cannot be created names the env vars.

    Args:
        monkeypatch: Pytest monkeypatch utility.
        tmp_path: Per-test temporary directory.
    """
    import os

    key_file = tmp_path / "missing-dir" / "token.key"
    monkeypatch.delenv("APME_GATEWAY_TOKEN_KEY", raising=False)
    monkeypatch.setenv("APME_GATEWAY_TOKEN_KEY_FILE", str(key_file))
    reset_token_cipher_cache()
    with pytest.raises(ValueError, match="APME_GATEWAY_TOKEN_KEY"):
        encrypt_token("secret")
    assert not os.path.exists(key_file)


def test_key_file_world_readable_warns(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A group/world-readable key file logs a hardening warning.

    Args:
        monkeypatch: Pytest monkeypatch utility.
        tmp_path: Per-test temporary directory.
        caplog: Log capture fixture.
    """
    import logging

    key_file = tmp_path / "token.key"
    key_file.write_text(_TEST_KEY + "\n")
    key_file.chmod(0o644)
    monkeypatch.delenv("APME_GATEWAY_TOKEN_KEY", raising=False)
    monkeypatch.setenv("APME_GATEWAY_TOKEN_KEY_FILE", str(key_file))
    reset_token_cipher_cache()
    with caplog.at_level(logging.WARNING, logger="apme_gateway.db.token_crypto"):
        assert decrypt_token(encrypt_token("secret")) == "secret"
    assert any("mode" in record.message for record in caplog.records)


# ── Migration hardening ─────────────────────────────────────────────


async def test_migration_skips_undecryptable_rows(controlled_cipher: None) -> None:
    """Ciphertext no key can decrypt is skipped, not fatal.

    Args:
        controlled_cipher: Fixed-key cipher fixture.
    """
    foreign_key = Fernet.generate_key()
    broken = CIPHER_PREFIX + Fernet(foreign_key).encrypt(b"lost-secret").decode("ascii")
    good = encrypt_token("good-secret")
    async with get_session() as db:
        await db.execute(
            text(
                "INSERT INTO galaxy_servers (name, url, token, auth_url, created_at, updated_at) "
                "VALUES ('broken', 'https://broken.example.com', :token, '', '2024-01-01', '2024-01-01')"
            ),
            {"token": broken},
        )
        await db.execute(
            text(
                "INSERT INTO galaxy_servers (name, url, token, auth_url, created_at, updated_at) "
                "VALUES ('good', 'https://good.example.com', :token, '', '2024-01-01', '2024-01-01')"
            ),
            {"token": good},
        )
        await db.execute(
            text(
                "INSERT INTO galaxy_servers (name, url, token, auth_url, created_at, updated_at) "
                "VALUES ('legacy', 'https://old.example.com', 'legacy-secret', '', '2024-01-01', '2024-01-01')"
            )
        )
        await db.commit()

        assert await reencrypt_plaintext_galaxy_tokens(db) == 1

        raw_broken = (await db.execute(text("SELECT token FROM galaxy_servers WHERE name = 'broken'"))).scalar_one()
        assert raw_broken == broken  # untouched
        raw_legacy = (await db.execute(text("SELECT token FROM galaxy_servers WHERE name = 'legacy'"))).scalar_one()
        assert raw_legacy.startswith(CIPHER_PREFIX)


async def test_migration_fails_when_no_ciphertext_decrypts(controlled_cipher: None) -> None:
    """A key that decrypts no stored token aborts startup instead of hiding data loss.

    Args:
        controlled_cipher: Fixed-key cipher fixture.
    """
    foreign_key = Fernet.generate_key()
    broken = CIPHER_PREFIX + Fernet(foreign_key).encrypt(b"lost-secret").decode("ascii")
    async with get_session() as db:
        await db.execute(
            text(
                "INSERT INTO galaxy_servers (name, url, token, auth_url, created_at, updated_at) "
                "VALUES ('broken', 'https://broken.example.com', :token, '', '2024-01-01', '2024-01-01')"
            ),
            {"token": broken},
        )
        await db.commit()
        with pytest.raises(TokenDecryptionError, match="None of the 1 encrypted"):
            await reencrypt_plaintext_galaxy_tokens(db)


async def test_migration_reencrypts_rotation_secondary_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rows encrypted under a rotation secondary key are rewritten with the primary.

    Args:
        monkeypatch: Pytest monkeypatch utility.
    """
    monkeypatch.setenv("APME_GATEWAY_TOKEN_KEY", _TEST_KEY)
    reset_token_cipher_cache()
    old_stored = CIPHER_PREFIX + Fernet(_TEST_KEY.encode()).encrypt(b"rotating-secret").decode("ascii")
    async with get_session() as db:
        await db.execute(
            text(
                "INSERT INTO galaxy_servers (name, url, token, auth_url, created_at, updated_at) "
                "VALUES ('rot', 'https://rot.example.com', :token, '', '2024-01-01', '2024-01-01')"
            ),
            {"token": old_stored},
        )
        await db.commit()

    # Rotate: new primary, old key retained for decryption.
    monkeypatch.setenv("APME_GATEWAY_TOKEN_KEY", f"{_ROTATION_KEY},{_TEST_KEY}")
    reset_token_cipher_cache()
    async with get_session() as db:
        assert await reencrypt_plaintext_galaxy_tokens(db) == 1
        raw = (await db.execute(text("SELECT token FROM galaxy_servers WHERE name = 'rot'"))).scalar_one()
        assert raw != old_stored
        assert encrypted_with_primary_key(raw)
        server = (await list_galaxy_servers(db))[0]
        assert server.name == "rot"
        assert server.token == "rotating-secret"


async def test_list_galaxy_servers_strict_raises_on_undecryptable(
    controlled_cipher: None,
) -> None:
    """Strict listing surfaces undecryptable rows to the API layer.

    Args:
        controlled_cipher: Fixed-key cipher fixture.
    """
    foreign_key = Fernet.generate_key()
    broken = CIPHER_PREFIX + Fernet(foreign_key).encrypt(b"lost-secret").decode("ascii")
    async with get_session() as db:
        await db.execute(
            text(
                "INSERT INTO galaxy_servers (name, url, token, auth_url, created_at, updated_at) "
                "VALUES ('broken', 'https://broken.example.com', :token, '', '2024-01-01', '2024-01-01')"
            ),
            {"token": broken},
        )
        await db.commit()
        with pytest.raises(TokenDecryptionError, match=r"Galaxy server\(s\) \d+"):
            await list_galaxy_servers(db)


async def test_list_galaxy_servers_skip_flag_skips_broken_rows(
    controlled_cipher: None,
) -> None:
    """Background consumers keep working servers when one row is broken.

    Args:
        controlled_cipher: Fixed-key cipher fixture.
    """
    foreign_key = Fernet.generate_key()
    broken = CIPHER_PREFIX + Fernet(foreign_key).encrypt(b"lost-secret").decode("ascii")
    async with get_session() as db:
        await create_galaxy_server(db, name="good", url="https://good.example.com", token="good-secret")
        await db.execute(
            text(
                "INSERT INTO galaxy_servers (name, url, token, auth_url, created_at, updated_at) "
                "VALUES ('broken', 'https://broken.example.com', :token, '', '2024-01-01', '2024-01-01')"
            ),
            {"token": broken},
        )
        await db.commit()

        servers = await list_galaxy_servers(db, skip_undecryptable_tokens=True)
        assert [server.name for server in servers] == ["good"]


async def test_update_galaxy_server_patch_reencrypts_legacy(
    controlled_cipher: None,
) -> None:
    """Patching an unrelated field re-encrypts a legacy plaintext token.

    Args:
        controlled_cipher: Fixed-key cipher fixture.
    """
    async with get_session() as db:
        await db.execute(
            text(
                "INSERT INTO galaxy_servers (name, url, token, auth_url, created_at, updated_at) "
                "VALUES ('legacy', 'https://old.example.com', 'legacy-secret', '', '2024-01-01', '2024-01-01')"
            )
        )
        await db.commit()
        server_id = (await db.execute(text("SELECT id FROM galaxy_servers WHERE name = 'legacy'"))).scalar_one()

        updated = await update_galaxy_server(db, server_id, name="renamed")
        assert updated is not None
        assert updated.name == "renamed"
        assert updated.token == "legacy-secret"

        raw = (
            await db.execute(text("SELECT token FROM galaxy_servers WHERE id = :id"), {"id": server_id})
        ).scalar_one()
        assert raw.startswith(CIPHER_PREFIX)
        assert "legacy-secret" not in raw


async def test_update_galaxy_server_resend_legacy_token_reencrypts(
    controlled_cipher: None,
) -> None:
    """Resending the unchanged legacy token still encrypts it at rest.

    Args:
        controlled_cipher: Fixed-key cipher fixture.
    """
    async with get_session() as db:
        await db.execute(
            text(
                "INSERT INTO galaxy_servers (name, url, token, auth_url, created_at, updated_at) "
                "VALUES ('legacy', 'https://old.example.com', 'legacy-secret', '', '2024-01-01', '2024-01-01')"
            )
        )
        await db.commit()
        server_id = (await db.execute(text("SELECT id FROM galaxy_servers WHERE name = 'legacy'"))).scalar_one()

        # SQLAlchemy sees no change for token, so only the repair pass can
        # re-encrypt the row.
        updated = await update_galaxy_server(db, server_id, token="legacy-secret")
        assert updated is not None
        assert updated.token == "legacy-secret"

        raw = (
            await db.execute(text("SELECT token FROM galaxy_servers WHERE id = :id"), {"id": server_id})
        ).scalar_one()
        assert raw.startswith(CIPHER_PREFIX)
        assert "legacy-secret" not in raw


async def test_delete_galaxy_server_bypasses_decryption(controlled_cipher: None) -> None:
    """An undecryptable row can still be deleted through the API.

    Args:
        controlled_cipher: Fixed-key cipher fixture.
    """
    foreign_key = Fernet.generate_key()
    broken = CIPHER_PREFIX + Fernet(foreign_key).encrypt(b"lost-secret").decode("ascii")
    async with get_session() as db:
        await db.execute(
            text(
                "INSERT INTO galaxy_servers (name, url, token, auth_url, created_at, updated_at) "
                "VALUES ('broken', 'https://broken.example.com', :token, '', '2024-01-01', '2024-01-01')"
            ),
            {"token": broken},
        )
        await db.commit()
        server_id = (await db.execute(text("SELECT id FROM galaxy_servers WHERE name = 'broken'"))).scalar_one()

        assert await delete_galaxy_server(db, server_id) is True
        remaining = (await db.execute(text("SELECT count(*) FROM galaxy_servers"))).scalar_one()
        assert remaining == 0


async def test_init_db_fails_closed_on_bad_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """A bad key configuration aborts startup instead of storing plaintext.

    Args:
        monkeypatch: Pytest monkeypatch utility.
    """
    from apme_gateway.db import close_db
    from tests.gateway_db import ensure_worker_database

    url = await ensure_worker_database()
    await close_db()
    monkeypatch.setenv("APME_GATEWAY_TOKEN_KEY", "not-a-valid-key")
    reset_token_cipher_cache()
    with pytest.raises(ValueError, match="Invalid Fernet key"):
        await init_db(url)


async def test_token_decryption_error_handler_returns_503() -> None:
    """The app maps TokenDecryptionError to a recovery-hint 503.

    Returns:
        None: Assertion-only test.
    """
    from fastapi import Request

    from apme_gateway.app import _token_decryption_error

    response = await _token_decryption_error(cast("Request", Request), TokenDecryptionError("no key"))
    assert response.status_code == 503
    assert b"APME_GATEWAY_TOKEN_KEY" in response.body
