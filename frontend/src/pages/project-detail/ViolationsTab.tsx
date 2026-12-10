import { useMemo, useState } from 'react';
import { severityClass, severityLabel, severityOrder } from '../../components/severity';
import { RuleId } from '../../components/RuleId';
import type { ViolationDetail } from '../../types/api';

export function ViolationsTab({ violations }: { violations: ViolationDetail[] }) {
  const [expandedRows, setExpandedRows] = useState<Set<number>>(new Set());

  const sorted = useMemo(
    () =>
      [...violations].sort(
        (a, b) =>
          severityOrder(severityClass(a.level, a.rule_id)) -
          severityOrder(severityClass(b.level, b.rule_id)),
      ),
    [violations],
  );

  const toggleRow = (id: number) => {
    setExpandedRows((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  return (
    <div style={{ marginTop: 16 }}>
      {sorted.length === 0 ? (
        <div style={{ padding: 24, textAlign: 'center', opacity: 0.6 }}>
          No violations in the latest check.
        </div>
      ) : (
        <table
          className="pf-v6-c-table pf-m-compact pf-m-grid-md apme-violations-table"
          role="grid"
        >
          <thead>
            <tr role="row">
              <th role="columnheader" className="apme-vt-col-rule">Rule</th>
              <th role="columnheader" className="apme-vt-col-severity">Severity</th>
              <th role="columnheader" className="apme-vt-col-file">File</th>
              <th role="columnheader" className="apme-vt-col-line">Line</th>
              <th role="columnheader" className="apme-vt-col-message">Message</th>
            </tr>
          </thead>
          <tbody>
            {sorted.map((v) => {
              const isExpanded = expandedRows.has(v.id);
              return (
                <tr key={v.id} role="row">
                  <td role="cell">
                    <RuleId ruleId={v.rule_id} />
                  </td>
                  <td role="cell">
                    <span
                      className={`apme-severity ${severityClass(v.level, v.rule_id)}`}
                      style={{ whiteSpace: 'nowrap' }}
                    >
                      {severityLabel(v.level, v.rule_id)}
                    </span>
                  </td>
                  <td role="cell" style={{ fontFamily: 'var(--pf-t--global--font--family--mono)' }}>
                    {v.file}
                  </td>
                  <td role="cell">{v.line ?? ''}</td>
                  <td
                    role="cell"
                    className={`apme-vt-message${isExpanded ? ' expanded' : ''}`}
                    onClick={() => toggleRow(v.id)}
                    onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') toggleRow(v.id); }}
                    tabIndex={0}
                  >
                    {v.message}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
    </div>
  );
}
