"""Part of a split module."""

from __future__ import annotations

from typing import Literal

from ._common import (
    BaseModel,
    Field,
    field_validator,
)
from ._part1 import (
    ActiveOperationSummary,
    ActivitySummary,
    NotificationSchema,
    SessionSummary,
    TopViolation,
)


class ProjectSummary(BaseModel):  # type: ignore[misc]
    """Summary representation of a project for list views.

    Attributes:
        id: Unique identifier.
        name: Display label.
        repo_url: SCM clone URL.
        branch: Target branch.
        created_at: ISO-8601 creation timestamp.
        health_score: Computed 0-100 score.
        total_violations: Count from latest check (scan row).
        violation_trend: Direction indicator.
        scan_count: Number of completed runs (``scan_count`` / scans table).
        last_scanned_at: ISO timestamp of most recent run (``last_scanned_at`` column).
        scm_provider: Explicit SCM provider type (ADR-050), or None for auto-detect.
        has_requirements_token: Whether a Git requirements override is configured.
        has_scm_token: Whether a project-level SCM token is configured (ADR-050).
        last_scanned_commit: Git SHA of the commit used in the most recent scan.
        has_new_commits: True when the remote branch HEAD is ahead of last_scanned_commit.
        active_operation: Summary of any in-flight operation (ADR-052), or null.
    """

    id: str
    name: str
    repo_url: str
    branch: str
    created_at: str
    health_score: int
    total_violations: int = 0
    violation_trend: str = "stable"
    scan_count: int = 0
    last_scanned_at: str | None = None
    scm_provider: str | None = None
    has_requirements_token: bool = False
    has_scm_token: bool = False
    last_scanned_commit: str = ""
    has_new_commits: bool = False
    active_operation: ActiveOperationSummary | None = None


class PaginatedResponse(BaseModel):  # type: ignore[misc]
    """Wrapper for paginated list responses.

    Attributes:
        total: Total number of items matching the query.
        limit: Page size.
        offset: Current offset.
        items: List of result items.
    """

    total: int
    limit: int
    offset: int
    items: (
        list[SessionSummary]
        | list[ActivitySummary]
        | list[TopViolation]
        | list[ProjectSummary]
        | list[NotificationSchema]
    )


class AiModelInfo(BaseModel):  # type: ignore[misc]
    """AI model available from the Abbenay daemon.

    Attributes:
        id: Model identifier (e.g. ``anthropic/claude-sonnet-4``).
        provider: LLM provider engine name.
        name: Human-readable model name.
    """

    id: str
    provider: str
    name: str


class ComponentHealth(BaseModel):  # type: ignore[misc]
    """Health status for a single service component.

    Attributes:
        name: Human-readable component name.
        status: Health status (ok, unavailable, or degraded).
        address: Network address of the component.
        detail: Optional human-readable detail (e.g. last-push freshness
            for the Galaxy Proxy component).
    """

    name: str
    status: str
    address: str
    detail: str | None = None


class HealthStatus(BaseModel):  # type: ignore[misc]
    """Gateway health response.

    Attributes:
        status: Overall health (ok or degraded).
        database: Database connectivity status.
        database_type: Human-readable database engine name (PostgreSQL).
        components: Health status of each upstream service.
    """

    status: str
    database: str
    database_type: str = "unknown"
    components: list[ComponentHealth] = Field(default_factory=list)


class ProjectDetail(ProjectSummary):
    """Full project representation with latest activity summary.

    Attributes:
        git_requirements_enabled: Global Git policy exposed to authorized project readers.
        latest_scan: Summary of the most recent run, if any (``latest_scan`` field name unchanged).
        severity_breakdown: Violation counts keyed by severity level.
    """

    git_requirements_enabled: bool = False
    latest_scan: ActivitySummary | None = None
    severity_breakdown: dict[str, int] = Field(default_factory=dict)


class CreateProjectRequest(BaseModel):  # type: ignore[misc]
    """Request body for creating a project.

    Attributes:
        name: Display label.
        repo_url: HTTPS clone URL.
        branch: Branch to clone (default main). 1-100 chars; letters,
            digits, '.', '_', '/', '-'; must satisfy git check-ref-format
            component rules. Invalid names fail with 422.
        requirements_token: Optional credential override for Git requirements.
        scm_token: Per-project SCM token for PR creation (ADR-050).
        scm_provider: Explicit SCM provider type (ADR-050). Auto-detected if omitted.
    """

    name: str
    repo_url: str
    branch: str = Field(
        default="main",
        max_length=100,
        description=(
            "Branch to clone (default main). 1-100 chars; "
            "letters, digits, '.', '_', '/', '-'; must satisfy git "
            "check-ref-format component rules. Invalid names fail with 422."
        ),
    )
    requirements_token: str | None = Field(
        default=None, repr=False, description="Git requirements credential override; empty clears it"
    )
    scm_token: str | None = None
    scm_provider: str | None = None

    @field_validator("repo_url")  # type: ignore[untyped-decorator]
    @classmethod
    def _validate_repo_url(cls, v: str) -> str:
        """Validate the repository clone URL as absolute HTTPS.

        Args:
            v: Candidate repository clone URL.

        Returns:
            The validated URL with surrounding whitespace trimmed.

        Raises:
            ValueError: If the URL is blank, not HTTPS, or otherwise invalid.
        """
        from apme_gateway.scm.repo_url import validate_repo_url  # noqa: PLC0415

        try:
            return validate_repo_url(v)
        except ValueError:
            raise

    @field_validator("branch")  # type: ignore[untyped-decorator]
    @classmethod
    def _validate_branch(cls, v: str) -> str:
        """Reject traversal and git-invalid branch names with a 422.

        Args:
            v: Candidate branch name.

        Returns:
            The validated branch name unchanged.

        Raises:
            ValueError: If the name fails git ref-format validation.
        """
        from apme_gateway.scm.urls import validate_branch_name  # noqa: PLC0415

        validated = validate_branch_name(v)
        if validated is None:
            msg = "branch name validation returned None"
            raise ValueError(msg)
        return validated


class UpdateProjectRequest(BaseModel):  # type: ignore[misc]
    """Partial update for project fields.

    Attributes:
        name: New display label.
        repo_url: New clone URL.
        branch: New branch.
        requirements_token: Optional Git requirements credential; empty clears it.
        scm_token: New SCM token (ADR-050). Set to empty string to clear.
        scm_provider: Explicit provider type (ADR-050). Set to empty string to clear.
    """

    name: str | None = None
    repo_url: str | None = None
    branch: str | None = Field(
        default=None,
        max_length=100,
        description=(
            "New branch to clone. 1-100 chars; "
            "letters, digits, '.', '_', '/', '-'; must satisfy git "
            "check-ref-format component rules. Invalid names fail with 422."
        ),
    )
    requirements_token: str | None = Field(
        default=None, repr=False, description="Git requirements credential override; empty clears it"
    )
    scm_token: str | None = None
    scm_provider: str | None = None

    @field_validator("repo_url")  # type: ignore[untyped-decorator]
    @classmethod
    def _validate_repo_url(cls, v: str | None) -> str | None:
        """Validate a repository clone URL update as absolute HTTPS.

        Args:
            v: Candidate repository clone URL, or None to leave it unchanged.

        Returns:
            The validated URL with surrounding whitespace trimmed, or None.

        Raises:
            ValueError: If the URL is blank, not HTTPS, or otherwise invalid.
        """
        if v is None:
            return None
        from apme_gateway.scm.repo_url import validate_repo_url  # noqa: PLC0415

        try:
            return validate_repo_url(v)
        except ValueError:
            raise

    @field_validator("branch")  # type: ignore[untyped-decorator]
    @classmethod
    def _validate_branch(cls, v: str | None) -> str | None:
        """Reject traversal and git-invalid branch names with a 422.

        Args:
            v: Candidate branch name (``None`` leaves the field unchanged).

        Returns:
            The validated branch name unchanged.
        """
        from apme_gateway.scm.urls import validate_branch_name  # noqa: PLC0415

        return validate_branch_name(v)


class CollectionRefSchema(BaseModel):  # type: ignore[misc]
    """A collection discovered in a project's session venv.

    Attributes:
        fqcn: Fully-qualified collection name.
        version: Installed version string.
        source: How the collection was included — specified, learned, or dependency.
        license: SPDX license identifier or name from collection metadata.
        supplier: Author or namespace from collection metadata.
        repository: Installer-observed repository label, or empty when unavailable.
        license_status: Open-source classification for legal-risk display.
    """

    fqcn: str
    version: str
    source: str
    license: str = ""
    supplier: str = ""
    repository: str = ""
    license_status: Literal["open-source", "proprietary", "unknown"] = "unknown"


class PythonPackageRefSchema(BaseModel):  # type: ignore[misc]
    """A Python package discovered in a project's session venv.

    Attributes:
        name: Python distribution name. The package index it was resolved
            from is not recorded; consumers that need index-private packages
            must verify them against their own package configuration.
        version: Installed version string.
        license: SPDX license identifier or name from package metadata.
        supplier: Author/maintainer from package metadata.
        license_status: Open-source classification for legal-risk display.
    """

    name: str
    version: str
    license: str = ""
    supplier: str = ""
    license_status: Literal["open-source", "proprietary", "unknown"] = "unknown"


class ProjectDependencies(BaseModel):  # type: ignore[misc]
    """Full dependency manifest for a project (ADR-040).

    Attributes:
        ansible_core_version: ansible-core version from the session venv.
        collections: Collections installed in the session venv.
        python_packages: Python packages installed in the session venv.
        requirements_files: Requirement file paths found in the project.
        dependency_tree: Raw ``uv pip tree`` output showing package relationships.
    """

    ansible_core_version: str = ""
    collections: list[CollectionRefSchema] = Field(default_factory=list)
    python_packages: list[PythonPackageRefSchema] = Field(default_factory=list)
    requirements_files: list[str] = Field(default_factory=list)
    dependency_tree: str = ""


class CollectionSummary(BaseModel):  # type: ignore[misc]
    """Collection seen across projects.

    Attributes:
        fqcn: Fully-qualified collection name.
        version: Version from the most recently scanned project.
        source: Classification — specified, learned, or dependency.
        project_count: Number of projects using this collection.
    """

    fqcn: str
    version: str
    source: str
    project_count: int


class CollectionProjectRef(BaseModel):  # type: ignore[misc]
    """A project that depends on a specific collection.

    Attributes:
        id: Project UUID.
        name: Project display label.
        health_score: Project health score.
        collection_version: Version of the collection in this project.
        last_scan_id: Scan ID where this collection was last seen.
    """

    id: str
    name: str
    health_score: int
    collection_version: str
    last_scan_id: str = ""


class CollectionDetail(BaseModel):  # type: ignore[misc]
    """Detail view for a single collection (ADR-040).

    Attributes:
        fqcn: Fully-qualified collection name.
        versions: All version strings seen across projects.
        source: Primary origin.
        project_count: Number of projects using this collection.
        projects: Projects that depend on this collection.
    """

    fqcn: str
    versions: list[str] = Field(default_factory=list)
    source: str = "galaxy"
    project_count: int = 0
    projects: list[CollectionProjectRef] = Field(default_factory=list)


class PythonPackageSummary(BaseModel):  # type: ignore[misc]
    """Python package seen across projects.

    Attributes:
        name: PyPI package name.
        version: Version from the most recently scanned project.
        project_count: Number of projects using this package.
    """

    name: str
    version: str
    project_count: int


class PythonPackageProjectRef(BaseModel):  # type: ignore[misc]
    """A project that depends on a specific Python package.

    Attributes:
        id: Project UUID.
        name: Project display label.
        health_score: Project health score.
        package_version: Version of the package in this project.
        last_scan_id: Scan ID where this package was last seen.
    """

    id: str
    name: str
    health_score: int = 0
    package_version: str = ""
    last_scan_id: str = ""


class PythonPackageDetail(BaseModel):  # type: ignore[misc]
    """Detail view for a single Python package (ADR-040).

    Attributes:
        name: PyPI package name.
        versions: All version strings seen across projects.
        project_count: Number of projects using this package.
        projects: Projects that depend on this package.
    """

    name: str
    versions: list[str] = Field(default_factory=list)
    project_count: int = 0
    projects: list[PythonPackageProjectRef] = Field(default_factory=list)
