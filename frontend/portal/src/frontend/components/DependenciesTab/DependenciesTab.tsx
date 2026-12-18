/*
 * Copyright Red Hat
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 */

import {
  lazy,
  Suspense,
  useCallback,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
} from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import {
  Box,
  Button,
  CircularProgress,
  Tooltip,
  Typography,
  makeStyles,
  useTheme,
} from "@material-ui/core";
import CheckCircleOutlineIcon from "@material-ui/icons/CheckCircleOutline";
import HelpOutlineIcon from "@material-ui/icons/HelpOutline";
import RefreshIcon from "@material-ui/icons/Refresh";
import { useRouteRef } from "@backstage/frontend-plugin-api";
import { licenseStatusColor } from "@apme/ui-workflow/colors";
import { collectionRepositoryLabel } from "@apme/ui-workflow";
import { useApi } from "@backstage/core-plugin-api";
import { catalogApiRef } from "@backstage/plugin-catalog-react";
import { useAsync } from "react-use";
import type { EntityContributionContext } from "@ansible/portal-extension-api/alpha";
import type { ProjectDependencies } from "../../../common/types";
import { apmeEeBuilderRouteRef } from "../../routes";
import { useApmeProjectContext } from "../../hooks/useApmeProjectContext";
import { ApmeUnavailable } from "../ApmeUnavailable";
import {
  ApmeOutlinedTableCard,
  useApmeOutlinedTableStyles,
} from "../ApmeOutlinedTable";
import {
  APME_GATEWAY_UNAVAILABLE_MESSAGE,
  isApmeConnectionError,
} from "../../utils/apmeConnectionError";
import {
  collectionViolationCount,
  pythonPackageViolationCount,
  violationsForCollection,
  violationsForPythonPackage,
} from "../../utils/violationAnalytics";
import { useViolationAcknowledge } from "../../hooks/useViolationAcknowledge";
import { useApmeColorTokens } from "../../hooks/useApmeColorTokens";
import { ViolationDetailModal } from "../ViolationDetailModal";
import { CollectionInclusion } from "../CollectionInclusion";

const DependencyDiagram = lazy(() =>
  import("@apme/ui-workflow/graph").then((module) => ({
    default: module.DependencyDiagram,
  })),
);

function LicenseCell({
  license,
  licenseStatus,
}: {
  license?: string;
  licenseStatus?: string;
}) {
  const label = license || "Not recorded";
  const color = licenseStatusColor(licenseStatus);
  return (
    <td>
      {color ? (
        <span
          style={{ color, fontWeight: 600 }}
          title="This dependency is not open source. Review its license with legal before use."
        >
          {label}
        </span>
      ) : (
        label
      )}
    </td>
  );
}

function activateOnKey(e: KeyboardEvent, action: () => void): void {
  if (e.key === "Enter" || e.key === " ") {
    e.preventDefault();
    action();
  }
}

const useStyles = makeStyles((theme) => ({
  root: {
    padding: "24px 0",
    colorScheme: theme.palette.type,
  },
  sectionTitle: {
    fontSize: 14,
    fontWeight: 600,
    marginBottom: 12,
    marginTop: 8,
  },
  sectionCard: {
    marginBottom: 24,
  },
  noData: {
    display: "flex",
    alignItems: "center",
    justifyContent: "center",
    padding: 40,
    color: theme.palette.text.secondary,
    fontSize: 14,
    gap: 8,
  },
}));

type ModalTarget = {
  title: string;
  subtitle?: string;
  violations: ReturnType<typeof violationsForCollection>;
} | null;

const EE_BUILDER_TEMPLATE =
  "ansible-execution-environment-builder-start-from-scratch";

/** PEP 503 normalized distribution name (e.g. "Ansible_Core" -> "ansible-core"). */
function normalizePythonDistName(name: string): string {
  return name.toLowerCase().replace(/[-_.]+/g, "-");
}

/** Packages to pin in the wizard. ansible-core is excluded because the base
 * image supplies the Ansible runtime; pinning the scanner's copy would
 * override the runtime selected in the wizard's base-image step. */
function pythonPackagesToPin(dependencies: ProjectDependencies) {
  return dependencies.python_packages.filter(
    ({ name }) => normalizePythonDistName(name) !== "ansible-core",
  );
}

/** Wizard guidance for what the scan handoff cannot express on its own. */
export function eeBuilderGuidance(dependencies: ProjectDependencies): string {
  const pinned = pythonPackagesToPin(dependencies);
  return [
    dependencies.collections.length > 0
      ? "Private or Git collections may need an install source in the wizard."
      : undefined,
    pinned.length > 0
      ? "Python pins are name and version only; private packages may need the builder's package index."
      : undefined,
    pinned.length !== dependencies.python_packages.length
      ? "ansible-core is not pinned; the base image selects the Ansible runtime."
      : undefined,
  ]
    .filter((part) => part !== undefined)
    .join(" ");
}

function BuildExecutionEnvironmentButton({
  dependencies,
}: {
  dependencies: ProjectDependencies;
}) {
  const templatePath = useRouteRef(apmeEeBuilderRouteRef)?.({
    namespace: "default",
    templateName: EE_BUILDER_TEMPLATE,
  });
  const navigate = useNavigate();
  const catalog = useApi(catalogApiRef);
  // useAsync has no retry; bumping this counter re-runs the lookup effect.
  const [lookupAttempt, setLookupAttempt] = useState(0);
  const { value: template, error: templateError } = useAsync(
    async () =>
      templatePath
        ? catalog.getEntityByRef(`template:default/${EE_BUILDER_TEMPLATE}`)
        : undefined,
    [catalog, templatePath, lookupAttempt],
  );
  if (!templatePath) return null;
  if (templateError) {
    return (
      <Tooltip title="The EE Builder template lookup failed. Select to retry.">
        <Button
          size="small"
          variant="outlined"
          color="primary"
          startIcon={<RefreshIcon />}
          onClick={() => setLookupAttempt((attempt) => attempt + 1)}
        >
          Retry template lookup
        </Button>
      </Tooltip>
    );
  }
  if (!template) return null;

  const openBuilder = () => {
    // APME records discovery provenance. The user can select an install source in the wizard.
    const collections = dependencies.collections.map(({ fqcn, version }) => ({
      name: fqcn,
      version: version || undefined,
    }));
    const pythonRequirements = pythonPackagesToPin(dependencies).map(
      ({ name, version }) => (version ? `${name}==${version}` : name),
    );

    const formData = {
      collections,
      ...(pythonRequirements.length > 0 && {
        advancedConfiguration: {
          specifyRequirements: true,
          pythonRequirements,
        },
      }),
      publishAndBuild: {
        publishToSCM: true,
        buildExecutionEnvironment: true,
      },
    };
    const query = new URLSearchParams({ formData: JSON.stringify(formData) });
    navigate({ pathname: templatePath, search: `?${query}` });
  };

  return (
    <Tooltip title={eeBuilderGuidance(dependencies)}>
      <Button
        size="small"
        variant="outlined"
        color="primary"
        onClick={openBuilder}
      >
        Build execution environment
      </Button>
    </Tooltip>
  );
}

export type DependenciesTabProps = Pick<EntityContributionContext, "entity">;

export const DependenciesTab = ({ entity }: DependenciesTabProps) => {
  const classes = useStyles();
  const tableClasses = useApmeOutlinedTableStyles();
  const theme = useTheme();
  const colorTokens = useApmeColorTokens();
  const [, setSearchParams] = useSearchParams();
  const [modalTarget, setModalTarget] = useState<ModalTarget>(null);
  const pendingViolationsRefreshRef = useRef(false);
  const ctx = useApmeProjectContext(entity);

  const handleAcknowledgeChanged = useCallback(() => {
    if (modalTarget) {
      pendingViolationsRefreshRef.current = true;
      return;
    }
    ctx.refreshViolations();
  }, [modalTarget, ctx]);

  const { acknowledge, unacknowledge, acknowledgingId, isAcknowledged } =
    useViolationAcknowledge(
      ctx.project?.id,
      handleAcknowledgeChanged,
      ctx.violations,
    );

  const handleCloseModal = useCallback(() => {
    setModalTarget(null);
    if (pendingViolationsRefreshRef.current) {
      pendingViolationsRefreshRef.current = false;
      ctx.refreshViolations();
    }
  }, [ctx]);

  const activeViolations = useMemo(
    () => ctx.violations.filter((v) => !isAcknowledged(v)),
    [ctx.violations, isAcknowledged],
  );

  const navigateToQuality = () => {
    const params = new URLSearchParams(window.location.search);
    params.set("tab", "quality");
    params.set("category", "dependencies");
    setSearchParams(params, { replace: true });
  };

  const collections = useMemo(() => {
    const rows = [...(ctx.dependencies?.collections ?? [])];
    return rows.sort(
      (a, b) =>
        collectionViolationCount(activeViolations, b, ctx.rulesById) -
        collectionViolationCount(activeViolations, a, ctx.rulesById),
    );
  }, [ctx.dependencies, activeViolations, ctx.rulesById]);

  const pythonPkgs = useMemo(() => {
    const rows = [...(ctx.dependencies?.python_packages ?? [])];
    return rows.sort(
      (a, b) =>
        pythonPackageViolationCount(activeViolations, b.name, ctx.rulesById) -
        pythonPackageViolationCount(activeViolations, a.name, ctx.rulesById),
    );
  }, [ctx.dependencies, activeViolations, ctx.rulesById]);

  if (
    ctx.loading ||
    ctx.dependenciesLoading ||
    (ctx.violationsLoading && ctx.violations.length === 0)
  ) {
    return (
      <Box className={classes.noData}>
        <CircularProgress size={24} />
      </Box>
    );
  }

  if (ctx.error && isApmeConnectionError(ctx.error.message)) {
    return <ApmeUnavailable message={APME_GATEWAY_UNAVAILABLE_MESSAGE} />;
  }

  if (!ctx.project) {
    return (
      <Box className={classes.noData} flexDirection="column">
        <Typography>No quality scans yet</Typography>
        <Typography
          variant="body2"
          color="textSecondary"
          style={{ marginBottom: 8 }}
        >
          Run a scan to discover dependencies for this repository.
        </Typography>
        <Button
          size="small"
          variant="contained"
          color="primary"
          startIcon={<RefreshIcon />}
          onClick={navigateToQuality}
        >
          Scan
        </Button>
      </Box>
    );
  }

  if (!ctx.dependencies) {
    return (
      <Box className={classes.noData} flexDirection="column">
        <Typography>Run a quality scan to discover dependencies.</Typography>
      </Box>
    );
  }

  const lastScanned = ctx.project.last_scanned_at
    ? new Date(ctx.project.last_scanned_at).toLocaleString()
    : "—";

  return (
    <Box className={classes.root}>
      <Box
        display="flex"
        alignItems="center"
        flexWrap="wrap"
        style={{ gap: 10, marginBottom: 6 }}
      >
        <Typography style={{ fontSize: 13 }}>
          <strong>{collections.length}</strong> collection
          {collections.length !== 1 ? "s" : ""}
          {" · "}
          <strong>{pythonPkgs.length}</strong> Python package
          {pythonPkgs.length !== 1 ? "s" : ""}
        </Typography>
        {(collections.length > 0 || pythonPkgs.length > 0) && (
          <BuildExecutionEnvironmentButton dependencies={ctx.dependencies} />
        )}
        <Button
          size="small"
          variant="outlined"
          startIcon={<RefreshIcon />}
          onClick={ctx.refresh}
        >
          Refresh dependencies
        </Button>
      </Box>

      <Box
        display="flex"
        alignItems="center"
        style={{ gap: 6, marginBottom: 20 }}
      >
        <Typography
          style={{ fontSize: 12, color: theme.palette.text.secondary }}
        >
          Discovered from latest{" "}
          <button
            type="button"
            onClick={navigateToQuality}
            onKeyDown={(e) => activateOnKey(e, navigateToQuality)}
            style={{
              background: "none",
              border: "none",
              padding: 0,
              font: "inherit",
              color: "inherit",
              textDecoration: "underline",
              cursor: "pointer",
            }}
          >
            quality scan
          </button>
          {" · "}
          {lastScanned}
        </Typography>
        <Tooltip title="Dependencies are detected from the latest quality scan of this repository.">
          <HelpOutlineIcon
            style={{ fontSize: 14, opacity: 0.5, cursor: "help" }}
          />
        </Tooltip>
      </Box>

      <Typography className={classes.sectionTitle}>
        Collections ({collections.length})
      </Typography>
      <Box className={classes.sectionCard}>
        <ApmeOutlinedTableCard>
          {collections.length === 0 ? (
            <Typography className={classes.noData}>
              No collections detected
            </Typography>
          ) : (
            <table className={tableClasses.table}>
              <thead>
                <tr>
                  <th>FQCN</th>
                  <th>Version</th>
                  <th>Source</th>
                  <th>Included via</th>
                  <th>License</th>
                  <th style={{ textAlign: "right" }}>Review findings</th>
                </tr>
              </thead>
              <tbody>
                {collections.map((c) => {
                  const vCount = collectionViolationCount(
                    activeViolations,
                    c,
                    ctx.rulesById,
                  );
                  const matched = violationsForCollection(
                    ctx.violations,
                    c.fqcn,
                    ctx.rulesById,
                  );
                  return (
                    <tr key={c.fqcn}>
                      <td>
                        <Typography
                          style={{
                            fontFamily: "monospace",
                            fontSize: 13,
                            fontWeight: 500,
                          }}
                        >
                          {c.fqcn}
                        </Typography>
                      </td>
                      <td>
                        <Typography
                          style={{
                            fontFamily: "monospace",
                            fontSize: 12,
                            color: theme.palette.text.secondary,
                          }}
                        >
                          {c.version}
                        </Typography>
                      </td>
                      <td>{collectionRepositoryLabel(c.repository)}</td>
                      <td>
                        <CollectionInclusion source={c.source} />
                      </td>
                      <LicenseCell
                        license={c.license}
                        licenseStatus={c.license_status}
                      />
                      <td style={{ textAlign: "right" }}>
                        {vCount > 0 ? (
                          <button
                            type="button"
                            aria-label={`View findings for ${c.fqcn}: ${vCount} open`}
                            onClick={() =>
                              setModalTarget({
                                title: `${c.fqcn} ${c.version}`,
                                subtitle: `${vCount} review finding${vCount !== 1 ? "s" : ""}`,
                                violations: matched,
                              })
                            }
                            onKeyDown={(e) =>
                              activateOnKey(e, () =>
                                setModalTarget({
                                  title: `${c.fqcn} ${c.version}`,
                                  subtitle: `${vCount} review finding${vCount !== 1 ? "s" : ""}`,
                                  violations: matched,
                                }),
                              )
                            }
                            style={{
                              border: "none",
                              cursor: "pointer",
                              fontSize: 11,
                              fontWeight: 600,
                              padding: "1px 7px",
                              borderRadius: 10,
                              backgroundColor:
                                colorTokens.dependencyViolation
                                  .countPillBackground,
                              color:
                                colorTokens.dependencyViolation.countPillText,
                            }}
                          >
                            {vCount}
                          </button>
                        ) : (
                          <CheckCircleOutlineIcon
                            style={{
                              fontSize: 12,
                              width: 12,
                              height: 12,
                              color:
                                colorTokens.dependencyViolation.okCheckColor,
                              opacity: 0.7,
                            }}
                            fontSize="inherit"
                          />
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </ApmeOutlinedTableCard>
      </Box>

      <Typography className={classes.sectionTitle}>
        Python packages ({pythonPkgs.length})
      </Typography>
      <ApmeOutlinedTableCard>
        {pythonPkgs.length === 0 ? (
          <Typography className={classes.noData}>
            No Python packages detected
          </Typography>
        ) : (
          <table className={tableClasses.table}>
            <thead>
              <tr>
                <th>Package</th>
                <th>Version</th>
                <th>License</th>
                <th style={{ textAlign: "right" }}>CVEs</th>
              </tr>
            </thead>
            <tbody>
              {pythonPkgs.map((p) => {
                const vCount = pythonPackageViolationCount(
                  activeViolations,
                  p.name,
                  ctx.rulesById,
                );
                const matched = violationsForPythonPackage(
                  ctx.violations,
                  p.name,
                  ctx.rulesById,
                );
                return (
                  <tr key={p.name}>
                    <td>
                      <Typography
                        style={{
                          fontFamily: "monospace",
                          fontSize: 13,
                          fontWeight: 500,
                        }}
                      >
                        {p.name}
                      </Typography>
                    </td>
                    <td>
                      <Typography
                        style={{
                          fontFamily: "monospace",
                          fontSize: 12,
                          color: theme.palette.text.secondary,
                        }}
                      >
                        {p.version}
                      </Typography>
                    </td>
                    <LicenseCell
                      license={p.license}
                      licenseStatus={p.license_status}
                    />
                    <td style={{ textAlign: "right" }}>
                      {vCount > 0 ? (
                        <button
                          type="button"
                          aria-label={`View CVEs for ${p.name}: ${vCount} open`}
                          onClick={() =>
                            setModalTarget({
                              title: p.name,
                              subtitle: `${vCount} CVE${vCount !== 1 ? "s" : ""}`,
                              violations: matched,
                            })
                          }
                          onKeyDown={(e) =>
                            activateOnKey(e, () =>
                              setModalTarget({
                                title: p.name,
                                subtitle: `${vCount} CVE${vCount !== 1 ? "s" : ""}`,
                                violations: matched,
                              }),
                            )
                          }
                          style={{
                            border: "none",
                            cursor: "pointer",
                            fontSize: 11,
                            fontWeight: 600,
                            padding: "1px 7px",
                            borderRadius: 10,
                            backgroundColor:
                              colorTokens.dependencyViolation
                                .countPillBackground,
                            color:
                              colorTokens.dependencyViolation.countPillText,
                          }}
                        >
                          {vCount}
                        </button>
                      ) : (
                        <CheckCircleOutlineIcon
                          style={{
                            fontSize: 12,
                            width: 12,
                            height: 12,
                            color: colorTokens.dependencyViolation.okCheckColor,
                            opacity: 0.7,
                          }}
                          fontSize="inherit"
                        />
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </ApmeOutlinedTableCard>

      <Box mt={3}>
        <Suspense
          fallback={
            <Typography role="status">Loading dependency graph…</Typography>
          }
        >
          <DependencyDiagram dependencies={ctx.dependencies} />
        </Suspense>
      </Box>

      {modalTarget && (
        <ViolationDetailModal
          open
          title={modalTarget.title}
          subtitle={modalTarget.subtitle}
          violations={modalTarget.violations}
          onClose={handleCloseModal}
          onAcknowledge={acknowledge}
          onUnacknowledge={unacknowledge}
          acknowledgingId={acknowledgingId}
          isAcknowledged={isAcknowledged}
        />
      )}
    </Box>
  );
};
