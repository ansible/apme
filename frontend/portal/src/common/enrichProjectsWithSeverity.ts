/*
 * Copyright Red Hat
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 */

import { mapPool } from "./mapPool";
import type { Project } from "./types";
import { projectNeedsSeverityEnrichment } from "./severity";

/** Cap parallel gateway getProject calls during list enrichment. */
export const DEFAULT_SEVERITY_ENRICHMENT_CONCURRENCY = 10;

export interface EnrichProjectsWithSeverityOptions {
  concurrency?: number;
}

/**
 * Gateway list_projects returns totals without severity_breakdown; enrich rows
 * that have violations so portal consumers (Violations column, fleet rollups)
 * can colorize by worst severity instead of defaulting to medium/amber.
 */
export async function enrichProjectsWithSeverityBreakdown(
  projects: Project[],
  fetchDetail: (
    projectId: string,
  ) => Promise<Pick<Project, "severity_breakdown">>,
  options?: EnrichProjectsWithSeverityOptions,
): Promise<Project[]> {
  const concurrency =
    options?.concurrency ?? DEFAULT_SEVERITY_ENRICHMENT_CONCURRENCY;

  return mapPool(projects, concurrency, async (project) => {
    if (!projectNeedsSeverityEnrichment(project)) {
      return project;
    }
    try {
      const detail = await fetchDetail(project.id);
      if (!detail.severity_breakdown) {
        return project;
      }
      return {
        ...project,
        severity_breakdown: detail.severity_breakdown,
      };
    } catch {
      return project;
    }
  });
}
