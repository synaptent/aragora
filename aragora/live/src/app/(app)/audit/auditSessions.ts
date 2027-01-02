import { unavailableReason } from '@/components/shared/ServerValue';

export interface AuditSession {
  id: string;
  status: string;
  document_ids: string[];
  audit_types: string[];
  created_at: string;
  started_at?: string | null;
  completed_at?: string | null;
  // The server leaves these out of some answers.
  name?: string;
  model?: string;
  /** Between 0 and 1. */
  progress?: number | { percentage?: number } | null;
  current_phase?: string;
  findings_count?: number;
  findings_by_severity?: Record<string, number>;
  duration_seconds?: number;
}

export function isAuditSession(value: unknown): value is AuditSession {
  const session = value as Partial<AuditSession> | null;
  return (
    typeof session?.id === 'string' &&
    typeof session.status === 'string' &&
    Array.isArray(session.document_ids) &&
    Array.isArray(session.audit_types)
  );
}

/** Add up a figure over all audits. Null if the server left it out for one of them. */
export function sumOverAudits(
  sessions: AuditSession[],
  read: (session: AuditSession) => number | undefined
): number | null {
  let sum = 0;
  for (const session of sessions) {
    const value = read(session);
    if (typeof value !== 'number') return null;
    sum += value;
  }
  return sum;
}

/** The server lists only the severities that have findings, so a missing one means none. */
export function findingsOfSeverity(session: AuditSession, severity: string): number | undefined {
  return session.findings_by_severity && (session.findings_by_severity[severity] ?? 0);
}

/** The finished share of an audit as a percentage, or null if the server didn't give one. */
export function auditPercentage({ progress }: AuditSession): number | null {
  const share = typeof progress === 'number' ? progress : progress?.percentage;
  return typeof share === 'number' ? Math.round(share * 100) : null;
}

/** Send a request that changes or exports an audit. A refusal throws an error with its status. */
export async function auditRequest(
  address: string,
  accessToken: string | undefined,
  init: RequestInit = {}
): Promise<Response> {
  const response = await fetch(address, {
    ...init,
    headers: {
      ...(init.body ? { 'Content-Type': 'application/json' } : {}),
      Authorization: `Bearer ${accessToken || ''}`,
    },
  });
  if (!response.ok) {
    throw Object.assign(new Error('Audit request failed'), { status: response.status });
  }
  return response;
}

/** Explain in plain words why a request to change or export an audit failed. */
export function requestProblem(error: unknown): string {
  const { status } = error as { status?: number };
  if (status === 401 || status === 403) return 'The server refused this request.';
  return unavailableReason(error as Error);
}
