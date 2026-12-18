/*
 * Copyright Red Hat
 *
 * Repository scan history and scan details (US-007).
 */

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
} from "react";
import { useSearchParams } from "react-router-dom";
import { configApiRef, useApi } from "@backstage/core-plugin-api";
import { useEntity } from "@backstage/plugin-catalog-react";
import { Progress, ResponseErrorPanel } from "@backstage/core-components";
import { makeStyles, useTheme } from "@material-ui/core";
import { Button, Card, CardBody, Flex, FlexItem } from "@patternfly/react-core";
import { ExternalLinkAltIcon } from "@patternfly/react-icons";
import "@patternfly/react-core/dist/styles/base.css";
import { ApmeApiProvider, toPrFilesDiffUrl } from "@apme/ui-workflow";
import type { Activity, ActivityDetail } from "../../../common/types";
import {
  defaultBranchFromEntity,
  normalizeRepoUrlFromEntity,
} from "../../../common/repositoryIdentity";
import { apmeApiRef } from "../../api";
import { useResolveApmeProject } from "../../hooks/useResolveApmeProject";
import { useSyncPatternFlyTheme } from "../../hooks/useSyncPatternFlyTheme";
import { resolveDefaultBranchDevSpacesUrl } from "../../utils/resolveDefaultBranchDevSpacesUrl";
import {
  ApmeOutlinedTableCard,
  useApmeOutlinedTableStyles,
} from "../ApmeOutlinedTable";
import { ApmeUnavailable } from "../ApmeUnavailable";
import { ActivityPublishedCell } from "../ActivityPublishedCell";
import { EditInDevSpacesButton } from "../EditInDevSpacesButton";
import { PreviewLabelRow } from "../PreviewChip";
import { QualityFindingsSection } from "../QualityFindingsSection";

function scanTypeChipStyle(isFix: boolean, isDark: boolean) {
  if (isFix) {
    return {
      backgroundColor: isDark
        ? "rgba(62, 134, 53, 0.25)"
        : "rgba(62, 134, 53, 0.12)",
      color: isDark ? "#BDE5B8" : "#3E8635",
    };
  }
  return {
    backgroundColor: isDark
      ? "rgba(0, 102, 204, 0.25)"
      : "rgba(0, 102, 204, 0.1)",
    color: isDark ? "#8EC8F7" : "#0066CC",
  };
}

const useActivityListStyles = makeStyles({
  typeChip: {
    display: "inline-block",
    padding: "2px 8px",
    borderRadius: 6,
    fontSize: 12,
    fontWeight: 600,
    lineHeight: 1.4,
  },
  sortHeader: {
    "&:focus-visible": {
      outline: "2px solid #0066cc",
      outlineOffset: -2,
    },
  },
});

type ActivitySortColumn =
  "type" | "violations" | "fixable" | "remediated" | "manual" | "time";

/** In-page panel dismiss — labeled (not icon-only); keeps control on the right. */
function CloseDetailButton({ onClose }: Readonly<{ onClose: () => void }>) {
  return (
    <Button
      variant="link"
      isInline
      aria-label="Close activity detail"
      onClick={(event) => {
        event.preventDefault();
        event.stopPropagation();
        onClose();
      }}
    >
      Close
    </Button>
  );
}

function displayType(scanType: string): string {
  if (scanType === "scan") return "check";
  if (scanType === "fix") return "remediate";
  return scanType;
}

function timeAgo(iso: string): string {
  const ms = Date.now() - new Date(iso).getTime();
  if (Number.isNaN(ms) || ms < 0) return iso;
  const mins = Math.floor(ms / 60000);
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins}m ago`;
  const hours = Math.floor(mins / 60);
  if (hours < 48) return `${hours}h ago`;
  const days = Math.floor(hours / 24);
  return `${days}d ago`;
}

function ActivityList({
  activities,
  onOpen,
}: Readonly<{
  activities: Activity[];
  onOpen: (scanId: string) => void;
}>) {
  const classes = useActivityListStyles();
  const tableClasses = useApmeOutlinedTableStyles();
  const theme = useTheme();
  const isDark = theme.palette.type === "dark";
  const [sortCol, setSortCol] = useState<ActivitySortColumn>("time");
  const [sortAsc, setSortAsc] = useState(false);

  const sorted = useMemo(() => {
    return [...activities].sort((a, b) => {
      let cmp: number;
      switch (sortCol) {
        case "type":
          cmp = displayType(a.scan_type).localeCompare(
            displayType(b.scan_type),
          );
          break;
        case "violations":
          cmp = a.total_violations - b.total_violations;
          break;
        case "fixable":
          cmp = a.fixable - b.fixable;
          break;
        case "remediated":
          cmp = a.remediated_count - b.remediated_count;
          break;
        case "manual":
          cmp = a.manual_review - b.manual_review;
          break;
        case "time":
        default:
          cmp =
            new Date(a.created_at).getTime() - new Date(b.created_at).getTime();
          break;
      }
      return sortAsc ? cmp : -cmp;
    });
  }, [activities, sortCol, sortAsc]);

  const handleSort = (col: ActivitySortColumn) => {
    if (sortCol === col) {
      setSortAsc(!sortAsc);
    } else {
      setSortCol(col);
      setSortAsc(col === "type");
    }
  };

  const sortArrow = (col: ActivitySortColumn): string => {
    if (sortCol !== col) return "";
    return sortAsc ? " ↑" : " ↓";
  };

  const sortDirection = (
    col: ActivitySortColumn,
  ): "ascending" | "descending" | "none" =>
    sortCol === col ? (sortAsc ? "ascending" : "descending") : "none";

  const handleSortKeyDown = (
    event: KeyboardEvent<HTMLTableCellElement>,
    col: ActivitySortColumn,
  ) => {
    if (event.key !== "Enter" && event.key !== " ") return;
    event.preventDefault();
    handleSort(col);
  };

  const isInteractiveTarget = (target: EventTarget | null) =>
    target instanceof Element &&
    Boolean(
      target.closest(
        "a, button, input, select, textarea, [role='button'], [role='link'], [data-row-click-ignore]",
      ),
    );

  if (activities.length === 0) {
    return (
      <div style={{ padding: 24, textAlign: "center", opacity: 0.6 }}>
        No scan history yet. Run a scan from the Scan tab.
      </div>
    );
  }

  return (
    <ApmeOutlinedTableCard>
      <table className={tableClasses.table} role="grid">
        <thead>
          <tr>
            <th
              className={`${tableClasses.sortableHeader} ${classes.sortHeader}`}
              style={{ width: 110 }}
              tabIndex={0}
              aria-sort={sortDirection("type")}
              onClick={() => handleSort("type")}
              onKeyDown={(event) => handleSortKeyDown(event, "type")}
            >
              Type{sortArrow("type")}
            </th>
            <th
              className={`${tableClasses.sortableHeader} ${classes.sortHeader}`}
              style={{ width: 100 }}
              tabIndex={0}
              aria-sort={sortDirection("violations")}
              onClick={() => handleSort("violations")}
              onKeyDown={(event) => handleSortKeyDown(event, "violations")}
            >
              Violations{sortArrow("violations")}
            </th>
            <th
              className={`${tableClasses.sortableHeader} ${classes.sortHeader}`}
              style={{ width: 88 }}
              tabIndex={0}
              aria-sort={sortDirection("fixable")}
              onClick={() => handleSort("fixable")}
              onKeyDown={(event) => handleSortKeyDown(event, "fixable")}
            >
              Fixable{sortArrow("fixable")}
            </th>
            <th
              className={`${tableClasses.sortableHeader} ${classes.sortHeader}`}
              style={{ width: 110 }}
              tabIndex={0}
              aria-sort={sortDirection("remediated")}
              onClick={() => handleSort("remediated")}
              onKeyDown={(event) => handleSortKeyDown(event, "remediated")}
            >
              Remediated{sortArrow("remediated")}
            </th>
            <th
              className={`${tableClasses.sortableHeader} ${classes.sortHeader}`}
              style={{ width: 88 }}
              tabIndex={0}
              aria-sort={sortDirection("manual")}
              onClick={() => handleSort("manual")}
              onKeyDown={(event) => handleSortKeyDown(event, "manual")}
            >
              Manual{sortArrow("manual")}
            </th>
            <th
              className={`${tableClasses.sortableHeader} ${classes.sortHeader}`}
              style={{ width: 120 }}
              tabIndex={0}
              aria-sort={sortDirection("time")}
              onClick={() => handleSort("time")}
              onKeyDown={(event) => handleSortKeyDown(event, "time")}
            >
              Time{sortArrow("time")}
            </th>
            <th style={{ width: 140 }}>Published</th>
          </tr>
        </thead>
        <tbody>
          {sorted.map((scan) => {
            const isFix = scan.scan_type === "remediate";
            const typeLabel = displayType(scan.scan_type);
            return (
              <tr
                key={scan.scan_id}
                role="row"
                tabIndex={0}
                aria-label={`Open ${typeLabel} activity from ${timeAgo(scan.created_at)}`}
                onClick={(event) => {
                  if (!isInteractiveTarget(event.target)) {
                    onOpen(scan.scan_id);
                  }
                }}
                onKeyDown={(e) => {
                  if (isInteractiveTarget(e.target)) return;
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    onOpen(scan.scan_id);
                  }
                }}
                style={{ cursor: "pointer" }}
              >
                <td>
                  <span
                    className={classes.typeChip}
                    style={scanTypeChipStyle(isFix, isDark)}
                  >
                    {typeLabel}
                  </span>
                </td>
                <td>{scan.total_violations}</td>
                <td style={{ opacity: isFix ? 0.35 : 1 }}>
                  {isFix ? "—" : scan.fixable}
                </td>
                <td style={{ opacity: isFix ? 1 : 0.35 }}>
                  {isFix ? scan.remediated_count : "—"}
                </td>
                <td>{scan.manual_review}</td>
                <td style={{ color: theme.palette.text.secondary }}>
                  {timeAgo(scan.created_at)}
                </td>
                <td data-row-click-ignore>
                  <ActivityPublishedCell
                    pr_url={scan.pr_url}
                    branch_name={scan.branch_name}
                    commit_sha={scan.commit_sha}
                  />
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </ApmeOutlinedTableCard>
  );
}

function ActivityDetailView({
  detail,
  isLatest,
  onBack,
  ruleFilter,
}: Readonly<{
  detail: ActivityDetail;
  isLatest: boolean;
  onBack: () => void;
  ruleFilter?: string;
}>) {
  return (
    <Flex direction={{ default: "column" }} gap={{ default: "gapMd" }}>
      <Flex
        justifyContent={{ default: "justifyContentSpaceBetween" }}
        alignItems={{ default: "alignItemsFlexStart" }}
      >
        <FlexItem>
          <h2 style={{ fontSize: 18, fontWeight: 600, margin: 0 }}>
            {isLatest ? "Last scan" : "Past scan"} –{" "}
            {displayType(detail.scan_type)}
          </h2>
          <div style={{ opacity: 0.7, marginTop: 4 }}>
            {new Date(detail.created_at).toLocaleString()} ·{" "}
            {detail.total_violations} violations
          </div>
          {(detail.pr_url || detail.branch_name) && (
            <Flex
              gap={{ default: "gapSm" }}
              alignItems={{ default: "alignItemsCenter" }}
              style={{ marginTop: 8 }}
            >
              {detail.pr_url && (
                <FlexItem>
                  <Button
                    variant="link"
                    isInline
                    component="a"
                    href={toPrFilesDiffUrl(detail.pr_url)}
                    target="_blank"
                    rel="noopener noreferrer"
                    icon={<ExternalLinkAltIcon />}
                    iconPosition="end"
                    size="sm"
                  >
                    View PR
                  </Button>
                </FlexItem>
              )}
              {detail.branch_name && (
                <FlexItem>
                  <span
                    style={{
                      fontFamily: "var(--pf-t--global--font--family--mono)",
                      fontSize: "0.875em",
                    }}
                  >
                    {detail.branch_name}
                    {detail.commit_sha
                      ? ` @ ${detail.commit_sha.slice(0, 8)}`
                      : ""}
                  </span>
                </FlexItem>
              )}
            </Flex>
          )}
        </FlexItem>
        <FlexItem>
          <CloseDetailButton onClose={onBack} />
        </FlexItem>
      </Flex>
      <QualityFindingsSection
        violations={detail.violations}
        ruleFilter={ruleFilter}
        description="Findings from this past quality check (read-only)."
      />
    </Flex>
  );
}

function QualityActivityBody({ projectId }: Readonly<{ projectId: string }>) {
  const apmeApi = useApi(apmeApiRef);
  const configApi = useApi(configApiRef);
  const { entity } = useEntity();
  const [searchParams, setSearchParams] = useSearchParams();
  const activityId = searchParams.get("activity") ?? undefined;
  const ruleFilter = searchParams.get("rule") ?? undefined;
  const dismissedAutoOpenRule = useRef<string | null>(null);

  const devSpacesUrl = resolveDefaultBranchDevSpacesUrl({
    devSpacesBaseUrl: configApi.getOptionalString("ansible.devSpaces.baseUrl"),
    repoUrl: normalizeRepoUrlFromEntity(entity),
    branch: defaultBranchFromEntity(entity),
  });

  const [activities, setActivities] = useState<Activity[] | null>(null);
  const latestActivity = useMemo(
    () =>
      activities &&
      [...activities].sort(
        (a, b) =>
          new Date(b.created_at).getTime() - new Date(a.created_at).getTime(),
      )[0],
    [activities],
  );
  const [detailResult, setDetailResult] = useState<{
    activityId: string;
    detail: ActivityDetail | null;
    error: Error | null;
  } | null>(null);
  const [listError, setListError] = useState<Error | null>(null);

  const openActivity = useCallback(
    (scanId: string, replace = false) => {
      const next = new URLSearchParams(searchParams);
      next.set("activity", scanId);
      setSearchParams(next, { replace });
    },
    [searchParams, setSearchParams],
  );

  const backToList = useCallback(() => {
    dismissedAutoOpenRule.current = ruleFilter ?? null;
    const next = new URLSearchParams(searchParams);
    next.delete("activity");
    setSearchParams(next, { replace: true });
    setDetailResult(null);
  }, [ruleFilter, searchParams, setSearchParams]);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const rows = await apmeApi.getActivity(projectId);
        if (!cancelled) {
          setActivities(rows);
          setListError(null);
        }
      } catch (e) {
        if (!cancelled) {
          setListError(e instanceof Error ? e : new Error(String(e)));
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [apmeApi, projectId]);

  // Fleet drill-down (?rule=): open the latest scan automatically.
  useEffect(() => {
    if (
      activityId ||
      !ruleFilter ||
      dismissedAutoOpenRule.current === ruleFilter ||
      !latestActivity
    )
      return;
    openActivity(latestActivity.scan_id, true);
  }, [activityId, ruleFilter, latestActivity, openActivity]);

  useEffect(() => {
    if (!activityId) {
      setDetailResult(null);
      return undefined;
    }
    let cancelled = false;
    void (async () => {
      try {
        const next = await apmeApi.getActivityDetail(activityId);
        if (!cancelled) {
          setDetailResult({ activityId, detail: next, error: null });
        }
      } catch (e) {
        if (!cancelled) {
          setDetailResult({
            activityId,
            detail: null,
            error: e instanceof Error ? e : new Error(String(e)),
          });
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [apmeApi, activityId]);

  if (listError && !activityId) {
    return <ResponseErrorPanel error={listError} />;
  }
  if (!activities && !activityId) {
    return <Progress />;
  }

  if (activityId) {
    let detailBody: JSX.Element;
    const currentDetail =
      detailResult?.activityId === activityId ? detailResult : null;
    if (!currentDetail) {
      detailBody = <Progress />;
    } else if (currentDetail.error) {
      detailBody = (
        <Flex direction={{ default: "column" }} gap={{ default: "gapSm" }}>
          <Flex justifyContent={{ default: "justifyContentFlexEnd" }}>
            <CloseDetailButton onClose={backToList} />
          </Flex>
          <ResponseErrorPanel error={currentDetail.error} />
        </Flex>
      );
    } else if (currentDetail.detail) {
      detailBody = (
        <ActivityDetailView
          detail={currentDetail.detail}
          isLatest={latestActivity?.scan_id === activityId}
          onBack={backToList}
          ruleFilter={ruleFilter}
        />
      );
    } else {
      detailBody = (
        <Flex direction={{ default: "column" }} gap={{ default: "gapSm" }}>
          <Flex justifyContent={{ default: "justifyContentFlexEnd" }}>
            <CloseDetailButton onClose={backToList} />
          </Flex>
          <div style={{ opacity: 0.7 }}>Activity not found.</div>
        </Flex>
      );
    }

    return (
      <Card>
        <CardBody>{detailBody}</CardBody>
      </Card>
    );
  }

  return (
    <Card>
      <CardBody>
        <Flex direction={{ default: "column" }} gap={{ default: "gapMd" }}>
          <PreviewLabelRow />
          <Flex
            justifyContent={{ default: "justifyContentSpaceBetween" }}
            alignItems={{ default: "alignItemsCenter" }}
          >
            <div style={{ fontSize: 18, fontWeight: 600 }}>
              Scan history ({activities?.length ?? 0})
            </div>
            <EditInDevSpacesButton url={devSpacesUrl} />
          </Flex>
          <ActivityList activities={activities ?? []} onOpen={openActivity} />
        </Flex>
      </CardBody>
    </Card>
  );
}

/**
 * Thin host: list project activity; open past scan via ?activity= with Back.
 */
export const ApmeQualityActivityTab = () => {
  useSyncPatternFlyTheme();
  const { adapter, projectId, error, unavailable } = useResolveApmeProject();

  if (unavailable) {
    return <ApmeUnavailable />;
  }
  if (error) {
    return <ResponseErrorPanel error={error} />;
  }
  if (!adapter || !projectId) {
    return <Progress />;
  }

  return (
    <ApmeApiProvider adapter={adapter}>
      <QualityActivityBody projectId={projectId} />
    </ApmeApiProvider>
  );
};
