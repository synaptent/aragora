'use client';

import { useMemo } from 'react';
import { runningDebates } from '@/lib/runningDebates';
import { useSWRFetch, type ActiveDebatesResponse } from './useSWRFetch';

// ============================================================================
// Types
// ============================================================================

export interface ConsensusMetrics {
  total_topics?: number;
  high_confidence_count?: number;
  avg_confidence?: number;
  total_dissents?: number;
  domains?: string[];
  by_strength?: Record<string, number>;
  by_domain?: Record<string, number>;
}

export interface ComplianceStatus {
  status?: string;
  frameworks?: Array<{
    name: string;
    status: string;
    score?: number;
    last_assessed?: string;
  }>;
  overall_score?: number;
  violations_count?: number;
  findings?: Array<{
    id?: string;
    severity: string;
    description: string;
    framework?: string;
    detected_at?: string;
  }>;
}

export interface MemoryStats {
  total_entries?: number;
  memory_pressure?: number;
  tiers?: Record<string, { count?: number; size_bytes?: number }>;
  hit_rate?: number;
  eviction_count?: number;
}

export interface ReceiptStats {
  total_receipts?: number;
  verified_count?: number;
  delivered?: number;
  pending?: number;
  failed?: number;
  delivery_rate?: number;
  by_verdict?: Record<string, number>;
  by_risk_level?: Record<string, number>;
  generated_at?: string;
  recent?: Array<{
    id: string;
    debate_id?: string;
    status: 'delivered' | 'pending' | 'failed';
    created_at?: string;
    delivered_at?: string;
    channel?: string;
  }>;
}

type RecentReceipt = NonNullable<ReceiptStats['recent']>[number];

interface ReceiptStatsApiResponse {
  stats?: {
    total?: number;
    total_receipts?: number;
    verified?: number;
    verified_count?: number;
    signed?: number;
    delivered?: number;
    delivered_count?: number;
    pending?: number;
    pending_count?: number;
    failed?: number;
    failed_count?: number;
    delivery_rate?: number;
    delivery_success_rate?: number;
    by_verdict?: Record<string, number>;
    by_risk_level?: Record<string, number>;
  };
  total?: number;
  total_receipts?: number;
  verified?: number;
  verified_count?: number;
  signed?: number;
  delivered?: number;
  delivered_count?: number;
  pending?: number;
  pending_count?: number;
  failed?: number;
  failed_count?: number;
  delivery_rate?: number;
  delivery_success_rate?: number;
  by_verdict?: Record<string, number>;
  by_risk_level?: Record<string, number>;
  generated_at?: string;
}

interface ReceiptDeliveryHistoryResponse {
  deliveries?: Array<{
    id?: string;
    receiptId?: string;
    receipt_id?: string;
    status?: string;
    deliveredAt?: string;
    delivered_at?: string;
    channel?: string;
  }>;
}

export interface AuditEvent {
  id?: string;
  event_type: string;
  actor?: string;
  resource?: string;
  action: string;
  timestamp: string;
  details?: string;
  severity?: string;
}

export interface AuditEventsResponse {
  events?: AuditEvent[];
  total?: number;
}

export interface AgentRanking {
  agent_id?: string;
  name: string;
  elo: number;
  wins?: number;
  losses?: number;
  debates_participated?: number;
  win_rate?: number;
  domains?: string[];
}

export interface LeaderboardResponse {
  agents?: AgentRanking[];
  rankings?: AgentRanking[];
  leaderboard?: AgentRanking[];
}

export interface ConsensusSettled {
  topics?: Array<{
    topic: string;
    confidence: number;
    strength?: string;
    domain?: string;
    settled_at?: string;
    debate_count?: number;
  }>;
}

// ============================================================================
// Derived metrics
// ============================================================================

/** A metric is null when the server's answer didn't contain what it is calculated from. */
export interface IntegrityMetrics {
  activeDebates: number | null;
  consensusHealth: number | null;
  complianceScore: number | null;
  memoryPressure: number | null;
  receiptDeliveryRate: number | null;
  systemIntegrity: number | null;
}

function toPercent(fraction: number | undefined): number | null {
  return typeof fraction === 'number' && Number.isFinite(fraction)
    ? Math.round(fraction * 100)
    : null;
}

function computeComplianceScore(compliance: ComplianceStatus | null): number | null {
  const overall = toPercent(compliance?.overall_score);
  if (overall !== null) return overall;

  const frameworks = compliance?.frameworks;
  if (!Array.isArray(frameworks) || frameworks.length === 0) return null;
  return toPercent(frameworks.filter((f) => f.status === 'compliant').length / frameworks.length);
}

function computeIntegrityMetrics(
  debates: ActiveDebatesResponse | null,
  consensus: ConsensusMetrics | null,
  compliance: ComplianceStatus | null,
  memory: MemoryStats | null,
  receipts: ReceiptStats | null,
): IntegrityMetrics {
  const activeDebates = runningDebates(debates)?.length ?? null;

  const consensusHealth = toPercent(consensus?.avg_confidence);
  const complianceScore = computeComplianceScore(compliance);
  const memoryPressure = toPercent(memory?.memory_pressure);
  const receiptDeliveryRate = toPercent(receipts?.delivery_rate);

  const systemIntegrity =
    consensusHealth !== null &&
    complianceScore !== null &&
    memoryPressure !== null &&
    receiptDeliveryRate !== null
      ? Math.round(
          consensusHealth * 0.3 +
            complianceScore * 0.3 +
            (100 - memoryPressure) * 0.2 +
            receiptDeliveryRate * 0.2,
        )
      : null;

  return {
    activeDebates,
    consensusHealth,
    complianceScore,
    memoryPressure,
    receiptDeliveryRate,
    systemIntegrity,
  };
}

function normalizeDeliveryStatus(
  value: unknown,
): 'delivered' | 'pending' | 'failed' {
  const status = typeof value === 'string' ? value.toLowerCase() : '';
  if (status === 'success' || status === 'delivered') return 'delivered';
  if (status === 'failed' || status === 'error') return 'failed';
  return 'pending';
}

function normalizeReceiptStats(
  stats: ReceiptStatsApiResponse | null,
  history: ReceiptDeliveryHistoryResponse | null,
): ReceiptStats | null {
  if (!stats && !history) return null;

  const resolvedStats = stats?.stats ?? stats;

  const recent: RecentReceipt[] = (history?.deliveries ?? []).flatMap((delivery) => {
    const id = delivery.receiptId ?? delivery.receipt_id ?? delivery.id;
    if (!id) return [];

    const deliveredAt = delivery.deliveredAt ?? delivery.delivered_at;
    return [
      {
        id,
        status: normalizeDeliveryStatus(delivery.status),
        created_at: deliveredAt,
        delivered_at: deliveredAt,
        channel: delivery.channel,
      },
    ];
  });

  const delivered = recent.filter((delivery) => delivery.status === 'delivered').length;
  const pending = recent.filter((delivery) => delivery.status === 'pending').length;
  const failed = recent.filter((delivery) => delivery.status === 'failed').length;
  const aggregateDelivered =
    resolvedStats?.delivered ?? resolvedStats?.delivered_count ?? delivered;
  const aggregatePending =
    resolvedStats?.pending ?? resolvedStats?.pending_count ?? pending;
  const aggregateFailed =
    resolvedStats?.failed ?? resolvedStats?.failed_count ?? failed;
  const deliveryRate =
    resolvedStats?.delivery_rate ??
    resolvedStats?.delivery_success_rate ??
    (aggregateDelivered + aggregateFailed > 0
      ? aggregateDelivered / (aggregateDelivered + aggregateFailed)
      : undefined);

  return {
    total_receipts:
      resolvedStats?.total ??
      resolvedStats?.total_receipts ??
      recent.length,
    verified_count:
      resolvedStats?.verified ??
      resolvedStats?.verified_count ??
      resolvedStats?.signed,
    delivered: aggregateDelivered,
    pending: aggregatePending,
    failed: aggregateFailed,
    delivery_rate: deliveryRate,
    by_verdict: resolvedStats?.by_verdict ?? {},
    by_risk_level: resolvedStats?.by_risk_level ?? {},
    generated_at: stats?.generated_at,
    recent,
  };
}

// ============================================================================
// Hook
// ============================================================================

const REFRESH_INTERVAL = 30_000;

/** SWR keeps the previous answer after a failed refresh; it is no longer known to be true. */
function latestAnswer<T>({ data, error }: { data: T | null; error: Error | null }): T | null {
  return error ? null : data;
}

interface DecisionIntegrityOptions {
  /** Override the default refresh interval (30s) */
  refreshInterval?: number;
  /** Whether to enable fetching (default: true) */
  enabled?: boolean;
}

/** Whether one of these still has to give its first answer; a retry after an error doesn't count. */
function isWaiting(...answers: Array<{ isLoading: boolean; error: Error | null }>): boolean {
  return answers.some(({ isLoading, error }) => isLoading && !error);
}

export function useDecisionIntegrity(options?: DecisionIntegrityOptions) {
  const { refreshInterval = REFRESH_INTERVAL, enabled = true } = options ?? {};

  const swrOpts = { refreshInterval, enabled };

  // Parallel SWR fetches -- each degrades independently on 404/error
  const debates = useSWRFetch<ActiveDebatesResponse>('/api/v1/debates/active', swrOpts);
  const consensus = useSWRFetch<ConsensusMetrics>('/api/v1/consensus/metrics', swrOpts);
  const compliance = useSWRFetch<ComplianceStatus>('/api/v1/compliance/status', swrOpts);
  const memory = useSWRFetch<MemoryStats>('/api/v1/memory/stats', swrOpts);
  const receiptStats = useSWRFetch<ReceiptStatsApiResponse>('/api/v2/receipts/stats', swrOpts);
  const receiptDeliveries = useSWRFetch<ReceiptDeliveryHistoryResponse>(
    '/api/v1/receipts/deliveries?limit=20',
    swrOpts,
  );
  const audit = useSWRFetch<AuditEventsResponse>('/api/v1/audit/events?limit=20', swrOpts);
  const leaderboard = useSWRFetch<LeaderboardResponse>('/api/v1/leaderboard', {
    refreshInterval: 60_000,
    enabled,
  });
  const settled = useSWRFetch<ConsensusSettled>('/api/v1/consensus/settled?limit=10', swrOpts);

  const receiptsError = receiptStats.error ?? receiptDeliveries.error;
  const receipts = useMemo(
    () =>
      receiptsError ? null : normalizeReceiptStats(receiptStats.data, receiptDeliveries.data),
    [receiptsError, receiptStats.data, receiptDeliveries.data],
  );

  const activeDebates = latestAnswer(debates);
  const consensusData = latestAnswer(consensus);
  const complianceData = latestAnswer(compliance);
  const memoryData = latestAnswer(memory);

  const metrics = useMemo(
    () =>
      computeIntegrityMetrics(activeDebates, consensusData, complianceData, memoryData, receipts),
    [activeDebates, consensusData, complianceData, memoryData, receipts],
  );

  return {
    // Raw data from each subsystem, null when its latest request failed
    debates: activeDebates,
    consensus: consensusData,
    compliance: complianceData,
    memory: memoryData,
    receipts,
    audit: latestAnswer(audit),
    leaderboard: latestAnswer(leaderboard),
    settled: latestAnswer(settled),

    // Derived metrics
    metrics,

    // Loading / error states
    loading: {
      overview: isWaiting(debates, consensus, compliance, memory, receiptStats, receiptDeliveries),
      consensus: isWaiting(consensus, settled),
      compliance: isWaiting(compliance),
      audit: isWaiting(audit, receiptStats, receiptDeliveries),
      agents: isWaiting(leaderboard),
    },
    errors: {
      debates: debates.error,
      consensus: consensus.error,
      compliance: compliance.error,
      memory: memory.error,
      receipts: receiptsError,
      audit: audit.error,
      leaderboard: leaderboard.error,
      settled: settled.error,
    },
  };
}
