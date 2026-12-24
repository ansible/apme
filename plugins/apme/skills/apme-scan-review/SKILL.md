---
name: apme-scan-review
description: Run an APME project scan and summarize findings, dependencies, SBOM, and graph evidence. Use when the user wants to assess an Ansible project with APME before deciding whether remediation is needed.
user-invocable: true
---

# APME scan review

Assess project health through the APME MCP server. Keep this workflow read-only.

## Workflow

1. Call `list_projects`, paging with increasing `offset` until the target
   project appears or every page has been returned — registration beyond the
   first page (50 records by default) is still registered. Only conclude the
   project is not registered after exhausting all pages.
2. If the target project is not registered, ask for its repository URL and name. Call `create_project` only after the user explicitly requests project setup. Never invent repository credentials.
3. Call `start_project_scan` for the selected project and record the returned `operation_id`.
4. Call `wait_for_operation` with that `operation_id` until the scan reaches `completed`, `failed`, `cancelled`, `expired`, or `pr_submitted`, or the wait limit is reached. If the wait reports `superseded`, another operation replaced the started scan on the project: report that the scan was superseded and do not record or summarize the replacement's findings. If it times out, report the operation ID and continue with `get_operation`, verifying its `operation_id` still matches the started operation — a mismatch means the scan was superseded and must not be summarized as the requested result.
5. If the scan failed, report status and error details. Do not retry repeatedly.
6. For a completed scan, record the completed operation's `scan_id`, then call:
   - `get_project_violations` with paging until all findings are retrieved,
     passing the recorded `scan_id` so every page is served by the completed
     scan even if a newer scan finishes mid-paging; do not page without it.
   - `get_project_dependencies`.
   - `get_project_sbom`.
   - `get_project_graph` only when graph context helps explain a finding.
   - `get_project_activity` when history or operation context matters; it also
     exposes the project's latest `scan_id`.

   Dependency, SBOM, and graph reads are served from the project's newest
   scan at call time, and their responses do not identify the scan that
   served them, so a newer scan can supply the evidence a report uses to
   explain the started scan's findings. Treat those results as project-level
   evidence with unverified scan provenance unless the response identifies
   the started scan, and do not use graph data with unverified provenance to
   explain a specific finding as though both came from the same scan.
7. If step 6 read findings without a `scan_id`, pages are served from the
   project's newest scan by creation time, and each page independently selects
   that scan; pages do not carry the scan ID that served them, so page-level
   provenance cannot be verified. Pages read with the recorded `scan_id` come
   from that scan; skip the rest of this step for them. For unpinned pages,
   after paging, call `get_project_activity` and compare the first item's
   `scan_id` with the recorded scan ID. Do not use `get_operation` for this
   check; its snapshot can keep a finished operation's `scan_id` after a newer
   scan is linked to the project. If the IDs differ, a newer scan finished
   mid-paging: discard the partial findings and report the scan change instead
   of summarizing a mixed result. If the IDs match, consistency is still not
   proven — a newer scan can finish mid-paging and then be deleted, leaving
   the recorded scan newest again while some pages came from the deleted scan
   — so present the findings with completeness marked unverified. If either
   scan ID is unavailable — the activity list is empty or its first item
   carries no `scan_id` — the completeness check cannot run: report that
   evidence gap instead of presenting the findings as complete. Do not
   present a partial page set as complete.
8. Summarize results by severity, rule ID, file/path, and remediation relevance. Distinguish observed findings from interpretation.
9. Recommend next steps without applying changes.

## Safety

- Do not call `start_remediation`, `begin_remediate`, `approve_proposals`, `escalate_ai`, `cancel_operation`, or `submit_remediation` in this workflow.
- Do not create a project, configure Galaxy, or submit credentials unless the user explicitly asks.
- Do not claim a clean scan until all violation pages are retrieved, and mark
  completeness unverified when page provenance is unavailable.
- Preserve operation IDs when a scan is still running or disconnected.
- Treat `expired` as terminal; report its operation details and do not retry repeatedly.
- Never expose credentials or reproduce secret-shaped values from tool output.

## Output

Return:

1. Scan status and project identity.
2. Finding totals, grouped by severity and rule ID.
3. Highest-impact findings with file/path context.
4. Dependency and SBOM highlights.
5. Evidence gaps, if any.
6. Safe next-step options: inspect, configure, remediate, or submit—without taking those actions.
