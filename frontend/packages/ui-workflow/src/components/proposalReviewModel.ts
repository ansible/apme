/**
 * Pure proposal-review helpers shared by the panel component and tests.
 * Keeps parsing, queue classification and inventory math out of the JSX file.
 */

import type { OperationProposal } from '../types/operation';
import { severityClass, severityOrder } from '../shared/severity';
import {
  REVIEW_DECISION_FILTER_ORDER,
  effectiveDecision,
  proposalHasVisibleDiff,
  type ReviewDecisionFilter,
  type ReviewDecisionValue,
} from '../remediation';

export interface ProposalDraftUpdate {
  proposal_id: string;
  status: 'approved' | 'declined' | 'pending';
}

/** Parse ``[rule|severity]: message`` (or ``[rule]: message``) explanation lines. */
export function parseViolationLine(line: string): {
  ruleId: string;
  severity: string;
  message: string;
} {
  const closeMarker = ']:';
  if (!line.startsWith('[')) {
    return { ruleId: '', severity: '', message: line };
  }
  const closeIdx = line.indexOf(closeMarker);
  if (closeIdx === -1) {
    return { ruleId: '', severity: '', message: line };
  }
  const header = line.slice(1, closeIdx);
  const message = line.slice(closeIdx + closeMarker.length).trimStart();
  const pipeIdx = header.indexOf('|');
  if (pipeIdx === -1) {
    return { ruleId: header, severity: '', message };
  }
  return {
    ruleId: header.slice(0, pipeIdx),
    severity: header.slice(pipeIdx + 1).trim(),
    message,
  };
}

export function proposalLocationKey(proposal: OperationProposal): string {
  const path = proposal.path?.trim();
  if (path) return `path:${path}`;
  if (proposal.file && (proposal.line_start ?? 0) > 0) {
    return `line:${proposal.file}:${proposal.line_start}`;
  }
  return `proposal:${proposal.id}`;
}

/** Highest severity present on a proposal (from explanation lines or rule id). */
export function proposalSeverity(p: OperationProposal): string {
  const found: string[] = [];
  if (p.explanation) {
    for (const line of p.explanation.split('\n').filter(Boolean)) {
      const { ruleId, severity } = parseViolationLine(line);
      found.push(severityClass(severity || 'info', ruleId || undefined));
    }
  }
  if (found.length === 0) {
    for (const rid of p.rule_id
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean)) {
      found.push(severityClass('info', rid));
    }
  }
  if (found.length === 0) return 'info';
  return found.sort((a, b) => severityOrder(a) - severityOrder(b))[0]!;
}

/** Count bundled findings on a node proposal (comma rules, else explanation lines). */
export function proposalFindingCount(p: OperationProposal): number {
  const rules = p.rule_id
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean);
  if (rules.length > 0) return rules.length;
  const lines = (p.explanation || '').split('\n').filter(Boolean);
  return Math.max(lines.length, 1);
}

/**
 * Rows the user can Accept / Decline. Draft PATCH sets status to approved/declined
 * optimistically — those must stay in the list (collapsed + green/red border).
 * Only engine "could not fix" rows (declined/rejected with no applyable diff) leave
 * the queue for the separate Declined-by-AI section.
 */
export function isInReviewQueue(p: OperationProposal): boolean {
  if (proposalHasVisibleDiff(p)) {
    return true;
  }
  return p.status !== 'declined' && p.status !== 'rejected';
}

export function isAiCouldNotFix(p: OperationProposal): boolean {
  return (
    (p.status === 'declined' || p.status === 'rejected') &&
    !proposalHasVisibleDiff(p)
  );
}

export function decisionToDraft(
  d: ReviewDecisionValue,
): ProposalDraftUpdate['status'] {
  if (d === 'accepted') return 'approved';
  if (d === 'declined' || d === 'ignored') return 'declined';
  return 'pending';
}

export interface ProposalInventoryBucket {
  findings: number;
  locations: number;
}

export interface ProposalInventory {
  totalFindings: number;
  totalLocations: number;
  pending: ProposalInventoryBucket;
  accepted: ProposalInventoryBucket;
  declined: ProposalInventoryBucket;
}

export function buildProposalInventory(
  actionable: readonly OperationProposal[],
  decisions: ReadonlyMap<string, ReviewDecisionValue>,
  groupByLocation: boolean,
): ProposalInventory {
  const byDecision: Record<ReviewDecisionFilter, ProposalInventoryBucket> = {
    pending: { findings: 0, locations: 0 },
    accepted: { findings: 0, locations: 0 },
    declined: { findings: 0, locations: 0 },
  };
  let totalFindings = 0;
  const locations: Record<ReviewDecisionFilter, Set<string>> = {
    pending: new Set(),
    accepted: new Set(),
    declined: new Set(),
  };
  for (const p of actionable) {
    const findings = proposalFindingCount(p);
    totalFindings += findings;
    const d = effectiveDecision(p.id, decisions);
    byDecision[d].findings += findings;
    locations[d].add(groupByLocation ? proposalLocationKey(p) : p.id);
  }
  for (const decision of REVIEW_DECISION_FILTER_ORDER) {
    byDecision[decision].locations = locations[decision].size;
  }
  return {
    totalFindings,
    totalLocations: new Set([
      ...locations.pending,
      ...locations.accepted,
      ...locations.declined,
    ]).size,
    ...byDecision,
  };
}
