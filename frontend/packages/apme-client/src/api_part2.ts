import type {
  ActivitySummary,
  CollectionDetail,
  CollectionProjectRef,
  CollectionSummary,
  CreateProjectRequest,
  DashboardSummary,
  PaginatedResponse,
  ProjectDependencies,
  ProjectDetail,
  ProjectRanking,
  ProjectSummary,
  PythonPackageDetail,
  PythonPackageSummary,
  TrendPoint,
  UpdateProjectRequest,
  ViolationDetail,
} from "./types.js";
import { getApmeApiAdapter } from "./transport.js";
import type { ApmeApiAdapter } from "./transport.js";
import type { ActiveOperation, GraphData } from "./api_types.js";
import { ApiError, apiFetch, discardResponse, request } from "./api_core.js";

/** Delete a configured AI provider and release its response body. */
export async function deleteAiProvider(
  id: string,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<void> {
  const response = await apiFetch(
    `/ai/provider/${encodeURIComponent(id)}`,
    { method: "DELETE" },
    adapter,
  );
  try {
    if (!response.ok)
      throw new ApiError(response.status, await response.text());
  } finally {
    await discardResponse(response);
  }
}

// ── Project API (ADR-037) ────────────────────────────────────────────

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

/** Fetch aggregate counts and health for the dashboard. */
export function getDashboardSummary(
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<DashboardSummary> {
  return request("/dashboard/summary", undefined, adapter);
}

/** List currently running Gateway operations. */
export function getActiveOperations(
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<ActiveOperation[]> {
  return request("/operations/active", undefined, adapter);
}

/** Fetch project rankings for the dashboard. */
export function getDashboardRankings(
  sortBy = "health_score",
  order = "desc",
  limit = 10,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<ProjectRanking[]> {
  return request(
    `/dashboard/rankings?sort_by=${sortBy}&order=${order}&limit=${limit}`,
    undefined,
    adapter,
  );
}

// ── Dependencies (ADR-040) ─────────────────────────────────────────────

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

/** List Ansible collections known to the Gateway. */
export function listCollections(
  limit = 200,
  offset = 0,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<CollectionSummary[]> {
  return request(
    `/collections?limit=${limit}&offset=${offset}`,
    undefined,
    adapter,
  );
}

/** Fetch metadata and project usage for one collection. */
export function getCollectionDetail(
  fqcn: string,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<CollectionDetail> {
  return request(
    `/collections/${encodeURIComponent(fqcn)}`,
    undefined,
    adapter,
  );
}

/** List projects that use a collection. */
export function listCollectionProjects(
  fqcn: string,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<CollectionProjectRef[]> {
  return request(
    `/collections/${encodeURIComponent(fqcn)}/projects`,
    undefined,
    adapter,
  );
}

/** List Python packages known to the Gateway. */
export function listPythonPackages(
  limit = 200,
  offset = 0,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<PythonPackageSummary[]> {
  return request(
    `/python-packages?limit=${limit}&offset=${offset}`,
    undefined,
    adapter,
  );
}

/** Fetch metadata and project usage for one Python package. */
export function getPythonPackageDetail(
  name: string,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<PythonPackageDetail> {
  return request(
    `/python-packages/${encodeURIComponent(name)}`,
    undefined,
    adapter,
  );
}
