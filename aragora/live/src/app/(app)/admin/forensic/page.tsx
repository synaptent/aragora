'use client';

import { useState } from 'react';
import Link from 'next/link';
import useSWR from 'swr';
import { Scanlines, CRTVignette } from '@/components/MatrixRain';
import { AsciiBannerCompact } from '@/components/AsciiBanner';
import { ThemeToggle } from '@/components/ThemeToggle';
import { BackendSelector, useBackend } from '@/components/BackendSelector';
import { PanelErrorBoundary } from '@/components/PanelErrorBoundary';
import { NotAvailable, ServerValue, unavailableReason } from '@/components/shared/ServerValue';
import { useAuth } from '@/context/AuthContext';
import { useAuthFetch } from '@/hooks/useAuthenticatedFetch';
import { swrFetcher } from '@/hooks/useSWRFetch';

interface AuditEvent {
  id: string;
  timestamp: string;
  category: string;
  action: string;
  actor_id: string;
  actor_type?: string;
  outcome: string;
  resource_type: string;
  resource_id: string;
  org_id: string | null;
  ip_address: string | null;
  user_agent: string;
  correlation_id: string;
  workspace_id: string;
  details: Record<string, unknown>;
  reason: string;
  event_hash: string;
}

interface AuditStats {
  total_events?: number;
  by_category?: Record<string, number>;
}

interface VerifyAnswer {
  verified?: boolean;
  total_errors?: number;
  verified_range?: { start_date: string; end_date: string };
}

type Verification =
  | { ran: true; verified: boolean; totalErrors: number; range?: { start_date: string; end_date: string } }
  | { ran: false; reason: string };

const CATEGORY_COLORS: Record<string, string> = {
  auth: 'text-[var(--accent)]',
  data: 'text-[var(--acid-cyan)]',
  admin: 'text-purple-400',
  system: 'text-[var(--acid-yellow)]',
  billing: 'text-orange-400',
  access: 'text-blue-400',
  api: 'text-pink-400',
  security: 'text-[var(--crimson)]',
  debate: 'text-emerald-400',
};

const OUTCOME_COLORS: Record<string, string> = {
  success: 'text-success bg-success/20',
  failure: 'text-[var(--crimson)] bg-[var(--crimson)]/20',
  denied: 'text-[var(--acid-yellow)] bg-acid-yellow/20',
  error: 'text-orange-400 bg-orange-400/20',
};

/** Read from the server, separately for each account. */
function useAuditAnswer<T>(url: string) {
  const { user } = useAuth();
  return useSWR<T, Error>([url, user?.id], () => swrFetcher<T>(url), { revalidateOnFocus: false });
}

function toError(err: unknown): Error {
  return err instanceof Error ? err : new Error(String(err));
}

/** Only an answer that says so counts as a check that ran. */
function readVerification(answer: VerifyAnswer | null): Verification {
  if (!answer) return { ran: false, reason: 'Sign in to run it.' };
  if (typeof answer.verified !== 'boolean') return { ran: false, reason: unavailableReason(null) };

  const totalErrors = answer.total_errors ?? 0;
  return {
    ran: true,
    verified: answer.verified && totalErrors === 0,
    totalErrors,
    range: answer.verified_range,
  };
}

function VerificationNotice({ result, onDismiss }: { result: Verification; onDismiss: () => void }) {
  let title = "INTEGRITY CHECK DIDN'T RUN";
  let color = 'text-[var(--acid-yellow)]';
  let box = 'bg-acid-yellow/20 border-[var(--acid-yellow)]/30';
  if (result.ran && result.verified) {
    title = 'INTEGRITY VERIFIED';
    color = 'text-success';
    box = 'bg-success/20 border-success/30';
  } else if (result.ran) {
    title = 'INTEGRITY ISSUES DETECTED';
    color = 'text-[var(--crimson)]';
    box = 'bg-[var(--crimson)]/20 border-[var(--crimson)]/30';
  }

  return (
    <div role="status" className={`mb-4 p-4 rounded border ${box}`}>
      <div className={`mb-2 font-theme-data font-bold ${color}`}>{title}</div>
      <div className="text-sm font-theme-data text-text-muted">
        {!result.ran && <p>{result.reason} The audit log has not been verified.</p>}
        {result.ran && result.totalErrors > 0 && <p>{result.totalErrors} error(s) found</p>}
        {result.ran && result.range && (
          <p>Checked from {result.range.start_date} to {result.range.end_date}</p>
        )}
      </div>
      <button
        onClick={onDismiss}
        className="mt-2 text-xs font-theme-data text-text-muted hover:text-text"
      >
        Dismiss
      </button>
    </div>
  );
}

export default function ForensicAuditPage() {
  const { config: backendConfig } = useBackend();
  const { authFetch, getAuthHeaders } = useAuthFetch();
  const [exportError, setExportError] = useState<string | null>(null);
  const [selectedEvent, setSelectedEvent] = useState<AuditEvent | null>(null);

  // Filters
  const [categoryFilter, setCategoryFilter] = useState<string>('');
  const [outcomeFilter, setOutcomeFilter] = useState<string>('');
  const [actorFilter, setActorFilter] = useState<string>('');
  const [searchQuery, setSearchQuery] = useState<string>('');
  const [startDate, setStartDate] = useState<string>('');
  const [endDate, setEndDate] = useState<string>('');

  // Verification
  const [verifying, setVerifying] = useState(false);
  const [verificationResult, setVerificationResult] = useState<Verification | null>(null);

  // Export
  const [exporting, setExporting] = useState(false);
  const [exportFormat, setExportFormat] = useState<string>('json');

  const params = new URLSearchParams();
  if (categoryFilter) params.set('category', categoryFilter);
  if (outcomeFilter) params.set('outcome', outcomeFilter);
  if (actorFilter) params.set('actor_id', actorFilter);
  if (searchQuery) params.set('search', searchQuery);
  if (startDate) params.set('start_date', new Date(startDate).toISOString());
  if (endDate) params.set('end_date', new Date(endDate).toISOString());
  params.set('limit', '100');

  const baseUrl = backendConfig.api;
  const eventsRequest = useAuditAnswer<{ events?: AuditEvent[] }>(`${baseUrl}/api/audit/events?${params}`);
  const statsRequest = useAuditAnswer<AuditStats>(`${baseUrl}/api/audit/stats`);
  const eventsError = eventsRequest.error ?? null;
  const statsError = statsRequest.error ?? null;
  const events = eventsError ? null : eventsRequest.data?.events ?? null;
  const stats = statsRequest.data;

  const verifyIntegrity = async () => {
    setVerifying(true);
    setVerificationResult(null);
    try {
      const body: Record<string, string> = {};
      if (startDate) body.start_date = new Date(startDate).toISOString();
      if (endDate) body.end_date = new Date(endDate).toISOString();

      const answer = await authFetch<VerifyAnswer>(`${baseUrl}/api/audit/verify`, {
        method: 'POST',
        body: JSON.stringify(body),
      });
      setVerificationResult(readVerification(answer));
    } catch (err) {
      setVerificationResult({ ran: false, reason: unavailableReason(toError(err)) });
    } finally {
      setVerifying(false);
    }
  };

  const exportAuditLog = async () => {
    setExporting(true);
    setExportError(null);
    try {
      const res = await fetch(`${baseUrl}/api/audit/export`, {
        method: 'POST',
        headers: getAuthHeaders(),
        body: JSON.stringify({
          format: exportFormat,
          start_date: new Date(startDate).toISOString(),
          end_date: new Date(endDate).toISOString(),
        }),
      });
      if (!res.ok) throw Object.assign(new Error('Export failed'), { status: res.status });

      const url = URL.createObjectURL(await res.blob());
      const a = document.createElement('a');
      a.href = url;
      a.download = `audit_export_${new Date().toISOString().split('T')[0]}.${exportFormat === 'csv' ? 'csv' : 'json'}`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      setExportError(unavailableReason(toError(err)));
    } finally {
      setExporting(false);
    }
  };

  // The active filter stays in its list when there are no events to read it from.
  const uniqueCategories = Array.from(new Set([categoryFilter, ...(events ?? []).map(e => e.category)])).filter(Boolean);
  const uniqueOutcomes = Array.from(new Set([outcomeFilter, ...(events ?? []).map(e => e.outcome)])).filter(Boolean);

  return (
    <>
      <Scanlines opacity={0.02} />
      <CRTVignette />

      <main className="min-h-screen bg-bg text-text relative z-10">
        {/* Header */}
        <header className="border-b border-[var(--accent)]/30 bg-surface/80 backdrop-blur-sm sticky top-0 z-50">
          <div className="container mx-auto px-4 py-3 flex items-center justify-between">
            <Link href="/">
              <AsciiBannerCompact showStatus={false} />
            </Link>
            <div className="flex items-center gap-4">
              <Link href="/admin" className="text-xs font-theme-data text-text-muted hover:text-[var(--accent)]">
                [ADMIN]
              </Link>
              <BackendSelector compact />
              <ThemeToggle />
            </div>
          </div>
        </header>

        <div className="container mx-auto px-4 py-6">
          <PanelErrorBoundary panelName="ForensicAudit">
            {/* Page Header */}
            <div className="flex items-center justify-between mb-6">
              <div>
                <div className="text-xs font-theme-data text-text-muted mb-1">
                  <Link href="/admin" className="hover:text-[var(--accent)]">Admin</Link>
                  <span className="mx-2">/</span>
                  <span className="text-[var(--accent)]">Forensic Audit</span>
                </div>
                <h1 className="text-2xl font-theme-data text-[var(--accent)]">Forensic Audit Trail</h1>
                <p className="text-text-muted font-theme-data text-sm mt-1">
                  Detailed audit logs with cryptographic integrity verification
                </p>
              </div>
              <div className="flex gap-2">
                <button
                  onClick={verifyIntegrity}
                  disabled={verifying}
                  className="px-3 py-1.5 bg-purple-500/20 border border-purple-500 text-purple-400 font-theme-data text-xs rounded hover:bg-purple-500/30 disabled:opacity-50"
                >
                  {verifying ? 'Verifying...' : 'Verify Integrity'}
                </button>
              </div>
            </div>

            {/* Stats Overview */}
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4 mb-6">
              <div className="card p-4">
                <div className="text-xs font-theme-data text-text-muted mb-1">TOTAL EVENTS</div>
                <ServerValue
                  value={stats?.total_events ?? null}
                  isLoading={statsRequest.isLoading}
                  error={statsError}
                >
                  {total => (
                    <div className="text-2xl font-theme-data text-[var(--accent)]">{total.toLocaleString()}</div>
                  )}
                </ServerValue>
              </div>
              <div className="card p-4">
                <div className="text-xs font-theme-data text-text-muted mb-1">SECURITY EVENTS</div>
                <ServerValue
                  value={stats?.by_category ?? null}
                  isLoading={statsRequest.isLoading}
                  error={statsError}
                >
                  {byCategory => (
                    <div className="text-2xl font-theme-data text-[var(--crimson)]">
                      {(byCategory.security || 0).toLocaleString()}
                    </div>
                  )}
                </ServerValue>
              </div>
            </div>

            {/* Filters */}
            <div className="card p-4 mb-6">
              <div className="grid grid-cols-2 md:grid-cols-6 gap-4">
                <div>
                  <label className="text-xs font-theme-data text-text-muted block mb-1">Category</label>
                  <select
                    value={categoryFilter}
                    onChange={(e) => setCategoryFilter(e.target.value)}
                    className="w-full bg-surface border border-border rounded px-3 py-1.5 text-sm font-theme-data"
                  >
                    <option value="">All</option>
                    {uniqueCategories.map(c => (
                      <option key={c} value={c}>{c}</option>
                    ))}
                  </select>
                </div>
                <div>
                  <label className="text-xs font-theme-data text-text-muted block mb-1">Outcome</label>
                  <select
                    value={outcomeFilter}
                    onChange={(e) => setOutcomeFilter(e.target.value)}
                    className="w-full bg-surface border border-border rounded px-3 py-1.5 text-sm font-theme-data"
                  >
                    <option value="">All</option>
                    {uniqueOutcomes.map(o => (
                      <option key={o} value={o}>{o}</option>
                    ))}
                  </select>
                </div>
                <div>
                  <label className="text-xs font-theme-data text-text-muted block mb-1">Actor ID</label>
                  <input
                    type="text"
                    value={actorFilter}
                    onChange={(e) => setActorFilter(e.target.value)}
                    placeholder="Filter by actor"
                    className="w-full bg-surface border border-border rounded px-3 py-1.5 text-sm font-theme-data"
                  />
                </div>
                <div>
                  <label className="text-xs font-theme-data text-text-muted block mb-1">Start Date</label>
                  <input
                    type="date"
                    value={startDate}
                    onChange={(e) => setStartDate(e.target.value)}
                    className="w-full bg-surface border border-border rounded px-3 py-1.5 text-sm font-theme-data"
                  />
                </div>
                <div>
                  <label className="text-xs font-theme-data text-text-muted block mb-1">End Date</label>
                  <input
                    type="date"
                    value={endDate}
                    onChange={(e) => setEndDate(e.target.value)}
                    className="w-full bg-surface border border-border rounded px-3 py-1.5 text-sm font-theme-data"
                  />
                </div>
                <div>
                  <label className="text-xs font-theme-data text-text-muted block mb-1">Search</label>
                  <input
                    type="text"
                    value={searchQuery}
                    onChange={(e) => setSearchQuery(e.target.value)}
                    placeholder="Full-text search"
                    className="w-full bg-surface border border-border rounded px-3 py-1.5 text-sm font-theme-data"
                  />
                </div>
              </div>

              {/* Export Controls */}
              <div className="mt-4 pt-4 border-t border-border flex items-center gap-4">
                <select
                  value={exportFormat}
                  onChange={(e) => setExportFormat(e.target.value)}
                  className="bg-surface border border-border rounded px-3 py-1.5 text-sm font-theme-data"
                >
                  <option value="json">JSON</option>
                  <option value="csv">CSV</option>
                  <option value="soc2">SOC 2 Format</option>
                </select>
                <button
                  onClick={exportAuditLog}
                  disabled={exporting || !startDate || !endDate}
                  className="px-3 py-1.5 bg-[var(--acid-cyan)]/20 border border-[var(--acid-cyan)] text-[var(--acid-cyan)] font-theme-data text-xs rounded hover:bg-[var(--acid-cyan)]/30 disabled:opacity-50"
                >
                  {exporting ? 'Exporting...' : 'Export'}
                </button>
                <div className="flex-1" />
                <div className="text-xs font-theme-data text-text-muted">
                  {events && `${events.length} events displayed`}
                </div>
              </div>
            </div>

            {exportError && (
              <div className="mb-4 p-3 bg-[var(--crimson)]/20 border border-[var(--crimson)]/30 rounded text-[var(--crimson)] font-theme-data text-sm">
                Nothing was exported. {exportError}
              </div>
            )}

            {verificationResult && (
              <VerificationNotice result={verificationResult} onDismiss={() => setVerificationResult(null)} />
            )}

            {eventsRequest.isLoading ? (
              <div className="card p-8 text-center">
                <div className="animate-pulse font-theme-data text-text-muted">Loading audit events...</div>
              </div>
            ) : !events ? (
              <div className="card p-8 text-center">
                <NotAvailable reason={unavailableReason(eventsError)} />
              </div>
            ) : (
              <div className="space-y-2">
                {events.map(event => (
                  <div
                    key={event.id}
                    className={`card p-4 cursor-pointer transition-colors ${
                      selectedEvent?.id === event.id ? 'border-[var(--accent)]' : 'hover:border-[var(--accent)]/50'
                    }`}
                    onClick={() => setSelectedEvent(selectedEvent?.id === event.id ? null : event)}
                  >
                    <div className="flex items-start justify-between">
                      <div className="flex items-center gap-3">
                        <span className={`text-xs font-theme-data px-2 py-0.5 rounded ${OUTCOME_COLORS[event.outcome] || 'text-text-muted bg-surface'}`}>
                          {event.outcome.toUpperCase()}
                        </span>
                        <span className={`font-theme-data text-sm ${CATEGORY_COLORS[event.category] || 'text-text'}`}>
                          {event.category}
                        </span>
                        <span className="font-theme-data text-sm">{event.action}</span>
                      </div>
                      <div className="text-xs font-theme-data text-text-muted">
                        {new Date(event.timestamp).toLocaleString()}
                      </div>
                    </div>

                    <div className="mt-2 flex items-center gap-4 text-xs font-theme-data text-text-muted">
                      <span>Actor: {event.actor_id}</span>
                      <span>Resource: {event.resource_type}/{event.resource_id}</span>
                      {event.ip_address && <span>IP: {event.ip_address}</span>}
                    </div>

                    {event.reason && (
                      <div className="mt-2 text-xs font-theme-data text-[var(--acid-yellow)]">
                        Reason: {event.reason}
                      </div>
                    )}

                    {/* Expanded Details */}
                    {selectedEvent?.id === event.id && (
                      <div className="mt-4 pt-4 border-t border-border">
                        <div className="grid grid-cols-2 gap-4 text-xs font-theme-data">
                          <div>
                            <span className="text-text-muted">Event ID:</span>
                            <span className="ml-2 text-[var(--acid-cyan)]">{event.id}</span>
                          </div>
                          <div>
                            <span className="text-text-muted">Actor Type:</span>
                            <span className="ml-2">{event.actor_type || 'N/A'}</span>
                          </div>
                          <div>
                            <span className="text-text-muted">Organization:</span>
                            <span className="ml-2">{event.org_id || 'N/A'}</span>
                          </div>
                          <div>
                            <span className="text-text-muted">Workspace:</span>
                            <span className="ml-2">{event.workspace_id || 'N/A'}</span>
                          </div>
                          <div>
                            <span className="text-text-muted">Correlation ID:</span>
                            <span className="ml-2 text-purple-400">{event.correlation_id}</span>
                          </div>
                          <div>
                            <span className="text-text-muted">Event Hash:</span>
                            <span className="ml-2 text-emerald-400">{event.event_hash.slice(0, 16)}...</span>
                          </div>
                        </div>
                        {event.user_agent && (
                          <div className="mt-3 text-xs font-theme-data">
                            <span className="text-text-muted">User Agent:</span>
                            <span className="ml-2 text-text-muted/70 break-all">{event.user_agent}</span>
                          </div>
                        )}
                        {Object.keys(event.details).length > 0 && (
                          <div className="mt-3">
                            <div className="text-xs font-theme-data text-text-muted mb-2">Details:</div>
                            <pre className="bg-surface p-3 rounded text-xs font-theme-data overflow-x-auto">
                              {JSON.stringify(event.details, null, 2)}
                            </pre>
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                ))}

                {events.length === 0 && (
                  <div className="card p-8 text-center">
                    <div className="font-theme-data text-text-muted">No audit events found matching filters</div>
                  </div>
                )}
              </div>
            )}
          </PanelErrorBoundary>
        </div>

        {/* Footer */}
        <footer className="text-center text-xs font-theme-data py-8 border-t border-[var(--accent)]/20 mt-8">
          <div className="text-[var(--accent)]/50 mb-2">{'='.repeat(40)}</div>
          <p className="text-text-muted">{'>'} ARAGORA // FORENSIC AUDIT</p>
        </footer>
      </main>
    </>
  );
}
