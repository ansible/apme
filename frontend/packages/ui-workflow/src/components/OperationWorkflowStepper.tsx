/**
 * Scan → Remediate workflow tracker — portal-style circles + always-visible labels.
 *
 * Visual pattern aligned with ansible-backstage-plugins QualityWorkflowStepper:
 * numbered/check badges, label beside each step, → connectors.
 */

import { type CSSProperties, type ReactNode } from 'react';
import { Card, CardBody } from '@backstage/ui';
import { RiCheckLine } from '@remixicon/react';
import { LoadingIndicator } from './WorkflowProgress';
import type { ProjectOperationState } from '../hooks/useProjectOperationState';
import type {
  WorkflowStepDef,
  WorkflowStepId,
} from '../remediation/workflowSteps';

export interface OperationWorkflowStepperProps {
  state: ProjectOperationState;
  /** Step definitions from the owning panel, so remounts cannot drift. */
  steps: WorkflowStepDef[];
  /** Current live step from the owning panel's latch. */
  currentStep: WorkflowStepId;
  selectedStep?: WorkflowStepId;
  onSelectStep?: (step: WorkflowStepId) => void;
}

const SPINNING_STEPS = new Set<WorkflowStepId>([
  'scan',
  'apply_findings',
  'tier1_applied',
  'ai_escalation',
  'ai_proposals',
  'commit',
]);

const styles = {
  root: {
    display: 'flex',
    alignItems: 'center',
    gap: 4,
    flexWrap: 'wrap' as const,
  },
  step: {
    display: 'flex',
    alignItems: 'center',
    gap: 8,
  },
  badge: {
    width: 28,
    height: 28,
    borderRadius: '50%',
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'center',
    fontSize: 12,
    fontWeight: 700,
    flexShrink: 0,
    transition: 'all 0.2s',
  },
  label: {
    fontSize: 13,
    fontWeight: 500,
    whiteSpace: 'nowrap' as const,
  },
  arrow: {
    color: 'var(--bui-fg-disabled)',
    fontSize: 18,
    margin: '0 4px',
    userSelect: 'none' as const,
  },
} satisfies Record<string, CSSProperties>;

function badgeStyle(
  isComplete: boolean,
  isActive: boolean,
  isDanger: boolean,
): CSSProperties {
  if (isDanger && isActive) {
    return {
      ...styles.badge,
      backgroundColor: 'var(--bui-bg-danger)',
      color: 'var(--bui-fg-danger-on-bg)',
      border: '2px solid var(--bui-bg-danger)',
    };
  }
  if (isComplete) {
    return {
      ...styles.badge,
      backgroundColor: 'var(--bui-bg-success)',
      color: 'var(--bui-fg-success-on-bg)',
      border: '2px solid var(--bui-bg-success)',
    };
  }
  if (isActive) {
    return {
      ...styles.badge,
      backgroundColor: 'var(--bui-bg-solid)',
      color: 'var(--bui-fg-solid)',
      border: '2px solid var(--bui-bg-solid)',
    };
  }
  return {
    ...styles.badge,
    backgroundColor: 'var(--bui-bg-neutral-2)',
    color: 'var(--bui-fg-secondary)',
    border: '2px solid var(--bui-border-1)',
  };
}

function labelStyle(isActive: boolean, isPending: boolean): CSSProperties {
  if (isActive) {
    return {
      ...styles.label,
      color: 'var(--bui-fg-primary)',
      fontWeight: 600,
    };
  }
  if (isPending) {
    return {
      ...styles.label,
      color: 'var(--bui-fg-secondary)',
    };
  }
  return {
    ...styles.label,
    color: 'var(--bui-fg-primary)',
  };
}

function badgeContent(
  isComplete: boolean,
  isSpinning: boolean,
  index: number,
): ReactNode {
  if (isComplete) {
    return <RiCheckLine aria-hidden style={{ width: 14, height: 14 }} />;
  }
  if (isSpinning) {
    return <LoadingIndicator size="small" label="In progress" />;
  }
  return index + 1;
}

export function OperationWorkflowStepper({
  state,
  steps,
  currentStep,
  selectedStep,
  onSelectStep,
}: OperationWorkflowStepperProps) {
  const currentId = currentStep;
  const activeIndex = steps.findIndex((d) => d.id === currentId);
  const failed = state.status === 'failed' || state.status === 'expired';

  return (
    <Card style={{ marginBottom: 16 }}>
      <CardBody style={{ paddingTop: 16, paddingBottom: 12 }}>
        <div
          style={styles.root}
          role="navigation"
          aria-label="Remediation workflow progress"
        >
          {steps.map((step, index) => {
            const isComplete =
              index < activeIndex ||
              (currentId === 'complete' && index === activeIndex && !failed);
            const isActive = index === activeIndex && !isComplete;
            const isPending = index > activeIndex;
            const isSpinning =
              !onSelectStep &&
              isActive &&
              SPINNING_STEPS.has(step.id) &&
              (state.status === 'queued' ||
                state.status === 'cloning' ||
                state.status === 'scanning' ||
                state.status === 'applying' ||
                state.status === 'submitting_pr');

            const badgeAndLabel = (
              <>
                <span
                  style={badgeStyle(isComplete, isActive, failed && isActive)}
                  aria-label={`${step.label}${isComplete ? ', completed' : isActive ? ', current' : ', pending'}`}
                >
                  {badgeContent(isComplete, isSpinning, index)}
                </span>
                <span style={labelStyle(isActive, isPending)}>
                  {step.label}
                </span>
              </>
            );
            return (
              <span key={step.id} style={styles.step}>
                {index > 0 && (
                  <span style={styles.arrow} aria-hidden>
                    →
                  </span>
                )}
                {onSelectStep && !isPending ? (
                  <button
                    type="button"
                    aria-label={`${step.label}${isComplete ? ', completed' : isActive ? ', current' : ''}`}
                    aria-current={isActive ? 'step' : undefined}
                    aria-pressed={selectedStep === step.id}
                    className="apme-workflow-step-button"
                    onClick={() => onSelectStep(step.id)}
                  >
                    {badgeAndLabel}
                  </button>
                ) : (
                  <span aria-current={isActive ? 'step' : undefined}>
                    {badgeAndLabel}
                  </span>
                )}
              </span>
            );
          })}
        </div>
      </CardBody>
    </Card>
  );
}
