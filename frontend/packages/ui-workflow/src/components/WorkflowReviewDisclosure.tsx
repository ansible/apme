import { useState, type ReactNode } from 'react';

export function WorkflowReviewDisclosure({
  children,
}: {
  children: ReactNode;
}) {
  const [opened, setOpened] = useState(false);

  return (
    <details
      className="apme-workflow-review-disclosure"
      onToggle={(event) => {
        if (event.currentTarget.open) setOpened(true);
      }}
    >
      <summary>View all findings and remediations</summary>
      {opened && (
        <div className="apme-workflow-review-disclosure-content">
          {children}
        </div>
      )}
    </details>
  );
}
