'use client';

/**
 * Codebase Audit Dashboard
 *
 * Comprehensive codebase security and quality analysis:
 * - SAST (Static Application Security Testing)
 * - Bug Detection
 * - Secrets Scanning
 * - Dependency Vulnerabilities
 * - Code Metrics
 */

import { useState, useEffect, useCallback, type ReactNode } from 'react';
import { useBackend } from '@/components/BackendSelector';
import { useAuth } from '@/context/AuthContext';
import { PanelErrorBoundary } from '@/components/PanelErrorBoundary';
import { NotAvailable, ServerValue } from '@/components/shared/ServerValue';
import { useSWRFetch } from '@/hooks/useSWRFetch';

// Types matching backend models
type ScanType = 'comprehensive' | 'sast' | 'bugs' | 'secrets' | 'dependencies' | 'metrics';
type ScanStatus = 'pending' | 'running' | 'completed' | 'failed';
type FindingSeverity = 'critical' | 'high' | 'medium' | 'low' | 'info';
type FindingStatus = 'open' | 'dismissed' | 'fixed' | 'false_positive' | 'accepted_risk';

interface Finding {
  id: string;
  scan_id: string;
  scan_type: ScanType;
  severity: FindingSeverity;
  title: string;
  description: string;
  file_path: string;
  line_number?: number;
  column_number?: number;
  code_snippet?: string;
  cwe_id?: string;
  owasp_category?: string;
  remediation?: string;
  status: FindingStatus;
  dismissed_by?: string;
  dismissed_at?: string;
  created_at: string;
}

interface ScanResult {
  id: string;
  tenant_id: string;
  scan_type: ScanType;
  status: ScanStatus;
  target_path: string;
  started_at: string;
  completed_at?: string;
  findings_count: number;
  duration_seconds?: number;
  error_message?: string;
}

interface Dashboard {
  /** Counts open findings only. */
  summary: {
    total_findings: number;
    severity_counts: Record<FindingSeverity, number>;
    type_counts: Record<string, number>;
  };
  recent_scans: ScanResult[];
}

interface CodeMetrics {
  total_lines: number;
  files_analyzed: number;
  average_complexity: number;
  maintainability_index: number;
  hotspots?: Array<{
    file_path: string;
    complexity: number;
    lines_of_code?: number;
  }>;
}

const SEVERITY_CONFIG: Record<FindingSeverity, { color: string; bgColor: string; icon: string }> = {
  critical: { color: 'text-red-400', bgColor: 'bg-red-500/20 border-red-500/40', icon: '!!' },
  high: { color: 'text-orange-400', bgColor: 'bg-orange-500/20 border-orange-500/40', icon: '!' },
  medium: { color: 'text-yellow-400', bgColor: 'bg-yellow-500/20 border-yellow-500/40', icon: '~' },
  low: { color: 'text-blue-400', bgColor: 'bg-blue-500/20 border-blue-500/40', icon: '-' },
  info: { color: 'text-gray-400', bgColor: 'bg-gray-500/20 border-gray-500/40', icon: 'i' },
};

const SCAN_TYPE_LABELS: Record<ScanType, { label: string; description: string }> = {
  comprehensive: { label: 'Comprehensive', description: 'Full security audit' },
  sast: { label: 'SAST', description: 'Static application security testing' },
  bugs: { label: 'Bugs', description: 'Bug detection and code quality' },
  secrets: { label: 'Secrets', description: 'Hardcoded secrets detection' },
  dependencies: { label: 'Dependencies', description: 'Vulnerable dependencies' },
  metrics: { label: 'Metrics', description: 'Code quality metrics' },
};

/** A metrics scan measures the code. It looks for no findings. */
const FINDING_TYPES: ScanType[] = ['sast', 'bugs', 'secrets', 'dependencies'];

const SCANNER_NOTE =
  "The server doesn't say when one of its scanners failed. It can then send examples or leave findings out.";

type Answer = Record<string, unknown>;

const isRecord = (value: unknown): value is Answer => typeof value === 'object' && value !== null;
const hasNumbers = (value: unknown, fields: string[]) =>
  isRecord(value) && fields.every((field) => Number.isFinite(value[field]));
const hasTexts = (value: unknown, fields: string[]) =>
  isRecord(value) && fields.every((field) => typeof value[field] === 'string');

const isScanList = (value: unknown): value is ScanResult[] =>
  Array.isArray(value) &&
  value.every((scan) => hasTexts(scan, ['id', 'scan_type', 'status', 'started_at']));
const isFinding = (value: unknown): value is Finding =>
  hasTexts(value, ['id', 'title', 'status']) && (value as Finding).severity in SEVERITY_CONFIG;

function readDashboard(answer: Answer): Dashboard | null {
  const { summary, recent_scans: recentScans } = answer;
  const isComplete =
    isRecord(summary) &&
    hasNumbers(summary, ['total_findings']) &&
    hasNumbers(summary.severity_counts, Object.keys(SEVERITY_CONFIG)) &&
    hasNumbers(summary.type_counts, FINDING_TYPES) &&
    isScanList(recentScans);
  return isComplete ? (answer as unknown as Dashboard) : null;
}

const readScans = ({ scans }: Answer) => (isScanList(scans) ? scans : null);
const readFindings = ({ findings, total }: Answer) =>
  Array.isArray(findings) && findings.every(isFinding) && typeof total === 'number' ? { findings, total } : null;
function readMetrics({ metrics }: Answer): CodeMetrics | null {
  const needed = ['total_lines', 'files_analyzed', 'average_complexity', 'maintainability_index'];
  return hasNumbers(metrics, needed) ? (metrics as CodeMetrics) : null;
}

interface ServerAnswer<T> {
  value: T | null;
  error: Error | null;
  isLoading: boolean;
}

/** Ask for one part of the audit. The value is null unless the latest answer was complete. */
function useCodebaseAnswer<T>(address: string | null, baseUrl: string, read: (a: Answer) => T | null) {
  const { data, error, isLoading, mutate } = useSWRFetch<Answer>(address, { baseUrl });
  const value = !error && isRecord(data?.data) ? read(data.data) : null;
  return { value, error, isLoading, refresh: mutate };
}

/** Like ServerValue, but "Sign in to see this" would not help someone who is signed in. */
function AuditValue<T>(props: ServerAnswer<T> & { children: (value: T) => ReactNode }) {
  const { tokens } = useAuth();
  if (tokens && (props.error as { status?: number } | null)?.status === 401) {
    return <NotAvailable reason="The server didn't accept your sign-in for this." />;
  }
  return (
    <>
      <ServerValue {...props} />
      {props.value !== null && <p className="mt-4 text-xs text-[var(--muted)]">{SCANNER_NOTE}</p>}
    </>
  );
}

type TabId = 'dashboard' | 'findings' | 'scans' | 'metrics';

export default function CodebaseAuditPage() {
  const { config: backendConfig } = useBackend();
  const { tokens } = useAuth();
  const [activeTab, setActiveTab] = useState<TabId>('dashboard');
  const [error, setError] = useState<string | null>(null);

  const [metrics, setMetrics] = useState<Omit<ServerAnswer<CodeMetrics>, 'isLoading'> | null>(null);

  // Findings state
  const [findingsFilter, setFindingsFilter] = useState<{
    severity?: FindingSeverity;
    type?: ScanType;
    status?: FindingStatus;
  }>({ status: 'open' });

  // New scan state
  const [targetPath, setTargetPath] = useState('.');
  const [selectedScanTypes, setSelectedScanTypes] = useState<ScanType[]>(['sast', 'bugs']);
  const [scanning, setScanning] = useState(false);

  const addressOn = (tab: TabId, path: string) => (activeTab === tab ? `/api/v1/codebase/${path}` : null);
  const api = backendConfig.api;
  const dashboard = useCodebaseAnswer(addressOn('dashboard', 'dashboard'), api, readDashboard);
  const scans = useCodebaseAnswer(addressOn('scans', 'scans'), api, readScans);
  const filters = new URLSearchParams(
    Object.entries(findingsFilter).filter((entry): entry is [string, FindingStatus] => !!entry[1])
  );
  const findings = useCodebaseAnswer(addressOn('findings', `findings?${filters}`), api, readFindings);

  const fetchMetrics = useCallback(async () => {
    try {
      const response = await fetch(`${backendConfig.api}/api/v1/codebase/metrics`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          ...(tokens?.access_token && { Authorization: `Bearer ${tokens.access_token}` }),
        },
        body: JSON.stringify({ target_path: '.' }),
      });

      if (!response.ok) throw Object.assign(new Error('No metrics'), { status: response.status });
      const data = await response.json();
      setMetrics({ value: readMetrics(data?.data ?? {}), error: null });
    } catch (err) {
      setMetrics({ value: null, error: err as Error });
    }
  }, [backendConfig.api, tokens?.access_token]);

  const startScan = async () => {
    try {
      setScanning(true);
      setError(null);

      const response = await fetch(`${backendConfig.api}/api/v1/codebase/scan`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          ...(tokens?.access_token && { Authorization: `Bearer ${tokens.access_token}` }),
        },
        body: JSON.stringify({
          target_path: targetPath,
          scan_types: selectedScanTypes,
        }),
      });

      if (!response.ok) throw new Error('Failed to start scan');

      // Refresh data after scan
      await dashboard.refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Scan failed');
    } finally {
      setScanning(false);
    }
  };

  const dismissFinding = async (findingId: string, reason: string, status: FindingStatus) => {
    try {
      const response = await fetch(
        `${backendConfig.api}/api/v1/codebase/findings/${findingId}/dismiss`,
        {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            ...(tokens?.access_token && { Authorization: `Bearer ${tokens.access_token}` }),
          },
          body: JSON.stringify({ reason, status }),
        }
      );

      if (!response.ok) throw new Error('Failed to dismiss finding');
      await findings.refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to dismiss finding');
    }
  };

  useEffect(() => {
    if (activeTab === 'metrics') fetchMetrics();
  }, [activeTab, fetchMetrics]);

  return (
    <div className="container mx-auto px-4 py-6 max-w-6xl">
      {/* Header */}
      <div className="mb-6">
        <h1 className="text-2xl font-theme-data font-bold text-[var(--text)]">Codebase Audit</h1>
        <p className="text-[var(--muted)] text-sm mt-1">
          Security scanning, bug detection, and code quality analysis
        </p>
      </div>

      {/* Tab Navigation */}
      <div className="flex gap-2 mb-6 border-b border-[var(--border)]">
        {(['dashboard', 'findings', 'scans', 'metrics'] as TabId[]).map((tab) => (
          <button
            key={tab}
            onClick={() => setActiveTab(tab)}
            className={`px-4 py-2 font-theme-data text-sm border-b-2 transition-colors capitalize ${
              activeTab === tab
                ? 'border-[var(--accent)] text-[var(--accent)]'
                : 'border-transparent text-[var(--muted)] hover:text-[var(--text)]'
            }`}
          >
            {tab}
          </button>
        ))}
      </div>

      {/* Error Display */}
      {error && (
        <div className="mb-4 p-3 bg-red-500/20 border border-red-500/40 rounded text-red-400 text-sm">
          {error}
          <button onClick={() => setError(null)} className="ml-2 text-red-300 hover:text-red-200">
            [dismiss]
          </button>
        </div>
      )}

      {/* Tab Content */}
      <PanelErrorBoundary panelName={`Codebase ${activeTab}`}>
        {activeTab === 'dashboard' && (
          <DashboardView
            dashboard={dashboard}
            targetPath={targetPath}
            setTargetPath={setTargetPath}
            selectedScanTypes={selectedScanTypes}
            setSelectedScanTypes={setSelectedScanTypes}
            onStartScan={startScan}
            scanning={scanning}
          />
        )}

        {activeTab === 'findings' && (
          <FindingsView
            answer={findings}
            filter={findingsFilter}
            setFilter={setFindingsFilter}
            onDismiss={dismissFinding}
          />
        )}

        {activeTab === 'scans' && (
          <AuditValue {...scans}>{(list) => <ScansView scans={list} />}</AuditValue>
        )}

        {activeTab === 'metrics' && (
          <AuditValue value={null} error={null} {...metrics} isLoading={!metrics}>
            {(value) => <MetricsView metrics={value} />}
          </AuditValue>
        )}
      </PanelErrorBoundary>
    </div>
  );
}

// Dashboard View Component
function DashboardView({
  dashboard,
  targetPath,
  setTargetPath,
  selectedScanTypes,
  setSelectedScanTypes,
  onStartScan,
  scanning,
}: {
  dashboard: ServerAnswer<Dashboard>;
  targetPath: string;
  setTargetPath: (path: string) => void;
  selectedScanTypes: ScanType[];
  setSelectedScanTypes: (types: ScanType[]) => void;
  onStartScan: () => void;
  scanning: boolean;
}) {
  const data = dashboard.value;

  return (
    <div className="space-y-6">
      <AuditValue {...dashboard}>{(value) => <SummaryStats {...value} />}</AuditValue>

      {/* New Scan Panel */}
      <div className="border border-[var(--border)] rounded p-4 bg-[var(--surface)]">
        <h3 className="font-theme-data font-bold mb-4">Start New Scan</h3>
        <div className="space-y-4">
          <div>
            <label className="block text-sm text-[var(--muted)] mb-1">Target Path</label>
            <input
              type="text"
              value={targetPath}
              onChange={(e) => setTargetPath(e.target.value)}
              className="w-full px-3 py-2 bg-[var(--background)] border border-[var(--border)] rounded font-theme-data text-sm"
              placeholder="."
            />
          </div>
          <div>
            <label className="block text-sm text-[var(--muted)] mb-2">Scan Types</label>
            <div className="flex flex-wrap gap-2">
              {(Object.keys(SCAN_TYPE_LABELS) as ScanType[])
                .filter((t) => t !== 'comprehensive')
                .map((type) => (
                  <button
                    key={type}
                    onClick={() =>
                      setSelectedScanTypes(
                        selectedScanTypes.includes(type)
                          ? selectedScanTypes.filter((t) => t !== type)
                          : [...selectedScanTypes, type]
                      )
                    }
                    className={`px-3 py-1 text-sm font-theme-data rounded border transition-colors ${
                      selectedScanTypes.includes(type)
                        ? 'bg-[var(--accent)]/20 border-[var(--accent)] text-[var(--accent)]'
                        : 'bg-[var(--surface)] border-[var(--border)] text-[var(--muted)] hover:text-[var(--text)]'
                    }`}
                  >
                    {SCAN_TYPE_LABELS[type].label}
                  </button>
                ))}
            </div>
          </div>
          <button
            onClick={onStartScan}
            disabled={scanning || selectedScanTypes.length === 0}
            className="px-4 py-2 bg-[var(--accent)] text-[var(--background)] font-theme-data text-sm rounded hover:opacity-90 disabled:opacity-50 disabled:cursor-not-allowed"
          >
            {scanning ? 'Scanning...' : 'Start Scan'}
          </button>
        </div>
      </div>

      {/* Recent Scans */}
      {data && data.recent_scans.length > 0 && (
        <div className="border border-[var(--border)] rounded p-4 bg-[var(--surface)]">
          <h3 className="font-theme-data font-bold mb-4">Recent Scans</h3>
          <div className="space-y-2">
            {data.recent_scans.slice(0, 5).map((scan) => (
              <div
                key={scan.id}
                className="flex items-center justify-between p-2 border border-[var(--border)] rounded text-sm"
              >
                <div className="flex items-center gap-3">
                  <span className={`font-theme-data ${scan.status === 'completed' ? 'text-green-400' : scan.status === 'running' ? 'text-cyan-400' : 'text-yellow-400'}`}>
                    [{scan.status}]
                  </span>
                  <span className="text-[var(--muted)]">{scan.scan_type}</span>
                </div>
                <div className="flex items-center gap-4 text-[var(--muted)]">
                  <span>{scan.findings_count} findings</span>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

function SummaryStats({ summary, recent_scans: recentScans }: Dashboard) {
  const { total_findings: open, severity_counts: counts, type_counts: types } = summary;
  const lookedForFindings = recentScans.some(
    (scan) => scan.status === 'completed' && scan.scan_type !== 'metrics'
  );
  if (open === 0 && !lookedForFindings) {
    return <p className="text-sm text-[var(--muted)]">No recent scan has looked for findings.</p>;
  }

  return (
    <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
      <StatCard label="Open Findings" value={open} severity="info" />
      <StatCard label="Critical" value={counts.critical} severity="critical" />
      <StatCard label="High" value={counts.high} severity="high" />
      <StatCard label="Medium" value={counts.medium} severity="medium" />
      {FINDING_TYPES.map((type) => (
        <StatCard key={type} label={SCAN_TYPE_LABELS[type].label} value={types[type]} severity="info" />
      ))}
    </div>
  );
}

// Stat Card Component
function StatCard({
  label,
  value,
  severity,
}: {
  label: string;
  value: number;
  severity: FindingSeverity;
}) {
  const config = SEVERITY_CONFIG[severity];
  return (
    <div className={`border rounded p-4 ${config.bgColor}`}>
      <div className={`text-2xl font-theme-data font-bold ${config.color}`}>{value}</div>
      <div className="text-sm text-[var(--muted)]">{label}</div>
    </div>
  );
}

// Findings View Component
function FindingsView({
  answer,
  filter,
  setFilter,
  onDismiss,
}: {
  answer: ServerAnswer<{ findings: Finding[]; total: number }>;
  filter: { severity?: FindingSeverity; type?: ScanType; status?: FindingStatus };
  setFilter: (f: typeof filter) => void;
  onDismiss: (id: string, reason: string, status: FindingStatus) => void;
}) {
  const [expandedId, setExpandedId] = useState<string | null>(null);

  return (
    <div className="space-y-4">
      {/* Filters */}
      <div className="flex flex-wrap gap-4 p-4 border border-[var(--border)] rounded bg-[var(--surface)]">
        <div>
          <label className="block text-xs text-[var(--muted)] mb-1">Severity</label>
          <select
            value={filter.severity || ''}
            onChange={(e) => setFilter({ ...filter, severity: (e.target.value || undefined) as FindingSeverity })}
            className="px-2 py-1 bg-[var(--background)] border border-[var(--border)] rounded text-sm font-theme-data"
          >
            <option value="">All</option>
            {(['critical', 'high', 'medium', 'low', 'info'] as FindingSeverity[]).map((s) => (
              <option key={s} value={s}>{s}</option>
            ))}
          </select>
        </div>
        <div>
          <label className="block text-xs text-[var(--muted)] mb-1">Type</label>
          <select
            value={filter.type || ''}
            onChange={(e) => setFilter({ ...filter, type: (e.target.value || undefined) as ScanType })}
            className="px-2 py-1 bg-[var(--background)] border border-[var(--border)] rounded text-sm font-theme-data"
          >
            <option value="">All</option>
            {FINDING_TYPES.map((t) => (
              <option key={t} value={t}>{SCAN_TYPE_LABELS[t].label}</option>
            ))}
          </select>
        </div>
        <div>
          <label className="block text-xs text-[var(--muted)] mb-1">Status</label>
          <select
            value={filter.status || ''}
            onChange={(e) => setFilter({ ...filter, status: (e.target.value || undefined) as FindingStatus })}
            className="px-2 py-1 bg-[var(--background)] border border-[var(--border)] rounded text-sm font-theme-data"
          >
            {(['open', 'dismissed', 'fixed', 'false_positive', 'accepted_risk'] as FindingStatus[]).map((s) => (
              <option key={s} value={s}>{s.replace('_', ' ')}</option>
            ))}
          </select>
        </div>
      </div>

      <AuditValue {...answer}>
        {({ findings, total }) => (
          <div className="space-y-2">
            {findings.length < total && (
              <p className="text-sm text-[var(--muted)]">
                The first {findings.length} of {total} findings. Use the filters to see others.
              </p>
            )}
            {findings.length === 0 && (
              <div className="text-center py-8 text-[var(--muted)]">
                The server lists no findings for this choice
              </div>
            )}
            {findings.map((finding) => (
              <FindingCard
                key={finding.id}
                finding={finding}
                expanded={expandedId === finding.id}
                onToggle={() => setExpandedId(expandedId === finding.id ? null : finding.id)}
                onDismiss={onDismiss}
              />
            ))}
          </div>
        )}
      </AuditValue>
    </div>
  );
}

// Finding Card Component
function FindingCard({
  finding,
  expanded,
  onToggle,
  onDismiss,
}: {
  finding: Finding;
  expanded: boolean;
  onToggle: () => void;
  onDismiss: (id: string, reason: string, status: FindingStatus) => void;
}) {
  const config = SEVERITY_CONFIG[finding.severity];

  return (
    <div className={`border rounded ${config.bgColor}`}>
      {/* Header */}
      <div
        className="flex items-center justify-between p-3 cursor-pointer hover:bg-[var(--surface)]"
        onClick={onToggle}
      >
        <div className="flex items-center gap-3">
          <span className={`font-theme-data font-bold ${config.color}`}>[{config.icon}]</span>
          <span className="font-theme-data text-sm">{finding.title}</span>
          <span className="text-xs text-[var(--muted)]">{SCAN_TYPE_LABELS[finding.scan_type]?.label}</span>
        </div>
        <div className="flex items-center gap-2">
          <span className="text-xs text-[var(--muted)] font-theme-data">{finding.file_path}</span>
          {finding.line_number && (
            <span className="text-xs text-[var(--muted)]">:{finding.line_number}</span>
          )}
        </div>
      </div>

      {/* Expanded Details */}
      {expanded && (
        <div className="border-t border-[var(--border)] p-4 space-y-4">
          <p className="text-sm text-[var(--muted)]">{finding.description}</p>

          {/* This line can contain the secret itself. */}
          {finding.code_snippet && finding.scan_type !== 'secrets' && (
            <pre className="p-3 bg-[var(--background)] rounded text-xs font-theme-data overflow-x-auto">
              {finding.code_snippet}
            </pre>
          )}

          {finding.remediation && (
            <div className="p-3 bg-green-500/10 border border-green-500/30 rounded">
              <div className="text-xs text-green-400 mb-1">Fix Suggestion:</div>
              <p className="text-sm text-green-300">{finding.remediation}</p>
            </div>
          )}

          <div className="flex flex-wrap gap-2 text-xs">
            {finding.cwe_id && (
              <span className="px-2 py-1 bg-[var(--surface)] rounded">{finding.cwe_id}</span>
            )}
            {finding.owasp_category && (
              <span className="px-2 py-1 bg-[var(--surface)] rounded">{finding.owasp_category}</span>
            )}
          </div>

          {/* Actions */}
          {finding.status === 'open' && (
            <div className="flex gap-2 pt-2 border-t border-[var(--border)]">
              <button
                onClick={() => onDismiss(finding.id, 'False positive', 'false_positive')}
                className="px-3 py-1 text-xs font-theme-data bg-[var(--surface)] border border-[var(--border)] rounded hover:border-[var(--accent)]"
              >
                False Positive
              </button>
              <button
                onClick={() => onDismiss(finding.id, 'Accepted risk', 'accepted_risk')}
                className="px-3 py-1 text-xs font-theme-data bg-[var(--surface)] border border-[var(--border)] rounded hover:border-[var(--accent)]"
              >
                Accept Risk
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

// Scans View Component
function ScansView({ scans }: { scans: ScanResult[] }) {
  return (
    <div className="space-y-4">
      {scans.length === 0 ? (
        <div className="text-center py-8 text-[var(--muted)]">
          No scans found. Start a new scan from the dashboard.
        </div>
      ) : (
        scans.map((scan) => (
          <div key={scan.id} className="border border-[var(--border)] rounded p-4 bg-[var(--surface)]">
            <div className="flex items-center justify-between mb-2">
              <div className="flex items-center gap-3">
                <span className={`font-theme-data text-sm ${
                  scan.status === 'completed' ? 'text-green-400' :
                  scan.status === 'running' ? 'text-cyan-400 animate-pulse' :
                  scan.status === 'failed' ? 'text-red-400' :
                  'text-yellow-400'
                }`}>
                  [{scan.status.toUpperCase()}]
                </span>
                <span className="font-theme-data">{scan.scan_type}</span>
              </div>
              <span className="text-xs text-[var(--muted)]">
                {new Date(scan.started_at).toLocaleString()}
              </span>
            </div>
            <div className="flex gap-6 text-sm text-[var(--muted)]">
              <span>{scan.findings_count} findings</span>
              {scan.duration_seconds && <span>{scan.duration_seconds.toFixed(1)}s</span>}
            </div>
            {scan.error_message && (
              <p className="text-sm text-red-400 mt-2">{scan.error_message}</p>
            )}
          </div>
        ))
      )}
    </div>
  );
}

// Metrics View Component
function MetricsView({ metrics }: { metrics: CodeMetrics }) {
  if (metrics.files_analyzed === 0) {
    return <p className="text-sm text-[var(--muted)]">The server found no files to measure.</p>;
  }

  return (
    <div className="space-y-6">
      {/* Overview Stats */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
        <div className="border border-[var(--border)] rounded p-4 bg-[var(--surface)]">
          <div className="text-2xl font-theme-data font-bold">{metrics.files_analyzed.toLocaleString()}</div>
          <div className="text-sm text-[var(--muted)]">Files Analyzed</div>
        </div>
        <div className="border border-[var(--border)] rounded p-4 bg-[var(--surface)]">
          <div className="text-2xl font-theme-data font-bold">{metrics.total_lines.toLocaleString()}</div>
          <div className="text-sm text-[var(--muted)]">Total Lines</div>
        </div>
        <div className="border border-[var(--border)] rounded p-4 bg-[var(--surface)]">
          <div className="text-2xl font-theme-data font-bold">{metrics.average_complexity.toFixed(1)}</div>
          <div className="text-sm text-[var(--muted)]">Avg Complexity</div>
        </div>
        <div className="border border-[var(--border)] rounded p-4 bg-[var(--surface)]">
          <div className="text-2xl font-theme-data font-bold">{metrics.maintainability_index.toFixed(0)}</div>
          <div className="text-sm text-[var(--muted)]">Maintainability</div>
        </div>
      </div>

      {/* Hotspots */}
      {metrics.hotspots && metrics.hotspots.length > 0 && (
        <div className="border border-[var(--border)] rounded p-4 bg-[var(--surface)]">
          <h3 className="font-theme-data font-bold mb-4">Complexity Hotspots</h3>
          <div className="space-y-2">
            {metrics.hotspots.map((hotspot, i) => (
              <div
                key={i}
                className="flex items-center justify-between p-2 border border-[var(--border)] rounded text-sm"
              >
                <span className="font-theme-data text-[var(--muted)] truncate flex-1">{hotspot.file_path}</span>
                <div className="flex gap-4 text-xs">
                  <span className="text-orange-400">complexity: {hotspot.complexity}</span>
                  <span className="text-[var(--muted)]">{hotspot.lines_of_code ?? '-'} lines</span>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
