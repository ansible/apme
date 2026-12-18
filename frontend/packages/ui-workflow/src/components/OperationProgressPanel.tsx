import { useEffect, useRef } from 'react';
import { Button, Card, CardBody, Badge, Flex } from '@backstage/ui';
import { RiAlertLine, RiErrorWarningLine } from '@remixicon/react';
import { WorkflowProgress } from './WorkflowProgress';
import type { OperationProgress, OperationStatus } from '../types/operation';

export interface OperationProgressPanelProps {
  status: OperationStatus;
  progress: OperationProgress[];
  onCancel: () => void;
  label?: string;
  showTimeline?: boolean;
}

const STATUS_LABELS: Partial<Record<OperationStatus, string>> = {
  connecting: 'Connecting...',
  preparing: 'Preparing...',
  cloning: 'Cloning repository...',
  checking: 'Checking...',
  applying: 'Applying approved fixes...',
};

const PHASE_WEIGHTS: Record<string, { start: number; end: number }> = {
  cloning: { start: 0, end: 5 },
  format: { start: 5, end: 15 },
  tier1: { start: 15, end: 90 },
  scan: { start: 20, end: 85 },
  'graph-tier1': { start: 85, end: 97 },
  ai: { start: 15, end: 90 },
};

function entryProgress(entry: OperationProgress): number | null {
  const weight = PHASE_WEIGHTS[entry.phase];
  if (!weight) return null;

  if (entry.progress != null && entry.progress > 0 && entry.progress <= 1) {
    return weight.start + (weight.end - weight.start) * entry.progress;
  }

  const passMatch = entry.message.match(/Pass (\d+)\/(\d+)/);
  if (passMatch) {
    const current = parseInt(passMatch[1]!, 10);
    const total = parseInt(passMatch[2]!, 10);
    return (
      weight.start + (weight.end - weight.start) * Math.min(current / total, 1)
    );
  }

  if (
    /[Cc]onverged|[Ff]ully converged|Final scan|ready for review/.test(
      entry.message,
    ) ||
    (entry.phase === 'format' && entry.message.startsWith('Formatted '))
  ) {
    return weight.end;
  }

  return weight.start + 1;
}

function validatorPercentage(
  status: OperationStatus,
  progress: OperationProgress[],
): number | undefined {
  if (status !== 'checking') return undefined;

  for (let index = progress.length - 1; index >= 0; index -= 1) {
    const entry = progress[index]!;
    if (entry.phase !== 'scan') continue;
    const fraction = entry.progress;
    // The scanner only measures the validator batch. Preparation and the
    // work after the last validator do not have a measured percentage.
    return fraction != null && fraction > 0 && fraction < 1
      ? fraction * 100
      : undefined;
  }
  return undefined;
}

export function OperationProgressPanel({
  status,
  progress,
  onCancel,
  label: labelOverride,
  showTimeline = true,
}: OperationProgressPanelProps) {
  const endRef = useRef<HTMLDivElement>(null);
  const highWaterRef = useRef(0);

  useEffect(() => {
    if (showTimeline) endRef.current?.scrollIntoView?.({ behavior: 'smooth' });
  }, [progress.length, showTimeline]);

  const label = labelOverride ?? STATUS_LABELS[status] ?? 'Processing...';

  let pct: number | undefined;
  if (status === 'complete') {
    pct = 100;
    highWaterRef.current = 0;
  } else if (status === 'error') {
    pct = undefined;
  } else if (!showTimeline) {
    pct = validatorPercentage(status, progress);
  } else {
    const phaseStart = status === 'cloning' ? 4 : status === 'checking' ? 6 : 1;
    highWaterRef.current = progress.reduce(
      (value, entry) => Math.max(value, entryProgress(entry) ?? 0),
      Math.max(highWaterRef.current, phaseStart),
    );
    pct = Math.min(highWaterRef.current, 99);
  }

  return (
    <Card style={{ marginBottom: 16 }}>
      <CardBody>
        <Flex gap="3" align="center">
          <div style={{ flex: 1 }}>
            <h2>{label}</h2>
          </div>
          <div>
            <Button variant="secondary" onPress={onCancel}>
              Cancel
            </Button>
          </div>
        </Flex>
        <WorkflowProgress
          value={pct}
          label={label}
          showActivity={!showTimeline}
          style={{ marginTop: 16 }}
        />
        {showTimeline && (
          <div
            className="apme-timeline"
            style={{ marginTop: 16, maxHeight: 200, overflowY: 'auto' }}
          >
            {progress.map((entry, i) => {
              const level = entry.level ?? 2;
              const labelColor =
                level >= 4
                  ? 'var(--bui-fg-danger)'
                  : level >= 3
                    ? 'var(--bui-fg-warning)'
                    : undefined;
              const msgStyle: React.CSSProperties =
                level >= 4
                  ? { color: 'var(--bui-fg-danger)' }
                  : level >= 3
                    ? { color: 'var(--bui-fg-warning)' }
                    : level <= 1
                      ? { opacity: 0.6 }
                      : {};
              const icon =
                level >= 4 ? (
                  <RiErrorWarningLine
                    size={16}
                    aria-label="Error"
                    style={{ color: 'var(--bui-fg-danger)' }}
                  />
                ) : level >= 3 ? (
                  <RiAlertLine
                    size={16}
                    aria-label="Warning"
                    style={{ color: 'var(--bui-fg-warning)' }}
                  />
                ) : null;
              return (
                <div key={i} className="apme-timeline-entry">
                  <Badge size="small" style={{ color: labelColor }}>
                    {entry.phase}
                  </Badge>
                  {icon && <span style={{ marginLeft: 4 }}>{icon}</span>}
                  <span style={{ marginLeft: 8, ...msgStyle }}>
                    {entry.message}
                  </span>
                </div>
              );
            })}
            <div ref={endRef} />
          </div>
        )}
      </CardBody>
    </Card>
  );
}
