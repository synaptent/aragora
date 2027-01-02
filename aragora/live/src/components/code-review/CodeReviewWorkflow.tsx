'use client';

import { useState, useCallback, useEffect, useRef } from 'react';
import { API_BASE_URL } from '@/config';
import { ServerJobError, startServerJob, waitForServerJob } from '@/lib/serverJob';
import { NoResultNotice } from '@/components/shared/NoResultNotice';
import { ReviewInput } from './ReviewInput';
import { ReviewProgress } from './ReviewProgress';
import { ReviewResults } from './ReviewResults';

export type ReviewStep = 'input' | 'reviewing' | 'complete';

export type ReviewFocus = 'security' | 'performance' | 'quality' | 'all';

export interface ReviewAgent {
  id: string;
  name: string;
  icon: string;
  specialty: string;
  enabled: boolean;
}

export interface ReviewFinding {
  id: string;
  agent?: string;
  category?: 'security' | 'performance' | 'quality' | 'architecture';
  severity?: 'critical' | 'high' | 'medium' | 'low' | 'info';
  title: string;
  description: string;
  file?: string;
  line?: number;
  suggestion?: string;
  codeSnippet?: string;
}

export interface ReviewDebateRound {
  round: number;
  agents: string[];
  topic: string;
  messages: Array<{
    agent: string;
    content: string;
    timestamp: string;
  }>;
  consensus?: string;
}

export interface ReviewResult {
  verdict: 'approve' | 'comment' | 'request_changes';
  summary: string;
  findings: ReviewFinding[];
  debateRounds: ReviewDebateRound[];
  metrics: {
    filesReviewed?: number;
    linesAnalyzed?: number;
    agentsParticipated?: number;
    debateRounds?: number;
    duration?: number;
  };
}

const DEFAULT_AGENTS: ReviewAgent[] = [
  { id: 'anthropic', name: 'Claude', icon: '🟣', specialty: 'Security & Architecture', enabled: true },
  { id: 'openai', name: 'GPT-4', icon: '🟢', specialty: 'Code Quality & Patterns', enabled: true },
  { id: 'gemini', name: 'Gemini', icon: '🔵', specialty: 'Performance & Optimization', enabled: true },
  { id: 'mistral', name: 'Mistral', icon: '🟠', specialty: 'Logic & Edge Cases', enabled: false },
];

const VERDICTS = ['approve', 'comment', 'request_changes'] as const;

export function CodeReviewWorkflow() {
  const apiBase = API_BASE_URL;
  const [step, setStep] = useState<ReviewStep>('input');
  const [agents, setAgents] = useState<ReviewAgent[]>(DEFAULT_AGENTS);
  const [focus, setFocus] = useState<ReviewFocus>('all');
  const [prUrl, setPrUrl] = useState('');
  const [diffContent, setDiffContent] = useState('');
  const [result, setResult] = useState<ReviewResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const currentRun = useRef(0);

  useEffect(() => () => {
    currentRun.current += 1;
  }, []);

  const handleStartReview = useCallback(async () => {
    const run = ++currentRun.current;
    const isCurrent = () => currentRun.current === run;
    setStep('reviewing');
    setError(null);

    try {
      const started = await startServerJob(`${apiBase}/api/github/pr/review`, {
        pr_url: prUrl || undefined,
        diff: diffContent || undefined,
        agents: agents.filter(a => a.enabled).map(a => a.id),
        focus: focus === 'all' ? ['security', 'performance', 'quality'] : [focus],
        rounds: 3,
      });
      if (typeof started.review_id !== 'string') {
        throw new ServerJobError("The server didn't start a review.");
      }
      const review = await waitForServerJob(
        `${apiBase}/api/github/pr/review/${encodeURIComponent(started.review_id)}`,
        { field: 'review', everyMs: 2000, limitMs: 120000, isCurrent }
      );
      if (!review || !isCurrent()) return;
      setResult(readReview(review));
      setStep('complete');
    } catch (e) {
      if (!isCurrent()) return;
      setError(e instanceof ServerJobError ? e.message : 'Something went wrong on this page.');
      setStep('input');
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps -- readReview only reads its argument
  }, [prUrl, diffContent, agents, focus]);

  const readReview = (data: Record<string, unknown>): ReviewResult => {
    if (data.status === 'failed') throw new ServerJobError('The review failed on the server.');
    const { findings, summary } = data;
    const verdict = VERDICTS.find(known => known === String(data.verdict).toLowerCase());
    if (!verdict || typeof summary !== 'string' || !Array.isArray(findings)) {
      throw new ServerJobError("The server's answer didn't include a complete review.");
    }
    const debateRounds = Array.isArray(data.debate_rounds) ? data.debate_rounds : [];
    const metrics = data.metrics as Record<string, number> | undefined;
    return {
      verdict,
      summary,
      findings: findings.map((f: Record<string, unknown>) => ({
        id: f.id as string || crypto.randomUUID(),
        agent: f.agent as string,
        category: f.category as ReviewFinding['category'],
        severity: f.severity as ReviewFinding['severity'],
        title: f.title as string || '',
        description: f.description as string || '',
        file: f.file as string,
        line: f.line as number,
        suggestion: f.suggestion as string,
        codeSnippet: f.code_snippet as string,
      })),
      debateRounds: debateRounds.map((r: Record<string, unknown>) => ({
        round: r.round as number,
        agents: Array.isArray(r.agents) ? r.agents as string[] : [],
        topic: r.topic as string || '',
        messages: Array.isArray(r.messages) ? r.messages.map((m: Record<string, unknown>) => ({
          agent: m.agent as string,
          content: m.content as string,
          timestamp: m.timestamp as string,
        })) : [],
        consensus: r.consensus as string,
      })),
      metrics: {
        filesReviewed: metrics?.files_reviewed,
        linesAnalyzed: metrics?.lines_analyzed,
        agentsParticipated: metrics?.agents_participated,
        debateRounds: metrics?.debate_rounds,
        duration: metrics?.duration,
      },
    };
  };

  const handleNewReview = useCallback(() => {
    setStep('input');
    setPrUrl('');
    setDiffContent('');
    setResult(null);
  }, []);

  return (
    <div className="space-y-6">
      {/* Header */}
      <div>
        <h1 className="text-xl font-theme-data text-[var(--acid-green)]">
          {'>'} MULTI-AGENT CODE REVIEW
        </h1>
        <p className="text-sm text-[var(--text-muted)] mt-1">
          AI agents debate and analyze your code for security, performance, and quality
        </p>
      </div>

      {error && <NoResultNotice title="There is no review." reason={error} />}

      {/* Workflow Steps */}
      {step === 'input' && (
        <ReviewInput
          prUrl={prUrl}
          setPrUrl={setPrUrl}
          diffContent={diffContent}
          setDiffContent={setDiffContent}
          agents={agents}
          setAgents={setAgents}
          focus={focus}
          setFocus={setFocus}
          onStartReview={handleStartReview}
        />
      )}

      {step === 'reviewing' && (
        <ReviewProgress agents={agents.filter(a => a.enabled)} />
      )}

      {step === 'complete' && result && (
        <ReviewResults
          result={result}
          onNewReview={handleNewReview}
        />
      )}
    </div>
  );
}

export default CodeReviewWorkflow;
