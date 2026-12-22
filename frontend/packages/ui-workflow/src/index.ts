/**
 * @apme/ui-workflow — shared scan → pause → choose → remediate UI.
 * Hosts: personal RHDH Local and Portal, using BUI presentation.
 * Hosts supply navigation callbacks and BUI React/Router peers.
 */

/* Inventory cards, review shell, proposals, diffs — required by Portal host.
 * Copied to dist/styles on pack so this relative import resolves for consumers. */
import './styles/workflow.css';

export {
  ApmeApiProvider,
  apmeApiUrl,
  apmeWsUrl,
  apmeSseUrl,
  createDefaultApmeApiAdapter,
  getApmeApiAdapter,
  setApmeApiAdapter,
  useApmeApi,
  type ApmeApiAdapter,
  type ApmeFetch,
} from './api/apmeApiAdapter';

export { parseSseChunk, readSseStream, type SseEvent } from './api/sseFetch';
export {
  createApmeUiWorkflowAdapter,
  type ApmeWorkflowDiscoveryApi,
  type ApmeWorkflowFetchApi,
} from './api/createApmeUiWorkflowAdapter';

export { listAiModels, type AiModelInfo } from './api/listAiModels';

export {
  useProjectWorkflow,
  type ProjectWorkflowCheckOptions,
  type ProjectWorkflowController,
  type UseProjectWorkflowOptions,
} from './useProjectWorkflow';

export {
  ProjectWorkflowPanel,
  type ProjectWorkflowPanelProps,
} from './ProjectWorkflowPanel';

export {
  OperationPanel,
  type OperationPanelProps,
} from './components/OperationPanel';
export { CheckOptionsForm } from './components/CheckOptionsForm';
export {
  AssessFindingsPanel,
  type AssessFindingsPanelProps,
} from './components/AssessFindingsPanel';
export { AiEscalationPanel } from './components/AiEscalationPanel';
export { ProposalReviewPanel } from './components/ProposalReviewPanel';
export { OperationProgressPanel } from './components/OperationProgressPanel';
export { Tier1ResultsPanel } from './components/Tier1ResultsPanel';
export { OperationResultCard } from './components/OperationResultCard';

export {
  LIVE_OPERATION_STATUSES,
  fetchProjectOperationState,
  useProjectOperationState,
  type ProjectOperationState,
  type AssessFinding,
  type ProgressEntry,
  type Proposal,
  type OperationResultData,
} from './hooks/useProjectOperationState';

export {
  useProjectOperationActions,
  SessionExpiredError,
  WorkingSetConflictError,
} from './hooks/useProjectOperationActions';

export {
  useSessionStream,
  getPersistedSession,
  type Patch,
  type SessionResult,
  type Tier1Result,
  type PersistedSession,
} from './hooks/useSessionStream';

export type {
  OperationStatus,
  OperationProgress,
  OperationProposal,
  OperationResult,
} from './types/operation';

export { AI_MODEL_STORAGE_KEY } from './shared/constants';
export {
  collectionInclusion,
  collectionRepositoryLabel,
} from './shared/dependencyLabels';
export { RuleId } from './shared/RuleId';
export { FeedbackModal, type FeedbackPayload } from './shared/FeedbackModal';
export {
  severityClass,
  severityLabel,
  severityOrder,
  SEVERITY_LABELS,
  SEVERITY_ORDER,
  SEVERITY_INT_OPTIONS,
  SEVERITY_INT_TO_API,
  healthColor,
  healthLabelColor,
  bareRuleId,
  ruleSource,
  scopeLabel,
} from './shared/severity';

export {
  DiffView,
  textsFromUnifiedDiff,
  CurrentYamlView,
} from './components/DiffView';

export { toPrFilesDiffUrl } from './utils/prDiffUrl';
export { needsCommitStep } from './remediation/workflowSteps';
export {
  violationToFinding,
  type FindingSource,
} from './shared/violationToFinding';
