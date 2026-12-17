"""Unit tests for project CRUD and dashboard REST API endpoints (ADR-037)."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from pydantic import ValidationError

from apme_gateway.api.schemas import CreateProjectRequest, UpdateProjectRequest
from apme_gateway.db import get_session
from apme_gateway.db import queries as q
from apme_gateway.db.models import Project
from apme_gateway.scm.repo_url import normalize_repo_url


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_find_project_by_repo_url_heal_failure_rolls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed isolated heal does not poison the caller session.

    Args:
        monkeypatch: Pytest fixture used to stub the isolated heal session.
    """
    from sqlalchemy import select

    from apme_gateway import db as db_module

    target_url = "https://github.com/org/heal-fail.git"
    async with get_session() as db:
        db.add(
            Project(
                id="heal-fail-proj-1234567890abcdef12345678",
                name="Heal Fail Project",
                repo_url=target_url,
                normalized_repo_url="",
                branch="main",
                created_at="2026-03-01T00:00:00Z",
                health_score=100,
            )
        )
        await db.commit()

    real_get_session = db_module.get_session
    get_session_calls = 0

    class _FailHealSession:
        """Minimal async session stub whose commit always fails."""

        async def execute(self, *_args: object, **_kwargs: object) -> None:
            return None

        async def commit(self) -> None:
            raise RuntimeError("isolated heal commit failed")

        async def __aenter__(self) -> _FailHealSession:
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

    def _get_session_router() -> object:
        nonlocal get_session_calls
        get_session_calls += 1
        if get_session_calls == 1:
            return real_get_session()
        return _FailHealSession()

    monkeypatch.setattr(db_module, "get_session", _get_session_router)

    async with db_module.get_session() as db:
        found = await q.find_project_by_repo_url(db, target_url)
        assert found is not None
        assert found.id == "heal-fail-proj-1234567890abcdef12345678"
        assert get_session_calls == 2
        stored = await db.get(Project, found.id)
        assert stored is not None
        assert stored.normalized_repo_url == ""
        rows = (await db.execute(select(Project.id))).scalars().all()
        assert "heal-fail-proj-1234567890abcdef12345678" in rows


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_heal_project_normalized_url_swallows_commit_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Isolated heal failures are logged and do not raise to callers.

    Args:
        monkeypatch: Pytest fixture used to stub the isolated heal session.
    """
    target = normalize_repo_url("https://github.com/org/heal-swallow.git")
    assert target
    async with get_session() as db:
        await q.create_project(
            db,
            project_id="heal-swallow-proj",
            name="Heal Swallow",
            repo_url="https://github.com/org/heal-swallow.git",
        )

    class _FailSession:
        """Minimal async session stub whose commit always fails."""

        async def execute(self, *_args: object, **_kwargs: object) -> None:
            return None

        async def commit(self) -> None:
            raise RuntimeError("boom")

        async def __aenter__(self) -> _FailSession:
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

    monkeypatch.setattr("apme_gateway.db.get_session", lambda: _FailSession())
    await q._heal_project_normalized_url("heal-swallow-proj", target)


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_find_project_by_repo_url_stale_normalized_index() -> None:
    """Stale non-empty normalized values fall back to raw URL matching."""
    new_url = "https://github.com/org/new-repo.git"
    old_canonical = normalize_repo_url("https://github.com/org/old-repo.git")
    assert old_canonical
    async with get_session() as db:
        db.add(
            Project(
                id="stale-norm-proj-1234567890abcdef123456",
                name="Stale Norm Project",
                repo_url=new_url,
                normalized_repo_url=old_canonical,
                branch="main",
                created_at="2026-03-01T00:00:00Z",
                health_score=100,
            )
        )
        await db.commit()
        found = await q.find_project_by_repo_url(db, new_url)
        assert found is not None
        assert found.id == "stale-norm-proj-1234567890abcdef123456"
        await db.refresh(found)
        assert found.normalized_repo_url == normalize_repo_url(new_url)
        assert await q.find_project_by_repo_url(db, "https://github.com/org/old-repo") is None


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_update_project_rejects_blank_repo_url() -> None:
    """Blank repo_url is rejected before colliding with the legacy sentinel."""
    async with get_session() as db:
        await q.create_project(
            db,
            project_id="proj-blank",
            name="Blank Project",
            repo_url="https://github.com/org/repo.git",
        )
        with pytest.raises(ValueError, match="repo_url"):
            await q.update_project(db, "proj-blank", repo_url="")
        with pytest.raises(ValueError, match="repo_url"):
            await q.update_project(db, "proj-blank", repo_url="   ")


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_find_project_by_repo_url_skips_stale_indexed_duplicate() -> None:
    """Indexed lookup skips stale rows and returns the first raw-URL match."""
    target = normalize_repo_url("https://github.com/org/wanted.git")
    async with get_session() as db:
        db.add(
            Project(
                id="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                name="Stale Indexed",
                repo_url="https://github.com/org/other.git",
                normalized_repo_url=target,
                branch="main",
                created_at="2026-03-01T00:00:00Z",
                health_score=100,
            )
        )
        db.add(
            Project(
                id="bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
                name="Valid Indexed",
                repo_url="https://github.com/org/wanted.git",
                normalized_repo_url=target,
                branch="main",
                created_at="2026-03-01T00:00:00Z",
                health_score=100,
            )
        )
        await db.commit()
        found = await q.find_project_by_repo_url(db, "https://github.com/org/wanted.git")
        assert found is not None
        assert found.id == "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_find_project_by_repo_url_deterministic_order() -> None:
    """Duplicate normalized URLs resolve to the smallest id deterministically."""
    async with get_session() as db:
        await q.create_project(
            db,
            project_id="zzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzz",
            name="Dup Z Project",
            repo_url="https://github.com/org/dup.git",
        )
        await q.create_project(
            db,
            project_id="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            name="Dup A Project",
            repo_url="https://github.com/org/dup.git",
        )
        first = await q.find_project_by_repo_url(db, "https://github.com/org/dup")
        second = await q.find_project_by_repo_url(db, "https://github.com/org/dup")
        assert first is not None
        assert second is not None
        assert first.id == "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        assert second.id == first.id


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_update_project_warns_on_normalized_url_pop(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Caller-supplied normalized_repo_url is popped with a warning.

    Args:
        caplog: Pytest log capture fixture.
    """
    async with get_session() as db:
        await q.create_project(
            db,
            project_id="proj-warn",
            name="Warn Project",
            repo_url="https://github.com/org/old.git",
        )
        with caplog.at_level("WARNING", logger="apme_gateway.db.queries"):
            updated = await q.update_project(
                db,
                "proj-warn",
                repo_url="https://github.com/org/new.git",
                normalized_repo_url="https://evil.example.com/spoof",
            )
        assert updated is not None
        assert updated.normalized_repo_url == normalize_repo_url("https://github.com/org/new.git")
        assert any("normalized_repo_url" in record.message for record in caplog.records)


def test_project_branch_fields_expose_max_length() -> None:
    """Project branch fields document the 100-char boundary for OpenAPI."""
    create_schema = CreateProjectRequest.model_json_schema()["properties"]["branch"]
    update_schema = UpdateProjectRequest.model_json_schema()["properties"]["branch"]
    assert create_schema.get("maxLength") == 100
    assert "1-100 chars" in (create_schema.get("description") or "")
    branch_anyof = update_schema.get("anyOf", [])
    assert any(option.get("maxLength") == 100 for option in branch_anyof)
    assert "1-100 chars" in (update_schema.get("description") or "")


def test_create_project_branch_validator_rejects_none_result() -> None:
    """None-result guard raises ValueError (surfaces as 422, survives -O)."""
    with patch("apme_gateway.scm.urls.validate_branch_name", return_value=None), pytest.raises(ValidationError):
        CreateProjectRequest(
            name="None Guard",
            repo_url="https://github.com/org/repo.git",
            branch="main",
        )
