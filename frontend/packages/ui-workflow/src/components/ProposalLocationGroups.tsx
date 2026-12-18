import { Badge } from '@backstage/ui';
import type { AssessFinding } from '../hooks/useProjectOperationState';
import { splitRuleIds } from '../remediation';
import { bareRuleId } from '../shared/severity';
import type { OperationProposal } from '../types/operation';
import type { NodeReviewItem } from './NodeReviewList';

export interface ProposalLocationItem extends NodeReviewItem {
  locationKey: string;
  ruleLabel: string;
}

export function proposalLocationKey(proposal: OperationProposal): string {
  const path = proposal.path?.trim();
  if (path) return `path:${path}`;
  if (proposal.file && (proposal.line_start ?? 0) > 0) {
    return `line:${proposal.file}:${proposal.line_start}`;
  }
  return `proposal:${proposal.id}`;
}

export function indexFindingsByLocation(
  findings: readonly AssessFinding[] = [],
) {
  const byLocation = new Map<string, AssessFinding[]>();
  for (const finding of findings) {
    const path = finding.path?.trim();
    const line = finding.node_line_start || finding.line;
    const key = path
      ? `path:${path}`
      : finding.file && line
        ? `line:${finding.file}:${line}`
        : undefined;
    if (!key) continue;
    const group = byLocation.get(key);
    if (group) group.push(finding);
    else byLocation.set(key, [finding]);
  }
  return byLocation;
}

export function findingsForProposal(
  proposal: OperationProposal,
  byLocation: ReadonlyMap<string, AssessFinding[]>,
) {
  const rules = new Set(splitRuleIds(proposal.rule_id).map(bareRuleId));
  return (byLocation.get(proposalLocationKey(proposal)) ?? []).filter(
    (finding) => rules.has(bareRuleId(finding.rule_id)),
  );
}

export function groupProposalItems(items: ProposalLocationItem[]) {
  const byLocation = new Map<string, ProposalLocationItem[]>();
  for (const item of items) {
    const group = byLocation.get(item.locationKey);
    if (group) group.push(item);
    else byLocation.set(item.locationKey, [item]);
  }
  return byLocation;
}

export function proposalLocationRows(
  groups: Map<string, ProposalLocationItem[]>,
): NodeReviewItem[] {
  return Array.from(groups, ([id, items]) => {
    const first = items[0]!;
    if (items.length === 1) return { ...first, id };
    return {
      id,
      title: first.title,
      className: first.className,
      meta: <Badge size="small">{items.length} proposals</Badge>,
      detail: items.map((item) => (
        <section key={item.id} className="apme-location-proposal">
          <div className="apme-location-proposal-heading">
            <strong>{item.ruleLabel}</strong>
            {item.meta}
          </div>
          {item.detail}
        </section>
      )),
    };
  });
}
