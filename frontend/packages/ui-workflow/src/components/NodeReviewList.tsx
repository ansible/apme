/**
 * Shared node card list for Assessment (group-by-node) and Gate 1/2 proposals.
 *
 * - Chevron + row click expands/collapses detail
 * - Optional Accept/Decline decision toggles; decided rows auto-collapse
 * - Expand all / Collapse all when requested
 */

import {
  useCallback,
  useContext,
  useId,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import {
  Button,
  ButtonIcon,
  Flex,
  ToggleButtonGroup,
  ToggleButton,
} from '@backstage/ui';
import { RiArrowDownSLine, RiArrowRightSLine } from '@remixicon/react';
import { createPortal } from 'react-dom';
import { WorkflowNavigationContext } from './WorkflowNextBar';

/** Per-node gate decision. ``ignored`` reserved for rule-based fix noqa. */
export type NodeDecision = 'accepted' | 'declined' | 'pending' | 'ignored';

export interface NodeReviewItem {
  id: string;
  title: string;
  /** Rule chips, badges, etc. shown after the title. */
  meta?: ReactNode;
  /** 0–1 confidence bar (AI proposals). */
  confidence?: number;
  /** Whether expand chevron / detail are available. */
  hasDetail?: boolean;
  detail?: ReactNode;
  className?: string;
}

export interface NodeReviewListProps {
  items: NodeReviewItem[];
  ariaLabel: string;
  /**
   * When true, show Accept/Decline toggles per row.
   * Ignore can be enabled later via ``allowIgnore``.
   */
  decisionMode?: boolean;
  /** Show Ignore option (rule-based fix noqa) — off until wired. */
  allowIgnore?: boolean;
  decisions?: Map<string, NodeDecision>;
  onDecisionChange?: (id: string, decision: NodeDecision) => void;
  /** Reset expand state when this key changes (e.g. gate key). */
  resetKey?: string;
  /** When true (default), expandable rows start open. */
  defaultExpanded?: boolean;
  /** Show Expand all / Collapse all above the list. */
  showExpandControls?: boolean;
  /**
   * Bulk-accept undecided rows only (link style, right of expand controls).
   * Does not change rows already Accept / Decline / Ignore.
   */
  onAcceptRemaining?: () => void;
  /**
   * Bulk-decline undecided rows only (link style, right of expand controls).
   * Does not change rows already Accept / Decline / Ignore.
   */
  onDeclineRemaining?: () => void;
  /** Count of undecided rows — disables remaining actions when 0. */
  pendingCount?: number;
  /**
   * Clear all Accept / Decline / Ignore choices and re-expand rows.
   * Shown after Accept remaining / Decline remaining when any row is decided.
   */
  onClearDecisions?: () => void;
  /** A grouped row can contain decisions even when its selections differ. */
  canClearDecisions?: boolean;
  /** Override Accept toggle label (e.g. Include for AI escalation). */
  acceptLabel?: string;
  /** Override Decline toggle label (e.g. Skip for AI escalation). */
  declineLabel?: string;
  /** Override bulk-accept control label. */
  acceptRemainingLabel?: string;
  /** Override bulk-decline control label. */
  declineRemainingLabel?: string;
}

function decisionClass(decision: NodeDecision | undefined): string {
  if (decision === 'accepted') return 'apme-proposal-decision-accepted';
  if (decision === 'declined') return 'apme-proposal-decision-declined';
  if (decision === 'ignored') return 'apme-proposal-decision-ignored';
  return '';
}

function isDecided(d: NodeDecision | undefined): boolean {
  return d === 'accepted' || d === 'declined' || d === 'ignored';
}

function expandableIds(items: NodeReviewItem[]): string[] {
  return items
    .filter((i) => i.hasDetail !== false && i.detail != null)
    .map((i) => i.id);
}

export function NodeReviewList({
  items,
  ariaLabel,
  decisionMode = false,
  allowIgnore = false,
  decisions,
  onDecisionChange,
  resetKey = '',
  defaultExpanded = true,
  showExpandControls = true,
  onAcceptRemaining,
  onDeclineRemaining,
  pendingCount,
  onClearDecisions,
  canClearDecisions,
  acceptLabel = 'Accept',
  declineLabel = 'Decline',
  acceptRemainingLabel = 'Accept remaining',
  declineRemainingLabel = 'Decline remaining',
}: NodeReviewListProps) {
  const navigation = useContext(WorkflowNavigationContext);
  const listId = useId();
  const expandables = useMemo(() => expandableIds(items), [items]);
  const itemKey = useMemo(() => items.map((i) => i.id).join('\0'), [items]);
  const [expanded, setExpanded] = useState<Set<string>>(() =>
    defaultExpanded ? new Set(expandableIds(items)) : new Set(),
  );
  const prevReset = useRef(resetKey);
  const prevItemKey = useRef(itemKey);

  // Reset / sync expand set when the gate or item set changes.
  useEffect(() => {
    const resetChanged = resetKey !== prevReset.current;
    const itemsChanged = itemKey !== prevItemKey.current;
    prevReset.current = resetKey;
    prevItemKey.current = itemKey;

    if (!resetChanged && !itemsChanged) return;

    setExpanded((prev) => {
      if (resetChanged) {
        return defaultExpanded ? new Set(expandables) : new Set();
      }
      // Item set changed (e.g. filters): keep decided collapsed; open the rest.
      const next = new Set<string>();
      for (const id of expandables) {
        if (decisionMode && isDecided(decisions?.get(id))) continue;
        if (defaultExpanded || prev.has(id)) next.add(id);
      }
      return next;
    });
  }, [
    resetKey,
    itemKey,
    expandables,
    defaultExpanded,
    decisionMode,
    decisions,
  ]);

  // Auto-collapse when Accept / Decline / Ignore is chosen.
  useEffect(() => {
    if (!decisionMode || !decisions) return;
    setExpanded((prev) => {
      let changed = false;
      const next = new Set(prev);
      for (const [id, d] of decisions) {
        if (isDecided(d) && next.has(id)) {
          next.delete(id);
          changed = true;
        }
      }
      return changed ? next : prev;
    });
  }, [decisions, decisionMode]);

  const toggleExpand = useCallback((id: string) => {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }, []);

  const expandAll = useCallback(() => {
    setExpanded(new Set(expandables));
  }, [expandables]);

  const collapseAll = useCallback(() => {
    setExpanded(new Set());
  }, []);

  const allExpanded =
    expandables.length > 0 && expandables.every((id) => expanded.has(id));

  const decidedCount = useMemo(() => {
    if (!decisions) return 0;
    let n = 0;
    for (const item of items) {
      if (isDecided(decisions.get(item.id))) n += 1;
    }
    return n;
  }, [decisions, items]);

  const showDecisionBulk =
    decisionMode &&
    (onAcceptRemaining != null ||
      onDeclineRemaining != null ||
      onClearDecisions != null) &&
    items.length > 0;
  const showToolbar =
    (showExpandControls && expandables.length > 0) ||
    (!navigation && showDecisionBulk);
  const remainingDisabled = pendingCount != null ? pendingCount === 0 : false;
  const remainingLabel =
    pendingCount != null && pendingCount > 0 ? ` (${pendingCount})` : '';

  const handleClear = useCallback(() => {
    onClearDecisions?.();
    setExpanded(new Set(expandables));
  }, [onClearDecisions, expandables]);

  const bulkActions = showDecisionBulk && (
    <Flex gap="2" align="center" className="apme-workflow-bulk-actions">
      {onAcceptRemaining && (
        <Button
          variant="tertiary"
          size="small"
          isDisabled={remainingDisabled}
          onPress={onAcceptRemaining}
        >
          {acceptRemainingLabel}
          {remainingLabel}
        </Button>
      )}
      {onAcceptRemaining && onDeclineRemaining && (
        <span style={{ opacity: 0.35 }}>|</span>
      )}
      {onDeclineRemaining && (
        <Button
          variant="tertiary"
          size="small"
          isDisabled={remainingDisabled}
          onPress={onDeclineRemaining}
        >
          {declineRemainingLabel}
          {remainingLabel}
        </Button>
      )}
      {onClearDecisions &&
        (onAcceptRemaining != null || onDeclineRemaining != null) && (
          <span style={{ opacity: 0.35 }}>|</span>
        )}
      {onClearDecisions && (
        <Button
          variant="tertiary"
          size="small"
          isDisabled={!(canClearDecisions ?? decidedCount > 0)}
          onPress={handleClear}
        >
          Clear
        </Button>
      )}
    </Flex>
  );

  return (
    <div>
      {navigation?.bulk &&
        bulkActions &&
        createPortal(bulkActions, navigation.bulk)}
      {showToolbar && (
        <Flex
          justify="between"
          align="center"
          style={{ marginBottom: 8 }}
          gap="4"
        >
          <Flex gap="2" align="center">
            {showExpandControls && expandables.length > 0 && (
              <>
                <Button
                  variant="tertiary"
                  size="small"
                  onPress={expandAll}
                  isDisabled={allExpanded}
                >
                  Expand all
                </Button>
                <span style={{ opacity: 0.35 }}>|</span>
                <Button
                  variant="tertiary"
                  size="small"
                  onPress={collapseAll}
                  isDisabled={expanded.size === 0}
                >
                  Collapse all
                </Button>
              </>
            )}
          </Flex>
          {!navigation && bulkActions}
        </Flex>
      )}

      <div className="apme-proposals-list" role="group" aria-label={ariaLabel}>
        {items.map((item) => {
          const isExpanded = expanded.has(item.id);
          const decision = decisions?.get(item.id) ?? 'pending';
          const canExpand = item.hasDetail !== false && item.detail != null;

          return (
            <div
              key={item.id}
              className={[
                'apme-proposal-card',
                decisionMode ? decisionClass(decision) : '',
                item.className ?? '',
              ]
                .filter(Boolean)
                .join(' ')}
            >
              {/* eslint-disable-next-line a11y/click-events-have-key-events -- row click is a pointer shortcut; the separate expand button supplies keyboard access */}
              <div
                className="apme-proposal-header"
                onClick={(event) => {
                  if ((event.target as HTMLElement).closest('button, a, input'))
                    return;
                  if (canExpand) toggleExpand(item.id);
                }}
              >
                <span className="apme-proposal-chevron">
                  {canExpand ? (
                    <ButtonIcon
                      variant="tertiary"
                      size="small"
                      aria-label={`${isExpanded ? 'Collapse' : 'Expand'} ${item.title}`}
                      aria-expanded={isExpanded}
                      aria-controls={`${listId}-${encodeURIComponent(item.id)}`}
                      icon={
                        isExpanded ? (
                          <RiArrowDownSLine />
                        ) : (
                          <RiArrowRightSLine />
                        )
                      }
                      onPress={() => toggleExpand(item.id)}
                    />
                  ) : (
                    <span className="apme-proposal-chevron-spacer" />
                  )}
                </span>

                <div className="apme-proposal-meta">
                  <span className="apme-proposal-file" title={item.title}>
                    {item.title}
                  </span>
                  {item.meta}
                </div>

                {item.confidence != null && (
                  <div className="apme-proposal-confidence">
                    <div className="apme-confidence-bar">
                      <div
                        className="apme-confidence-fill"
                        style={{
                          width: `${Math.round(item.confidence * 100)}%`,
                        }}
                      />
                    </div>
                    <span className="apme-confidence-label">
                      {Math.round(item.confidence * 100)}%
                    </span>
                  </div>
                )}

                {decisionMode && (
                  <div
                    className="apme-proposal-decision"
                    onClick={(e) => e.stopPropagation()}
                    onKeyDown={(e) => e.stopPropagation()}
                  >
                    <ToggleButtonGroup
                      selectionMode="single"
                      disallowEmptySelection
                      selectedKeys={decision === 'pending' ? [] : [decision]}
                      onSelectionChange={(keys) => {
                        const next = [...keys][0];
                        if (next)
                          onDecisionChange?.(item.id, next as NodeDecision);
                      }}
                      className="apme-decision-toggle"
                      aria-label={`Decision for ${item.title}`}
                    >
                      <ToggleButton
                        id="accepted"
                        size="small"
                        className="apme-decision-accept"
                      >
                        {acceptLabel}
                      </ToggleButton>
                      <ToggleButton
                        id="declined"
                        size="small"
                        className="apme-decision-decline"
                      >
                        {declineLabel}
                      </ToggleButton>
                      {allowIgnore && (
                        <ToggleButton id="ignored" size="small">
                          Ignore
                        </ToggleButton>
                      )}
                    </ToggleButtonGroup>
                  </div>
                )}
              </div>

              {isExpanded && item.detail != null && (
                <div
                  id={`${listId}-${encodeURIComponent(item.id)}`}
                  className="apme-proposal-detail"
                >
                  {item.detail}
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
