"""Part of a split module."""

from __future__ import annotations

from ._common import (
    BaseModel,
    Field,
    field_validator,
    ipaddress,
    socket,
    urlsplit,
)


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


class CollectionHealthSummary(BaseModel):  # type: ignore[misc]
    """Collection health findings count (ADR-051).

    Attributes:
        fqcn: Fully-qualified collection name.
        finding_count: Total findings from collection health scan.
        critical: Critical-severity count.
        error: Error-severity count.
        high: High-severity count.
        medium: Medium-severity count.
        low: Low-severity count.
        info: Info-severity count.
    """

    fqcn: str
    finding_count: int
    critical: int = 0
    error: int = 0
    high: int = 0
    medium: int = 0
    low: int = 0
    info: int = 0


class PythonCveSummary(BaseModel):  # type: ignore[misc]
    """Python CVE finding summary (ADR-051).

    Attributes:
        rule_id: Rule identifier (e.g. R200).
        level: Severity level string.
        message: Human-readable CVE description.
        occurrence_count: Number of projects affected.
    """

    rule_id: str
    level: str
    message: str
    occurrence_count: int


class DepHealthSummary(BaseModel):  # type: ignore[misc]
    """Aggregated dependency health findings (ADR-051).

    Attributes:
        collection_findings: Per-collection finding counts.
        python_cves: Per-CVE finding summaries.
        suppressed_count: Number of violations excluded by active suppressions.
    """

    collection_findings: list[CollectionHealthSummary] = Field(default_factory=list)
    python_cves: list[PythonCveSummary] = Field(default_factory=list)
    suppressed_count: int = 0


class GalaxyServerSchema(BaseModel):  # type: ignore[misc]
    """A globally configured Galaxy/Automation Hub server.

    Attributes:
        id: Auto-increment primary key.
        name: Short label (e.g. ``automation_hub``).
        url: Base URL of the Galaxy / Automation Hub API.
        auth_url: SSO/Keycloak token endpoint (empty if not applicable).
        has_token: Whether a token is configured (token value is never exposed).
        validate_certs: TLS verification override, or null to inherit the proxy default.
        created_at: ISO 8601 creation timestamp.
        updated_at: ISO 8601 last-update timestamp.
    """

    id: int
    name: str
    url: str
    auth_url: str = ""
    has_token: bool = False
    validate_certs: bool | None = None
    created_at: str
    updated_at: str


def _require_https_galaxy_url(url: str, *, allow_empty: bool = False) -> str:
    """Reject Galaxy server URLs the proxy would refuse with 422.

    Mirrors the proxy's scheme/userinfo/host gate (including the
    encoded-literal and IPv4-mapped-IPv6 traps) so one bad row is
    rejected at the row that caused it instead of failing the entire
    pushed server list at sync time. The same gate applies to the
    optional ``auth_url`` endpoint (contacted during token exchange);
    callers validating it pass ``allow_empty=True`` so an absent/blank
    value stays valid. Existing unsafe rows (for example ``http://``)
    should be updated or deleted; they can no longer be created, and
    Gateway proxy sync omits unsafe legacy ``auth_url`` values from its
    push so remaining safe servers still restore. Rejection messages
    deliberately omit the raw URL: a rejected URL may embed userinfo
    credentials (including characters no downstream scrubber can
    reliably match, such as whitespace), and validation errors flow
    into Gateway and MCP diagnostics where an echoed URL would expose
    them.

    Args:
        url: Galaxy server base API URL or optional auth URL.
        allow_empty: Return an empty or whitespace-only value unchanged
            instead of rejecting it (for optional fields such as ``auth_url``).

    Returns:
        The unchanged URL.

    Raises:
        ValueError: If the URL is not ``https://`` with a host, embeds
            userinfo, targets a local/link-local literal address, or
            cannot be parsed as a URL at all.
    """
    if allow_empty and not (url or "").strip():
        return url
    try:
        parsed = urlsplit((url or "").strip())
    except ValueError:
        # urlsplit raises ValueError for netlocs it cannot normalize
        # (NFKC-normalizable characters such as a fullwidth colon, invalid
        # IPv6 literals, ...), and its message echoes the raw netloc —
        # userinfo included — into validation diagnostics. Report a fixed
        # message instead; the caller already holds the URL it submitted.
        raise ValueError("Galaxy server URL could not be parsed as a URL.") from None
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("Galaxy server URL must use https with a host.")
    if parsed.username or parsed.password:
        raise ValueError("Galaxy server URL must not embed userinfo credentials.")
    host = parsed.hostname
    bare_host = host.rstrip(".")
    if bare_host == "localhost" or bare_host.endswith(".localhost"):
        raise ValueError("Galaxy server URL must not target a local/link-local address.")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        try:
            socket.inet_aton(host)
        except OSError:
            return url  # Hostname: cannot judge without DNS; allowed.
        raise ValueError("Galaxy server URL must not target a local/link-local address.") from None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved:
        raise ValueError("Galaxy server URL must not target a local/link-local address.")
    return url


class CreateGalaxyServerRequest(BaseModel):  # type: ignore[misc]
    """Request body for creating a Galaxy server.

    Attributes:
        name: Short label.
        url: Base API URL (``https://`` only — mirrors the proxy's 422 gate).
        token: API token (optional, empty for public Galaxy).
        auth_url: SSO/Keycloak token endpoint (optional, same gate as ``url``).
        validate_certs: TLS verification override, or null to inherit the proxy default.
    """

    name: str
    url: str
    token: str = ""
    auth_url: str = ""
    validate_certs: bool | None = None

    @field_validator("url")  # type: ignore[untyped-decorator]
    @classmethod
    def _validate_url(cls, url: str) -> str:
        """Reject non-HTTPS Galaxy server URLs before storing.

        Args:
            url: Galaxy server base API URL.

        Returns:
            The unchanged URL.
        """
        return _require_https_galaxy_url(url)

    @field_validator("auth_url")  # type: ignore[untyped-decorator]
    @classmethod
    def _validate_auth_url(cls, auth_url: str) -> str:
        """Validate the optional SSO endpoint with the same URL gate.

        Args:
            auth_url: Optional SSO/Keycloak token endpoint.

        Returns:
            The unchanged auth URL (empty values are allowed).
        """
        return _require_https_galaxy_url(auth_url, allow_empty=True)


class UpdateGalaxyServerRequest(BaseModel):  # type: ignore[misc]
    """Partial update for Galaxy server fields.

    Attributes:
        name: New display label.
        url: New base API URL (``https://`` only when provided).
        token: New API token (omit or None to leave unchanged).
        auth_url: New SSO endpoint (same gate as ``url``; empty clears).
        validate_certs: TLS policy; explicit null resets to the proxy default.
    """

    name: str | None = None
    url: str | None = None
    token: str | None = None
    auth_url: str | None = None
    validate_certs: bool | None = None

    @field_validator("url")  # type: ignore[untyped-decorator]
    @classmethod
    def _validate_url(cls, url: str | None) -> str | None:
        """Reject non-HTTPS Galaxy server URLs before storing.

        Args:
            url: New base API URL, or None to leave unchanged.

        Returns:
            The unchanged URL.
        """
        if url is None:
            return None
        return _require_https_galaxy_url(url)

    @field_validator("auth_url")  # type: ignore[untyped-decorator]
    @classmethod
    def _validate_auth_url(cls, auth_url: str | None) -> str | None:
        """Validate an updated SSO endpoint with the same URL gate.

        Args:
            auth_url: New SSO endpoint, or None to leave unchanged.

        Returns:
            The unchanged auth URL (empty values are allowed).
        """
        if auth_url is None:
            return None
        return _require_https_galaxy_url(auth_url, allow_empty=True)


class DashboardSummary(BaseModel):  # type: ignore[misc]
    """Cross-project aggregate statistics (ADR-037).

    Attributes:
        total_projects: Number of defined projects.
        total_scans: Number of completed runs across all projects (``total_scans`` column).
        total_violations: Cumulative violations across all runs.
        current_violations: Violations from each project's latest run.
        current_fixable: Auto-fixable violations from each project's latest run.
        current_ai_candidates: AI-candidate violations from each project's latest run.
        total_fixed: Sum of remediated violations (``total_fixed`` field name unchanged).
        avg_health_score: Mean health score across projects.
    """

    total_projects: int
    total_scans: int
    total_violations: int
    current_violations: int
    current_fixable: int
    current_ai_candidates: int
    total_fixed: int
    avg_health_score: int


class ProjectRanking(BaseModel):  # type: ignore[misc]
    """Project ranking entry for dashboard tables (ADR-037).

    Attributes:
        id: Project identifier.
        name: Display label.
        health_score: Computed 0-100 score.
        total_violations: Latest run violation count.
        scan_count: Number of completed runs (``scan_count`` column).
        last_scanned_at: ISO timestamp of most recent run (``last_scanned_at`` column).
        days_since_last_scan: Age in days since last run (``days_since_last_scan`` column).
    """

    id: str
    name: str
    health_score: int
    total_violations: int
    scan_count: int
    last_scanned_at: str | None = None
    days_since_last_scan: int | None = None


class SuppressionSchema(BaseModel):  # type: ignore[misc]
    """A fingerprint-based violation suppression (ADR-055).

    Attributes:
        id: Auto-increment PK.
        fingerprint_hash: SHA-256 hex digest.
        fingerprint_mode: Granularity — ``full`` or ``rule_only``.
        rule_id: Canonical rule identifier.
        scope: ``global`` or ``project:<uuid>``.
        reason: Human justification.
        created_by: Author of the suppression.
        created_at: ISO 8601 creation timestamp.
    """

    id: int
    fingerprint_hash: str
    fingerprint_mode: str
    rule_id: str
    scope: str
    reason: str
    created_by: str
    created_at: str
