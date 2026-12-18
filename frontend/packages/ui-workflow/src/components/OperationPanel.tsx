/**
 * OperationPanel — pure state-to-screen renderer for project operations (ADR-052).
 *
 * Renders the correct UI panel based on the current OperationState.status.
 * All 11 states map to a specific UI:
 *
 *   queued          → spinner + "Starting..."
 *   cloning         → progress bar + clone status
 *   scanning        → streaming progress log
 *   assessed        → findings panel + Remediate (ADR-064)
 *   awaiting_ai_triage → AI escalation Include/Skip panel
 *   awaiting_approval → proposal review panel
 *   applying        → progress log + "Applying fixes..."
 *   completed       → Commit step (if patches) or results
 *   submitting_pr   → Commit step (in progress)
 *   pr_submitted    → results + PR link
 *   failed          → error banner
 *   expired         → "Session expired" banner
 *   cancelled       → null (no panel)
 */

import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { Button, ButtonLink, Card, CardBody, Flex } from '@backstage/ui';
import { LoadingIndicator } from './WorkflowProgress';
import { RiExternalLinkLine } from '@remixicon/react';
import { toPrFilesDiffUrl } from '../utils/prDiffUrl';
import type {
  ProjectOperationState,
  ProjectOperationStatus,
} from '../hooks/useProjectOperationState';
import type { OperationProgress, OperationResult } from '../types/operation';
import { needsCommitStep, resolveProposalReviewGate } from '../remediation';
import {
  emptyWorkflowLatch,
  resolveCurrentWorkflowStep,
  shouldIncludeAiSteps,
  updateWorkflowLatch,
  workflowStepDefs,
  type WorkflowLatch,
} from '../remediation/workflowSteps';
import { OperationProgressPanel } from './OperationProgressPanel';
import {
  ProposalReviewPanel,
  type ProposalDraftUpdate,
} from './ProposalReviewPanel';
import { OperationResultCard } from './OperationResultCard';
import { AssessFindingsPanel } from './AssessFindingsPanel';
import { AiEscalationPanel, type AiEscalateTarget } from './AiEscalationPanel';
import { OperationWorkflowStepper } from './OperationWorkflowStepper';
import { OperationWizard } from './OperationWizard';
import { WorkflowRunReview } from './WorkflowRunReview';
import {
  CommitChangesPanel,
  type CommitSubmitOptions,
  type CommitSubmitResult,
} from './CommitChangesPanel';

export interface OperationPanelProps {
  state: ProjectOperationState | null;
  onApprove: (ids: string[]) => Promise<unknown>;
  onBeginRemediate?: () => Promise<unknown>;
  /** ADR-062: leave awaiting_ai_triage (empty targets skips AI). */
  onEscalateAi?: (targets: AiEscalateTarget[]) => Promise<unknown>;
  onDraftUpdate?: (updates: ProposalDraftUpdate[]) => void;
  onCancel: () => Promise<unknown>;
  onCreatePR: (options?: CommitSubmitOptions) => Promise<CommitSubmitResult>;
  onDismiss: () => void;
  feedbackEnabled?: boolean;
  /** Activity "Enable AI" — drives AI steps on the workflow tracker. */
  enableAi?: boolean;
  wizardNavigation?: boolean;
  /** Host navigation for "View details" on completed operations. */
  onViewDetails?: (scanId: string) => void;
  /** Host controls for the commit and completion steps. */
  hostShipActions?: ReactNode;
}

const RUNNING_STATUSES = new Set<ProjectOperationStatus>([
  'queued',
  'cloning',
  'scanning',
  'applying',
]);

/** Show proposal review UI whenever engine is paused for user approval. */
function shouldShowProposalReview(state: ProjectOperationState): boolean {
  return state.status === 'awaiting_approval';
}

function mapStatus(
  s: ProjectOperationStatus,
): import('../types/operation').OperationStatus {
  const mapping: Partial<Record<ProjectOperationStatus, string>> = {
    queued: 'connecting',
    cloning: 'cloning',
    scanning: 'checking',
    applying: 'applying',
  };
  return (mapping[s] ?? s) as import('../types/operation').OperationStatus;
}

export function OperationPanel({
  state,
  onApprove,
  onBeginRemediate,
  onEscalateAi,
  onDraftUpdate,
  onCancel,
  onCreatePR,
  onDismiss,
  feedbackEnabled,
  enableAi = false,
  wizardNavigation = false,
  onViewDetails,
  hostShipActions,
}: OperationPanelProps) {
  const [prCreating, setPrCreating] = useState(false);
  const [prError, setPrError] = useState<string | null>(null);
  const [beginning, setBeginning] = useState(false);
  const [beginError, setBeginError] = useState<string | null>(null);
  const [escalating, setEscalating] = useState(false);
  const [escalateError, setEscalateError] = useState<string | null>(null);
  const [commitFinished, setCommitFinished] = useState(false);
  const [localPrUrl, setLocalPrUrl] = useState<string | null>(null);
  const latchRef = useRef<WorkflowLatch>(emptyWorkflowLatch());
  const opIdRef = useRef(state?.operation_id);

  useEffect(() => {
    setCommitFinished(false);
    setPrError(null);
    setBeginError(null);
    setEscalateError(null);
    setLocalPrUrl(null);
  }, [state?.operation_id]);

  useEffect(() => {
    if (state?.pr_url) {
      setCommitFinished(true);
      setLocalPrUrl(state.pr_url);
    }
  }, [state?.pr_url]);

  const handleCancel = useCallback(() => {
    onCancel().catch(() => {});
  }, [onCancel]);

  const handleApprove = useCallback(
    (ids: string[]) => {
      onApprove(ids).catch(() => {});
    },
    [onApprove],
  );

  const handleBeginRemediate = useCallback(async () => {
    if (!onBeginRemediate) return;
    setBeginning(true);
    setBeginError(null);
    try {
      await onBeginRemediate();
    } catch (err) {
      const message =
        err instanceof Error ? err.message : 'Failed to begin remediation';
      setBeginError(message);
      console.error('begin-remediate failed:', err);
    } finally {
      setBeginning(false);
    }
  }, [onBeginRemediate]);

  const handleEscalateAi = useCallback(
    async (targets: AiEscalateTarget[]) => {
      if (!onEscalateAi) return;
      setEscalating(true);
      setEscalateError(null);
      try {
        await onEscalateAi(targets);
      } catch (err) {
        const message =
          err instanceof Error ? err.message : 'Failed to escalate to AI';
        setEscalateError(message);
        console.error('escalate-ai failed:', err);
      } finally {
        setEscalating(false);
      }
    },
    [onEscalateAi],
  );

  const handleSubmit = useCallback(
    async (options?: CommitSubmitOptions) => {
      setPrCreating(true);
      setPrError(null);
      try {
        const result = await onCreatePR(options);
        if (result.pr_url) {
          setLocalPrUrl(result.pr_url);
          setCommitFinished(true);
        }
        return result;
      } catch (err) {
        const message =
          err instanceof Error ? err.message : 'Failed to submit changes';
        setPrError(message);
        throw err instanceof Error ? err : new Error(message);
      } finally {
        setPrCreating(false);
      }
    },
    [onCreatePR],
  );

  if (!state || state.status === 'cancelled') {
    return null;
  }

  const status = state.status;
  const includeAi = shouldIncludeAiSteps(enableAi, state);
  if (opIdRef.current !== state.operation_id) {
    opIdRef.current = state.operation_id;
    latchRef.current = emptyWorkflowLatch();
  }
  latchRef.current = updateWorkflowLatch(latchRef.current, state, includeAi);
  const stepperOpts = { commitFinished };

  function renderStep(body: ReactNode, options: { commitFinished?: boolean } = {}) {
    if (!state) return null;
    const steps = workflowStepDefs(includeAi, {
      skipTier1: latchRef.current.tier1GateSkipped,
    });
    const currentStep = resolveCurrentWorkflowStep(
      state, includeAi, latchRef.current, options,
    );
    if (wizardNavigation) {
      return (
        <OperationWizard
          key={state.operation_id}
          state={state}
          enableAi={enableAi}
          steps={steps}
          currentStep={currentStep}
        >
          {body}
        </OperationWizard>
      );
    }
    return (
      <div>
        <OperationWorkflowStepper
          state={state}
          steps={steps}
          currentStep={currentStep}
        />
        {body}
      </div>
    );
  }

  if (shouldShowProposalReview(state)) {
    if (!state.proposals) {
      return renderStep(
        <Card style={{ marginBottom: 16 }}>
          <CardBody style={{ textAlign: 'center', padding: '32px 24px' }}>
            <LoadingIndicator />
            <div style={{ marginTop: 12, fontSize: 16 }}>
              Loading proposals...
            </div>
            <Button
              variant="tertiary"
              onPress={handleCancel}
              style={{ marginTop: 8 }}
            >
              Cancel
            </Button>
          </CardBody>
        </Card>,
      );
    }
    // state.proposals is OperationProposal[] via the hook's Proposal alias —
    // pass through directly so new shared fields cannot be dropped here.
    const proposals = state.proposals;
    return renderStep(
      <ProposalReviewPanel
        proposals={proposals}
        assessedFindings={wizardNavigation ? state.findings : undefined}
        reviewGate={resolveProposalReviewGate(proposals, {
          enableAi,
          pastAiEscalation: (state.ai_triage_candidates?.length ?? 0) > 0,
        })}
        pastAiEscalation={(state.ai_triage_candidates?.length ?? 0) > 0}
        onApprove={handleApprove}
        onDraftUpdate={onDraftUpdate}
        feedbackEnabled={feedbackEnabled ?? false}
        scanId={state.scan_id}
        onCancel={handleCancel}
      />,
    );
  }

  if (RUNNING_STATUSES.has(status)) {
    if (status === 'queued' && !wizardNavigation) {
      return renderStep(
        <Card style={{ marginBottom: 16 }}>
          <CardBody style={{ textAlign: 'center', padding: '32px 24px' }}>
            <LoadingIndicator />
            <div style={{ marginTop: 12, fontSize: 16 }}>
              Starting operation...
            </div>
            <Button
              variant="tertiary"
              onPress={handleCancel}
              style={{ marginTop: 8 }}
            >
              Cancel
            </Button>
          </CardBody>
        </Card>,
      );
    }

    const progressEntries: OperationProgress[] = state.progress.map((p) => ({
      phase: p.phase,
      message: p.message,
      timestamp: new Date(p.timestamp).getTime(),
      progress: p.progress ?? undefined,
      level: p.level ?? undefined,
    }));
    const isProcessingAi =
      status === 'applying' &&
      resolveCurrentWorkflowStep(state, includeAi, latchRef.current) ===
        'ai_escalation';
    const label = status === 'queued' ? 'Starting operation...' : undefined;

    return renderStep(
      <OperationProgressPanel
        key={state.operation_id}
        status={mapStatus(status)}
        label={isProcessingAi ? 'Processing AI review…' : label}
        progress={progressEntries}
        onCancel={handleCancel}
        showTimeline={!wizardNavigation}
      />,
    );
  }

  if (status === 'assessed') {
    return renderStep(
      <AssessFindingsPanel
        findings={state.findings ?? []}
        enableAi={enableAi}
        error={beginError}
        onRemediate={() => {
          handleBeginRemediate().catch(() => {});
        }}
        onCancel={handleCancel}
        remediating={beginning}
      />,
    );
  }

  if (status === 'awaiting_ai_triage') {
    const candidatesRaw = state.ai_triage_candidates;
    const candidatesLoading = candidatesRaw === undefined;
    const candidates = candidatesRaw ?? [];
    return renderStep(
      candidatesLoading ? (
        <Card style={{ marginBottom: 16 }}>
          <CardBody style={{ textAlign: 'center', padding: '32px 24px' }}>
            <LoadingIndicator />
            <div style={{ marginTop: 12, fontSize: 16 }}>
              Loading AI-eligible findings…
            </div>
            <Button
              variant="tertiary"
              onPress={handleCancel}
              style={{ marginTop: 8 }}
            >
              Cancel
            </Button>
          </CardBody>
        </Card>
      ) : (
        <AiEscalationPanel
          candidates={candidates}
          onEscalate={(targets) => {
            handleEscalateAi(targets).catch(() => {});
          }}
          onCancel={handleCancel}
          escalating={escalating}
          error={escalateError}
        />
      ),
    );
  }

  if (
    status === 'completed' ||
    status === 'submitting_pr' ||
    status === 'pr_submitted'
  ) {
    const resultData: OperationResult | null = state.result
      ? {
          total_violations: state.result.total_violations,
          fixable: state.result.fixable,
          ai_candidate: state.result.ai_proposed,
          ai_proposed: state.result.ai_proposed,
          ai_declined: state.result.ai_declined,
          ai_accepted: state.result.ai_accepted,
          manual_review: state.result.manual_review,
          remediated_count: state.result.remediated_count,
        }
      : null;

    const showCommit =
      (status === 'completed' || status === 'submitting_pr') &&
      !commitFinished &&
      needsCommitStep(state);

    if (showCommit && resultData) {
      return renderStep(
        <CommitChangesPanel
          remediatedCount={resultData.remediated_count ?? 0}
          scanId={state.scan_id}
          onSubmit={handleSubmit}
          onFinish={() => setCommitFinished(true)}
          onDismiss={onDismiss}
          submitting={prCreating || status === 'submitting_pr'}
          error={prError}
          hostShipActions={hostShipActions}
          prUrl={state.pr_url || localPrUrl}
          runReview={wizardNavigation ? (
            <WorkflowRunReview key={state.scan_id} state={state} section="all" enableAi={includeAi} />
          ) : undefined}
        />,
        stepperOpts,
      );
    }

    if (!resultData) {
      return renderStep(
        <Card
          style={{
            marginBottom: 16,
            borderLeft: '4px solid var(--bui-fg-success)',
          }}
        >
          <CardBody style={{ textAlign: 'center', padding: 32 }}>
            <div style={{ fontSize: 48, color: 'var(--bui-fg-success)' }}>
              &#10003;
            </div>
            <h2>Operation Complete</h2>
            <Flex justify="center" gap="2" style={{ marginTop: 8 }}>
              {(state.pr_url || localPrUrl) && hostShipActions}
              {(state.pr_url || localPrUrl) && (
                <ButtonLink
                  href={toPrFilesDiffUrl((state.pr_url || localPrUrl)!)}
                  target="_blank"
                  rel="noopener noreferrer"
                  variant="secondary"
                  iconEnd={<RiExternalLinkLine />}
                >
                  View pull request
                </ButtonLink>
              )}
              <Button variant="tertiary" onPress={onDismiss}>
                Dismiss
              </Button>
            </Flex>
          </CardBody>
        </Card>,
        { ...stepperOpts, commitFinished: true },
      );
    }

    return renderStep(
      <OperationResultCard
        result={resultData}
        isRemediate={
          state.scan_type === 'remediate' ||
          (resultData.remediated_count ?? 0) > 0
        }
        onDismiss={onDismiss}
        hostShipActions={hostShipActions}
        prUrl={state.pr_url || localPrUrl}
        prError={prError}
        scanId={state.scan_id}
        onViewDetails={onViewDetails}
      />,
      { ...stepperOpts, commitFinished: true },
    );
  }

  if (status === 'failed') {
    return renderStep(
      <Card
        style={{
          marginBottom: 16,
          borderLeft: '4px solid var(--bui-fg-danger)',
        }}
      >
        <CardBody>
          <h3 style={{ color: 'var(--bui-fg-danger)' }}>Operation Failed</h3>
          <p>{state.error || 'An unknown error occurred.'}</p>
          <Flex gap="2" style={{ marginTop: 8 }}>
            <div>
              <Button variant="tertiary" onPress={onDismiss}>
                Dismiss
              </Button>
            </div>
          </Flex>
        </CardBody>
      </Card>,
    );
  }

  if (status === 'expired') {
    return renderStep(
      <Card
        style={{
          marginBottom: 16,
          borderLeft: '4px solid var(--bui-fg-warning)',
        }}
      >
        <CardBody>
          <h3>Session Expired</h3>
          <p>This operation session has expired. Please start a new one.</p>
          <Button variant="tertiary" onPress={onDismiss}>
            Dismiss
          </Button>
        </CardBody>
      </Card>,
    );
  }

  // Unknown / future statuses must not blank the Session tab.
  return renderStep(
    <Card style={{ marginBottom: 16 }}>
      <CardBody>
        <h3 style={{ marginTop: 0 }}>Session in progress</h3>
        <p style={{ opacity: 0.8 }}>
          Status: <code>{status}</code>
        </p>
        <Flex gap="2" style={{ marginTop: 8 }}>
          <div>
            <Button variant="tertiary" onPress={handleCancel}>
              Cancel
            </Button>
          </div>
          <div>
            <Button variant="tertiary" onPress={onDismiss}>
              Dismiss
            </Button>
          </div>
        </Flex>
      </CardBody>
    </Card>,
  );
}
