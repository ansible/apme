import { fixColor, nodeColor, severityColor } from '../shared/colors';
import {
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { Button, Badge } from '@backstage/ui';
import { RuleId } from '../shared/RuleId';
import type { OperationProposal } from '../types/operation';
import { DiffView } from './DiffView';
import { FeedbackModal, type FeedbackPayload } from '../shared/FeedbackModal';
import {
  NodeReviewList,
  type NodeDecision,
  type NodeReviewItem,
} from './NodeReviewList';
import { toggleInFilterSet, type ReviewFilterGroup } from './ReviewFilterBar';
import { ReviewStepShell } from './ReviewStepShell';
import { parseViolationLine, renderProposalFindings } from './ProposalFindings';
import type { AssessFinding } from '../hooks/useProjectOperationState';
import { ReviewInventoryRow } from './ReviewInventoryRow';
import {
  WorkflowNavigationContext,
  type WorkflowNextConfig,
} from './WorkflowNextBar';
import {
  findingsForProposal,
  groupProposalItems,
  indexFindingsByLocation,
  proposalLocationKey,
  proposalLocationRows,
  type ProposalLocationItem,
} from './ProposalLocationGroups';
import {
  SEVERITY_LABELS,
  SEVERITY_ORDER,
  severityClass,
  severityOrder,
} from '../shared/severity';
import {
  descendantProposalIds,
  filterByRuleKeepingNodeContext,
  nodeTypeLabel,
  normalizeFindingNodeType,
  orderPresentNodeTypes,
  presentRuleIds,
  proposalHasVisibleDiff,
  proposalNodeTitle,
  proposalsGateKey,
  resolveProposalReviewGate,
  type FindingNodeType,
  type ProposalReviewGate,
} from '../remediation';
import { RuleFilterInput } from './RuleFilterInput';

type DecisionFilter = 'pending' | 'accepted' | 'declined';
const DECISION_FILTER_ORDER: DecisionFilter[] = [
  'pending',
  'accepted',
  'declined',
];
const DECISION_FILTER_LABELS: Record<DecisionFilter, string> = {
  pending: 'Undecided',
  accepted: 'Accepted',
  declined: 'Declined',
};

/** Highest severity present on a proposal (from explanation lines or rule id). */
function proposalSeverity(p: OperationProposal): string {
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

function effectiveDecision(
  id: string,
  decisions: Map<string, NodeDecision>,
): DecisionFilter {
  const d = decisions.get(id);
  if (d === 'accepted') return 'accepted';
  if (d === 'declined' || d === 'ignored') return 'declined';
  return 'pending';
}

/** Count bundled findings on a node proposal (comma rules, else explanation lines). */
function proposalFindingCount(p: OperationProposal): number {
  const rules = p.rule_id
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean);
  if (rules.length > 0) return rules.length;
  const lines = (p.explanation || '').split('\n').filter(Boolean);
  return Math.max(lines.length, 1);
}

export interface ProposalDraftUpdate {
  proposal_id: string;
  status: 'approved' | 'declined' | 'pending';
}

export interface ProposalReviewPanelProps {
  proposals: OperationProposal[];
  assessedFindings?: AssessFinding[];
  /** Gate 1 rule-based vs Gate 2 AI — prefer explicit signal from operation state. */
  reviewGate?: ProposalReviewGate;
  /** Operation had AI escalation triage before this review step. */
  pastAiEscalation?: boolean;
  onApprove: (ids: string[]) => void;
  /** Optional optimistic draft decision sync (PATCH /operation/proposals). */
  onDraftUpdate?: (updates: ProposalDraftUpdate[]) => void;
  feedbackEnabled?: boolean;
  scanId?: string;
  /** Cancel the in-flight operation (not a soft dismiss). */
  onCancel?: () => void;
}

/**
 * Rows the user can Accept / Decline. Draft PATCH sets status to approved/declined
 * optimistically — those must stay in the list (collapsed + green/red border).
 * Only engine "could not fix" rows (declined/rejected with no applyable diff) leave
 * the queue for the separate Declined-by-AI section.
 */
function isInReviewQueue(p: OperationProposal): boolean {
  if (proposalHasVisibleDiff(p)) {
    return true;
  }
  return p.status !== 'declined' && p.status !== 'rejected';
}

function isAiCouldNotFix(p: OperationProposal): boolean {
  return (
    (p.status === 'declined' || p.status === 'rejected') &&
    !proposalHasVisibleDiff(p)
  );
}

function decisionToDraft(d: NodeDecision): ProposalDraftUpdate['status'] {
  if (d === 'accepted') return 'approved';
  if (d === 'declined' || d === 'ignored') return 'declined';
  return 'pending';
}

export function ProposalReviewPanel({
  proposals,
  assessedFindings,
  reviewGate: reviewGateProp,
  pastAiEscalation = false,
  onApprove,
  onDraftUpdate,
  feedbackEnabled,
  scanId,
  onCancel,
}: ProposalReviewPanelProps) {
  const groupByLocation = useContext(WorkflowNavigationContext) !== null;
  const findingsByLocation = useMemo(
    () => indexFindingsByLocation(assessedFindings),
    [assessedFindings],
  );
  const proposed = useMemo(
    () => proposals.filter(isInReviewQueue),
    [proposals],
  );
  const declined = useMemo(
    () => proposals.filter(isAiCouldNotFix),
    [proposals],
  );
  const actionable = useMemo(
    () => proposed.filter(proposalHasVisibleDiff),
    [proposed],
  );
  const explanationOnly = useMemo(
    () => proposed.filter((p) => !proposalHasVisibleDiff(p)),
    [proposed],
  );

  const gateKey = proposalsGateKey(proposals);
  const isAiGate =
    (reviewGateProp ??
      resolveProposalReviewGate(proposals, { pastAiEscalation })) === 'ai';

  const [decisions, setDecisions] = useState<Map<string, NodeDecision>>(
    () => new Map(),
  );
  const [decisionFilters, setDecisionFilters] = useState<Set<DecisionFilter>>(
    () => new Set(DECISION_FILTER_ORDER),
  );
  const [sevFilters, setSevFilters] = useState<Set<string>>(() => {
    const present = new Set(actionable.map(proposalSeverity));
    return new Set(SEVERITY_ORDER.filter((s) => present.has(s)));
  });
  const [nodeTypeFilters, setNodeTypeFilters] = useState<Set<FindingNodeType>>(
    () =>
      new Set(
        orderPresentNodeTypes(
          actionable.map((p) => normalizeFindingNodeType(p.node_type)),
        ),
      ),
  );
  const [ruleFilters, setRuleFilters] = useState<string[]>([]);
  const [showDeclined, setShowDeclined] = useState(false);
  const [feedbackTarget, setFeedbackTarget] =
    useState<OperationProposal | null>(null);
  const draftTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const prevGateKey = useRef<string>('');

  const presentSeverities = useMemo(() => {
    const present = new Set(actionable.map(proposalSeverity));
    return SEVERITY_ORDER.filter((s) => present.has(s));
  }, [actionable]);

  const presentNodeTypes = useMemo(
    () =>
      orderPresentNodeTypes(
        actionable.map((p) => normalizeFindingNodeType(p.node_type)),
      ),
    [actionable],
  );

  const presentRules = useMemo(() => presentRuleIds(actionable), [actionable]);
  const presentRulesKey = presentRules.join(',');
  const ruleFilterSet = useMemo(() => new Set(ruleFilters), [ruleFilters]);

  useEffect(() => {
    const present = new Set(presentRules);
    setRuleFilters((prev) => {
      const next = prev.filter((r) => present.has(r));
      return next.length === prev.length ? prev : next;
    });
  }, [presentRulesKey, presentRules]);

  const toggleRuleFilter = useCallback((bareId: string) => {
    setRuleFilters((prev) =>
      prev.includes(bareId)
        ? prev.filter((r) => r !== bareId)
        : [...prev, bareId],
    );
  }, []);

  const severityCounts = useMemo(() => {
    const counts = new Map<string, number>();
    for (const p of actionable) {
      const sev = proposalSeverity(p);
      counts.set(sev, (counts.get(sev) ?? 0) + 1);
    }
    return counts;
  }, [actionable]);

  const nodeTypeCounts = useMemo(() => {
    const counts = new Map<FindingNodeType, number>();
    for (const p of actionable) {
      const nt = normalizeFindingNodeType(p.node_type);
      counts.set(nt, (counts.get(nt) ?? 0) + 1);
    }
    return counts;
  }, [actionable]);

  const inventory = useMemo(() => {
    const byDecision: Record<
      DecisionFilter,
      { findings: number; locations: number }
    > = {
      pending: { findings: 0, locations: 0 },
      accepted: { findings: 0, locations: 0 },
      declined: { findings: 0, locations: 0 },
    };
    let totalFindings = 0;
    const locations: Record<DecisionFilter, Set<string>> = {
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
    for (const decision of DECISION_FILTER_ORDER) {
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
  }, [actionable, decisions, groupByLocation]);

  useEffect(() => {
    if (gateKey && gateKey !== prevGateKey.current) {
      prevGateKey.current = gateKey;
      setDecisions(new Map());
      setDecisionFilters(new Set(DECISION_FILTER_ORDER));
    }
  }, [gateKey]);

  const presentSevKey = presentSeverities.join(',');
  const presentNodeKey = presentNodeTypes.join(',');
  useEffect(() => {
    setSevFilters(new Set(presentSeverities));
    setNodeTypeFilters(new Set(presentNodeTypes));
  }, [presentSevKey, presentNodeKey, presentSeverities, presentNodeTypes]);

  // Mirror draft PATCH status onto toggles (e.g. after SSE / remount) without
  // overwriting an in-progress local choice.
  useEffect(() => {
    setDecisions((prev) => {
      let changed = false;
      const next = new Map(prev);
      for (const p of actionable) {
        if (next.has(p.id)) continue;
        if (p.status === 'approved') {
          next.set(p.id, 'accepted');
          changed = true;
        } else if (p.status === 'declined') {
          next.set(p.id, 'declined');
          changed = true;
        }
      }
      return changed ? next : prev;
    });
  }, [actionable]);

  const flushDraft = useCallback(
    (next: Map<string, NodeDecision>) => {
      if (!onDraftUpdate) return;
      if (draftTimer.current) clearTimeout(draftTimer.current);
      draftTimer.current = setTimeout(() => {
        const updates: ProposalDraftUpdate[] = actionable.map((p) => ({
          proposal_id: p.id,
          status: decisionToDraft(next.get(p.id) ?? 'pending'),
        }));
        onDraftUpdate(updates);
      }, 300);
    },
    [onDraftUpdate, actionable],
  );

  useEffect(
    () => () => {
      if (draftTimer.current) clearTimeout(draftTimer.current);
    },
    [],
  );

  const setDecisionForIds = useCallback(
    (ids: string[], decision: NodeDecision) => {
      setDecisions((prev) => {
        const next = new Map(prev);
        for (const id of ids) next.set(id, decision);
        flushDraft(next);
        return next;
      });
    },
    [flushDraft],
  );

  const handleDecisionChange = useCallback(
    (id: string, decision: NodeDecision) => {
      const parent = actionable.find((p) => p.id === id);
      const kids = parent ? descendantProposalIds(parent, actionable) : [];
      setDecisionForIds([id, ...kids], decision);
    },
    [actionable, setDecisionForIds],
  );


  const clearDecisions = useCallback(() => {
    setDecisions(() => {
      const next = new Map<string, NodeDecision>();
      for (const p of actionable) {
        next.set(p.id, 'pending');
      }
      flushDraft(next);
      return next;
    });
  }, [actionable, flushDraft]);

  const acceptedIds = useMemo(() => {
    const ids: string[] = [];
    for (const p of actionable) {
      if (decisions.get(p.id) === 'accepted') ids.push(p.id);
    }
    return ids;
  }, [actionable, decisions]);

  const declinedCount = useMemo(() => {
    let n = 0;
    for (const p of actionable) {
      if (decisions.get(p.id) === 'declined') n += 1;
    }
    return n;
  }, [actionable, decisions]);

  /** All undecided locations (gates Next regardless of filters). */
  const pendingIds = useMemo(() => {
    const ids: string[] = [];
    for (const p of actionable) {
      const d = decisions.get(p.id);
      if (d !== 'accepted' && d !== 'declined' && d !== 'ignored') {
        ids.push(p.id);
      }
    }
    return ids;
  }, [actionable, decisions]);

  const pendingCount = inventory.pending.locations;

  const workflowNext = useMemo((): WorkflowNextConfig => {
    // No silent default: every location must be Accept or Decline before Next.
    if (pendingCount > 0) {
      return {
        label: 'Next',
        summary: `${pendingCount} location${
          pendingCount !== 1 ? 's' : ''
        } still undecided. Accept or decline each one to continue.`,
        onNext: () => onApprove(acceptedIds),
        isDisabled: true,
      };
    }
    const declinedNote =
      declinedCount > 0 ? ` (${declinedCount} declined)` : '';
    let summary: string;
    if (isAiGate) {
      summary =
        acceptedIds.length > 0
          ? `Apply ${acceptedIds.length} accepted AI fix${acceptedIds.length !== 1 ? 'es' : ''}${declinedNote}, then finish remediation.`
          : 'Continue with no AI fixes applied, then finish remediation.';
    } else {
      summary =
        acceptedIds.length > 0
          ? `Apply ${acceptedIds.length} accepted rule-based fix${acceptedIds.length !== 1 ? 'es' : ''}${declinedNote}, then continue to AI assessment if enabled.`
          : 'Continue with no rule-based fixes applied, then AI assessment if enabled (or finish if AI is off).';
    }
    return {
      label: 'Next',
      summary,
      onNext: () => onApprove(acceptedIds),
      // No actionable diffs (e.g. only "Declined by AI") — still allow continue.
      isDisabled: false,
    };
  }, [acceptedIds, declinedCount, isAiGate, onApprove, pendingCount]);

  const actionableItems: ProposalLocationItem[] = useMemo(
    () =>
      actionable.map((p) => {
        const matched = findingsForProposal(p, findingsByLocation);
        const findings = renderProposalFindings(
          p,
          isAiGate,
          toggleRuleFilter,
          matched,
          groupByLocation,
        );
        const count = Math.max(proposalFindingCount(p), matched.length);
        const hasDetail = !!(
          findings ||
          p.diff_hunk ||
          p.before_text ||
          p.after_text ||
          (feedbackEnabled && isAiGate)
        );
        return {
          id: p.id,
          title: proposalNodeTitle(p),
          locationKey: proposalLocationKey(p),
          ruleLabel: p.rule_id,
          confidence: isAiGate ? p.confidence : undefined,
          hasDetail,
          meta: (
            <>
              {groupByLocation && count > 1 && (
                <Badge size="small">{count} findings</Badge>
              )}
              {isAiGate && (
                <RuleId ruleId={p.rule_id} onRuleClick={toggleRuleFilter} />
              )}
              <Badge
                size="small"
                style={{ color: fixColor(isAiGate ? 'ai' : 'auto') }}
              >
                {isAiGate ? 'AI fix' : 'Rule-based fix'}
              </Badge>
              <Badge
                size="small"
                style={{ color: nodeColor(normalizeFindingNodeType(p.node_type)) }}
              >
                {nodeTypeLabel(normalizeFindingNodeType(p.node_type))}
              </Badge>
            </>
          ),
          detail: (
            <>
              {findings}
              {(p.diff_hunk || p.before_text || p.after_text) && (
                <div className="apme-proposal-diff">
                  <DiffView
                    mode="side-by-side"
                    diff={p.diff_hunk}
                    before={p.before_text}
                    after={p.after_text}
                  />
                </div>
              )}
              {feedbackEnabled && isAiGate && (
                <div style={{ padding: '4px 12px 8px' }}>
                  <Button
                    variant="tertiary"
                    size="small"
                    onPress={() => setFeedbackTarget(p)}
                  >
                    Report Issue
                  </Button>
                </div>
              )}
            </>
          ),
        };
      }),
    [
      actionable,
      isAiGate,
      feedbackEnabled,
      toggleRuleFilter,
      findingsByLocation,
      groupByLocation,
    ],
  );

  const hasNarrowedFilters =
    ruleFilters.length > 0 ||
    decisionFilters.size < DECISION_FILTER_ORDER.length ||
    (presentSeverities.length > 0 &&
      sevFilters.size < presentSeverities.length) ||
    (presentNodeTypes.length > 0 &&
      presentNodeTypes.some((t) => !nodeTypeFilters.has(t)));

  const filteredActionableItems = useMemo(() => {
    // Rule filter is node-scoped (siblings stay). Decision stays row-level so
    // Accepted/Declined chips do not re-surface via a sibling on the same path.
    const afterRules = filterByRuleKeepingNodeContext(
      actionable,
      ruleFilterSet,
      (proposal) => {
        if (presentSeverities.length > 0 && sevFilters.size > 0) {
          if (!sevFilters.has(proposalSeverity(proposal))) return false;
        }
        if (presentNodeTypes.length > 0 && nodeTypeFilters.size > 0) {
          const nt = normalizeFindingNodeType(proposal.node_type);
          if (!nodeTypeFilters.has(nt)) return false;
        }
        return true;
      },
    );
    const visible = new Set(
      afterRules
        .filter((p) => decisionFilters.has(effectiveDecision(p.id, decisions)))
        .map((p) => p.id),
    );
    return actionableItems.filter((item) => visible.has(item.id));
  }, [
    actionableItems,
    actionable,
    decisions,
    decisionFilters,
    sevFilters,
    nodeTypeFilters,
    ruleFilterSet,
    presentSeverities.length,
    presentNodeTypes.length,
  ]);

  /** Bulk Accept/Decline only the currently visible undecided rows. */
  const visiblePendingIds = useMemo(() => {
    const visible = new Set(filteredActionableItems.map((i) => i.id));
    return pendingIds.filter((id) => visible.has(id));
  }, [filteredActionableItems, pendingIds]);

  const locationGroups = useMemo(
    () => (groupByLocation ? groupProposalItems(filteredActionableItems) : null),
    [groupByLocation, filteredActionableItems],
  );
  const visibleLocationDecisions = useMemo(() => {
    const grouped = new Map<string, NodeDecision>();
    for (const [key, items] of locationGroups ?? []) {
      const decision = decisions.get(items[0]!.id);
      if (
        decision &&
        items.every((item) => decisions.get(item.id) === decision)
      ) {
        grouped.set(key, decision);
      }
    }
    return grouped;
  }, [decisions, locationGroups]);
  const visiblePendingCount = locationGroups
    ? Array.from(locationGroups.values()).filter((items) =>
        items.some((item) => effectiveDecision(item.id, decisions) === 'pending'),
      ).length
    : visiblePendingIds.length;

  const decideLocation = (key: string, decision: NodeDecision) => {
    const ids = new Set(locationGroups?.get(key)?.map((item) => item.id));
    const targets = actionable.filter((proposal) => ids.has(proposal.id));
    setDecisionForIds(
      [...ids, ...targets.flatMap((proposal) => descendantProposalIds(proposal, actionable))],
      decision,
    );
  };

  const acceptRemaining = useCallback(() => {
    setDecisionForIds(visiblePendingIds, 'accepted');
  }, [visiblePendingIds, setDecisionForIds]);

  const declineRemaining = useCallback(() => {
    setDecisionForIds(visiblePendingIds, 'declined');
  }, [visiblePendingIds, setDecisionForIds]);

  const explanationItems: NodeReviewItem[] = useMemo(
    () =>
      explanationOnly.map((p) => {
        const detail = isAiGate
          ? p.explanation && (
              <div className="apme-proposal-explanation">{p.explanation}</div>
            )
          : renderProposalFindings(p, false, toggleRuleFilter);
        return {
          id: p.id,
          title: proposalNodeTitle(p),
          hasDetail: Boolean(detail),
          className: 'apme-proposal-declined',
          meta: (
            <>
              {isAiGate && <RuleId ruleId={p.rule_id} />}
              <Badge style={{ color: 'var(--bui-fg-secondary)' }} size="small">
                No visible diff
              </Badge>
            </>
          ),
          detail,
        };
      }),
    [explanationOnly, isAiGate, toggleRuleFilter],
  );

  const declinedItems: NodeReviewItem[] = useMemo(
    () =>
      declined.map((p) => ({
        id: p.id,
        title: proposalNodeTitle(p),
        hasDetail: !!(p.explanation || p.suggestion),
        className: 'apme-proposal-declined',
        meta: <RuleId ruleId={p.rule_id} />,
        detail: (
          <div className="apme-proposal-explanation">
            {p.explanation && (
              <div style={{ marginBottom: p.suggestion ? 8 : 0 }}>
                <strong>Reason:</strong> {p.explanation}
              </div>
            )}
            {p.suggestion && (
              <div>
                <strong>Suggestion:</strong> {p.suggestion}
              </div>
            )}
          </div>
        ),
      })),
    [declined],
  );

  const filterGroups: ReviewFilterGroup[] = useMemo(
    () => [
      {
        label: 'Decision',
        ariaLabel: 'Filter by decision',
        options: DECISION_FILTER_ORDER.map((d) => ({
          id: d,
          label: DECISION_FILTER_LABELS[d],
          count: inventory[d].locations,
          selected: decisionFilters.has(d),
          onToggle: () =>
            setDecisionFilters((prev) => toggleInFilterSet(prev, d)),
        })),
      },
      {
        label: 'Severity',
        ariaLabel: 'Filter by severity',
        options: presentSeverities.map((sev) => ({
          id: sev,
          label: SEVERITY_LABELS[sev] ?? sev,
          count: severityCounts.get(sev) ?? 0,
          color: severityColor(severityClass(sev)),
          selected: sevFilters.has(sev),
          onToggle: () => setSevFilters((prev) => toggleInFilterSet(prev, sev)),
        })),
      },
      {
        label: 'Kind',
        ariaLabel: 'Filter by kind',
        options: presentNodeTypes.map((nt) => ({
          id: nt,
          label: nodeTypeLabel(nt),
          count: nodeTypeCounts.get(nt) ?? 0,
          color: nodeColor(nt),
          selected: nodeTypeFilters.has(nt),
          onToggle: () =>
            setNodeTypeFilters((prev) => toggleInFilterSet(prev, nt)),
        })),
      },
    ],
    [
      inventory,
      decisionFilters,
      presentSeverities,
      presentNodeTypes,
      severityCounts,
      nodeTypeCounts,
      sevFilters,
      nodeTypeFilters,
    ],
  );

  const titleProposals = useMemo(() => {
    const ids = new Set(filteredActionableItems.map((i) => i.id));
    return actionable.filter((p) => ids.has(p.id));
  }, [actionable, filteredActionableItems]);

  const visibleFindingsCount = useMemo(
    () => titleProposals.reduce((n, p) => n + proposalFindingCount(p), 0),
    [titleProposals],
  );

  const title = hasNarrowedFilters
    ? `Showing ${visibleFindingsCount} finding${
        visibleFindingsCount !== 1 ? 's' : ''
      } of ${inventory.totalFindings}`
    : undefined;

  const inventoryDescription = (
    <div>
      <ReviewInventoryRow
        ariaLabel="Proposal inventory"
        boxes={[
          {
            key: 'total',
            label: 'Total',
            primary: inventory.totalFindings,
            secondary: inventory.totalLocations,
            tone: 'total',
          },
          {
            key: 'pending',
            label: 'Undecided',
            primary: inventory.pending.findings,
            secondary: inventory.pending.locations,
            tone: 'pending',
          },
          {
            key: 'accepted',
            label: 'Accepted',
            primary: inventory.accepted.findings,
            secondary: inventory.accepted.locations,
            tone: 'accepted',
          },
          {
            key: 'declined',
            label: 'Declined',
            primary: inventory.declined.findings,
            secondary: inventory.declined.locations,
            tone: 'declined',
          },
        ]}
      />
      <div style={{ marginTop: 8, fontSize: 13, opacity: 0.7 }}>
        {actionable.length > 0 ? (
          pendingCount > 0 ? (
            <>
              Bulk actions apply to visible undecided locations. Clear resets
              your decisions.
            </>
          ) : (
            <>
              All fixes are decided. Select Next to continue with your accepted
              changes.
            </>
          )
        ) : declined.length > 0 ? (
          <>
            AI could not propose fixes for the remaining violations. Review the
            declined items below, then Next to continue without applying AI
            changes.
          </>
        ) : (
          <>No fixes to review. Next to continue.</>
        )}
        {explanationOnly.length > 0
          ? ` ${explanationOnly.length} explanation-only proposal${
              explanationOnly.length !== 1 ? 's' : ''
            } listed below.`
          : ''}
      </div>
    </div>
  );

  return (
    <ReviewStepShell
      title={title}
      description={inventoryDescription}
      onCancel={onCancel}
      next={workflowNext}
      filterGroups={filterGroups}
      filterAccessory={
        <RuleFilterInput
          id="proposal-rule-filter"
          options={presentRules}
          selected={ruleFilters}
          onChange={setRuleFilters}
        />
      }
      emptyMessage="No proposals match the current filters."
      list={
        filteredActionableItems.length === 0
          ? undefined
          : {
              items: locationGroups
                ? proposalLocationRows(locationGroups)
                : filteredActionableItems,
              ariaLabel: isAiGate ? 'AI proposals' : 'Rule-based fix proposals',
              decisionMode: true,
              decisions: locationGroups ? visibleLocationDecisions : decisions,
              onDecisionChange: locationGroups ? decideLocation : handleDecisionChange,
              resetKey: `${gateKey}|${ruleFilters.join(',')}`,
              defaultExpanded: true,
              showExpandControls: true,
              onAcceptRemaining: acceptRemaining,
              onDeclineRemaining: declineRemaining,
              acceptRemainingLabel: hasNarrowedFilters
                ? 'Accept filtered'
                : undefined,
              declineRemainingLabel: hasNarrowedFilters
                ? 'Decline filtered'
                : undefined,
              pendingCount: visiblePendingCount,
              onClearDecisions: clearDecisions,
              canClearDecisions: filteredActionableItems.some(
                (item) => effectiveDecision(item.id, decisions) !== 'pending',
              ),
            }
      }
      afterBody={
        feedbackTarget ? (
          <FeedbackModal
            isOpen={!!feedbackTarget}
            onClose={() => setFeedbackTarget(null)}
            prefill={
              {
                type: 'bad_ai_suggestion',
                rule_id: feedbackTarget.rule_id,
                file: feedbackTarget.file,
                scan_id: scanId ?? '',
                context: {
                  violation_message: '',
                  ai_proposal_diff: feedbackTarget.diff_hunk ?? '',
                  ai_explanation: feedbackTarget.explanation ?? '',
                  source_snippet: '',
                },
              } satisfies Partial<FeedbackPayload>
            }
          />
        ) : undefined
      }
    >
      {explanationItems.length > 0 && (
        <div style={{ marginTop: 16 }}>
          <NodeReviewList
            items={explanationItems}
            ariaLabel="Explanation-only proposals"
            resetKey={`${gateKey}-explain`}
            defaultExpanded={false}
            showExpandControls={false}
          />
        </div>
      )}

      {declined.length > 0 && (
        <div style={{ marginTop: 20 }}>
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: 8,
              cursor: 'pointer',
              marginBottom: 8,
            }}
            onClick={() => setShowDeclined((v) => !v)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                setShowDeclined((v) => !v);
              }
            }}
            role="button"
            tabIndex={0}
          >
            <span style={{ opacity: 0.5, fontSize: 12 }}>
              {showDeclined ? '\u25BC' : '\u25B6'}
            </span>
            <Badge style={{ color: 'var(--bui-fg-warning)' }} size="small">
              Declined by AI
            </Badge>
            <span style={{ fontSize: 13, opacity: 0.7 }}>
              {declined.length} violation{declined.length !== 1 ? 's' : ''} the
              AI could not fix
            </span>
          </div>
          {showDeclined && (
            <NodeReviewList
              items={declinedItems}
              ariaLabel="Declined AI proposals"
              resetKey={`${gateKey}-declined`}
              defaultExpanded={false}
              showExpandControls={false}
            />
          )}
        </div>
      )}
    </ReviewStepShell>
  );
}
