'use client';

import { useEffect, useState } from 'react';
import type { ReviewAgent } from './CodeReviewWorkflow';

interface ReviewProgressProps {
  agents: ReviewAgent[];
}

export function ReviewProgress({ agents }: ReviewProgressProps) {
  const [dots, setDots] = useState('');

  // Animate the dots
  useEffect(() => {
    const interval = setInterval(() => {
      setDots(prev => prev.length >= 3 ? '' : prev + '.');
    }, 500);
    return () => clearInterval(interval);
  }, []);

  return (
    <div className="space-y-6">
      <div className="bg-[var(--surface)] border border-[var(--acid-green)]/30 rounded p-6">
        <div role="status" className="text-center">
          <h2 className="text-lg font-theme-data text-[var(--acid-green)]">
            Waiting for the review<span aria-hidden="true">{dots}</span>
          </h2>
          <p className="text-sm text-[var(--text-muted)] mt-1">
            This page doesn&apos;t show how far the review is. The result appears here when it has finished.
          </p>
        </div>
      </div>

      <div className="bg-[var(--surface)] border border-[var(--border)] rounded p-4">
        <h3 className="text-sm font-theme-data text-[var(--acid-green)] mb-4">
          {'>'} AGENTS YOU CHOSE
        </h3>
        <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
          {agents.map(agent => {
            return (
              <div
                key={agent.id}
                className="p-3 rounded border bg-[var(--bg)] border-[var(--border)]"
              >
                <div className="flex items-center gap-2 mb-2">
                  <span className="text-xl">{agent.icon}</span>
                  <span className="text-sm font-theme-data text-[var(--text)]">
                    {agent.name}
                  </span>
                </div>
                <div className="text-xs text-[var(--text-muted)]">
                  {agent.specialty}
                </div>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}

export default ReviewProgress;
