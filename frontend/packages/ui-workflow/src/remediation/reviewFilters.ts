/**
 * Shared review-panel filter helpers for Assessment, Gate 1/2 and AI escalation.
 *
 * Pure derivations only: panels keep their own state and distinct labels while
 * sharing option ordering, counts, decision mapping and filter-group builders.
 */

import { nodeColor, severityColor } from '../shared/colors';
import {
  SEVERITY_LABELS,
  SEVERITY_ORDER,
  severityClass,
} from '../shared/severity';
import {
  nodeTypeLabel,
  normalizeFindingNodeType,
  orderPresentNodeTypes,
  type FindingNodeType,
} from './nodeType';

export interface ReviewFilterOption {
  id: string;
  label: string;
  count?: number;
  color?: string;
  selected: boolean;
  onToggle: () => void;
}

export interface ReviewFilterGroup {
  label: string;
  ariaLabel: string;
  options: ReviewFilterOption[];
}

export type ReviewDecisionFilter = 'pending' | 'accepted' | 'declined';
export type ReviewDecisionValue = 'accepted' | 'declined' | 'pending' | 'ignored';

export const REVIEW_DECISION_FILTER_ORDER: ReviewDecisionFilter[] = [
  'pending',
  'accepted',
  'declined',
];

/** Toggle membership; refuse to clear the last selected value (avoids empty lists). */
export function toggleInFilterSet<T>(prev: Set<T>, value: T): Set<T> {
  const next = new Set(prev);
  if (next.has(value)) {
    if (next.size <= 1) return prev;
    next.delete(value);
  } else {
    next.add(value);
  }
  return next;
}

export function findingsPhrase(n: number): string {
  return `${n} finding${n !== 1 ? 's' : ''}`;
}

/** Map a review decision (including legacy ``ignored``) to a filter bucket. */
export function effectiveDecision(
  id: string,
  decisions: ReadonlyMap<string, ReviewDecisionValue>,
): ReviewDecisionFilter {
  const d = decisions.get(id);
  if (d === 'accepted') return 'accepted';
  if (d === 'declined' || d === 'ignored') return 'declined';
  return 'pending';
}

export interface FindingSeveritySource {
  severity?: string;
  rule_id?: string;
}

export function findingSeverity(item: FindingSeveritySource): string {
  return severityClass(item.severity || 'info', item.rule_id);
}

export function presentSeverityOptions<T>(
  items: readonly T[],
  severityOf: (item: T) => string,
): string[];
export function presentSeverityOptions(
  items: readonly FindingSeveritySource[],
): string[];
export function presentSeverityOptions<T>(
  items: readonly T[],
  severityOf?: (item: T) => string,
): string[] {
  const of =
    severityOf ??
    ((item: T) =>
      findingSeverity(item as unknown as FindingSeveritySource));
  const present = new Set(items.map(of));
  return SEVERITY_ORDER.filter((s) => present.has(s));
}

export function presentNodeTypeOptions<
  T extends { node_type?: string | null },
>(items: readonly T[]): FindingNodeType[] {
  return orderPresentNodeTypes(
    items.map((item) => normalizeFindingNodeType(item.node_type)),
  );
}

export function countBy<T, K>(
  items: readonly T[],
  keyOf: (item: T) => K,
): Map<K, number> {
  const counts = new Map<K, number>();
  for (const item of items) {
    const key = keyOf(item);
    counts.set(key, (counts.get(key) ?? 0) + 1);
  }
  return counts;
}

export function decisionFilterGroup(args: {
  labels: Record<ReviewDecisionFilter, string>;
  counts: Record<ReviewDecisionFilter, number>;
  selected: ReadonlySet<ReviewDecisionFilter>;
  onToggle: (value: ReviewDecisionFilter) => void;
}): ReviewFilterGroup {
  return {
    label: 'Decision',
    ariaLabel: 'Filter by decision',
    options: REVIEW_DECISION_FILTER_ORDER.map((d) => ({
      id: d,
      label: args.labels[d],
      count: args.counts[d],
      selected: args.selected.has(d),
      onToggle: () => args.onToggle(d),
    })),
  };
}

export function severityFilterGroup(args: {
  options: readonly string[];
  counts: ReadonlyMap<string, number>;
  selected: ReadonlySet<string>;
  onToggle: (value: string) => void;
}): ReviewFilterGroup {
  return {
    label: 'Severity',
    ariaLabel: 'Filter by severity',
    options: args.options.map((sev) => ({
      id: sev,
      label: SEVERITY_LABELS[sev] ?? sev,
      count: args.counts.get(sev) ?? 0,
      color: severityColor(severityClass(sev)),
      selected: args.selected.has(sev),
      onToggle: () => args.onToggle(sev),
    })),
  };
}

export function nodeTypeFilterGroup(args: {
  options: readonly FindingNodeType[];
  counts: ReadonlyMap<FindingNodeType, number>;
  selected: ReadonlySet<FindingNodeType>;
  onToggle: (value: FindingNodeType) => void;
}): ReviewFilterGroup {
  return {
    label: 'Kind',
    ariaLabel: 'Filter by kind',
    options: args.options.map((nt) => ({
      id: nt,
      label: nodeTypeLabel(nt),
      count: args.counts.get(nt) ?? 0,
      color: nodeColor(nt),
      selected: args.selected.has(nt),
      onToggle: () => args.onToggle(nt),
    })),
  };
}
