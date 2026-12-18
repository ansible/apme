import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it, vi } from 'vitest';
import { ApmeApiProvider } from '../api/apmeApiAdapter';
import type { ProjectOperationState } from '../hooks/useProjectOperationState';
import { OperationPanel, type OperationPanelProps } from './OperationPanel';

const processingAi: ProjectOperationState = {
  operation_id: 'op-1',
  project_id: 'project-1',
  scan_id: 'scan-1',
  started_at: '2026-12-11T00:00:00Z',
  scan_type: 'remediate',
  status: 'applying',
  progress: [],
  ai_triage_candidates: [
    { rule_id: 'L001', message: 'Finding', file: 'a.yml' },
  ],
};

const actions = {
  onApprove: vi.fn(),
  onCancel: vi.fn(),
  onCreatePR: vi.fn(),
  onDismiss: vi.fn(),
} satisfies Omit<OperationPanelProps, 'state'>;

it('shows each phase and advances scan progress without the log', () => {
  const state: ProjectOperationState = {
    ...processingAi,
    scan_type: 'check',
    status: 'queued',
    ai_triage_candidates: undefined,
  };
  const { rerender } = render(
    <OperationPanel state={state} {...actions} wizardNavigation />,
  );
  const scanStep = screen.getByRole('button', { name: 'Scan, current' });
  expect(scanStep).toHaveAttribute('aria-current', 'step');
  expect(within(scanStep).getByText(/^1$/)).toBeVisible();
  expect(
    screen.getByRole('heading', { name: 'Starting operation...' }),
  ).toBeVisible();
  rerender(
    <OperationPanel
      state={{ ...state, status: 'cloning' }}
      {...actions}
      wizardNavigation
    />,
  );
  const bar = screen.getByRole('progressbar', {
    name: 'Cloning repository...',
  });
  expect(bar).not.toHaveAttribute('aria-valuenow');
  const firstValidator = {
    phase: 'scan',
    message: 'Native validator complete',
    timestamp: state.started_at,
    progress: 0.25,
  };
  const preparing = { ...firstValidator, phase: 'tier1', progress: 0 };

  rerender(
    <OperationPanel
      state={{ ...state, status: 'scanning', progress: [preparing] }}
      {...actions}
      wizardNavigation
    />,
  );
  expect(bar).not.toHaveAttribute('aria-valuenow');

  rerender(
    <OperationPanel
      state={{ ...state, status: 'scanning', progress: [firstValidator] }}
      {...actions}
      wizardNavigation
    />,
  );
  expect(screen.getByRole('progressbar', { name: 'Checking...' })).toBe(bar);
  expect(bar).toHaveAttribute('aria-valuenow', '25');
  expect(screen.queryByText(firstValidator.message)).not.toBeInTheDocument();

  rerender(
    <OperationPanel
      state={{
        ...state,
        status: 'scanning',
        progress: [
          firstValidator,
          {
            ...firstValidator,
            message: 'Ansible validator complete',
            progress: 0.75,
          },
        ],
      }}
      {...actions}
      wizardNavigation
    />,
  );
  expect(bar).toHaveAttribute('aria-valuenow', '75');

  const finishedValidators = { ...firstValidator, progress: 1 };
  rerender(
    <OperationPanel
      state={{ ...state, status: 'scanning', progress: [finishedValidators] }}
      {...actions}
      wizardNavigation
    />,
  );
  expect(bar).not.toHaveAttribute('aria-valuenow');

  rerender(
    <OperationPanel
      state={{
        ...state,
        status: 'applying',
        progress: [
          finishedValidators,
          { ...preparing, phase: 'graph-tier1', message: 'Pass 4/5' },
        ],
      }}
      {...actions}
      wizardNavigation
    />,
  );
  expect(
    screen.getByRole('heading', { name: 'Applying approved fixes...' }),
  ).toBeVisible();
  expect(bar).not.toHaveAttribute('aria-valuenow');
});

it('shows AI processing during escalation and opens branch creation after applying fixes', () => {
  const { rerender } = render(
    <OperationPanel state={processingAi} {...actions} />,
  );
  expect(
    screen.getByRole('heading', { name: 'Processing AI review…' }),
  ).toBeVisible();

  const reviewingAi: ProjectOperationState = {
    ...processingAi,
    status: 'awaiting_approval',
    proposals: [
      { id: 'ai-1', rule_id: 'L001', file: 'a.yml', tier: 2, confidence: 1, source: 'ai' },
    ],
  };
  rerender(<OperationPanel state={reviewingAi} {...actions} />);
  rerender(<OperationPanel state={processingAi} {...actions} />);
  expect(
    screen.getByRole('heading', { name: 'Applying approved fixes...' }),
  ).toBeVisible();

  const completed: ProjectOperationState = {
    ...processingAi,
    status: 'completed',
    result: {
      total_violations: 1,
      fixable: 0,
      ai_proposed: 1,
      ai_declined: 0,
      ai_accepted: 1,
      manual_review: 0,
      remediated_count: 1,
      fixed_violations: [],
      patches: [],
    },
  };
  rerender(<OperationPanel state={completed} {...actions} />);
  expect(
    screen.getByRole('heading', { name: 'Commit 1 remediated change' }),
  ).toBeVisible();
  expect(
    screen.getByRole('button', { name: 'Commit & open PR' }),
  ).toBeVisible();
  expect(screen.queryByText('AI applied')).not.toBeInTheDocument();
});

it('keeps decisions in the footer and preserves the active draft when revisiting findings', async () => {
  const user = userEvent.setup();
  const finding = {
    rule_id: 'L001',
    message: 'Finding',
    file: 'a.yml',
    path: 'a.yml/tasks[0]',
  };
  const state: ProjectOperationState = {
    ...processingAi,
    status: 'assessed',
    findings: [
      finding,
      {
        ...finding,
        rule_id: 'L002',
        message: 'Another finding on the same task',
      },
    ],
  };
  const approve = vi.fn(async () => {});
  const { rerender } = render(
    <OperationPanel state={state} {...actions} wizardNavigation />,
  );
  const disclosure = screen.getByText('View all findings and remediations');
  expect(disclosure.closest('details')).not.toHaveAttribute('open');
  expect(
    screen.queryByRole('group', { name: 'Findings by location' }),
  ).not.toBeInTheDocument();
  await user.click(disclosure);
  expect(
    await screen.findByRole('button', { name: /Expand a\.yml/ }),
  ).toHaveAttribute('aria-expanded', 'false');

  rerender(
    <OperationPanel
      state={{
        ...state,
        status: 'awaiting_approval',
        proposals: ['rule-1', 'rule-2', 'rule-3'].map((id, index) => ({
          id,
          rule_id: `L00${index + 1}`,
          file: 'a.yml',
          path: `a.yml/tasks[${index < 2 ? 0 : 1}]`,
          tier: 1,
          confidence: 1,
          source: 'deterministic',
          diff_hunk: '@@ -1 +1 @@\n-old\n+new',
        })),
      }}
      {...actions}
      onApprove={approve}
      wizardNavigation
    />,
  );
  const footer = within(
    screen.getByRole('navigation', { name: 'Workflow actions' }),
  );
  expect(footer.getByRole('button', { name: 'Next' })).toBeDisabled();
  expect(footer.getByRole('button', { name: 'Cancel' })).toBeVisible();
  expect(footer.queryByText(/still undecided/)).not.toBeInTheDocument();
  const location = within(
    screen.getByRole('radiogroup', { name: 'Decision for a.yml/tasks[0]' }),
  );
  await user.click(
    screen.getByRole('button', { name: 'Expand a.yml/tasks[0]' }),
  );
  const proposals = within(
    screen.getByRole('group', { name: 'Rule-based fix proposals' }),
  );
  expect(proposals.getByText('Finding', { exact: true })).toBeVisible();
  expect(proposals.getByText('Another finding on the same task')).toBeVisible();
  await user.click(location.getByRole('radio', { name: 'Accept' }));
  expect(footer.getByRole('button', { name: 'Next' })).toBeDisabled();
  await user.click(
    footer.getByRole('button', { name: 'Decline remaining (1)' }),
  );
  expect(footer.getByRole('button', { name: 'Next' })).toBeEnabled();

  await user.click(footer.getByRole('button', { name: 'Back' }));
  expect(screen.getByRole('region', { name: 'Review findings' })).toBeVisible();
  expect(
    footer.queryByRole('button', { name: /Accept remaining/ }),
  ).not.toBeInTheDocument();
  await user.click(footer.getByRole('button', { name: 'Next' }));
  expect(approve).not.toHaveBeenCalled();
  await user.click(footer.getByRole('button', { name: 'Next' }));
  expect(approve).toHaveBeenCalledExactlyOnceWith(['rule-1', 'rule-2']);
});

it('returns to the live step when the operation fails while browsing a past step', async () => {
  const user = userEvent.setup();
  const finding = {
    rule_id: 'L001',
    message: 'Finding',
    file: 'a.yml',
    path: 'a.yml/tasks[0]',
  };
  const state: ProjectOperationState = {
    ...processingAi,
    status: 'assessed',
    findings: [finding],
  };
  const { rerender } = render(
    <OperationPanel state={state} {...actions} wizardNavigation />,
  );
  rerender(
    <OperationPanel
      state={{
        ...state,
        status: 'awaiting_approval',
        findings: undefined,
        proposals: [
          {
            id: 'rule-1',
            rule_id: 'L001',
            file: 'a.yml',
            path: 'a.yml/tasks[0]',
            tier: 1,
            confidence: 1,
            source: 'deterministic',
            diff_hunk: '@@ -1 +1 @@\n-old\n+new',
          },
        ],
      }}
      {...actions}
      wizardNavigation
    />,
  );
  const footer = within(
    screen.getByRole('navigation', { name: 'Workflow actions' }),
  );
  await user.click(footer.getByRole('button', { name: 'Back' }));
  expect(screen.getByRole('region', { name: 'Review findings' })).toBeVisible();
  expect(
    screen.queryByRole('heading', { name: 'Operation Failed' }),
  ).not.toBeInTheDocument();

  rerender(
    <OperationPanel
      state={{ ...state, status: 'failed', error: 'Scan failed' }}
      {...actions}
      wizardNavigation
    />,
  );
  expect(
    screen.queryByRole('region', { name: 'Review findings' }),
  ).not.toBeInTheDocument();
  expect(screen.getByRole('heading', { name: 'Operation Failed' })).toBeVisible();
  expect(screen.getByText('Scan failed')).toBeVisible();
});

it('loads the current run for a read-only review before pushing', async () => {
  const user = userEvent.setup();
  const state: ProjectOperationState = {
    ...processingAi,
    status: 'completed',
    result: {
      total_violations: 1,
      fixable: 1,
      ai_proposed: 0,
      ai_declined: 0,
      ai_accepted: 0,
      manual_review: 0,
      remediated_count: 1,
      fixed_violations: [],
      patches: [],
    },
  };
  const fetch = vi.fn(async () =>
    Response.json({
      project_id: state.project_id,
      violations: [
        {
          id: 1,
          rule_id: 'L001',
          level: 'high',
          message: 'Saved finding',
          file: 'play.yml',
          path: 'play.yml/tasks/0',
        },
        {
          id: 2,
          rule_id: 'L002',
          level: 'low',
          message: 'Another saved finding',
          file: 'play.yml',
          path: 'play.yml/tasks/0',
        },
      ],
      proposals: [
        {
          id: 3,
          proposal_id: 'patch-1',
          rule_id: 'L001',
          rule_ids: ['L001', 'L002', 'L003'],
          file: 'play.yml',
          path: 'play.yml/tasks/0',
          source: 'deterministic',
          tier: 1,
        },
      ],
      patches: [{ id: 1, file: 'play.yml', diff: '@@ -1 +1 @@\n-old\n+new' }],
    }),
  );
  render(
    <ApmeApiProvider adapter={{ fetch, apiBase: '/api/v1' }}>
      <OperationPanel state={state} {...actions} wizardNavigation />
    </ApmeApiProvider>,
  );
  expect(fetch).not.toHaveBeenCalled();
  const footer = within(
    screen.getByRole('navigation', { name: 'Workflow actions' }),
  );
  expect(
    footer.queryByText(/Continue without pushing/),
  ).not.toBeInTheDocument();
  expect(
    footer.getByRole('button', { name: 'Cancel' }),
  ).toBeVisible();
  await user.click(screen.getByText('View all findings and remediations'));
  expect(
    await screen.findByRole('group', { name: 'Applied changes' }),
  ).toBeVisible();
  expect(
    screen.getByRole('group', { name: 'Findings by location' }),
  ).toBeVisible();
  const proposals = within(
    screen.getByRole('group', { name: 'Reviewed proposals' }),
  );
  await user.click(
    proposals.getByRole('button', { name: 'Expand play.yml/tasks/0' }),
  );
  expect(proposals.getByText('Saved finding', { exact: true })).toBeVisible();
  expect(proposals.getByText('Another saved finding')).toBeVisible();
  expect(proposals.getByText('L003')).toBeVisible();
  expect(fetch).toHaveBeenCalledExactlyOnceWith(
    `/api/v1/activity/${state.scan_id}`,
    expect.anything(),
  );
  expect(
    screen.getByRole('button', { name: 'Commit & open PR' }),
  ).toBeEnabled();
});
