export interface ActiveOperation {
  operation_id: string;
  project_id: string;
  project_name: string;
  scan_id: string;
  status: string;
  scan_type: string;
  started_at: string;
}

// ── ContentGraph visualization ─────────────────────────────────────────

export interface GraphData {
  version: number;
  nodes: Array<{ id: string; data: Record<string, unknown> }>;
  edges: Array<{
    source: string;
    target: string;
    edge_type?: string;
    position?: number;
  }>;
  execution_edges?: Array<{ source: string; target: string }>;
}

// ── Rule catalog (ADR-041) ─────────────────────────────────────────────

/** Gateway ``RuleListItem`` / ``RuleDetailOut`` JSON (resolved_* + nested override). */
export interface RuleApiRow {
  rule_id: string;
  category: string;
  source: string;
  description: string;
  scope: number;
  default_severity: number;
  default_severity_label: string;
  resolved_severity: number;
  resolved_severity_label: string;
  enabled: boolean;
  resolved_enabled: boolean;
  registered_at: string;
  override: {
    severity_override: number | null;
    enabled_override: boolean | null;
    enforced: boolean;
    updated_at: string;
  } | null;
}
