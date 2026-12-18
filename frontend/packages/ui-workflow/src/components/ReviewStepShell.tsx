/**
 * Shared chrome for workflow review steps: header + Next + filters + node list.
 *
 * Assessment and Gate 1/2 proposal review use this so layout tweaks land once.
 */

import { useContext, type ReactNode } from 'react';
import {
  Accordion,
  AccordionPanel,
  AccordionTrigger,
  Button,
  Card,
  CardBody,
  Flex,
  Text,
} from '@backstage/ui';
import { NodeReviewList, type NodeReviewListProps } from './NodeReviewList';
import { ReviewFilterBar, type ReviewFilterGroup } from './ReviewFilterBar';
import { WorkflowReviewDisclosure } from './WorkflowReviewDisclosure';
import {
  WorkflowNavigationContext,
  WorkflowNextBar,
  type WorkflowNextConfig,
} from './WorkflowNextBar';

export interface ReviewStepShellProps {
  /** Optional; omit when the workflow tracker already names the step. */
  title?: ReactNode;
  description?: ReactNode;
  /** Put the title, filters and list in a collapsed Backstage accordion. */
  detailsLabel?: string;
  /** Omit for read-only history (no Next CTA). */
  next?: WorkflowNextConfig;
  onCancel?: () => void;
  filterGroups?: ReviewFilterGroup[];
  /** Extra filter controls under the pill row (e.g. rule ID typeahead). */
  filterAccessory?: ReactNode;
  /** Main review list; omit or pass empty items with emptyMessage for empty state. */
  list?: NodeReviewListProps;
  /** Shown when ``list`` is omitted or ``list.items`` is empty. */
  emptyMessage?: string;
  /** Extra sections under the main list (explanation-only, Declined by AI, …). */
  children?: ReactNode;
  /** Rendered after CardBody (e.g. modals). */
  afterBody?: ReactNode;
}

export function ReviewStepShell({
  title,
  description,
  detailsLabel,
  next,
  onCancel,
  filterGroups = [],
  filterAccessory,
  list,
  emptyMessage = 'Nothing to show.',
  children,
  afterBody,
}: ReviewStepShellProps) {
  const navigation = useContext(WorkflowNavigationContext);
  const disclosure = navigation ? undefined : detailsLabel;
  const hasItems = (list?.items.length ?? 0) > 0;
  const heading =
    title != null && title !== '' ? <h3 style={{ marginTop: 0 }}>{title}</h3> : null;
  const cancel = onCancel && (
    <Button variant="tertiary" onPress={onCancel}>
      Cancel
    </Button>
  );
  const details = (
    <>
      <ReviewFilterBar groups={filterGroups} />
      {filterAccessory != null && (
        <div className="apme-review-filter-accessory">{filterAccessory}</div>
      )}
      {hasItems && list ? (
        <NodeReviewList
          {...list}
          defaultExpanded={navigation ? false : list.defaultExpanded}
        />
      ) : (
        <div style={{ padding: 24, textAlign: 'center', opacity: 0.65 }}>
          {emptyMessage}
        </div>
      )}
      {children}
    </>
  );

  return (
    <Card className="apme-workflow-review-card" style={{ marginBottom: 16 }}>
      <CardBody className="apme-workflow-review-content">
        <div className="apme-review-step-header">
          <div className="apme-review-step-header__text">
            {!disclosure && heading}
            {description != null && description !== '' && (
              <div className="apme-review-step-header__description">
                {description}
              </div>
            )}
          </div>
          {next && (
            <div className="apme-review-step-header__actions">
              <WorkflowNextBar
                placement="header"
                label={next.label}
                summary={disclosure ? undefined : next.summary}
                onNext={next.onNext}
                isDisabled={next.isDisabled}
                isLoading={next.isLoading}
                secondary={disclosure ? undefined : cancel ?? next.secondary}
              />
            </div>
          )}
          {!disclosure && !next && cancel && (
            <div className="apme-review-step-header__actions">{cancel}</div>
          )}
        </div>

        {disclosure ? (
          <Accordion defaultExpanded={false}>
            <AccordionTrigger title={disclosure} />
            <AccordionPanel>
              {heading}
              {(next?.summary || cancel || next?.secondary) && (
                <Flex align="center" justify="between" gap="2">
                  {next?.summary && (
                    <Text color="secondary">{next.summary}</Text>
                  )}
                  {cancel ?? next?.secondary}
                </Flex>
              )}
              {details}
            </AccordionPanel>
          </Accordion>
        ) : navigation && detailsLabel ? (
          <WorkflowReviewDisclosure>{details}</WorkflowReviewDisclosure>
        ) : details}
      </CardBody>
      {afterBody}
    </Card>
  );
}
