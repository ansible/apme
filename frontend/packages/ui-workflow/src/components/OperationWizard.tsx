import { useEffect, useRef, useState, type ReactNode } from 'react';
import { Button, Text } from '@backstage/ui';
import type { ProjectOperationState } from '../hooks/useProjectOperationState';
import type {
  WorkflowStepDef,
  WorkflowStepId,
} from '../remediation/workflowSteps';
import { AssessFindingsPanel } from './AssessFindingsPanel';
import { OperationWorkflowStepper } from './OperationWorkflowStepper';
import { WorkflowNavigationContext } from './WorkflowNextBar';
import { WorkflowReviewDisclosure } from './WorkflowReviewDisclosure';
import { WorkflowRunReview } from './WorkflowRunReview';

interface OperationWizardProps {
  state: ProjectOperationState;
  enableAi: boolean;
  steps: WorkflowStepDef[];
  currentStep: WorkflowStepId;
  children: ReactNode;
}

export function OperationWizard({
  state,
  enableAi,
  steps,
  currentStep,
  children,
}: OperationWizardProps) {
  const [reviewStep, setReviewStep] = useState<WorkflowStepId>();
  const [primary, setPrimary] = useState<HTMLDivElement | null>(null);
  const [bulk, setBulk] = useState<HTMLDivElement | null>(null);
  const root = useRef<HTMLElement>(null);
  const snapshots = useRef(new Map<WorkflowStepId, ProjectOperationState>());
  const currentIndex = steps.findIndex((step) => step.id === currentStep);
  const reviewIndex = steps.findIndex((step) => step.id === reviewStep);
  const index =
    reviewIndex >= 0 && reviewIndex < currentIndex ? reviewIndex : currentIndex;
  const selected = steps[index];
  const browsing = index < currentIndex;
  const previousSelection = useRef(selected?.id);

  useEffect(() => {
    const previous = snapshots.current.get(currentStep);
    snapshots.current.set(currentStep, {
      ...state,
      proposals: state.proposals ?? previous?.proposals,
      findings: state.findings ?? previous?.findings,
      ai_triage_candidates:
        state.ai_triage_candidates ?? previous?.ai_triage_candidates,
    });
  }, [currentStep, state]);

  useEffect(() => {
    if (previousSelection.current !== selected?.id) {
      previousSelection.current = selected?.id;
      root.current?.scrollIntoView?.({ block: 'start' });
    }
  }, [selected?.id]);

  // A failed or expired operation must not stay hidden behind a past step:
  // drop the past-step selection so the live status card becomes visible.
  useEffect(() => {
    if (state.status === 'failed' || state.status === 'expired') {
      setReviewStep(undefined);
    }
  }, [state.status]);

  function select(step: WorkflowStepId) {
    setReviewStep(step === currentStep ? undefined : step);
  }

  return (
    <section className="apme-operation-wizard" ref={root}>
      <OperationWorkflowStepper
        state={state}
        steps={steps}
        currentStep={currentStep}
        selectedStep={selected?.id}
        onSelectStep={select}
      />
      <WorkflowNavigationContext.Provider value={{ primary, bulk }}>
        <div hidden={browsing}>{children}</div>
        {browsing && selected && (
          <section
            className="apme-workflow-past-step"
            aria-label={selected.label}
          >
            <h3>{selected.label}</h3>
            <PastStep
              key={selected.id}
              step={selected.id}
              snapshot={snapshots.current.get(selected.id)}
              state={state}
              enableAi={enableAi}
            />
          </section>
        )}
      </WorkflowNavigationContext.Provider>
      <nav className="apme-workflow-footer" aria-label="Workflow actions">
        <div
          className="apme-workflow-footer-bulk"
          ref={setBulk}
          hidden={browsing}
        />
        <div className="apme-workflow-footer-navigation">
          {index > 0 && (
            <Button
              variant="secondary"
              onPress={() => select(steps[index - 1]!.id)}
            >
              Back
            </Button>
          )}
          <div
            className="apme-workflow-footer-primary"
            ref={setPrimary}
            hidden={browsing}
          />
          {browsing && (
            <Button
              variant="primary"
              onPress={() => select(steps[index + 1]!.id)}
            >
              Next
            </Button>
          )}
        </div>
      </nav>
    </section>
  );
}

function PastStep({
  step,
  snapshot,
  state,
  enableAi,
}: {
  step: WorkflowStepId;
  snapshot?: ProjectOperationState;
  state: ProjectOperationState;
  enableAi: boolean;
}) {
  if (step === 'scan') {
    return (
      <>
        <Text>Started {new Date(state.started_at).toLocaleString()}</Text>
        {state.clone_commit && <Text>Revision {state.clone_commit}</Text>}
        {Boolean(snapshot?.progress.length) && (
          <ul>
            {snapshot?.progress.map((entry, index) => (
              <li key={`${entry.timestamp}:${index}`}>{entry.message}</li>
            ))}
          </ul>
        )}
      </>
    );
  }

  if (step === 'findings') {
    const findings = snapshot?.findings ?? state.findings;
    return (
      <WorkflowReviewDisclosure>
        {findings ? (
          <AssessFindingsPanel
            findings={findings}
            defaultExpanded={false}
            enableAi={enableAi}
          />
        ) : (
          <WorkflowRunReview
            state={state}
            section="findings"
            enableAi={enableAi}
          />
        )}
      </WorkflowReviewDisclosure>
    );
  }

  if (step === 'ai_escalation') {
    const findings =
      snapshot?.ai_triage_candidates ?? state.ai_triage_candidates;
    return findings ? (
      <AssessFindingsPanel
        findings={findings}
        defaultExpanded={false}
        enableAi={enableAi}
      />
    ) : (
      <Text>No saved AI escalation findings are available for this run.</Text>
    );
  }

  const section =
    step === 'ai_proposals'
      ? 'ai-proposals'
      : step === 'tier1_proposals' || step === 'apply_findings'
        ? 'rule-proposals'
        : step === 'tier1_applied'
          ? 'changes'
          : 'all';
  return (
    <WorkflowRunReview
      state={{ ...state, proposals: snapshot?.proposals }}
      section={section}
      enableAi={enableAi}
    />
  );
}
