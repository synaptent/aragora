'use client';

import Link from 'next/link';
import { NotAvailable, ServerValue } from '@/components/shared/ServerValue';
import { useSWRFetch } from '@/hooks/useSWRFetch';

interface RLMStatus {
  available: boolean;
  provider: string;
  features: string[];
}

function readStatus(answer: unknown): RLMStatus | null {
  if (typeof answer !== 'object' || answer === null) return null;
  const { available, provider, features } = answer as Record<string, unknown>;
  if (typeof available !== 'boolean' || typeof provider !== 'string') return null;
  return {
    available,
    provider,
    features: Array.isArray(features)
      ? features.filter((feature): feature is string => typeof feature === 'string')
      : [],
  };
}

export default function RLMDashboard() {
  const { data, isLoading, isValidating, error, mutate } = useSWRFetch<unknown>('/api/rlm/status', {
    refreshInterval: 60000,
  });

  return (
    <main className="min-h-screen bg-bg text-text">
      {/* Header */}
      <header className="border-b border-[var(--accent)]/30 bg-surface/80 backdrop-blur-sm">
        <div className="container mx-auto px-4 py-3 flex items-center justify-between">
          <div className="flex items-center gap-4">
            <Link href="/" className="text-[var(--accent)] font-theme-data text-sm hover:opacity-80">
              [ARAGORA]
            </Link>
            <span className="text-[var(--accent)]/30">/</span>
            <span className="text-[var(--acid-cyan)] font-theme-data text-sm">RLM MONITOR</span>
          </div>
          <button
            onClick={() => mutate()}
            disabled={isValidating}
            className="px-3 py-1 font-theme-data text-[10px] border border-[var(--accent)]/30 text-[var(--accent)] hover:bg-[var(--accent)]/10 disabled:opacity-50 transition-colors"
          >
            REFRESH
          </button>
        </div>
      </header>

      <div className="container mx-auto px-4 py-8 space-y-8">
        <section>
          <h2 className="text-[var(--accent)]/60 font-theme-data text-[10px] tracking-widest mb-4">
            STATUS
          </h2>
          <div className="p-4 border border-[var(--accent)]/20 bg-surface/30">
            <ServerValue value={readStatus(data)} isLoading={isLoading} error={error}>
              {(status) => (
                <div className="flex flex-wrap items-center justify-between gap-4">
                  <div className="flex items-center gap-4">
                    <span
                      className={`w-2 h-2 rounded-full ${status.available ? 'bg-[var(--accent)]' : 'bg-warning'}`}
                    />
                    <span className="text-text font-theme-data text-xs">
                      RLM {status.available ? 'AVAILABLE' : 'NOT AVAILABLE'}
                    </span>
                    <span className="text-text-muted font-theme-data text-[10px]">
                      Provider: {status.provider}
                    </span>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    {status.features.map((feature) => (
                      <span
                        key={feature}
                        className="px-2 py-0.5 border border-[var(--acid-cyan)]/30 text-[var(--acid-cyan)] font-theme-data text-[10px]"
                      >
                        {feature}
                      </span>
                    ))}
                  </div>
                </div>
              )}
            </ServerValue>
          </div>
        </section>

        <section>
          <h2 className="text-[var(--accent)]/60 font-theme-data text-[10px] tracking-widest mb-4">
            USAGE FIGURES
          </h2>
          <div className="p-4 border border-[var(--accent)]/20 bg-surface/30">
            <NotAvailable reason="The server doesn't report measured figures for compressions, queries, cache or refinement." />
          </div>
        </section>

        {/* Info Section */}
        <section className="border-t border-[var(--accent)]/20 pt-8">
          <h3 className="text-[var(--accent)]/60 font-theme-data text-[10px] tracking-widest mb-4">
            ABOUT RLM
          </h3>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-4 text-text-muted/60 font-theme-data text-[10px]">
            <div className="p-4 border border-[var(--accent)]/10 bg-surface/20">
              <div className="text-[var(--accent)] font-bold mb-2">Compression</div>
              Build hierarchical context representations with multiple abstraction levels
              (FULL, DETAILED, SUMMARY, ABSTRACT, METADATA).
            </div>
            <div className="p-4 border border-[var(--accent)]/10 bg-surface/20">
              <div className="text-[var(--accent)] font-bold mb-2">Queries</div>
              Semantic queries with automatic strategy selection (peek, grep, partition_map,
              summarize, hierarchical, auto).
            </div>
            <div className="p-4 border border-[var(--accent)]/10 bg-surface/20">
              <div className="text-[var(--accent)] font-bold mb-2">Refinement</div>
              Iterative improvement with LLM feedback loops. Continues until ready=True
              or max iterations reached.
            </div>
          </div>
        </section>
      </div>
    </main>
  );
}
