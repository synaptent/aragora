'use client';

import { useState, useCallback, useEffect, useRef } from 'react';
import { API_BASE_URL } from '@/config';
import { ServerJobError, startServerJob, waitForServerJob } from '@/lib/serverJob';
import { NoResultNotice } from '@/components/shared/NoResultNotice';
import { ReviewInput } from './ReviewInput';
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
  category: string;
  severity: string;
  title: string;
  description: string;
  file?: string;
  line?: number;
  suggestion?: string;
}

export interface ReviewResult {
  verdict: 'approve' | 'comment' | 'request_changes';
  summary: string;
  findings: ReviewFinding[];
  filesReviewed?: number;
}

const DEFAULT_AGENTS: ReviewAgent[] = [
  { id: 'anthropic', name: 'Claude', icon: '🟣', specialty: 'Security & Architecture', enabled: true },
  { id: 'openai', name: 'GPT-4', icon: '🟢', specialty: 'Code Quality & Patterns', enabled: true },
  { id: 'gemini', name: 'Gemini', icon: '🔵', specialty: 'Performance & Optimization', enabled: true },
  { id: 'mistral', name: 'Mistral', icon: '🟠', specialty: 'Logic & Edge Cases', enabled: false },
];

const VERDICTS = ['approve', 'comment', 'request_changes'] as const;

type Comment = Record<string, string | undefined> & { body: string; line?: number };

const isComment = (value: unknown): value is Comment =>
  typeof (value as Comment | null)?.body === 'string';

function readFinding(comment: Comment, index: number): ReviewFinding {
  const { body, suggestion } = comment;
  // The server marks the start of a line as bold, in Markdown.
  const [title, ...rest] = body.replace(/^\*\*(.+?)\*\*/gm, '$1').split('\n');
  return {
    id: comment.id ?? String(index),
    category: comment.category ?? 'general',
    severity: comment.severity ?? 'no severity given',
    title,
    description: rest.join('\n').trim(),
    file: comment.file_path,
    line: comment.line,
    suggestion: suggestion && !body.includes(suggestion) ? suggestion : undefined,
  };
}

/** Turn a finished review into a result, or throw when the answer doesn't contain one. */
function readReview(review: Record<string, unknown>): ReviewResult {
  if (review.status === 'failed') throw new ServerJobError('The review failed on the server.');
  const { summary, comments } = review;
  const verdict = VERDICTS.find(known => known === String(review.verdict).toLowerCase());
  if (!verdict || typeof summary !== 'string' || !Array.isArray(comments) || !comments.every(isComment)) {
    throw new ServerJobError("The server's answer didn't include a complete review.");
  }
  const files = (review.metrics as { files_reviewed?: unknown } | null)?.files_reviewed;
  // The server can approve a pull request when it couldn't load any of its files.
  if (files === 0) throw new ServerJobError('The server found no changed files to review.');
  return {
    verdict,
    summary,
    findings: comments.map(readFinding),
    filesReviewed: typeof files === 'number' ? files : undefined,
  };
}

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
  }, [apiBase, prUrl, diffContent, agents, focus]);

  const stopWaiting = () => {
    currentRun.current += 1;
    setStep('input');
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
        <div className="bg-[var(--surface)] border border-[var(--border)] rounded p-6 space-y-4 text-sm text-[var(--text-muted)]">
          <div role="status" className="space-y-4">
            <h2 className="text-lg font-theme-data text-[var(--acid-green)] animate-pulse">
              Waiting for the review...
            </h2>
            <p>
              The server doesn&apos;t report how far it is. The result appears here when the review has
              finished.
            </p>
          </div>
          <button
            onClick={stopWaiting}
            className="px-4 py-2 font-theme-data border border-[var(--border)] rounded hover:text-[var(--text)] hover:border-[var(--acid-green)]/30 transition-colors"
          >
            Stop waiting
          </button>
        </div>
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
