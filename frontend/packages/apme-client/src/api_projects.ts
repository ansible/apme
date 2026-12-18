// Projects (ADR-037) and their dependency views (ADR-040).
import type {
  ActivitySummary,
  CreateProjectRequest,
  PaginatedResponse,
  ProjectDependencies,
  ProjectDetail,
  ProjectSummary,
  TrendPoint,
  UpdateProjectRequest,
  ViolationDetail,
} from "./types.js";
import { getApmeApiAdapter } from "./transport.js";
import type { ApmeApiAdapter } from "./transport.js";
import type { GraphData } from "./api_types.js";
import { ApiError, apiFetch, request } from "./api_core.js";

/** Register a repository as an APME project. */
export function createProject(
  body: CreateProjectRequest,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<ProjectSummary> {
  return request(
    "/projects",
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    },
    adapter,
  );
}

/** List registered projects with optional pagination and filters. */
export function listProjects(
  limit = 50,
  offset = 0,
  sortBy = "created_at",
  order = "desc",
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<PaginatedResponse<ProjectSummary>> {
  return request(
    `/projects?limit=${limit}&offset=${offset}&sort_by=${sortBy}&order=${order}`,
    undefined,
    adapter,
  );
}

/** Fetch one project by its catalog ID. */
export function getProject(
  projectId: string,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<ProjectDetail> {
  return request(
    `/projects/${encodeURIComponent(projectId)}`,
    undefined,
    adapter,
  );
}

/** Update the repository settings for an existing project. */
export function updateProject(
  projectId: string,
  body: UpdateProjectRequest,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<ProjectSummary> {
  return request(
    `/projects/${encodeURIComponent(projectId)}`,
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    },
    adapter,
  );
}

/** Remove a project and consume the Gateway's mutation response. */
export async function deleteProject(
  projectId: string,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<void> {
  const res = await apiFetch(
    `/projects/${encodeURIComponent(projectId)}`,
    { method: "DELETE" },
    adapter,
  );
  if (!res.ok) throw new ApiError(res.status, await res.text());
  await res.text();
}

/** List activity records associated with a project. */
export function listProjectActivity(
  projectId: string,
  limit = 50,
  offset = 0,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<PaginatedResponse<ActivitySummary>> {
  return request(
    `/projects/${encodeURIComponent(projectId)}/activity?limit=${limit}&offset=${offset}`,
    undefined,
    adapter,
  );
}

/** List violations found in a project's scans. */
export function listProjectViolations(
  projectId: string,
  limit = 50,
  offset = 0,
  severity?: string,
  ruleId?: string,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
  signal?: AbortSignal,
): Promise<ViolationDetail[]> {
  const query = new URLSearchParams({
    limit: String(limit),
    offset: String(offset),
  });
  if (severity) query.set("severity", severity);
  if (ruleId) query.set("rule_id", ruleId);
  return request(
    `/projects/${encodeURIComponent(projectId)}/violations?${query}`,
    signal ? { signal } : undefined,
    adapter,
  );
}

/** Fetch scan and remediation trends for one project. */
export function getProjectTrend(
  projectId: string,
  limit = 20,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<TrendPoint[]> {
  return request(
    `/projects/${encodeURIComponent(projectId)}/trend?limit=${limit}`,
    undefined,
    adapter,
  );
}

/** Fetch dependency inventory for a project. */
export function getProjectDependencies(
  projectId: string,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<ProjectDependencies> {
  return request(
    `/projects/${encodeURIComponent(projectId)}/dependencies`,
    undefined,
    adapter,
  );
}

/** Fetch the content graph for a project. */
export function getProjectGraph(
  projectId: string,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<GraphData> {
  return request(
    `/projects/${encodeURIComponent(projectId)}/graph`,
    undefined,
    adapter,
  );
}

/** Download a project's software bill of materials. */
export async function getProjectSbom(
  projectId: string,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<Blob> {
  const res = await apiFetch(
    `/projects/${encodeURIComponent(projectId)}/sbom`,
    { headers: { Accept: "application/vnd.cyclonedx+json" } },
    adapter,
  );
  if (!res.ok) {
    const text = await res.text();
    throw new Error(`${res.status}: ${text}`);
  }
  return res.blob();
}
