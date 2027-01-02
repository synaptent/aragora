'use client';

import { useState, useCallback, useEffect, useRef } from 'react';
import { ServerJobError, startServerJob, waitForServerJob } from '@/lib/serverJob';
import { NoResultNotice } from '@/components/shared/NoResultNotice';
import { FindingsSummary } from './FindingsSummary';
import { ReportExporter } from './ReportExporter';

type WizardStep = 'configure' | 'scanning' | 'results';

type ScanType = 'quick' | 'full' | 'secrets';

interface ScanConfig {
  scanType: ScanType;
  repoPath: string;
  includeSecrets: boolean;
  includeHistory: boolean;
  historyDepth: number;
}

interface ScanResult {
  scan_id: string;
  status: 'completed';
  repository: string;
  files_scanned?: number;
  packages_found?: number;
  lines_scanned?: number;
  risk_score?: number;
  summary: {
    critical: number;
    high: number;
    medium: number;
    low: number;
    info?: number;
  };
  findings: Finding[];
}

interface Finding {
  id: string;
  title: string;
  description: string;
  category: string;
  severity: 'critical' | 'high' | 'medium' | 'low' | 'info';
  confidence?: number;
  file_path: string;
  line_number?: number;
  code_snippet?: string;
  cwe_id?: string;
  recommendation?: string;
}

const SCAN_TYPES: Array<{ id: ScanType; name: string; description: string; icon: string }> = [
  {
    id: 'quick',
    name: 'Quick Scan',
    description: 'Fast pattern-based scan for common vulnerabilities (~30 seconds)',
    icon: '⚡',
  },
  {
    id: 'full',
    name: 'Full Scan',
    description: 'Check the packages in your lock files for known vulnerabilities (~2-5 minutes)',
    icon: '🔍',
  },
  {
    id: 'secrets',
    name: 'Secrets Scan',
    description: 'Detect hardcoded secrets, API keys, and credentials',
    icon: '🔐',
  },
];

type Entry = Record<string, string | undefined>;

/** A full scan lists vulnerabilities under each package, a secrets scan lists secrets. */
function listFindings(scan: Record<string, unknown>): unknown {
  if (Array.isArray(scan.secrets)) {
    return scan.secrets.map((secret: Entry) => ({
      id: secret.commit_sha ? `${secret.id} (${secret.commit_sha.slice(0, 8)})` : secret.id,
      title: `Secret: ${secret.secret_type?.replace(/_/g, ' ')}`,
      description: secret.is_in_history ? 'Found in the git history.' : 'Found in a current file.',
      category: 'secret',
      severity: secret.severity,
      confidence: secret.confidence,
      file_path: secret.file_path,
      line_number: secret.line_number,
      // Not context_line: it hides only this secret, and a line can hold a second one.
      code_snippet: secret.matched_text,
      recommendation: secret.remediation,
    }));
  }
  if (Array.isArray(scan.dependencies)) {
    return scan.dependencies.flatMap((found: Entry & { vulnerabilities: Entry[] }) =>
      found.vulnerabilities.map((entry) => ({
        id: `${entry.id} (${found.name} ${found.version})`,
        title: entry.severity === 'unknown' ? `${entry.title} (severity not rated)` : entry.title,
        severity: entry.severity === 'unknown' ? 'info' : entry.severity,
        description: entry.description,
        category: 'dependency',
        file_path: found.file_path,
        recommendation:
          entry.recommended_version && `Update ${found.name} to ${entry.recommended_version}.`,
      }))
    );
  }
  return scan.findings;
}

/** A quick scan counts as "high", the other scans as "high_count". Neither counts unrated ones. */
function readCounts(summary: unknown, findings: Finding[]): unknown {
  const counts = (summary ?? {}) as Record<string, unknown>;
  if (!('high_count' in counts)) return summary;
  return {
    critical: counts.critical_count,
    high: counts.high_count,
    medium: counts.medium_count,
    low: counts.low_count,
    info: findings.filter((finding) => finding.severity === 'info').length,
  };
}

const SEVERITIES = ['critical', 'high', 'medium', 'low', 'info'] as const;

function hasSeverityCounts(summary: unknown): summary is ScanResult['summary'] {
  const counts = (summary ?? {}) as Record<string, unknown>;
  return SEVERITIES.every(
    (level) => typeof counts[level] === 'number' || (level === 'info' && counts[level] === undefined)
  );
}

const numberIn = (value: unknown) => (typeof value === 'number' ? value : undefined);

/** Turn a finished scan into a result, or throw when the answer doesn't contain one. */
function readScanResult(scan: Record<string, unknown>, repoPath: string): ScanResult {
  if (scan.status === 'failed') throw new ServerJobError('The scan failed on the server.');

  const { scan_id: scanId } = scan;
  const files = numberIn(scan.files_scanned);
  const packages = Array.isArray(scan.dependencies) ? scan.dependencies.length : undefined;
  const findings = listFindings(scan);
  const summary = Array.isArray(findings) && readCounts(scan.summary, findings);
  if (
    scan.status !== 'completed' ||
    typeof scanId !== 'string' ||
    (packages ?? files) === undefined ||
    !hasSeverityCounts(summary) ||
    !Array.isArray(findings)
  ) {
    throw new ServerJobError("The server's answer didn't include the scan's findings.");
  }
  if (files === 0) {
    throw new ServerJobError('The server found no files to scan. Check the repository path.');
  }
  if (packages === 0) {
    throw new ServerJobError('The server found no packages to look up. Check the repository path.');
  }
  const counted = SEVERITIES.reduce((total, level) => total + (summary[level] ?? 0), 0);
  if (counted !== findings.length) {
    throw new ServerJobError("The server's counts don't match the findings it sent.");
  }

  return {
    scan_id: scanId,
    repository: typeof scan.repository === 'string' ? scan.repository : repoPath,
    status: 'completed',
    files_scanned: files,
    packages_found: packages,
    lines_scanned: numberIn(scan.lines_scanned),
    risk_score: numberIn(scan.risk_score),
    summary,
    findings: findings as Finding[],
  };
}

function scanRequest(config: ScanConfig): { address: string; body: Record<string, unknown> } {
  const body = { repo_path: config.repoPath };
  if (config.scanType === 'secrets') {
    return {
      address: '/api/v1/codebase/default/scan/secrets',
      body: { ...body, include_history: config.includeHistory, history_depth: config.historyDepth },
    };
  }
  if (config.scanType === 'quick') {
    return { address: '/api/codebase/quick-scan', body: { ...body, severity_threshold: 'medium' } };
  }
  return { address: '/api/v1/codebase/default/scan', body };
}

/** Returns null when the person has left this scan. */
async function runScan(config: ScanConfig, isCurrent: () => boolean): Promise<ScanResult | null> {
  const { address, body } = scanRequest(config);
  let scan: Record<string, unknown> | null = await startServerJob(address, body);
  if (scan.status === 'running' && typeof scan.scan_id === 'string') {
    scan = await waitForServerJob(`${address}/${encodeURIComponent(scan.scan_id)}`, {
      field: 'scan_result',
      everyMs: 5000,
      limitMs: 5 * 60 * 1000,
      isCurrent,
    });
  }
  return scan && readScanResult(scan, config.repoPath);
}

export function SecurityScanWizard() {
  const [step, setStep] = useState<WizardStep>('configure');
  const [config, setConfig] = useState<ScanConfig>({
    scanType: 'quick',
    repoPath: process.cwd?.() || '.',
    includeSecrets: true,
    includeHistory: false,
    historyDepth: 100,
  });
  const [scanResult, setScanResult] = useState<ScanResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const currentRun = useRef(0);

  useEffect(
    () => () => {
      currentRun.current += 1;
    },
    []
  );

  const startScan = useCallback(async () => {
    const run = ++currentRun.current;
    const isCurrent = () => currentRun.current === run;
    setStep('scanning');
    setError(null);

    try {
      const result = await runScan(config, isCurrent);
      if (!result || !isCurrent()) return;
      setScanResult(result);
      setStep('results');
    } catch (e) {
      if (!isCurrent()) return;
      setError(e instanceof ServerJobError ? e.message : 'Something went wrong on this page.');
      setStep('configure');
    }
  }, [config]);

  const resetWizard = () => {
    currentRun.current += 1;
    setStep('configure');
    setScanResult(null);
    setError(null);
  };

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-xl font-theme-data text-[var(--acid-green)]">
            {'>'} SECURITY SCAN
          </h1>
          <p className="text-sm text-[var(--text-muted)] mt-1">
            Scan your codebase for vulnerabilities, secrets, and security issues
          </p>
        </div>
        {step !== 'configure' && (
          <button
            onClick={resetWizard}
            className="px-4 py-2 text-sm font-theme-data text-[var(--text-muted)] hover:text-[var(--text)] border border-[var(--border)] rounded hover:border-[var(--acid-green)]/30 transition-colors"
          >
            New Scan
          </button>
        )}
      </div>

      {/* Progress Indicator */}
      <div className="flex items-center gap-2">
        <StepIndicator step={1} active={step === 'configure'} completed={step !== 'configure'} label="Configure" />
        <div className="flex-1 h-px bg-[var(--border)]" />
        <StepIndicator step={2} active={step === 'scanning'} completed={step === 'results'} label="Scanning" />
        <div className="flex-1 h-px bg-[var(--border)]" />
        <StepIndicator step={3} active={step === 'results'} completed={false} label="Results" />
      </div>

      {error && <NoResultNotice title="There is no scan result." reason={error} />}

      {/* Step Content */}
      {step === 'configure' && (
        <ConfigureStep
          config={config}
          onChange={setConfig}
          onStart={startScan}
        />
      )}

      {step === 'scanning' && (
        <div
          role="status"
          className="bg-[var(--surface)] border border-[var(--border)] rounded p-6 space-y-4 text-sm text-[var(--text-muted)]"
        >
          <h3 className="text-lg font-theme-data text-[var(--acid-green)] animate-pulse">Scanning...</h3>
          <p className="break-words">
            Repository: <span className="text-[var(--acid-cyan)]">{config.repoPath}</span>
          </p>
          <p>
            The server doesn&apos;t report how far it is. The result appears here when the scan has
            finished.
          </p>
        </div>
      )}

      {step === 'results' && scanResult && (
        <div className="space-y-6">
          {config.scanType === 'quick' && (
            <p className="text-sm text-[var(--text-muted)]">
              A quick scan reports findings of medium severity and higher.
            </p>
          )}
          {config.scanType === 'full' && (
            <p className="text-sm text-[var(--text-muted)]">
              A full scan looks up the packages in lock files, not the code. The server doesn&apos;t
              say when it couldn&apos;t look up a package.
            </p>
          )}
          <FindingsSummary result={scanResult} />
          <ReportExporter result={scanResult} />
        </div>
      )}
    </div>
  );
}

interface StepIndicatorProps {
  step: number;
  active: boolean;
  completed: boolean;
  label: string;
}

function StepIndicator({ step, active, completed, label }: StepIndicatorProps) {
  return (
    <div className="flex items-center gap-2">
      <div
        className={`w-8 h-8 rounded-full flex items-center justify-center font-theme-data text-sm border transition-colors ${
          active
            ? 'bg-[var(--acid-green)] text-[var(--bg)] border-[var(--acid-green)]'
            : completed
            ? 'bg-[var(--acid-green)]/20 text-[var(--acid-green)] border-[var(--acid-green)]'
            : 'bg-[var(--surface)] text-[var(--text-muted)] border-[var(--border)]'
        }`}
      >
        {completed ? '✓' : step}
      </div>
      <span className={`text-xs font-theme-data ${active ? 'text-[var(--acid-green)]' : 'text-[var(--text-muted)]'}`}>
        {label}
      </span>
    </div>
  );
}

interface ConfigureStepProps {
  config: ScanConfig;
  onChange: (config: ScanConfig) => void;
  onStart: () => void;
}

function ConfigureStep({ config, onChange, onStart }: ConfigureStepProps) {
  return (
    <div className="space-y-6">
      {/* Scan Type Selection */}
      <div className="bg-[var(--surface)] border border-[var(--border)] rounded p-4">
        <h3 className="text-sm font-theme-data text-[var(--acid-green)] mb-4">
          {'>'} SELECT SCAN TYPE
        </h3>
        <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
          {SCAN_TYPES.map((type) => (
            <button
              key={type.id}
              onClick={() => onChange({ ...config, scanType: type.id })}
              className={`p-4 text-left border rounded transition-colors ${
                config.scanType === type.id
                  ? 'border-[var(--acid-green)] bg-[var(--acid-green)]/10'
                  : 'border-[var(--border)] hover:border-[var(--acid-green)]/30'
              }`}
            >
              <div className="text-2xl mb-2">{type.icon}</div>
              <div className="font-theme-data text-sm text-[var(--text)]">{type.name}</div>
              <div className="text-xs text-[var(--text-muted)] mt-1">{type.description}</div>
            </button>
          ))}
        </div>
      </div>

      {/* Repository Path */}
      <div className="bg-[var(--surface)] border border-[var(--border)] rounded p-4">
        <h3 className="text-sm font-theme-data text-[var(--acid-green)] mb-4">
          {'>'} REPOSITORY PATH
        </h3>
        <input
          type="text"
          value={config.repoPath}
          onChange={(e) => onChange({ ...config, repoPath: e.target.value })}
          placeholder="/path/to/repository"
          className="w-full px-3 py-2 bg-[var(--bg)] border border-[var(--border)] rounded font-theme-data text-sm text-[var(--text)] focus:border-[var(--acid-green)] focus:outline-none"
        />
        <p className="text-xs text-[var(--text-muted)] mt-2">
          Enter the absolute path to your repository or leave as default
        </p>
      </div>

      {/* Advanced Options */}
      {config.scanType === 'secrets' && (
        <div className="bg-[var(--surface)] border border-[var(--border)] rounded p-4">
          <h3 className="text-sm font-theme-data text-[var(--acid-green)] mb-4">
            {'>'} SECRETS SCAN OPTIONS
          </h3>
          <div className="space-y-3">
            <label className="flex items-center gap-3 cursor-pointer">
              <input
                type="checkbox"
                checked={config.includeHistory}
                onChange={(e) => onChange({ ...config, includeHistory: e.target.checked })}
                className="w-4 h-4 accent-[var(--acid-green)]"
              />
              <span className="text-sm text-[var(--text)]">Scan git history for leaked secrets</span>
            </label>
            {config.includeHistory && (
              <div className="ml-7">
                <label className="text-xs text-[var(--text-muted)] block mb-1">History depth (commits)</label>
                <input
                  type="number"
                  value={config.historyDepth}
                  onChange={(e) => onChange({ ...config, historyDepth: parseInt(e.target.value) || 100 })}
                  min={10}
                  max={1000}
                  className="w-24 px-2 py-1 bg-[var(--bg)] border border-[var(--border)] rounded font-theme-data text-sm text-[var(--text)]"
                />
              </div>
            )}
          </div>
        </div>
      )}

      {/* Start Button */}
      <div className="flex justify-end">
        <button
          onClick={onStart}
          className="px-6 py-3 bg-[var(--acid-green)] text-[var(--bg)] font-theme-data text-sm rounded hover:bg-[var(--acid-green)]/80 transition-colors flex items-center gap-2"
        >
          <span>Start Scan</span>
          <span>→</span>
        </button>
      </div>
    </div>
  );
}

export default SecurityScanWizard;
