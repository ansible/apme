import { useCallback, useMemo, useState } from 'react';
import { useNavigate } from 'react-router';
import { severityClass } from '../../components/severity';
import { Badge, Button, Card, CardBody, Flex, FlexItem, Label } from '@patternfly/react-core';
import { ExclamationCircleIcon, ExclamationTriangleIcon, ShieldAltIcon } from '@patternfly/react-icons';
import { useApmeApi } from '../../api/apmeApiAdapter';
import { getProjectSbom } from '../../services/api';
import type { DepHealthSummary, ProjectDependencies } from '../../types/api';

export function DependenciesTab({ dependencies, depHealth, loading, projectId }: { dependencies: ProjectDependencies | null; depHealth: DepHealthSummary | null; loading: boolean; projectId?: string }) {
  const api = useApmeApi();
  const navigate = useNavigate();
  const [downloading, setDownloading] = useState(false);

  const collHealthMap = useMemo(() => {
    const map = new Map<string, { finding_count: number; critical: number; error: number; high: number; medium: number; low: number; info: number }>();
    if (!depHealth) return map;
    for (const f of depHealth.collection_findings) {
      map.set(f.fqcn, f);
    }
    return map;
  }, [depHealth]);

  const pkgCveMap = useMemo(() => {
    const map = new Map<string, { count: number; hasCritical: boolean }>();
    if (!depHealth) return map;
    for (const cve of depHealth.python_cves) {
      const match = cve.message.match(/^([a-zA-Z0-9_.-]+)==/);
      if (!match?.[1]) continue;
      const pkg = match[1].toLowerCase();
      const existing = map.get(pkg) ?? { count: 0, hasCritical: false };
      existing.count += cve.occurrence_count;
      const cls = severityClass(cve.level);
      if (cls === 'critical' || cls === 'error' || cls === 'high') existing.hasCritical = true;
      map.set(pkg, existing);
    }
    return map;
  }, [depHealth]);

  const handleSbomDownload = useCallback(async () => {
    if (!projectId) return;
    setDownloading(true);
    try {
      const blob = await getProjectSbom(projectId, api);
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      const safeId = projectId.replace(/[^a-zA-Z0-9_-]/g, '_');
      a.download = `sbom-${safeId}.cdx.json`;
      a.style.display = 'none';
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      window.setTimeout(() => URL.revokeObjectURL(url), 0);
    } catch {
      alert('Failed to download SBOM. Make sure a scan has been run.');
    } finally {
      setDownloading(false);
    }
  }, [projectId, api]);

  if (loading && !dependencies) {
    return (
      <div style={{ marginTop: 16, padding: 24, textAlign: 'center', opacity: 0.6 }}>
        Loading dependencies...
      </div>
    );
  }

  if (!dependencies) {
    return (
      <div style={{ marginTop: 16, padding: 24, textAlign: 'center', opacity: 0.6 }}>
        No dependency information available. Run a check to collect dependencies.
      </div>
    );
  }

  const hasCollections = dependencies.collections.length > 0;
  const hasPackages = dependencies.python_packages.length > 0;
  const hasAnsibleCore = !!dependencies.ansible_core_version;

  if (!hasCollections && !hasPackages && !hasAnsibleCore) {
    return (
      <div style={{ marginTop: 16, padding: 24, textAlign: 'center', opacity: 0.6 }}>
        No dependency information available. Run a check to collect dependencies.
      </div>
    );
  }

  return (
    <div style={{ marginTop: 16 }}>
      <Flex justifyContent={{ default: 'justifyContentFlexEnd' }} style={{ marginBottom: 12 }}>
        <Button
          variant="secondary"
          size="sm"
          isDisabled={downloading}
          onClick={handleSbomDownload}
        >
          {downloading ? 'Downloading...' : 'Download SBOM (CycloneDX)'}
        </Button>
      </Flex>

      {depHealth && (depHealth.collection_findings.length > 0 || depHealth.python_cves.length > 0) && (
        <Card style={{ marginBottom: 16, borderLeft: '4px solid var(--pf-t--global--color--status--warning--default)' }}>
          <CardBody>
            <h3 style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8 }}>
              <ShieldAltIcon />
              Dependency Health Summary
            </h3>
            <Flex gap={{ default: 'gapLg' }}>
              {depHealth.collection_findings.length > 0 && (
                <FlexItem>
                  <span style={{ fontWeight: 600 }}>
                    {depHealth.collection_findings.reduce((s, c) => s + c.finding_count, 0)}
                  </span>{' '}
                  collection findings in{' '}
                  <span style={{ fontWeight: 600 }}>
                    {depHealth.collection_findings.length}
                  </span>{' '}
                  collection{depHealth.collection_findings.length !== 1 ? 's' : ''}
                </FlexItem>
              )}
              {depHealth.python_cves.length > 0 && (
                <FlexItem>
                  <ExclamationCircleIcon style={{ color: 'var(--pf-t--global--color--status--danger--default)', marginRight: 4 }} />
                  <span style={{ fontWeight: 600 }}>
                    {depHealth.python_cves.length}
                  </span>{' '}
                  Python CVE{depHealth.python_cves.length !== 1 ? 's' : ''} detected
                </FlexItem>
              )}
            </Flex>
          </CardBody>
        </Card>
      )}

      {hasAnsibleCore && (
        <Card style={{ marginBottom: 16 }}>
          <CardBody>
            <h3 style={{ marginBottom: 8 }}>Ansible Core</h3>
            <div style={{ fontFamily: 'var(--pf-t--global--font--family--mono)' }}>
              ansible-core=={dependencies.ansible_core_version}
            </div>
          </CardBody>
        </Card>
      )}

      {hasCollections && (
        <Card style={{ marginBottom: 16 }}>
          <CardBody>
            <h3 style={{ marginBottom: 8 }}>Collections ({dependencies.collections.length})</h3>
            <table className="pf-v6-c-table pf-m-compact pf-m-grid-md" role="grid">
              <thead>
                <tr role="row">
                  <th role="columnheader">FQCN</th>
                  <th role="columnheader">Version</th>
                  <th role="columnheader">Source</th>
                  <th role="columnheader">Findings</th>
                </tr>
              </thead>
              <tbody>
                {dependencies.collections.map((c) => {
                  const h = collHealthMap.get(c.fqcn);
                  const hasCritical = h && (h.critical > 0 || h.error > 0);
                  return (
                  <tr
                    key={`${c.fqcn}-${c.version}`}
                    role="row"
                    tabIndex={0}
                    style={{ cursor: 'pointer' }}
                    onClick={() => navigate(`/collections/${encodeURIComponent(c.fqcn)}`)}
                    onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); navigate(`/collections/${encodeURIComponent(c.fqcn)}`); } }}
                  >
                    <td role="cell" style={{ fontFamily: 'var(--pf-t--global--font--family--mono)', fontWeight: 600 }}>
                      {c.fqcn}
                    </td>
                    <td role="cell">{c.version}</td>
                    <td role="cell" style={{ opacity: 0.7 }}>{c.source}</td>
                    <td role="cell">
                      {h ? (
                        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                          {hasCritical && <ExclamationCircleIcon style={{ color: 'var(--pf-t--global--color--status--danger--default)' }} />}
                          {h.high > 0 && <ExclamationTriangleIcon style={{ color: 'var(--pf-t--global--color--status--warning--default)' }} />}
                          <Badge isRead={!hasCritical}>{h.finding_count}</Badge>
                        </span>
                      ) : (
                        <span style={{ opacity: 0.4 }}>&mdash;</span>
                      )}
                    </td>
                  </tr>
                  );
                })}
              </tbody>
            </table>
          </CardBody>
        </Card>
      )}

      {hasPackages && (
        <Card style={{ marginBottom: 16 }}>
          <CardBody>
            <h3 style={{ marginBottom: 8 }}>Python Packages ({dependencies.python_packages.length})</h3>
            <table className="pf-v6-c-table pf-m-compact pf-m-grid-md" role="grid">
              <thead>
                <tr role="row">
                  <th role="columnheader">Package</th>
                  <th role="columnheader">Version</th>
                  <th role="columnheader">CVEs</th>
                </tr>
              </thead>
              <tbody>
                {dependencies.python_packages.map((p) => {
                  const cveInfo = pkgCveMap.get(p.name.toLowerCase());
                  return (
                  <tr
                    key={`${p.name}-${p.version}`}
                    role="row"
                    tabIndex={0}
                    style={{ cursor: 'pointer' }}
                    onClick={() => navigate(`/python-packages/${encodeURIComponent(p.name)}`)}
                    onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); navigate(`/python-packages/${encodeURIComponent(p.name)}`); } }}
                  >
                    <td role="cell" style={{ fontFamily: 'var(--pf-t--global--font--family--mono)', fontWeight: 600 }}>
                      {p.name}
                    </td>
                    <td role="cell">{p.version}</td>
                    <td role="cell">
                      {cveInfo ? (
                        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                          {cveInfo.hasCritical && <ExclamationCircleIcon style={{ color: 'var(--pf-t--global--color--status--danger--default)' }} />}
                          <Badge isRead={!cveInfo.hasCritical}>{cveInfo.count}</Badge>
                        </span>
                      ) : (
                        <span style={{ opacity: 0.4 }}>&mdash;</span>
                      )}
                    </td>
                  </tr>
                  );
                })}
              </tbody>
            </table>
          </CardBody>
        </Card>
      )}

      {depHealth && depHealth.python_cves.length > 0 && (
        <Card style={{ marginBottom: 16, borderLeft: '4px solid var(--pf-t--global--color--status--danger--default)' }}>
          <CardBody>
            <h3 style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8 }}>
              <ExclamationCircleIcon style={{ color: 'var(--pf-t--global--color--status--danger--default)' }} />
              Python CVEs ({depHealth.python_cves.length})
            </h3>
            <table className="pf-v6-c-table pf-m-compact" role="grid">
              <thead>
                <tr role="row">
                  <th role="columnheader" style={{ width: 90 }}>Severity</th>
                  <th role="columnheader" style={{ width: 160 }}>CVE / Rule</th>
                  <th role="columnheader">Details</th>
                  <th role="columnheader" style={{ width: 100 }}>Occurrences</th>
                </tr>
              </thead>
              <tbody>
                {depHealth.python_cves.map((cve, i) => {
                  const cls = severityClass(cve.level);
                  const cveId = cve.message.match(/CVE-\d{4}-\d+/)?.[0] ?? cve.rule_id;
                  return (
                    <tr key={`${cve.rule_id}-${i}`} role="row">
                      <td role="cell">
                        <Label
                          color={cls === 'critical' || cls === 'error' ? 'red' : cls === 'high' ? 'orange' : cls === 'medium' ? 'yellow' : 'blue'}
                          isCompact
                        >
                          {cls.toUpperCase()}
                        </Label>
                      </td>
                      <td role="cell">
                        <span style={{ fontFamily: 'var(--pf-t--global--font--family--mono)', fontWeight: 600 }}>
                          {cveId}
                        </span>
                      </td>
                      <td role="cell" style={{ fontSize: 13 }}>{cve.message}</td>
                      <td role="cell"><Badge isRead>{cve.occurrence_count}</Badge></td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </CardBody>
        </Card>
      )}

      {dependencies.requirements_files.length > 0 && (
        <Card>
          <CardBody>
            <h3 style={{ marginBottom: 8 }}>Requirements Files</h3>
            <ul style={{ margin: 0, paddingLeft: 20 }}>
              {dependencies.requirements_files.map((f) => (
                <li key={f} style={{ fontFamily: 'var(--pf-t--global--font--family--mono)' }}>{f}</li>
              ))}
            </ul>
          </CardBody>
        </Card>
      )}
    </div>
  );
}
