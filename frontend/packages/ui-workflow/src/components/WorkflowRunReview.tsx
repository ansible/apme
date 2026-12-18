import { useEffect, useState } from 'react';
import { Alert, Button, Text } from '@backstage/ui';
import { getActivity, type ActivityDetail } from '@apme/client';
import { useApmeApi } from '../api/apmeApiAdapter';
import {
  isAiRemediationProposal,
  proposalHasVisibleDiff,
  proposalNodeTitle,
  splitRuleIds,
} from '../remediation';
import { violationToFinding } from '../shared/violationToFinding';
import type { ProjectOperationState } from '../hooks/useProjectOperationState';
import type { OperationProposal } from '../types/operation';
import { AssessFindingsPanel } from './AssessFindingsPanel';
import { DiffView } from './DiffView';
import { NodeReviewList } from './NodeReviewList';
import {
  findingsForProposal,
  groupProposalItems,
  indexFindingsByLocation,
  proposalLocationKey,
  proposalLocationRows,
} from './ProposalLocationGroups';
import { renderProposalFindings } from './ProposalFindings';

type ReviewSection =
  'findings' | 'rule-proposals' | 'ai-proposals' | 'changes' | 'all';

export function WorkflowRunReview({
  state,
  section,
  enableAi,
}: {
  state: ProjectOperationState;
  section: ReviewSection;
  enableAi: boolean;
}) {
  const adapter = useApmeApi();
  const { project_id: projectId, scan_id: scanId } = state;
  const [activity, setActivity] = useState<ActivityDetail>();
  const [error, setError] = useState(false);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let cancelled = false;
    if (scanId) {
      getActivity(scanId, adapter).then(
        (detail) => {
          if (cancelled) return;
          if (detail.project_id === projectId) setActivity(detail);
          else setError(true);
        },
        () => {
          if (!cancelled) setError(true);
        },
      );
    }
    return () => {
      cancelled = true;
    };
  }, [adapter, projectId, scanId, attempt]);

  const findings = activity?.violations?.length
    ? activity.violations.map(violationToFinding)
    : (state.findings ?? activity?.violations?.map(violationToFinding));
  const proposals = activity?.proposals?.length
    ? activity.proposals.map((proposal) => ({
        ...proposal,
        id: proposal.proposal_id,
        rule_id: [
          ...new Set([
            ...splitRuleIds(proposal.rule_id),
            ...(proposal.rule_ids ?? []),
          ]),
        ].join(','),
      }))
    : state.proposals;
  const findingsByLocation = indexFindingsByLocation(findings);
  const patches = activity?.patches?.length
    ? activity.patches
    : state.result?.patches;
  const showFindings = section === 'all' || section === 'findings';
  const showChanges = section === 'all' || section === 'changes';
  const showProposals =
    section === 'all' ||
    section === 'rule-proposals' ||
    section === 'ai-proposals';
  const visibleProposals = proposals?.filter((proposal) => {
    if (section === 'all') return true;
    return (
      isAiRemediationProposal({ ...proposal, status: undefined }) ===
      (section === 'ai-proposals')
    );
  });
  const hasData =
    (showFindings && findings != null) ||
    (showProposals && visibleProposals != null) ||
    (showChanges && patches != null);
  const loading = Boolean(scanId) && !activity && !error;

  return (
    <div>
      {loading && <Text role="status">Loading saved scan details…</Text>}
      {error && (
        <Alert
          status="warning"
          title={
            hasData
              ? 'Showing available session details'
              : 'Saved scan details are unavailable'
          }
          customActions={
            <Button
              variant="secondary"
              onPress={() => {
                setError(false);
                setAttempt((value) => value + 1);
              }}
            >
              Retry
            </Button>
          }
        />
      )}
      {showFindings && findings && (
        <AssessFindingsPanel
          findings={findings}
          defaultExpanded={false}
          description="Findings from this workflow."
          enableAi={enableAi}
        />
      )}
      {showProposals && !!visibleProposals?.length && (
        <section>
          <h3>Proposals</h3>
          <NodeReviewList
            ariaLabel="Reviewed proposals"
            defaultExpanded={false}
            items={proposalLocationRows(
              groupProposalItems(
                visibleProposals.map((proposal) => {
                  const entry: OperationProposal = {
                    ...proposal,
                    status: undefined,
                  };
                  const hasDiff = proposalHasVisibleDiff(entry);
                  const proposalFindings = renderProposalFindings(
                    entry,
                    isAiRemediationProposal(entry),
                    undefined,
                    findingsForProposal(entry, findingsByLocation),
                    true,
                  );
                  return {
                    id: proposal.id,
                    title: proposalNodeTitle(entry),
                    locationKey: proposalLocationKey(entry),
                    ruleLabel: proposal.rule_id,
                    meta: proposal.status ? (
                      <Text>{proposal.status}</Text>
                    ) : undefined,
                    detail:
                      proposalFindings || proposal.suggestion || hasDiff ? (
                        <>
                          {proposalFindings}
                          {proposal.suggestion && (
                            <Text>{proposal.suggestion}</Text>
                          )}
                          {hasDiff && (
                            <DiffView
                              diff={entry.diff_hunk}
                              before={entry.before_text}
                              after={entry.after_text}
                            />
                          )}
                        </>
                      ) : undefined,
                  };
                }),
              ),
            )}
          />
        </section>
      )}
      {showChanges && !!patches?.length && (
        <section>
          <h3>Applied changes</h3>
          <NodeReviewList
            ariaLabel="Applied changes"
            defaultExpanded={false}
            items={patches.map((patch, index) => ({
              id: `${patch.file}:${index}`,
              title: patch.file,
              detail: <DiffView diff={patch.diff} />,
            }))}
          />
        </section>
      )}
      {!loading && !error && !hasData && (
        <Text>No details are available for this step.</Text>
      )}
      {!loading &&
        !error &&
        showProposals &&
        !showFindings &&
        !visibleProposals?.length && (
          <Text>No proposals were recorded for this step.</Text>
        )}
      {!loading && !error && section === 'changes' && !patches?.length && (
        <Text>No applied changes were recorded for this step.</Text>
      )}
    </div>
  );
}
