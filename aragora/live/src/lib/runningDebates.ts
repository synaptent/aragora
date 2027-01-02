import type { ActiveDebate, ActiveDebatesResponse } from '@/hooks/useSWRFetch';

const FINISHED_STATUSES = ['completed', 'error', 'failed', 'timeout', 'cancelled'];

/**
 * Pick the running debates out of the answer from /api/v1/debates/active, or null without a list.
 *
 * The server keeps finished debates in that list for a while.
 */
export function runningDebates(answer: ActiveDebatesResponse | null): ActiveDebate[] | null {
  if (!Array.isArray(answer?.debates)) return null;
  return answer.debates.filter((debate) => !FINISHED_STATUSES.includes(debate.status));
}
