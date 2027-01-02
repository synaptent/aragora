'use client';

/**
 * Compliance Dashboard
 *
 * Shows only what the server answers. A part with no answer says it isn't
 * available; nothing falls back to sample figures.
 *
 * Backend endpoints used:
 *   GET  /api/v1/compliance/rbac-coverage        - Handler functions with a permission check
 *   GET  /api/v2/security/rbac-coverage          - Roles and permissions defined
 *   GET  /api/v2/security/encryption-status      - Encryption service
 *   GET  /api/health                             - Database mode
 *   GET  /api/v2/compliance/audit-events         - Audit trail entries
 *   POST /api/v2/compliance/eu-ai-act/classify   - EU AI Act risk classification
 *
 * /api/v2/compliance/status is not used: its score, control counts and audit
 * dates are fixed values, not measurements.
 */

import { useState, useCallback, type ReactNode } from 'react';
import Link from 'next/link';
import { Scanlines, CRTVignette } from '@/components/MatrixRain';
import { AsciiBannerCompact } from '@/components/AsciiBanner';
import { ThemeToggle } from '@/components/ThemeToggle';
import { BackendSelector, useBackend } from '@/components/BackendSelector';
import { PanelErrorBoundary } from '@/components/PanelErrorBoundary';
import { NotAvailable, ServerValue, unavailableReason } from '@/components/shared/ServerValue';
import { useAuth } from '@/context/AuthContext';
import { useSWRFetch } from '@/hooks/useSWRFetch';
import {
  useAuditTrail,
  useEncryptionService,
  usePermissionCheckCoverage,
  useRBACDefinitions,
} from '@/hooks/useComplianceDashboard';

// ---------------------------------------------------------------------------
// EU AI Act classification
// ---------------------------------------------------------------------------

interface RiskClassification {
  risk_level: string;
  annex_iii_category: string | null;
  annex_iii_number: number | null;
  rationale: string;
  matched_keywords: string[];
  applicable_articles: string[];
  obligations: string[];
}

const RISK_COLORS: Record<string, { bg: string; text: string; border: string }> = {
  unacceptable: { bg: 'bg-red-500/10', text: 'text-red-400', border: 'border-red-500/40' },
  high: { bg: 'bg-orange-500/10', text: 'text-orange-400', border: 'border-orange-500/40' },
  limited: { bg: 'bg-yellow-500/10', text: 'text-yellow-400', border: 'border-yellow-500/40' },
  minimal: { bg: 'bg-[var(--acid-green)]/10', text: 'text-[var(--acid-green)]', border: 'border-[var(--acid-green)]/40' },
};
const OUTCOME_STYLES: Record<string, string> = {
  success: 'bg-green-500/10 text-green-400',
  failure: 'bg-red-500/10 text-red-400',
  denied: 'bg-orange-500/10 text-orange-400',
};

const SAMPLE_USE_CASES = [
  {
    label: 'Hiring Decision AI',
    description:
      'AI system that screens job applicants, scores resumes, and recommends candidates for interview based on historical hiring data and job requirements.',
  },
  {
    label: 'Clinical Decision Support',
    description:
      'AI-assisted diagnostic system that analyzes medical imaging (X-rays, MRIs) and patient history to suggest differential diagnoses for emergency department physicians.',
  },
  {
    label: 'Credit Risk Assessment',
    description:
      'Automated creditworthiness scoring system that evaluates loan applications using financial history, employment data, and behavioral patterns to determine approval and interest rates.',
  },
  {
    label: 'Content Recommendation',
    description:
      'AI system that recommends articles and videos to users based on browsing history and engagement patterns for a news aggregation platform.',
  },
];

function readClassification(answer: unknown): RiskClassification | null {
  const raw = (answer as { classification?: Partial<RiskClassification> | null } | null)?.classification;
  if (!raw?.risk_level || !(raw.risk_level in RISK_COLORS)) return null;
  return {
    risk_level: raw.risk_level,
    annex_iii_category: raw.annex_iii_category ?? null,
    annex_iii_number: raw.annex_iii_number ?? null,
    rationale: raw.rationale ?? '',
    matched_keywords: raw.matched_keywords ?? [],
    applicable_articles: raw.applicable_articles ?? [],
    obligations: raw.obligations ?? [],
  };
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function formatRelativeTime(isoDate: string | null): string {
  const time = isoDate ? new Date(isoDate).getTime() : NaN;
  if (Number.isNaN(time)) return 'no time';
  const minutes = Math.floor((Date.now() - time) / 60_000);
  if (minutes < 1) return 'just now';
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.floor(hours / 24);
  return `${days}d ago`;
}

function Panel({ title, action, children }: { title: string; action?: ReactNode; children: ReactNode }) {
  return (
    <PanelErrorBoundary panelName={title}>
      <section className="bg-[var(--surface)] border border-[var(--border)]">
        <div className="p-4 border-b border-[var(--border)] flex items-center justify-between">
          <h3 className="text-sm font-theme-data text-[var(--acid-green)]">{'>'} {title.toUpperCase()}</h3>
          {action}
        </div>
        <div className="p-4 space-y-4">{children}</div>
      </section>
    </PanelErrorBoundary>
  );
}

function PanelNote({ children }: { children: ReactNode }) {
  return <p className="text-[10px] font-theme-data text-[var(--text-muted)]">{children}</p>;
}

// ---------------------------------------------------------------------------
// Panels
// ---------------------------------------------------------------------------

function PermissionChecksPanel() {
  const coverage = usePermissionCheckCoverage();
  const definitions = useRBACDefinitions();

  return (
    <Panel title="Permission checks">
      <div>
        <div className="text-xs font-theme-data text-[var(--text-muted)] mb-1">
          Handler functions with a permission or role check
        </div>
        <ServerValue {...coverage}>
          {({ covered, total, percent }) => (
            <>
              <div className="text-sm font-theme-data text-[var(--text)] mb-1">
                {covered} of {total} ({percent}%)
              </div>
              <div className="w-full h-2 bg-[var(--bg)] rounded overflow-hidden mb-2">
                <div
                  className="h-full bg-[var(--acid-green)]"
                  style={{ width: `${Math.min(percent, 100)}%` }}
                />
              </div>
              <PanelNote>
                Counted by function name in the server&apos;s source code, so some helper functions
                are included. Checks made elsewhere, such as in middleware, aren&apos;t counted.
              </PanelNote>
            </>
          )}
        </ServerValue>
      </div>
      <div>
        <div className="text-xs font-theme-data text-[var(--text-muted)] mb-1">
          Roles and permissions defined
        </div>
        <ServerValue {...definitions}>
          {({ roles, permissions }) => (
            <div className="text-sm font-theme-data text-[var(--text)]">
              {roles} roles, {permissions} permissions
            </div>
          )}
        </ServerValue>
      </div>
    </Panel>
  );
}

function EncryptionPanel() {
  const encryption = useEncryptionService();

  return (
    <Panel title="Encryption service">
      <ServerValue {...encryption}>
        {({ active, algorithm }) => (
          <>
            <div
              className={`text-sm font-theme-data ${active ? 'text-green-400' : 'text-[var(--text-muted)]'}`}
            >
              {active ? 'Started' : 'Not started'}
              {active && algorithm && ` (${algorithm})`}
            </div>
            <PanelNote>
              This doesn&apos;t show which data is encrypted, how often keys change, or how
              connections are protected.
            </PanelNote>
          </>
        )}
      </ServerValue>
    </Panel>
  );
}

interface HealthResponse {
  db_mode?: string;
  database_mode?: string;
}

function DatabaseModePanel() {
  const { data, ...health } = useSWRFetch<HealthResponse>('/api/health', { refreshInterval: 60000 });

  return (
    <Panel title="Database mode">
      <ServerValue {...health} value={data?.db_mode ?? data?.database_mode ?? null}>
        {(mode) => <div className="text-sm font-theme-data text-[var(--text)]">{mode}</div>}
      </ServerValue>
    </Panel>
  );
}

function AuditTrailPanel() {
  const audit = useAuditTrail(8);

  return (
    <Panel
      title="Recent audit trail"
      action={
        <Link
          href="/audit"
          className="text-[10px] font-theme-data text-[var(--text-muted)] hover:text-[var(--acid-green)] transition-colors"
        >
          VIEW ALL
        </Link>
      }
    >
      <ServerValue {...audit}>
        {(entries) =>
          entries.length === 0 ? (
            <div className="text-xs font-theme-data text-[var(--text-muted)]">
              The server returned no audit entries.
            </div>
          ) : (
            <div className="divide-y divide-[var(--border)] max-h-80 overflow-y-auto">
              {entries.map((entry, index) => (
                <div key={`${entry.id}-${index}`} className="py-3 flex items-start gap-3">
                  <div className="text-[10px] font-theme-data text-[var(--text-muted)] w-14 shrink-0 pt-0.5">
                    {formatRelativeTime(entry.timestamp)}
                  </div>
                  <div className="flex-1 min-w-0">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="text-xs font-theme-data text-[var(--text)]">{entry.event}</span>
                      {entry.outcome && (
                        <span
                          className={`px-1.5 py-0 text-[10px] font-theme-data rounded ${
                            OUTCOME_STYLES[entry.outcome] ?? 'bg-gray-500/10 text-gray-400'
                          }`}
                        >
                          {entry.outcome}
                        </span>
                      )}
                    </div>
                    <div className="text-[10px] font-theme-data text-[var(--text-muted)] mt-0.5 truncate">
                      {entry.actor ?? 'Actor not recorded'}
                      {entry.resource && <> &rarr; {entry.resource}</>}
                    </div>
                    {entry.details && (
                      <div className="text-[10px] font-theme-data text-[var(--text-muted)] mt-0.5 italic">
                        {entry.details}
                      </div>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )
        }
      </ServerValue>
    </Panel>
  );
}

function ClassificationResult({ result }: { result: RiskClassification }) {
  // The server answers "minimal" whenever it recognises nothing in the description.
  const nothingMatched = result.risk_level === 'minimal' && result.matched_keywords.length === 0;
  const style = nothingMatched
    ? { bg: 'bg-[var(--bg)]', text: 'text-[var(--text)]', border: 'border-[var(--border)]' }
    : RISK_COLORS[result.risk_level];

  return (
    <div className={`mt-4 border rounded p-4 space-y-2 text-xs font-theme-data ${style.bg} ${style.border}`}>
      <div className={`text-lg font-bold ${style.text}`}>
        {nothingMatched ? 'NO KEYWORDS MATCHED' : `${result.risk_level.toUpperCase()} RISK`}
      </div>

      {nothingMatched ? (
        <p>
          The server found none of its keywords in this description. That doesn&apos;t mean the
          system is minimal risk.
        </p>
      ) : (
        <>
          {result.rationale && <p>{result.rationale}</p>}
          {result.annex_iii_category && (
            <div>
              <span className="text-[var(--text-muted)]">Annex III category:</span>{' '}
              {result.annex_iii_number !== null && `${result.annex_iii_number}. `}
              {result.annex_iii_category}
            </div>
          )}
          {result.matched_keywords.length > 0 && (
            <div>
              <span className="text-[var(--text-muted)]">Matched keywords:</span>{' '}
              {result.matched_keywords.join(', ')}
            </div>
          )}
          {result.applicable_articles.length > 0 && (
            <div>
              <span className="text-[var(--text-muted)]">Applicable articles:</span>{' '}
              {result.applicable_articles.join(', ')}
            </div>
          )}
          {result.obligations.length > 0 && (
            <div>
              <span className="text-[var(--text-muted)]">Obligations:</span>
              <ul className="mt-1 list-disc pl-5 space-y-1">
                {result.obligations.map((obligation) => (
                  <li key={obligation}>{obligation}</li>
                ))}
              </ul>
            </div>
          )}
        </>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

export default function CompliancePage() {
  const { config: backendConfig } = useBackend();
  const { tokens } = useAuth();

  // EU AI Act interactive state
  const [euAiActExpanded, setEuAiActExpanded] = useState(false);
  const [useCase, setUseCase] = useState('');
  const [classification, setClassification] = useState<RiskClassification | null>(null);
  const [classifyError, setClassifyError] = useState<string | null>(null);
  const [classifying, setClassifying] = useState(false);

  const changeUseCase = (description: string) => {
    setUseCase(description);
    setClassification(null);
    setClassifyError(null);
  };

  const classify = useCallback(async () => {
    if (!useCase.trim()) return;
    setClassifying(true);
    setClassification(null);
    setClassifyError(null);

    try {
      const response = await fetch(`${backendConfig.api}/api/v2/compliance/eu-ai-act/classify`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          ...(tokens?.access_token ? { Authorization: `Bearer ${tokens.access_token}` } : {}),
        },
        body: JSON.stringify({ description: useCase }),
      });
      if (!response.ok) {
        throw Object.assign(new Error('Classification failed'), { status: response.status });
      }

      const result = readClassification(await response.json());
      setClassification(result);
      if (!result) setClassifyError(unavailableReason(null));
    } catch (error) {
      setClassifyError(unavailableReason(error instanceof Error ? error : new Error(String(error))));
    } finally {
      setClassifying(false);
    }
  }, [useCase, backendConfig.api, tokens?.access_token]);

  return (
    <div className="min-h-screen bg-[var(--bg)]">
      <Scanlines />
      <CRTVignette />

      <header className="border-b border-[var(--border)] bg-[var(--surface)]/50 backdrop-blur-sm sticky top-0 z-40">
        <div className="container mx-auto px-4 py-3 flex items-center justify-between">
          <div className="flex items-center gap-4">
            <Link href="/" className="hover:text-[var(--acid-green)]">
              <AsciiBannerCompact />
            </Link>
            <span className="text-[var(--text-muted)] font-theme-data text-sm">{'//'} COMPLIANCE DASHBOARD</span>
          </div>
          <div className="flex items-center gap-3">
            <BackendSelector />
            <ThemeToggle />
          </div>
        </div>
      </header>

      <main className="container mx-auto px-4 py-6 max-w-5xl relative z-10">
        {/* Header */}
        <div className="mb-6">
          <div className="flex items-center gap-3 mb-2">
            <Link
              href="/dashboard"
              className="text-xs font-theme-data text-[var(--text-muted)] hover:text-[var(--acid-green)] transition-colors"
            >
              DASHBOARD
            </Link>
            <span className="text-xs font-theme-data text-[var(--text-muted)]">/</span>
            <span className="text-xs font-theme-data text-[var(--acid-green)]">COMPLIANCE</span>
          </div>
          <h1 className="text-xl font-theme-data text-[var(--acid-green)] mb-1">
            {'>'} COMPLIANCE DASHBOARD
          </h1>
          <p className="text-xs text-[var(--text-muted)] font-theme-data">
            What this server reports about permission checks, encryption and its audit trail
          </p>
        </div>

        <div className="grid grid-cols-1 lg:grid-cols-2 gap-6 mb-6">
          <PermissionChecksPanel />
          <EncryptionPanel />
          <DatabaseModePanel />
          <Panel title="Receipt anchors">
            <NotAvailable reason="This page can't check decision receipts against on-chain anchors." />
          </Panel>
        </div>

        <div className="space-y-6 mb-6">
          <Panel title="Compliance frameworks">
            <NotAvailable reason="There is no measured assessment to show for SOC 2, GDPR, the EU AI Act or HIPAA." />
          </Panel>
          <AuditTrailPanel />
        </div>

        {/* ============================================================= */}
        {/* Quick Links */}
        {/* ============================================================= */}
        <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-6">
          <Link
            href="/policy"
            className="p-3 bg-[var(--surface)] border border-[var(--border)] hover:border-[var(--acid-green)]/50 transition-colors text-center"
          >
            <div className="text-xs font-theme-data text-[var(--text)] hover:text-[var(--acid-green)]">Policies</div>
            <div className="text-[10px] font-theme-data text-[var(--text-muted)]">Manage rules</div>
          </Link>
          <Link
            href="/audit"
            className="p-3 bg-[var(--surface)] border border-[var(--border)] hover:border-[var(--acid-green)]/50 transition-colors text-center"
          >
            <div className="text-xs font-theme-data text-[var(--text)] hover:text-[var(--acid-green)]">Audit</div>
            <div className="text-[10px] font-theme-data text-[var(--text-muted)]">Audit trails</div>
          </Link>
          <Link
            href="/receipts"
            className="p-3 bg-[var(--surface)] border border-[var(--border)] hover:border-[var(--acid-green)]/50 transition-colors text-center"
          >
            <div className="text-xs font-theme-data text-[var(--text)] hover:text-[var(--acid-green)]">Receipts</div>
            <div className="text-[10px] font-theme-data text-[var(--text-muted)]">Decision records</div>
          </Link>
          <Link
            href="/privacy"
            className="p-3 bg-[var(--surface)] border border-[var(--border)] hover:border-[var(--acid-green)]/50 transition-colors text-center"
          >
            <div className="text-xs font-theme-data text-[var(--text)] hover:text-[var(--acid-green)]">Privacy</div>
            <div className="text-[10px] font-theme-data text-[var(--text-muted)]">GDPR controls</div>
          </Link>
        </div>

        {/* ============================================================= */}
        {/* EU AI Act: Collapsible Section */}
        {/* ============================================================= */}
        <div className="bg-[var(--surface)] border border-[var(--border)] mb-6">
          <button
            onClick={() => setEuAiActExpanded(!euAiActExpanded)}
            className="w-full p-4 flex items-center justify-between hover:bg-[var(--bg)]/30 transition-colors"
          >
            <div className="flex items-center gap-3">
              <h3 className="text-sm font-theme-data text-[var(--acid-green)]">{'>'} EU AI ACT TOOLKIT</h3>
              <span className="text-[10px] font-theme-data text-[var(--text-muted)]">
                Risk classification
              </span>
            </div>
            <span className="text-xs font-theme-data text-[var(--text-muted)]">
              {euAiActExpanded ? '[-]' : '[+]'}
            </span>
          </button>

          {euAiActExpanded && (
            <div className="border-t border-[var(--border)] p-6 space-y-6">
              <PanelErrorBoundary panelName="Risk Classification">
                <section>
                  <h2 className="text-base font-theme-data mb-1 text-[var(--text)]">CLASSIFY AI USE CASE</h2>
                  <p className="text-xs text-[var(--text-muted)] font-theme-data mb-4">
                    Describe your AI system. The server looks for keywords linked to the risk categories of
                    the EU AI Act.
                  </p>

                  <div className="flex flex-wrap gap-2 mb-4">
                    {SAMPLE_USE_CASES.map((sample) => (
                      <button
                        key={sample.label}
                        onClick={() => changeUseCase(sample.description)}
                        disabled={classifying}
                        className="px-3 py-1 text-xs font-theme-data border border-[var(--border)] rounded hover:border-[var(--acid-green)] hover:text-[var(--acid-green)] transition-colors"
                      >
                        {sample.label}
                      </button>
                    ))}
                  </div>

                  <textarea
                    value={useCase}
                    onChange={(e) => changeUseCase(e.target.value)}
                    disabled={classifying}
                    placeholder="Describe your AI system's purpose and functionality..."
                    rows={3}
                    className="w-full bg-[var(--bg)] border border-[var(--border)] rounded p-3 font-theme-data text-sm text-[var(--text)] focus:border-[var(--acid-green)] focus:outline-none resize-none"
                  />

                  <button
                    onClick={classify}
                    disabled={!useCase.trim() || classifying}
                    className="mt-3 px-4 py-2 text-sm font-theme-data bg-[var(--acid-green)]/10 text-[var(--acid-green)] border border-[var(--acid-green)]/40 rounded hover:bg-[var(--acid-green)]/20 disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
                  >
                    {classifying ? 'CLASSIFYING...' : 'CLASSIFY RISK LEVEL'}
                  </button>

                  {classifyError && (
                    <div className="mt-4" role="alert">
                      <NotAvailable reason={classifyError} />
                    </div>
                  )}
                  {classification && <ClassificationResult result={classification} />}
                </section>
              </PanelErrorBoundary>
            </div>
          )}
        </div>

        {/* Navigation */}
        <div className="flex items-center gap-2 pt-4 border-t border-[var(--border)]">
          <span className="text-xs font-theme-data text-[var(--text-muted)]">Navigate:</span>
          <Link
            href="/dashboard"
            className="px-3 py-1 text-xs font-theme-data bg-[var(--surface)] text-[var(--text-muted)] border border-[var(--border)] hover:border-[var(--acid-green)]/30 transition-colors"
          >
            DASHBOARD
          </Link>
          <Link
            href="/arena"
            className="px-3 py-1 text-xs font-theme-data bg-[var(--acid-green)]/10 text-[var(--acid-green)] border border-[var(--acid-green)]/30 hover:bg-[var(--acid-green)]/20 transition-colors"
          >
            NEW DEBATE
          </Link>
          <Link
            href="/settings"
            className="px-3 py-1 text-xs font-theme-data bg-[var(--surface)] text-[var(--text-muted)] border border-[var(--border)] hover:border-[var(--acid-green)]/30 transition-colors"
          >
            SETTINGS
          </Link>
        </div>
      </main>

      <footer className="border-t border-[var(--border)] bg-[var(--surface)]/50 py-4 mt-8">
        <div className="container mx-auto px-4 flex items-center justify-between text-xs text-[var(--text-muted)] font-theme-data">
          <span>EU AI Act enforcement: August 2, 2026</span>
          <div className="flex items-center gap-4">
            <Link href="/audit" className="hover:text-[var(--acid-green)]">
              AUDIT
            </Link>
            <Link href="/receipts" className="hover:text-[var(--acid-green)]">
              RECEIPTS
            </Link>
          </div>
        </div>
      </footer>
    </div>
  );
}
