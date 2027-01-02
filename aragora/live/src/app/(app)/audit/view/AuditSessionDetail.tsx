'use client';

/**
 * Audit Session Detail Client Component
 *
 * Real-time view of an active or completed audit session:
 * - Live findings stream via SSE
 * - Severity distribution visualization
 * - Progress by document
 * - Agent activity timeline
 * - Human intervention controls
 * - Report export functionality
 */

import { useState, useEffect, useRef } from 'react';
import useSWR from 'swr';
import { useSearchParams, useRouter } from 'next/navigation';
import Link from 'next/link';
import { Scanlines, CRTVignette } from '@/components/MatrixRain';
import { AsciiBannerCompact } from '@/components/AsciiBanner';
import { ThemeToggle } from '@/components/ThemeToggle';
import { BackendSelector, useBackend } from '@/components/BackendSelector';
import { PanelErrorBoundary } from '@/components/PanelErrorBoundary';
import { NotAvailable, unavailableReason } from '@/components/shared/ServerValue';
import { useAuth } from '@/context/AuthContext';
import { swrFetcher } from '@/hooks/useSWRFetch';
import {
  auditPercentage,
  auditRequest,
  isAuditSession,
  requestProblem,
  type AuditSession,
} from '../auditSessions';

interface AuditFinding {
  id: string;
  document_id: string;
  document_name?: string;
  chunk_id?: string;
  category: string;
  severity: 'critical' | 'high' | 'medium' | 'low' | 'info';
  confidence: number;
  title: string;
  description: string;
  evidence_text: string;
  evidence_location: string;
  found_by: string;
  confirmed_by: string[];
  disputed_by: string[];
  status: string;
  created_at: string;
}

interface Audit {
  session: AuditSession;
  /** Null if the server didn't send the list. */
  findings: AuditFinding[] | null;
  /** All findings on the server, which can be more than it sent. */
  totalFindings?: number;
  findingsError: Error | null;
}

async function fetchAudit(address: string): Promise<Audit> {
  const session = await swrFetcher<unknown>(address);
  if (!isAuditSession(session)) throw new SyntaxError('The answer is not an audit');

  // Asked for second, so that a finished audit never appears with an earlier list of findings.
  try {
    const answer = await swrFetcher<{ findings?: AuditFinding[]; total?: number }>(`${address}/findings`);
    const findings = Array.isArray(answer.findings) ? answer.findings : null;
    return { session, findings, totalFindings: answer.total, findingsError: null };
  } catch (error) {
    return { session, findings: null, findingsError: error as Error };
  }
}

/** A refusal ends what the page may show. Any other failure may pass. */
function isRefusal(error: (Error & { status?: number }) | undefined): boolean {
  return [401, 403, 404].includes(error?.status ?? 0);
}

const FINISHED = ['completed', 'failed', 'cancelled'];

function noFindingsText(status: string): string {
  if (status === 'completed') return 'No findings detected';
  if (status === 'running') return 'Scanning for issues...';
  if (FINISHED.includes(status)) return "No findings. This audit didn't finish.";
  return "No findings so far. This audit hasn't finished.";
}

interface AgentActivity {
  agent: string;
  action: string;
  timestamp: string;
  document_id?: string;
}

type TabId = 'findings' | 'documents' | 'activity' | 'export';

const SEVERITY_COLORS: Record<string, string> = {
  critical: 'bg-acid-red/20 text-acid-red border-acid-red/40',
  high: 'bg-acid-orange/20 text-acid-orange border-acid-orange/40',
  medium: 'bg-acid-yellow/20 text-[var(--acid-yellow)] border-acid-yellow/40',
  low: 'bg-acid-blue/20 text-acid-blue border-acid-blue/40',
  info: 'bg-muted/20 text-muted border-muted/40',
};

const SEVERITY_ORDER = ['critical', 'high', 'medium', 'low', 'info'];

function StatusBadge({ status }: { status: string }) {
  const colors: Record<string, string> = {
    completed: 'bg-[var(--accent)]/20 text-[var(--accent)] border-[var(--accent)]/40',
    running: 'bg-[var(--acid-cyan)]/20 text-[var(--acid-cyan)] border-[var(--acid-cyan)]/40 animate-pulse',
    pending: 'bg-acid-blue/20 text-acid-blue border-acid-blue/40',
    paused: 'bg-acid-purple/20 text-acid-purple border-acid-purple/40',
    failed: 'bg-acid-red/20 text-acid-red border-acid-red/40',
    cancelled: 'bg-muted/20 text-muted border-muted/40',
  };
  return (
    <span className={`px-2 py-0.5 text-xs font-theme-data rounded border ${colors[status] || colors.pending}`}>
      {status.toUpperCase()}
    </span>
  );
}

function SeverityBadge({ severity }: { severity: string }) {
  return (
    <span className={`px-2 py-0.5 text-xs font-theme-data rounded border ${SEVERITY_COLORS[severity] || SEVERITY_COLORS.info}`}>
      {severity.toUpperCase()}
    </span>
  );
}

function formatDuration(seconds?: number): string {
  if (!seconds) return '-';
  if (seconds < 60) return `${Math.round(seconds)}s`;
  if (seconds < 3600) return `${Math.round(seconds / 60)}m ${Math.round(seconds % 60)}s`;
  return `${Math.floor(seconds / 3600)}h ${Math.round((seconds % 3600) / 60)}m`;
}

function formatDate(dateStr?: string | null): string {
  if (!dateStr) return '-';
  return new Date(dateStr).toLocaleString('en-US', {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
}

export default function AuditSessionDetail() {
  const searchParams = useSearchParams();
  const router = useRouter();
  // Get session ID from query params: /audit/view?id=xxx
  const sessionId = searchParams.get('id');
  const { config: backendConfig } = useBackend();
  const { tokens } = useAuth();

  const [activities, setActivities] = useState<AgentActivity[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [activeTab, setActiveTab] = useState<TabId>('findings');
  const [severityFilter, setSeverityFilter] = useState<string>('all');
  const [categoryFilter, setCategoryFilter] = useState<string>('all');
  const [exportFormat, setExportFormat] = useState<string>('json');
  const [exporting, setExporting] = useState(false);

  const eventSourceRef = useRef<EventSource | null>(null);
  const findingsEndRef = useRef<HTMLDivElement>(null);

  const address = `${backendConfig.api}/api/audit/sessions/${sessionId}`;
  const {
    data: audit,
    error: auditError,
    isLoading: loading,
    mutate: refreshAudit,
  } = useSWR<Audit, Error & { status?: number }>(sessionId ? address : null, fetchAudit, {
    refreshInterval: (latest) => (FINISHED.includes(latest?.session.status ?? '') ? 0 : 5000),
    shouldRetryOnError: (problem) => !isRefusal(problem),
    revalidateOnFocus: false,
  });
  const session = isRefusal(auditError) ? undefined : audit?.session;
  const findings = audit?.findings ?? [];
  const findingsCount = audit?.findings && (audit.totalFindings ?? audit.findings.length);

  // Connect to SSE for live updates
  useEffect(() => {
    if (!session || session.status !== 'running') return;

    const eventSource = new EventSource(
      `${backendConfig.api}/api/audit/sessions/${sessionId}/events`
    );
    eventSourceRef.current = eventSource;

    eventSource.onmessage = (event) => {
      const data = JSON.parse(event.data);

      switch (data.type) {
        case 'finding':
          refreshAudit(
            (prev) =>
              prev?.findings
                ? { ...prev, findings: [data.finding, ...prev.findings], totalFindings: undefined }
                : prev,
            { revalidate: false }
          );
          // Auto-scroll to new finding
          findingsEndRef.current?.scrollIntoView({ behavior: 'smooth' });
          break;
        case 'progress':
          refreshAudit(
            (prev) =>
              prev && {
                ...prev,
                session: { ...prev.session, progress: data.progress, current_phase: data.phase },
              },
            { revalidate: false }
          );
          break;
        case 'activity':
          setActivities((prev) => [data.activity, ...prev].slice(0, 100));
          break;
        case 'complete':
          refreshAudit();
          eventSource.close();
          break;
        case 'error':
          refreshAudit();
          setError(data.message);
          eventSource.close();
          break;
      }
    };

    eventSource.onerror = () => {
      // Reconnect on error
      eventSource.close();
    };

    return () => {
      eventSource.close();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- only re-subscribe when status changes, not entire session
  }, [session?.status, backendConfig.api, sessionId]);

  /** Returns null, and says what went wrong, when the server didn't do it. */
  const request = async (problem: string, path = '', method = 'GET') => {
    setError(null);
    try {
      return await auditRequest(`${address}${path}`, tokens?.access_token, { method });
    } catch (err) {
      setError(`${problem} ${requestProblem(err)}`);
      return null;
    }
  };

  // Session controls
  const handlePause = async () => {
    await request('The audit was not paused.', '/pause', 'POST');
    refreshAudit();
  };

  const handleResume = async () => {
    await request('The audit was not resumed.', '/resume', 'POST');
    refreshAudit();
  };

  const handleCancel = async () => {
    if (confirm('Are you sure you want to cancel this audit?')) {
      if (await request('The audit was not cancelled.', '', 'DELETE')) router.push('/audit');
    }
  };

  // Export report
  const handleExport = async () => {
    setExporting(true);
    try {
      const response = await request('There is no report.', `/report?format=${exportFormat}`);
      if (!response) return;

      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `audit-report-${sessionId}.${exportFormat}`;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      URL.revokeObjectURL(url);
    } catch {
      setError('Failed to export report');
    } finally {
      setExporting(false);
    }
  };

  // Filter findings
  const filteredFindings = findings.filter((f) => {
    if (severityFilter !== 'all' && f.severity !== severityFilter) return false;
    if (categoryFilter !== 'all' && f.category !== categoryFilter) return false;
    return true;
  });

  // Get unique categories
  const categories = [...new Set(findings.map((f) => f.category))];

  // Severity distribution for chart
  const severityDistribution = SEVERITY_ORDER.map((sev) => ({
    severity: sev,
    count: findings.filter((f) => f.severity === sev).length,
  }));

  if (loading) {
    return (
      <div className="min-h-screen bg-background flex items-center justify-center">
        <div className="text-muted font-theme-data animate-pulse">LOADING SESSION...</div>
      </div>
    );
  }

  // If no session ID provided (direct access to /audit), show error
  if (!sessionId) {
    return (
      <div className="min-h-screen bg-background flex items-center justify-center">
        <div className="text-center">
          <div className="text-muted font-theme-data mb-4">No session ID provided</div>
          <Link href="/audit" className="btn btn-primary">
            Go to Audit Dashboard
          </Link>
        </div>
      </div>
    );
  }

  if (!session) {
    return (
      <div className="min-h-screen bg-background flex items-center justify-center">
        <div className="text-center">
          <div role="alert" className="mb-4">
            <NotAvailable
              reason={
                auditError?.status === 404
                  ? "The server doesn't have this audit."
                  : unavailableReason(auditError ?? null)
              }
            />
          </div>
          <Link href="/audit" className="btn btn-primary">
            Back to Dashboard
          </Link>
        </div>
      </div>
    );
  }

  const percentage = auditPercentage(session);
  const tabs = [
    { id: 'findings' as TabId, label: 'FINDINGS', count: findingsCount ?? undefined },
    { id: 'documents' as TabId, label: 'DOCUMENTS', count: session.document_ids.length || 0 },
    { id: 'activity' as TabId, label: 'ACTIVITY' },
    { id: 'export' as TabId, label: 'EXPORT' },
  ];

  return (
    <div className="min-h-screen bg-background">
      <Scanlines />
      <CRTVignette />

      <header className="border-b border-border bg-surface/50 backdrop-blur-sm sticky top-0 z-40">
        <div className="container mx-auto px-4 py-3 flex items-center justify-between">
          <div className="flex items-center gap-4">
            <Link href="/" className="hover:text-accent">
              <AsciiBannerCompact />
            </Link>
            <span className="text-muted font-theme-data text-sm">{'//'} AUDIT SESSION</span>
          </div>
          <div className="flex items-center gap-3">
            <BackendSelector />
            <ThemeToggle />
          </div>
        </div>
      </header>

      <main className="container mx-auto px-4 py-6">
        {(error || auditError) && (
          <div role="alert" className="card p-4 mb-6 text-sm font-theme-data border-acid-red">
            {error ?? `${unavailableReason(auditError ?? null)} This page shows an earlier answer.`}
          </div>
        )}

        {/* Session Header */}
        <div className="card p-4 mb-6">
          <div className="flex items-start justify-between mb-4">
            <div>
              <div className="flex items-center gap-3 mb-2">
                <h1 className="text-xl font-theme-data">{session.name || sessionId.slice(0, 8)}</h1>
                <StatusBadge status={session.status} />
              </div>
              <div className="text-sm text-muted font-theme-data">
                {session.document_ids.length} documents | {session.model && `Model: ${session.model} | `}
                Started: {formatDate(session.started_at)}
              </div>
            </div>
            <div className="flex items-center gap-2">
              {session.status === 'running' && (
                <button onClick={handlePause} className="btn btn-sm btn-ghost">
                  Pause
                </button>
              )}
              {session.status === 'paused' && (
                <button onClick={handleResume} className="btn btn-sm btn-ghost">
                  Resume
                </button>
              )}
              {['pending', 'running', 'paused'].includes(session.status) && (
                <button onClick={handleCancel} className="btn btn-sm btn-ghost text-acid-red">
                  Cancel
                </button>
              )}
              <Link href="/audit" className="btn btn-sm btn-ghost">
                Back
              </Link>
            </div>
          </div>

          {/* Progress Bar */}
          {percentage !== null && ['running', 'paused'].includes(session.status) && (
            <div className="mb-4">
              <div className="flex items-center justify-between text-xs font-theme-data text-muted mb-1">
                <span>{session.current_phase || 'Processing'}</span>
                <span>{percentage}%</span>
              </div>
              <div className="w-full bg-surface rounded-full h-2">
                <div
                  className={`h-2 rounded-full transition-all ${
                    session.status === 'paused' ? 'bg-acid-yellow' : 'bg-accent'
                  }`}
                  style={{ width: `${percentage}%` }}
                />
              </div>
            </div>
          )}

          {/* Severity Summary */}
          <div className="flex items-center gap-4">
            {severityDistribution.map(({ severity, count }) =>
              count > 0 ? (
                <div key={severity} className="flex items-center gap-2">
                  <span className={`px-2 py-0.5 rounded text-xs font-theme-data ${SEVERITY_COLORS[severity]}`}>
                    {count}
                  </span>
                  <span className="text-xs text-muted capitalize">{severity}</span>
                </div>
              ) : null
            )}
            {session.duration_seconds && (
              <div className="ml-auto text-xs font-theme-data text-muted">
                Duration: {formatDuration(session.duration_seconds)}
              </div>
            )}
          </div>
        </div>

        {/* Tabs */}
        <div className="border-b border-border mb-6">
          <div className="flex gap-4 overflow-x-auto">
            {tabs.map((tab) => (
              <button
                key={tab.id}
                onClick={() => setActiveTab(tab.id)}
                className={`px-4 py-2 font-theme-data text-sm transition-colors flex items-center gap-2 ${
                  activeTab === tab.id
                    ? 'text-accent border-b-2 border-accent'
                    : 'text-muted hover:text-foreground'
                }`}
              >
                {tab.label}
                {tab.count !== undefined && (
                  <span className="px-1.5 py-0.5 bg-surface rounded text-xs">{tab.count}</span>
                )}
              </button>
            ))}
          </div>
        </div>

        <PanelErrorBoundary panelName="Session Content">
          {/* Findings Tab */}
          {activeTab === 'findings' && (
            <div>
              {/* Filters */}
              <div className="flex items-center gap-4 mb-4">
                <select
                  value={severityFilter}
                  onChange={(e) => setSeverityFilter(e.target.value)}
                  className="input"
                >
                  <option value="all">All Severities</option>
                  {SEVERITY_ORDER.map((sev) => (
                    <option key={sev} value={sev}>
                      {sev.charAt(0).toUpperCase() + sev.slice(1)}
                    </option>
                  ))}
                </select>
                <select
                  value={categoryFilter}
                  onChange={(e) => setCategoryFilter(e.target.value)}
                  className="input"
                >
                  <option value="all">All Categories</option>
                  {categories.map((cat) => (
                    <option key={cat} value={cat}>
                      {cat.charAt(0).toUpperCase() + cat.slice(1)}
                    </option>
                  ))}
                </select>
                {findingsCount !== null && findingsCount !== undefined && (
                  <span className="text-sm text-muted font-theme-data ml-auto">
                    {findingsCount > findings.length && `first ${findings.length} of ${findingsCount}, `}
                    {filteredFindings.length} findings
                  </span>
                )}
              </div>

              {/* Findings List */}
              <div className="space-y-4">
                {!audit?.findings ? (
                  <div role="alert" className="card p-8 text-center">
                    <NotAvailable reason={unavailableReason(audit?.findingsError ?? null)} />
                  </div>
                ) : filteredFindings.length === 0 ? (
                  <div className="card p-8 text-center">
                    <div className="text-4xl mb-3">🔍</div>
                    <div className="text-muted font-theme-data">
                      {findings.length === 0
                        ? noFindingsText(session.status)
                        : 'No findings match filters'}
                    </div>
                  </div>
                ) : (
                  filteredFindings.map((finding) => (
                    <div key={finding.id} className="card p-4">
                      <div className="flex items-start justify-between mb-2">
                        <div className="flex items-center gap-2">
                          <SeverityBadge severity={finding.severity} />
                          <span className="text-xs font-theme-data text-muted px-2 py-0.5 bg-surface rounded">
                            {finding.category}
                          </span>
                        </div>
                        <span className="text-xs font-theme-data text-muted">
                          {Math.round(finding.confidence * 100)}% confidence
                        </span>
                      </div>

                      <h3 className="font-theme-data font-medium mb-2">{finding.title}</h3>
                      <p className="text-sm text-muted mb-3">{finding.description}</p>

                      {finding.evidence_text && (
                        <div className="p-3 bg-surface rounded border-l-2 border-accent mb-3">
                          <div className="text-xs font-theme-data text-muted mb-1">Evidence:</div>
                          <code className="text-sm">{finding.evidence_text}</code>
                          {finding.evidence_location && (
                            <div className="text-xs text-muted mt-1">
                              Location: {finding.evidence_location}
                            </div>
                          )}
                        </div>
                      )}

                      <div className="flex items-center justify-between text-xs font-theme-data text-muted">
                        <div className="flex items-center gap-4">
                          <span>Found by: {finding.found_by}</span>
                          {finding.confirmed_by.length > 0 && (
                            <span className="text-[var(--accent)]">
                              Confirmed: {finding.confirmed_by.join(', ')}
                            </span>
                          )}
                          {finding.disputed_by.length > 0 && (
                            <span className="text-acid-red">
                              Disputed: {finding.disputed_by.join(', ')}
                            </span>
                          )}
                        </div>
                        <span>{formatDate(finding.created_at)}</span>
                      </div>
                    </div>
                  ))
                )}
                <div ref={findingsEndRef} />
              </div>
            </div>
          )}

          {/* Documents Tab */}
          {activeTab === 'documents' && (
            <div className="card">
              <table className="w-full">
                <thead className="bg-surface border-b border-border">
                  <tr>
                    <th className="p-3 text-left font-theme-data text-xs text-muted">DOCUMENT</th>
                    <th className="p-3 text-left font-theme-data text-xs text-muted">FINDINGS</th>
                    <th className="p-3 text-left font-theme-data text-xs text-muted">STATUS</th>
                  </tr>
                </thead>
                <tbody>
                  {session.document_ids.map((docId) => {
                    const docFindings = findings.filter((f) => f.document_id === docId);
                    const criticalCount = docFindings.filter((f) => f.severity === 'critical').length;
                    const highCount = docFindings.filter((f) => f.severity === 'high').length;

                    return (
                      <tr key={docId} className="border-b border-border">
                        <td className="p-3 font-theme-data text-sm">{docId.slice(0, 16)}...</td>
                        <td className="p-3">
                          <div className="flex items-center gap-2">
                            <span className="font-theme-data">{audit?.findings ? docFindings.length : '-'}</span>
                            {criticalCount > 0 && (
                              <span className="px-1.5 py-0.5 text-xs rounded bg-acid-red/20 text-acid-red">
                                {criticalCount} critical
                              </span>
                            )}
                            {highCount > 0 && (
                              <span className="px-1.5 py-0.5 text-xs rounded bg-acid-orange/20 text-acid-orange">
                                {highCount} high
                              </span>
                            )}
                          </div>
                        </td>
                        <td className="p-3">
                          <StatusBadge status={session.status} />
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}

          {/* Activity Tab */}
          {activeTab === 'activity' && (
            <div className="space-y-2">
              {activities.length === 0 ? (
                <div className="card p-8 text-center">
                  <div className="text-muted font-theme-data">No activity received since this page was opened</div>
                </div>
              ) : (
                activities.map((activity, idx) => (
                  <div key={idx} className="card p-3 flex items-center gap-4">
                    <span className="text-xs font-theme-data text-muted">{formatDate(activity.timestamp)}</span>
                    <span className="text-sm font-theme-data text-accent">{activity.agent}</span>
                    <span className="text-sm">{activity.action}</span>
                  </div>
                ))
              )}
            </div>
          )}

          {/* Export Tab */}
          {activeTab === 'export' && (
            <div className="max-w-xl">
              <div className="card p-6">
                <h3 className="font-theme-data text-lg mb-4">Export Audit Report</h3>

                <div className="mb-6">
                  <label className="block text-sm font-theme-data text-muted mb-2">FORMAT</label>
                  <div className="grid grid-cols-4 gap-2">
                    {['json', 'markdown', 'html', 'csv'].map((format) => (
                      <button
                        key={format}
                        onClick={() => setExportFormat(format)}
                        className={`px-4 py-2 rounded border font-theme-data text-sm transition-colors ${
                          exportFormat === format
                            ? 'border-accent bg-accent/10 text-accent'
                            : 'border-border hover:border-accent/50'
                        }`}
                      >
                        {format.toUpperCase()}
                      </button>
                    ))}
                  </div>
                </div>

                <div className="mb-6 p-4 bg-surface rounded">
                  <div className="text-sm font-theme-data text-muted mb-2">Report will include:</div>
                  <ul className="text-sm space-y-1">
                    <li>Session metadata and configuration</li>
                    <li>{findingsCount ?? 'All'} findings with evidence</li>
                    <li>Severity distribution summary</li>
                    <li>Agent attribution details</li>
                  </ul>
                </div>

                <button
                  onClick={handleExport}
                  disabled={exporting}
                  className="btn btn-primary w-full"
                >
                  {exporting ? 'EXPORTING...' : `DOWNLOAD ${exportFormat.toUpperCase()} REPORT`}
                </button>
              </div>
            </div>
          )}
        </PanelErrorBoundary>
      </main>

      <footer className="border-t border-border bg-surface/50 py-4 mt-8">
        <div className="container mx-auto px-4 flex items-center justify-between text-xs text-muted font-theme-data">
          <span>ARAGORA AUDIT ENGINE</span>
          <Link href="/audit" className="hover:text-accent">
            DASHBOARD
          </Link>
        </div>
      </footer>
    </div>
  );
}
