"""System API schemas."""

from __future__ import annotations

from pydantic import BaseModel, Field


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
