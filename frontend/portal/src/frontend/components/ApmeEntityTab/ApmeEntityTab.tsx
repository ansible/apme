/*
 * Copyright Red Hat
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

import {
  useCallback,
  useEffect,
  useMemo,
  useState,
  type ComponentProps,
  type FC,
} from "react";
import { configApiRef, useApi, useApiHolder } from "@backstage/core-plugin-api";
import { scmAuthApiRef } from "@backstage/integration-react";
import { Progress, ResponseErrorPanel } from "@backstage/core-components";
import { makeStyles } from "@material-ui/core";
import { Button, Card, CardBody, Flex, FlexItem } from "@patternfly/react-core";
import "@patternfly/react-core/dist/styles/base.css";
import {
  ApmeApiProvider,
  CheckOptionsForm,
  fetchProjectOperationState,
  LIVE_OPERATION_STATUSES,
  needsCommitStep,
  ProjectWorkflowPanel,
  useApmeApi,
  useProjectWorkflow,
  type ProjectWorkflowController,
} from "@apme/ui-workflow";
import { healthScoreColor } from "@apme/ui-workflow/colors";
import { apmeApiRef } from "../../api";
import { useApmeAiEnabled } from "../../hooks/useApmeEnabled";
import { useApmeWorkflowAiModel } from "../../hooks/useApmeWorkflowAiModel";
import { useResolveApmeProject } from "../../hooks/useResolveApmeProject";
import { useProjectSummary } from "../../hooks/useProjectSummary";
import { useSyncPatternFlyTheme } from "../../hooks/useSyncPatternFlyTheme";
import { resolveDefaultAnsibleVersionForScan } from "../../utils/resolveDefaultAnsibleVersionForScan";
import { resolveRepositoryScanScmToken } from "../../utils/resolveScanScmToken";

/** Until @apme/ui-workflow types include showCollections (ansible/apme#622). */
type PortalCheckOptionsFormProps = ComponentProps<typeof CheckOptionsForm> & {
  showCollections?: boolean;
};
const PortalCheckOptionsForm =
  CheckOptionsForm as FC<PortalCheckOptionsFormProps>;
import { resolvePostPushDevSpacesUrl } from "../../utils/resolvePostPushDevSpacesUrl";
import { ApmeUnavailable } from "../ApmeUnavailable";
import { EditInDevSpacesButton } from "../EditInDevSpacesButton";
import { PreviewLabelRow } from "../PreviewChip";

const useWorkflowStyles = makeStyles((theme) => ({
  workflow: {
    "& .apme-operation-wizard .apme-workflow-footer": {
      backgroundColor: theme.palette.background.paper,
      backgroundImage: "none",
      borderColor: theme.palette.divider,
      boxShadow: "none",
    },
    "& .apme-operation-wizard .apme-workflow-review-card": {
      backgroundColor: theme.palette.background.paper,
      border: `1px solid ${theme.palette.divider}`,
      borderRadius: theme.shape.borderRadius,
    },
    "& .apme-operation-wizard .apme-workflow-review-content": {
      paddingInline: theme.spacing(2),
    },
    "& .apme-operation-wizard .apme-review-inventory-box": {
      backgroundColor: theme.palette.background.default,
    },
    "& .apme-progress-track": {
      backgroundColor: theme.palette.action.selected,
    },
    "& .apme-progress-fill, & .apme-progress-activity": {
      backgroundColor: theme.palette.primary.main,
    },
  },
}));

export interface ApmeEntityTabProps {
  /** Reserved — fleet drill-down targets Quality activity, not this tab. */
  initialRuleFilter?: string;
  initialCategoryFilter?: string;
}

/**
 * Portal host chrome: Overview (idle) vs Session (live op).
 * Findings / history live on Quality activity; this tab starts scans.
 * ``ProjectWorkflowPanel`` is session-only — mounting it when detached shows a
 * permanent "Starting scan…" spinner (native SPA only mounts it when
 * ``sessionTabVisible``).
 */
function WorkflowBody({ projectId }: Readonly<{ projectId: string }>) {
  const classes = useWorkflowStyles();
  const apmeApi = useApi(apmeApiRef);
  const workflowApi = useApmeApi();
  const configApi = useApi(configApiRef);
  const portalAiEnabled = useApmeAiEnabled();
  const [ansibleVersion, setAnsibleVersion] = useState("");
  const [collections, setCollections] = useState("");
  const [enableAi, setEnableAi] = useState(portalAiEnabled);
  const [autoApplyTier1, setAutoApplyTier1] = useState(false);
  const [starting, setStarting] = useState(false);
  const [canResume, setCanResume] = useState(false);
  /** Remediation branch captured from the last successful createPR/push. */
  const [pushedBranchName, setPushedBranchName] = useState<string | null>(null);

  useEffect(() => {
    setEnableAi(portalAiEnabled);
    if (!portalAiEnabled) {
      setAutoApplyTier1(false);
    }
  }, [portalAiEnabled]);

  // Prefill from Quality settings / project scan-target (US-004).
  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const version = await resolveDefaultAnsibleVersionForScan(
          apmeApi,
          projectId,
        );
        if (!cancelled) {
          setAnsibleVersion(version);
        }
      } catch {
        // Silently fail - default version will be used
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [apmeApi, projectId]);

  const getAiModel = useApmeWorkflowAiModel();

  const workflow = useProjectWorkflow(projectId, {
    checkOptions: {
      ansibleVersion,
      collections,
      enableAi: portalAiEnabled && enableAi,
      autoApplyTier1: portalAiEnabled && autoApplyTier1,
    },
    getAiModel,
  });

  const {
    sessionTabVisible,
    isRunning,
    startScan,
    cancel,
    dismiss,
    resumeSession,
  } = workflow;

  useEffect(() => {
    setCanResume(false);
    if (sessionTabVisible) return undefined;

    const controller = new AbortController();
    void fetchProjectOperationState(projectId, workflowApi, controller.signal)
      .then((operation) => {
        if (!controller.signal.aborted && operation) {
          setCanResume(
            LIVE_OPERATION_STATUSES.has(operation.status) ||
              (operation.status === "completed" && needsCommitStep(operation)),
          );
        }
      })
      .catch(() => {
        // A failed resume lookup should leave the scan form usable.
      });
    return () => controller.abort();
  }, [projectId, sessionTabVisible, workflowApi]);

  const createPRWithCapture = useCallback(
    async (options?: Parameters<ProjectWorkflowController["createPR"]>[0]) => {
      const result = await workflow.createPR(options);
      if (result.branch_name) {
        setPushedBranchName(result.branch_name);
      }
      return result;
    },
    [workflow],
  );

  const handleStartScan = useCallback(async () => {
    setPushedBranchName(null);
    setStarting(true);
    try {
      await startScan();
    } finally {
      setStarting(false);
    }
  }, [startScan]);

  const workflowForPanel = useMemo(
    (): ProjectWorkflowController => ({
      ...workflow,
      createPR: createPRWithCapture,
      dismiss: () => {
        setPushedBranchName(null);
        dismiss();
      },
    }),
    [workflow, createPRWithCapture, dismiss],
  );

  useEffect(() => {
    if (!sessionTabVisible) {
      setPushedBranchName(null);
    }
  }, [sessionTabVisible]);

  const { project, error: loadError } = useProjectSummary(
    apmeApi,
    projectId,
    sessionTabVisible,
  );

  const devSpacesUrl = resolvePostPushDevSpacesUrl({
    sessionVisible: sessionTabVisible,
    devSpacesBaseUrl: configApi.getOptionalString("ansible.devSpaces.baseUrl"),
    repoUrl: project?.repo_url,
    pushedBranchName,
    prUrl: workflow.opState?.pr_url,
    operationStatus: workflow.opState?.status,
  });

  const hostShipActions = devSpacesUrl ? (
    <EditInDevSpacesButton url={devSpacesUrl} />
  ) : undefined;

  if (sessionTabVisible) {
    return (
      <div className={classes.workflow}>
        <ProjectWorkflowPanel
          workflow={workflowForPanel}
          enableAi={portalAiEnabled && enableAi}
          feedbackEnabled={false}
          hostShipActions={hostShipActions}
          wizardNavigation
        />
      </div>
    );
  }

  if (loadError) {
    return <ResponseErrorPanel error={loadError} />;
  }
  if (!project) {
    return <Progress />;
  }

  return (
    <Card>
      <CardBody>
        <Flex direction={{ default: "column" }} gap={{ default: "gapMd" }}>
          <PreviewLabelRow />
          <FlexItem>
            <div style={{ fontSize: 18, fontWeight: 600 }}>{project.name}</div>
            <div style={{ opacity: 0.7, marginTop: 4 }}>
              {project.repo_url} ({project.branch})
            </div>
          </FlexItem>
          <Flex gap={{ default: "gapLg" }}>
            <FlexItem>
              <div
                style={{
                  fontSize: 28,
                  fontWeight: 700,
                  color:
                    typeof project.health_score === "number"
                      ? healthScoreColor(project.health_score)
                      : undefined,
                }}
              >
                {project.health_score ?? "—"}
              </div>
              <div style={{ opacity: 0.7 }}>Health</div>
            </FlexItem>
            <FlexItem>
              <div style={{ fontSize: 28, fontWeight: 700 }}>
                {project.total_violations ?? 0}
              </div>
              <div style={{ opacity: 0.7 }}>Violations</div>
            </FlexItem>
            <FlexItem>
              <div style={{ fontSize: 28, fontWeight: 700 }}>
                {project.scan_count ?? 0}
              </div>
              <div style={{ opacity: 0.7 }}>Scans</div>
            </FlexItem>
          </Flex>
          <FlexItem>
            <PortalCheckOptionsForm
              ansibleVersion={ansibleVersion}
              onAnsibleVersionChange={setAnsibleVersion}
              collections={collections}
              onCollectionsChange={setCollections}
              enableAi={portalAiEnabled && enableAi}
              onEnableAiChange={(checked) => {
                if (portalAiEnabled) setEnableAi(checked);
              }}
              autoApplyTier1={autoApplyTier1}
              onAutoApplyTier1Change={setAutoApplyTier1}
              showCollections={false}
              showAiOptions={portalAiEnabled}
              idPrefix="portal-quality"
            />
            {!portalAiEnabled && (
              <div style={{ opacity: 0.6, fontSize: 13, marginTop: 8 }}>
                AI is disabled in Quality settings.
              </div>
            )}
          </FlexItem>
          <Flex gap={{ default: "gapSm" }}>
            <Button
              variant="primary"
              isDisabled={starting || isRunning}
              onClick={() => {
                void handleStartScan();
              }}
            >
              Scan
            </Button>
            {canResume && (
              <Button
                variant="secondary"
                isDisabled={starting}
                onClick={resumeSession}
              >
                Resume workflow
              </Button>
            )}
            {isRunning ? (
              <Button variant="link" onClick={() => void cancel()}>
                Cancel
              </Button>
            ) : null}
          </Flex>
        </Flex>
      </CardBody>
    </Card>
  );
}

/**
 * Thin entity Quality tab: resolve/register APME project, mount shared
 * `@apme/ui-workflow` (ADR-056: Gateway owns SCM push; no file bundles).
 */
export const ApmeEntityTab = (_props: ApmeEntityTabProps) => {
  // The hook sets both the PatternFly class and BUI's root theme mode.
  useSyncPatternFlyTheme();

  const apiHolder = useApiHolder();
  const apmeApi = useApi(apmeApiRef);
  const scmAuthApi = apiHolder.get(scmAuthApiRef);
  const {
    adapter,
    projectId,
    repoUrl,
    branch,
    manualRegistration,
    hasScmToken,
    error,
    unavailable,
  } = useResolveApmeProject();

  const portalAdapter = useMemo(() => {
    if (!adapter || !repoUrl || !manualRegistration || hasScmToken) {
      return adapter;
    }
    return {
      ...adapter,
      fetch: async (input: RequestInfo | URL, init?: RequestInit) => {
        const target =
          typeof input === "string"
            ? input
            : input instanceof URL
              ? input.toString()
              : input.url;
        const path = new URL(target, "http://localhost").pathname;
        if (
          (init?.method ?? "GET").toUpperCase() === "POST" &&
          path.endsWith("/operation")
        ) {
          const token = await resolveRepositoryScanScmToken(
            repoUrl,
            branch,
            apmeApi,
            scmAuthApi,
          );
          if (token) {
            const headers = new Headers(init?.headers);
            headers.set("X-SCM-Token", token);
            return adapter.fetch(input, { ...init, headers });
          }
        }
        return adapter.fetch(input, init);
      },
    };
  }, [
    adapter,
    apmeApi,
    scmAuthApi,
    repoUrl,
    branch,
    manualRegistration,
    hasScmToken,
  ]);

  if (unavailable) {
    return <ApmeUnavailable />;
  }
  if (error) {
    return <ResponseErrorPanel error={error} />;
  }
  if (!portalAdapter || !projectId) {
    return <Progress />;
  }

  return (
    <ApmeApiProvider adapter={portalAdapter}>
      <WorkflowBody key={projectId} projectId={projectId} />
    </ApmeApiProvider>
  );
};
