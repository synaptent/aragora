type Answer = Record<string, unknown>;

/** A reason, in plain words, why a job on the server gave no result. */
export class ServerJobError extends Error {}

function isRecord(value: unknown): value is Answer {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function refusalReason(status: number): string {
  if (status === 401 || status === 403) return 'The server refused this request.';
  if (status === 404) return "The server doesn't provide this.";
  return "The server couldn't answer this request.";
}

async function readAnswer(response: Response): Promise<Answer> {
  if (!response.ok) throw new ServerJobError(refusalReason(response.status));
  const answer: unknown = await response.json().catch(() => null);
  if (!isRecord(answer)) throw new ServerJobError("The server's answer couldn't be read.");
  if (answer.success === false) throw new ServerJobError("The server couldn't do this.");
  return isRecord(answer.data) ? answer.data : answer;
}

export async function startServerJob(address: string, body: Answer): Promise<Answer> {
  const response = await fetch(address, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  }).catch(() => {
    throw new ServerJobError("Couldn't reach the server.");
  });
  return readAnswer(response);
}

interface WaitOptions {
  /** The field of the answer that holds the job. */
  field: string;
  everyMs: number;
  limitMs: number;
  /** False once the person has left this job. */
  isCurrent: () => boolean;
}

/**
 * Ask for a job until it has ended. Returns null when the person has left it.
 *
 * A network error or a 5xx answer may pass, so only a 4xx answer ends the wait early.
 */
export async function waitForServerJob(
  address: string,
  { field, everyMs, limitMs, isCurrent }: WaitOptions
): Promise<Answer | null> {
  for (let waited = 0; waited < limitMs; waited += everyMs) {
    await new Promise((resolve) => setTimeout(resolve, everyMs));
    if (!isCurrent()) return null;

    const response = await fetch(address).catch(() => null);
    if (!response || response.status >= 500) continue;

    const answer = await readAnswer(response);
    const job = isRecord(answer[field]) ? answer[field] : answer;
    if (job.status === 'completed' || job.status === 'failed') return job;
  }
  const minutes = Math.round(limitMs / 60000);
  throw new ServerJobError(
    `There was no result within ${minutes} minutes. The server may still be working on it.`
  );
}
