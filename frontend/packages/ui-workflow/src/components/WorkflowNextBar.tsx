/**
 * Workflow primary CTA: Next + short summary of what the next step does.
 */

import { Button, Flex, Tooltip, TooltipTrigger } from '@backstage/ui';
import { RiArrowRightLine } from '@remixicon/react';
import { createContext, useContext, type ReactNode } from 'react';
import { createPortal } from 'react-dom';

export const WorkflowNavigationContext = createContext<{
  primary: HTMLDivElement | null;
  bulk: HTMLDivElement | null;
} | null>(null);

export interface WorkflowNextConfig {
  label?: string;
  summary?: string;
  onNext: () => void;
  isLoading?: boolean;
  isDisabled?: boolean;
  secondary?: ReactNode;
}

export interface WorkflowNextBarProps extends WorkflowNextConfig {
  /**
   * ``header`` — top-right of a review panel (no border).
   * ``panel`` — block under panel content (bordered).
   */
  placement?: 'panel' | 'header';
}

export function WorkflowNextBar({
  label = 'Next',
  summary,
  onNext,
  isLoading,
  isDisabled,
  secondary,
  placement = 'panel',
}: WorkflowNextBarProps) {
  const navigation = useContext(WorkflowNavigationContext);
  const nextButton = (
    <Button
      variant="primary"
      onPress={onNext}
      isPending={isLoading}
      isDisabled={isDisabled || isLoading}
      iconEnd={<RiArrowRightLine aria-hidden />}
    >
      {label}
    </Button>
  );
  if (navigation) {
    return (
      navigation.primary &&
      createPortal(
        <>
          {secondary}
          {!summary ? (
            nextButton
          ) : isDisabled || isLoading ? (
            <span
              className="apme-workflow-disabled-next"
              title={summary}
              role="group"
              aria-label={summary}
            >
              {nextButton}
            </span>
          ) : (
            <TooltipTrigger>
              {nextButton}
              <Tooltip placement="top">{summary}</Tooltip>
            </TooltipTrigger>
          )}
        </>,
        navigation.primary,
      )
    );
  }
  const isHeader = placement === 'header';
  return (
    <div
      className={
        isHeader
          ? 'apme-workflow-next apme-workflow-next--header'
          : 'apme-workflow-next'
      }
    >
      <Flex direction="column" align={isHeader ? 'end' : 'start'} gap="2">
        <Flex gap="2" align="center">
          {secondary}
          {nextButton}
        </Flex>
        {summary && <p className="apme-workflow-next-summary">{summary}</p>}
      </Flex>
    </div>
  );
}
