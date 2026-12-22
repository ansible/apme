import { Badge } from '@backstage/ui';
import type { AssessFinding } from '../hooks/useProjectOperationState';
import { splitRuleIds } from '../remediation';
import { fixColor, severityColor } from '../shared/colors';
import { RuleId } from '../shared/RuleId';
import {
  bareRuleId,
  severityClass,
  severityDisplayLabel,
} from '../shared/severity';
import type { OperationProposal } from '../types/operation';
import { parseViolationLine } from './proposalReviewModel';

export { parseViolationLine } from './proposalReviewModel';

export function renderProposalFindings(
  proposal: OperationProposal,
  isAiGate: boolean,
  onRuleClick?: (ruleId: string) => void,
  matched: AssessFinding[] = [],
  showAllRules = false,
) {
  const matchedRules = new Set(
    matched.map((finding) => bareRuleId(finding.rule_id)),
  );
  const findings = [
    ...matched.map((finding) => ({
      ruleId: finding.rule_id,
      severity: finding.severity ?? '',
      message: finding.message,
    })),
    ...(proposal.explanation ?? '')
      .split('\n')
      .filter(Boolean)
      .map(parseViolationLine)
      .filter(
        ({ ruleId }) =>
          !ruleId ||
          splitRuleIds(ruleId).some((id) => !matchedRules.has(bareRuleId(id))),
      ),
  ];
  const explainedRules = new Set(
    findings.flatMap(({ ruleId }) => splitRuleIds(ruleId).map(bareRuleId)),
  );
  const remainingRules =
    isAiGate && !showAllRules
      ? []
      : splitRuleIds(proposal.rule_id).filter(
          (ruleId) => !explainedRules.has(bareRuleId(ruleId)),
        );
  if (!findings.length && !remainingRules.length) return undefined;

  return (
    <div className="apme-assess-findings-detail">
      {findings.map(({ ruleId, severity, message }, i) => {
        const sev = severity || 'info';
        return (
          <div
            key={`${proposal.id}-desc-${i}`}
            className="apme-assess-finding-row"
          >
            {ruleId && <RuleId ruleId={ruleId} onRuleClick={onRuleClick} />}
            {(ruleId || severity) && (
              <Badge
                size="small"
                style={{ color: severityColor(severityClass(sev, ruleId)) }}
              >
                {severityDisplayLabel(sev, ruleId)}
              </Badge>
            )}
            {!isAiGate && (
              <Badge size="small" style={{ color: fixColor('auto') }}>
                Rule-based fix
              </Badge>
            )}
            <span className="apme-assess-finding-msg">{message}</span>
          </div>
        );
      })}
      {remainingRules.map((ruleId) => (
        <div key={ruleId} className="apme-assess-finding-row">
          <RuleId ruleId={ruleId} onRuleClick={onRuleClick} />
        </div>
      ))}
    </div>
  );
}
