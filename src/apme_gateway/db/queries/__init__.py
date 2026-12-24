"""Gateway database query facade grouped by domain module."""

from __future__ import annotations

from apme_gateway.db.queries.common import (
    _chunked_not_in as _chunked_not_in,
)
from apme_gateway.db.queries.common import (
    compute_health_score as compute_health_score,
)
from apme_gateway.db.queries.dependencies import (
    _latest_scan_id_for_project as _latest_scan_id_for_project,
)
from apme_gateway.db.queries.dependencies import (
    all_collections as all_collections,
)
from apme_gateway.db.queries.dependencies import (
    all_python_packages as all_python_packages,
)
from apme_gateway.db.queries.dependencies import (
    collection_detail as collection_detail,
)
from apme_gateway.db.queries.dependencies import (
    collection_health_counts as collection_health_counts,
)
from apme_gateway.db.queries.dependencies import (
    collection_projects as collection_projects,
)
from apme_gateway.db.queries.dependencies import (
    project_collection_health_counts as project_collection_health_counts,
)
from apme_gateway.db.queries.dependencies import (
    project_dependencies as project_dependencies,
)
from apme_gateway.db.queries.dependencies import (
    project_python_cve_counts as project_python_cve_counts,
)
from apme_gateway.db.queries.dependencies import (
    python_cve_counts as python_cve_counts,
)
from apme_gateway.db.queries.dependencies import (
    python_package_detail as python_package_detail,
)
from apme_gateway.db.queries.galaxy import (
    create_galaxy_server as create_galaxy_server,
)
from apme_gateway.db.queries.galaxy import (
    delete_galaxy_server as delete_galaxy_server,
)
from apme_gateway.db.queries.galaxy import (
    get_galaxy_server as get_galaxy_server,
)
from apme_gateway.db.queries.galaxy import (
    list_galaxy_servers as list_galaxy_servers,
)
from apme_gateway.db.queries.galaxy import (
    reencrypt_plaintext_galaxy_tokens as reencrypt_plaintext_galaxy_tokens,
)
from apme_gateway.db.queries.galaxy import (
    update_galaxy_server as update_galaxy_server,
)
from apme_gateway.db.queries.notifications import (
    delete_notification as delete_notification,
)
from apme_gateway.db.queries.notifications import (
    insert_notification as insert_notification,
)
from apme_gateway.db.queries.notifications import (
    list_notifications as list_notifications,
)
from apme_gateway.db.queries.notifications import (
    mark_all_notifications_read as mark_all_notifications_read,
)
from apme_gateway.db.queries.notifications import (
    mark_notification_read as mark_notification_read,
)
from apme_gateway.db.queries.projects import (
    _heal_project_normalized_url as _heal_project_normalized_url,
)
from apme_gateway.db.queries.projects import (
    create_project as create_project,
)
from apme_gateway.db.queries.projects import (
    dashboard_summary as dashboard_summary,
)
from apme_gateway.db.queries.projects import (
    delete_project as delete_project,
)
from apme_gateway.db.queries.projects import (
    find_project_by_repo_url as find_project_by_repo_url,
)
from apme_gateway.db.queries.projects import (
    get_project as get_project,
)
from apme_gateway.db.queries.projects import (
    link_scan_to_project as link_scan_to_project,
)
from apme_gateway.db.queries.projects import (
    list_projects as list_projects,
)
from apme_gateway.db.queries.projects import (
    project_count as project_count,
)
from apme_gateway.db.queries.projects import (
    project_names as project_names,
)
from apme_gateway.db.queries.projects import (
    project_rankings as project_rankings,
)
from apme_gateway.db.queries.projects import (
    project_scan_count as project_scan_count,
)
from apme_gateway.db.queries.projects import (
    project_scan_counts as project_scan_counts,
)
from apme_gateway.db.queries.projects import (
    project_scan_overview as project_scan_overview,
)
from apme_gateway.db.queries.projects import (
    project_scans as project_scans,
)
from apme_gateway.db.queries.projects import (
    project_severity_breakdown as project_severity_breakdown,
)
from apme_gateway.db.queries.projects import (
    project_trend as project_trend,
)
from apme_gateway.db.queries.projects import (
    project_violation_count as project_violation_count,
)
from apme_gateway.db.queries.projects import (
    project_violations as project_violations,
)
from apme_gateway.db.queries.projects import (
    resolve_project as resolve_project,
)
from apme_gateway.db.queries.projects import (
    update_project as update_project,
)
from apme_gateway.db.queries.projects import (
    update_project_commit as update_project_commit,
)
from apme_gateway.db.queries.projects import (
    update_project_health as update_project_health,
)
from apme_gateway.db.queries.rules import (
    delete_rule_override as delete_rule_override,
)
from apme_gateway.db.queries.rules import (
    get_rule as get_rule,
)
from apme_gateway.db.queries.rules import (
    get_rule_override as get_rule_override,
)
from apme_gateway.db.queries.rules import (
    get_rule_stats as get_rule_stats,
)
from apme_gateway.db.queries.rules import (
    list_rules as list_rules,
)
from apme_gateway.db.queries.rules import (
    list_rules_with_resolved_config as list_rules_with_resolved_config,
)
from apme_gateway.db.queries.rules import (
    upsert_rule_override as upsert_rule_override,
)
from apme_gateway.db.queries.scans import (
    SCM_CLAIM_TTL_SECONDS as SCM_CLAIM_TTL_SECONDS,
)
from apme_gateway.db.queries.scans import (
    ScmPublishClaim as ScmPublishClaim,
)
from apme_gateway.db.queries.scans import (
    ScmPublishRecord as ScmPublishRecord,
)
from apme_gateway.db.queries.scans import (
    ai_acceptance as ai_acceptance,
)
from apme_gateway.db.queries.scans import (
    claim_scan_for_scm_publish as claim_scan_for_scm_publish,
)
from apme_gateway.db.queries.scans import (
    delete_scan as delete_scan,
)
from apme_gateway.db.queries.scans import (
    finalize_operation_scan as finalize_operation_scan,
)
from apme_gateway.db.queries.scans import (
    get_patched_files as get_patched_files,
)
from apme_gateway.db.queries.scans import (
    get_scan as get_scan,
)
from apme_gateway.db.queries.scans import (
    get_servable_scan_project_id as get_servable_scan_project_id,
)
from apme_gateway.db.queries.scans import (
    get_session as get_session,
)
from apme_gateway.db.queries.scans import (
    list_scans as list_scans,
)
from apme_gateway.db.queries.scans import (
    list_sessions as list_sessions,
)
from apme_gateway.db.queries.scans import (
    project_graph as project_graph,
)
from apme_gateway.db.queries.scans import (
    record_scan_scm_publish as record_scan_scm_publish,
)
from apme_gateway.db.queries.scans import (
    release_scan_scm_publish as release_scan_scm_publish,
)
from apme_gateway.db.queries.scans import (
    remediation_rates as remediation_rates,
)
from apme_gateway.db.queries.scans import (
    renew_scan_scm_publish as renew_scan_scm_publish,
)
from apme_gateway.db.queries.scans import (
    scan_count as scan_count,
)
from apme_gateway.db.queries.scans import (
    session_count as session_count,
)
from apme_gateway.db.queries.scans import (
    session_trend as session_trend,
)
from apme_gateway.db.queries.scans import (
    store_patches as store_patches,
)
from apme_gateway.db.queries.scans import (
    top_violations as top_violations,
)
from apme_gateway.db.queries.scans import (
    update_ai_counts as update_ai_counts,
)
from apme_gateway.db.queries.suppressions import (
    _batch_suppression_hashes as _batch_suppression_hashes,
)
from apme_gateway.db.queries.suppressions import (
    _latest_scan_ids_subquery as _latest_scan_ids_subquery,
)
from apme_gateway.db.queries.suppressions import (
    _match_violations as _match_violations,
)
from apme_gateway.db.queries.suppressions import (
    create_suppression as create_suppression,
)
from apme_gateway.db.queries.suppressions import (
    delete_suppression as delete_suppression,
)
from apme_gateway.db.queries.suppressions import (
    get_suppression_hashes as get_suppression_hashes,
)
from apme_gateway.db.queries.suppressions import (
    list_suppressions as list_suppressions,
)
from apme_gateway.db.queries.suppressions import (
    suppressed_violation_ids as suppressed_violation_ids,
)

__all__ = [
    "ScmPublishRecord",
    "_batch_suppression_hashes",
    "_chunked_not_in",
    "_heal_project_normalized_url",
    "_latest_scan_id_for_project",
    "_latest_scan_ids_subquery",
    "_match_violations",
    "ai_acceptance",
    "all_collections",
    "all_python_packages",
    "collection_detail",
    "collection_health_counts",
    "collection_projects",
    "compute_health_score",
    "create_galaxy_server",
    "create_project",
    "create_suppression",
    "dashboard_summary",
    "delete_galaxy_server",
    "delete_notification",
    "delete_project",
    "delete_rule_override",
    "delete_scan",
    "delete_suppression",
    "finalize_operation_scan",
    "find_project_by_repo_url",
    "get_galaxy_server",
    "get_patched_files",
    "get_project",
    "get_rule",
    "get_rule_override",
    "get_rule_stats",
    "get_scan",
    "get_session",
    "get_suppression_hashes",
    "insert_notification",
    "link_scan_to_project",
    "list_galaxy_servers",
    "list_notifications",
    "list_projects",
    "list_rules",
    "list_rules_with_resolved_config",
    "list_scans",
    "list_sessions",
    "list_suppressions",
    "mark_all_notifications_read",
    "mark_notification_read",
    "project_collection_health_counts",
    "project_count",
    "project_dependencies",
    "project_graph",
    "project_names",
    "project_python_cve_counts",
    "project_rankings",
    "project_scan_count",
    "project_scan_counts",
    "project_scan_overview",
    "project_scans",
    "project_severity_breakdown",
    "project_trend",
    "project_violation_count",
    "project_violations",
    "python_cve_counts",
    "python_package_detail",
    "SCM_CLAIM_TTL_SECONDS",
    "ScmPublishClaim",
    "claim_scan_for_scm_publish",
    "record_scan_scm_publish",
    "release_scan_scm_publish",
    "renew_scan_scm_publish",
    "remediation_rates",
    "resolve_project",
    "scan_count",
    "session_count",
    "session_trend",
    "store_patches",
    "suppressed_violation_ids",
    "top_violations",
    "update_ai_counts",
    "update_galaxy_server",
    "update_project",
    "update_project_commit",
    "update_project_health",
    "upsert_rule_override",
]
