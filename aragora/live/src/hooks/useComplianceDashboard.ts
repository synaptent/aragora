'use client';

import { useSWRFetch, type UseSWRFetchOptions } from './useSWRFetch';

// Each hook returns null when the server's answer lacks the value, so the page
// can say so. Don't add fallback figures here.

export interface PermissionCheckCoverage {
  covered: number;
  total: number;
  percent: number;
}

export interface RBACDefinitions {
  roles: number;
  permissions: number;
}

export interface EncryptionService {
  active: boolean;
  algorithm: string | null;
}

export interface AuditEntry {
  id: string;
  timestamp: string | null;
  event: string;
  actor: string | null;
  resource: string | null;
  outcome: string | null;
  details: string | null;
}

type JsonObject = Record<string, unknown>;

function asObject(value: unknown): JsonObject | null {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    ? (value as JsonObject)
    : null;
}

function asText(value: unknown): string | null {
  if (typeof value === 'number') return String(value);
  return typeof value === 'string' && value !== '' ? value : null;
}

function asCount(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : null;
}

/** The server answers 0 of 0 when its scan fails, so a total of 0 is not a result. */
function readCoverage(answer: unknown): PermissionCheckCoverage | null {
  const data = asObject(asObject(answer)?.data);
  const covered = asCount(data?.covered_endpoints);
  const total = asCount(data?.total_endpoints);
  const percent = asCount(data?.coverage_pct);
  if (covered === null || percent === null || !total) return null;
  return { covered, total, percent };
}

/**
 * The same answer also holds assignment and endpoint figures. They are left out
 * because the server estimates them or reports 0 when it can't count them.
 */
function readDefinitions(answer: unknown): RBACDefinitions | null {
  const data = asObject(asObject(answer)?.data);
  const roles = asCount(data?.roles_defined);
  const permissions = asCount(data?.permissions_defined);
  return roles && permissions ? { roles, permissions } : null;
}

/**
 * The same answer also holds key rotation and TLS details. They are left out
 * because the server fills them with defaults it hasn't checked.
 */
function readEncryption(answer: unknown): EncryptionService | null {
  const atRest = asObject(asObject(asObject(answer)?.data)?.at_rest);
  const status = asText(atRest?.status);
  if (status === null) return null;
  return { active: status === 'active', algorithm: asText(atRest?.algorithm) };
}

function readAuditEntry(raw: JsonObject): AuditEntry {
  const resource = [asText(raw.resource_type), asText(raw.resource_id)].filter(Boolean).join(' ');
  return {
    id: asText(raw.id) ?? asText(raw.event_id) ?? '',
    timestamp: asText(raw.timestamp),
    event: asText(raw.event_type) ?? asText(raw.action) ?? 'Unnamed event',
    actor: asText(raw.actor) ?? asText(raw.user_id),
    resource: asText(raw.resource) ?? (resource || null),
    outcome: asText(raw.outcome),
    details: asText(raw.details),
  };
}

/** The standard server answers `{events}`; the FastAPI server answers `{data: {entries}}`. */
function readAuditEntries(answer: unknown): AuditEntry[] | null {
  const body = asObject(answer);
  const list = body?.events ?? asObject(body?.data)?.entries;
  if (!Array.isArray(list)) return null;
  return list
    .map(asObject)
    .filter((entry): entry is JsonObject => entry !== null)
    .map(readAuditEntry);
}

/** Handler functions in the server's source that carry a permission or role check. */
export function usePermissionCheckCoverage(options?: UseSWRFetchOptions<unknown>) {
  const { data, ...rest } = useSWRFetch<unknown>('/api/v1/compliance/rbac-coverage', {
    refreshInterval: 300000,
    ...options,
  });
  return { ...rest, value: readCoverage(data) };
}

/** Roles and permissions defined in the server's code. */
export function useRBACDefinitions(options?: UseSWRFetchOptions<unknown>) {
  const { data, ...rest } = useSWRFetch<unknown>('/api/v2/security/rbac-coverage', {
    refreshInterval: 300000,
    ...options,
  });
  return { ...rest, value: readDefinitions(data) };
}

/** Whether the server's encryption service started. */
export function useEncryptionService(options?: UseSWRFetchOptions<unknown>) {
  const { data, ...rest } = useSWRFetch<unknown>('/api/v2/security/encryption-status', {
    refreshInterval: 300000,
    ...options,
  });
  return { ...rest, value: readEncryption(data) };
}

export function useAuditTrail(limit: number = 10, options?: UseSWRFetchOptions<unknown>) {
  const { data, ...rest } = useSWRFetch<unknown>(
    `/api/v2/compliance/audit-events?limit=${limit}&format=json`,
    {
      refreshInterval: 60000,
      ...options,
    }
  );
  return { ...rest, value: readAuditEntries(data) };
}
