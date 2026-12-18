/**
 * Derive Scan → Remediate workflow stepper position (ADR-064 + ADR-062 Option C).
 *
 * Non-AI (EAP) path — simplified per AAP-88780:
 *   Scan → Review findings → Apply findings → Create branch → Commit
 *
 * AI path:
 *   Scan → Review findings → Rule-based fix proposals → Rule-based fix applied
 *     → AI escalation → AI proposals → Create branch → Commit
 */

import type { ProjectOperationState } from '../hooks/useProjectOperationState';
import { isAiRemediationProposal } from './proposalTier';

export type WorkflowStepId =
  | 'scan'
  | 'findings'
  | 'apply_findings'
  | 'tier1_proposals'
  | 'tier1_applied'
  | 'ai_escalation'
  | 'ai_proposals'
  | 'commit'
  | 'complete';

export interface WorkflowStepDef {
  id: WorkflowStepId;
  label: string;
}

/** Latched milestones so brief status gaps still advance the tracker. */
export interface WorkflowLatch {
  pastFindings: boolean;
  pastTier1Review: boolean;
  pastTier1Applied: boolean;
  /** Gate 1 had no tier1 proposals — engine skips straight to AI triage. */
  tier1GateSkipped: boolean;
  pastAiEscalation: boolean;
  /** Gate 2 review screen was reached (awaiting_approval with AI proposals). */
  seenGate2Review: boolean;
}

export function emptyWorkflowLatch(): WorkflowLatch {
  return {
    pastFindings: false,
    pastTier1Review: false,
    pastTier1Applied: false,
    tier1GateSkipped: false,
    pastAiEscalation: false,
    seenGate2Review: false,
  };
}

export interface WorkflowStepDefOptions {
  /** Omit tier1 steps when Gate 1 never ran (AI-only findings). */
  skipTier1?: boolean;
}

export function workflowStepDefs(
  includeAi: boolean,
  options: WorkflowStepDefOptions = {},
): WorkflowStepDef[] {
  const steps: WorkflowStepDef[] = [
    { id: 'scan', label: 'Scan' },
    { id: 'findings', label: 'Review findings' },
  ];
  if (includeAi) {
    if (!options.skipTier1) {
      steps.push(
        { id: 'tier1_proposals', label: 'Rule-based fix proposals' },
        { id: 'tier1_applied', label: 'Rule-based fix applied' },
      );
    }
    steps.push(
      { id: 'ai_escalation', label: 'AI escalation' },
      { id: 'ai_proposals', label: 'AI proposals' },
    );
  } else {
    steps.push({ id: 'apply_findings', label: 'Apply findings' });
  }
  steps.push(
    { id: 'commit', label: 'Create branch' },
    { id: 'complete', label: 'Commit' },
  );
  return steps;
}

/** Whether the tracker should show AI steps for this operation. */
export function shouldIncludeAiSteps(
  enableAi: boolean,
  state: ProjectOperationState | null,
): boolean {
  if (enableAi) return true;
  if (!state) return false;
  if ((state.result?.ai_proposed ?? 0) > 0) return true;
  if ((state.result?.ai_accepted ?? 0) > 0) return true;
  if (state.status === 'awaiting_ai_triage' || state.ai_triage_candidates != null) {
    return true;
  }
  return isAiGate(state);
}

/** True when the operation applied changes that still need a commit/PR decision. */
export function needsCommitStep(state: ProjectOperationState): boolean {
  if (state.pr_url) return false;
  const remediated = state.result?.remediated_count;
  // Proposal diffs can remain in the response even when the user accepted no
  // fixes. When the applied count is present, it is authoritative for shipping.
  if (remediated !== undefined) return remediated > 0;
  const patches = state.result?.patches?.length ?? 0;
  return patches > 0;
}

function isTerminalSuccess(status: string): boolean {
  return status === 'completed' || status === 'submitting_pr' || status === 'pr_submitted';
}

function isAiGate(state: ProjectOperationState): boolean {
  const proposals = state.proposals ?? [];
  if (proposals.length === 0) return false;
  if (proposals.some((p) => isAiRemediationProposal(p))) return true;
  // Gate 2 may bundle post-AI deterministic cleanup at tier=2.
  return proposals.some((p) => (p.tier ?? 0) >= 2);
}

/** Advance latch from the latest operation state. */
export function updateWorkflowLatch(
  latch: WorkflowLatch,
  state: ProjectOperationState,
  includeAi: boolean,
): WorkflowLatch {
  const next = { ...latch };
  const status = state.status;
  const aiGate = isAiGate(state);

  if (status === 'assessed') {
    next.pastFindings = true;
  }

  if (status === 'awaiting_ai_triage') {
    next.pastFindings = true;
    next.pastAiEscalation = true;
    if (next.pastTier1Review && !next.tier1GateSkipped) {
      next.pastTier1Applied = true;
    }
  }

  if (status === 'awaiting_approval') {
    next.pastFindings = true;
    if (aiGate) {
      if (next.pastTier1Review && !next.tier1GateSkipped) {
        next.pastTier1Applied = true;
      }
      next.pastAiEscalation = true;
      next.seenGate2Review = true;
    } else {
      next.pastTier1Review = true;
      next.tier1GateSkipped = false;
    }
  }

  if (status === 'applying') {
    next.pastFindings = true;
    // A resumed operation can arrive after an AI gate without showing it first.
    if (includeAi && (aiGate || state.ai_triage_candidates != null)) {
      next.pastAiEscalation = true;
      next.seenGate2Review ||= aiGate;
    }
    if (!next.seenGate2Review && !next.pastAiEscalation) {
      if (next.pastTier1Review) {
        next.pastTier1Applied = true;
      } else {
        next.tier1GateSkipped = true;
      }
    }
  }

  if (isTerminalSuccess(status)) {
    next.pastFindings = true;
    next.pastTier1Review = true;
    next.pastTier1Applied = true;
    if (includeAi) {
      const aiProposed = state.result?.ai_proposed ?? 0;
      const aiAccepted = state.result?.ai_accepted ?? 0;
      const aiDeclined = state.result?.ai_declined ?? 0;
      const hadTriage = state.ai_triage_candidates != null;
      if (next.pastAiEscalation || hadTriage || aiProposed > 0 || aiAccepted > 0) {
        next.pastAiEscalation = true;
      }
      if (
        next.seenGate2Review ||
        aiProposed > 0 ||
        aiAccepted > 0 ||
        aiDeclined > 0
      ) {
        next.seenGate2Review = true;
      }
    }
  }

  if (status === 'failed' || status === 'expired') {
    // Keep whatever we already latched; do not invent later milestones.
    if (status === 'failed' && !next.pastFindings && state.findings?.length) {
      next.pastFindings = true;
    }
  }

  return next;
}

/** Last meaningful step from latch (for failed / expired). */
function stepFromLatch(latch: WorkflowLatch, includeAi: boolean): WorkflowStepId {
  if (includeAi && latch.seenGate2Review) return 'ai_proposals';
  if (includeAi && latch.pastAiEscalation) return 'ai_escalation';
  if (latch.pastTier1Applied) return includeAi ? 'tier1_applied' : 'apply_findings';
  if (latch.pastTier1Review) return includeAi ? 'tier1_proposals' : 'apply_findings';
  if (latch.pastFindings) return 'findings';
  return 'scan';
}

export interface WorkflowStepOptions {
  /**
   * User finished or skipped the Commit step (or PR already exists).
   * When false and patches remain, ``completed`` lands on Commit.
   */
  commitFinished?: boolean;
}

/** Resolve which step is current (info / isCurrent). */
export function resolveCurrentWorkflowStep(
  state: ProjectOperationState,
  includeAi: boolean,
  latch: WorkflowLatch,
  options: WorkflowStepOptions = {},
): WorkflowStepId {
  const status = state.status;
  const commitFinished = options.commitFinished === true || Boolean(state.pr_url);

  if (status === 'pr_submitted') {
    return 'complete';
  }

  if (status === 'submitting_pr') {
    return 'commit';
  }

  if (status === 'completed') {
    if (!commitFinished && needsCommitStep(state)) {
      return 'commit';
    }
    return 'complete';
  }

  if (status === 'failed' || status === 'expired' || status === 'cancelled') {
    return stepFromLatch(latch, includeAi);
  }

  if (status === 'assessed') {
    return 'findings';
  }

  if (status === 'awaiting_ai_triage') {
    return 'ai_escalation';
  }

  if (status === 'awaiting_approval') {
    if (isAiGate(state)) return 'ai_proposals';
    return includeAi ? 'tier1_proposals' : 'apply_findings';
  }

  if (status === 'applying') {
    if (includeAi && (latch.seenGate2Review || isAiGate(state))) {
      return 'ai_proposals';
    }
    if (includeAi && latch.pastAiEscalation) {
      return 'ai_escalation';
    }
    return includeAi ? 'tier1_applied' : 'apply_findings';
  }

  // queued | cloning | scanning
  if (latch.pastFindings) {
    if (includeAi && latch.pastAiEscalation) {
      return 'ai_escalation';
    }
    if (latch.pastTier1Applied) {
      return includeAi ? 'tier1_applied' : 'apply_findings';
    }
    if (latch.pastTier1Review) {
      return includeAi ? 'tier1_applied' : 'apply_findings';
    }
    return includeAi ? 'tier1_proposals' : 'apply_findings';
  }

  return 'scan';
}

export type StepVisualVariant = 'success' | 'info' | 'pending' | 'danger';

export function stepVisualState(
  stepId: WorkflowStepId,
  currentId: WorkflowStepId,
  defs: WorkflowStepDef[],
  status: string,
): { variant: StepVisualVariant; isCurrent: boolean } {
  const idx = defs.findIndex((d) => d.id === stepId);
  const cur = defs.findIndex((d) => d.id === currentId);
  const failed = status === 'failed' || status === 'expired';

  if (idx < 0 || cur < 0) {
    return { variant: 'pending', isCurrent: false };
  }
  if (idx < cur) {
    return { variant: 'success', isCurrent: false };
  }
  if (idx === cur) {
    if (failed) {
      return { variant: 'danger', isCurrent: true };
    }
    if (currentId === 'complete' && !failed) {
      return { variant: 'success', isCurrent: true };
    }
    return { variant: 'info', isCurrent: true };
  }
  return { variant: 'pending', isCurrent: false };
}
