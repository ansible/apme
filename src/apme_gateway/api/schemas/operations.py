"""Operations API schemas."""

from __future__ import annotations

from pydantic import BaseModel, Field, field_validator


class SubmitRequest(BaseModel):  # type: ignore[misc]
    """Request body for the unified SCM submit endpoint (ADR-050).

    Pushes patched files to a branch and optionally opens a PR.
    All fields are optional — the Gateway generates sensible defaults.

    When ``activity_id`` is provided, patched files are loaded from the
    database (supports historical scans).  When omitted, the endpoint
    uses the live in-memory operation for the project.

    Attributes:
        activity_id: Optional scan/activity ID to submit from DB history.
        branch_name: Name for the new branch (default auto-generated).
        create_pr: Whether to open a PR after pushing (default ``True``).
        title: PR title (default auto-generated from remediation stats).
        body: PR body in Markdown (default auto-generated).
        scm_token: One-time SCM token (overrides project/global token).
    """

    activity_id: str | None = None
    branch_name: str | None = Field(
        default=None,
        max_length=100,
        description=(
            "Name for the new branch (default auto-generated). 1-100 chars; "
            "letters, digits, '.', '_', '/', '-'; must satisfy git "
            "check-ref-format component rules. Invalid names fail with 422."
        ),
    )
    create_pr: bool = True
    title: str | None = None
    body: str | None = None
    scm_token: str | None = None

    @field_validator("branch_name")  # type: ignore[untyped-decorator]
    @classmethod
    def _validate_branch_name(cls, v: str | None) -> str | None:
        """Ensure an explicit branch name is safe for SCM ref creation.

        Shared rules live in :func:`apme_gateway.scm.urls.validate_branch_name`
        so REST validation and ``clone_repo`` agree; invalid names raise
        ``ValueError`` from that helper and surface as 422.

        Args:
            v: The branch name value to validate (``None`` selects the
                auto-generated default).

        Returns:
            The validated branch name unchanged.
        """
        from apme_gateway.scm.urls import validate_branch_name  # noqa: PLC0415

        return validate_branch_name(v)


class SubmitResponse(BaseModel):  # type: ignore[misc]
    """Response after a successful SCM submit (ADR-050).

    Attributes:
        branch_name: Name of the head branch that was created.
        commit_sha: SHA of the commit pushed to the branch.
        pr_url: PR URL stored on the activity after persist (existing
            or newly recorded), or ``None`` if none is stored.
        provider: SCM provider that was used (e.g. ``github``).
    """

    branch_name: str
    commit_sha: str
    pr_url: str | None = None
    provider: str
