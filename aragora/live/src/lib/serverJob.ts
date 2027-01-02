type Answer = Record<string, unknown>;

/** A reason, in plain words, why a job on the server gave no result. */
export class ServerJobError extends Error {}

function isRecord(value: unknown): value is Answer {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function refusalReason(status: number): string {
  if (status === 401 || status === 403) return 'The server refused this request.';
  if (status === 404) return "The server doesn't provide this.";
  if (status === 400 || status === 422) return "The server didn't accept what this page sent.";
  if (status === 409) return 'The server is already working on one. Try again when it has finished.';
  if (status === 429) return 'The server got too many requests. Try again in a minute.';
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

/** An answer that takes longer counts as missing, and the next request is sent. */
const LONGEST_REQUEST_MS = 30000;
const PASSING = [408, 429];

const pause = (ms: number) => new Promise<null>((resolve) => setTimeout(() => resolve(null), ms));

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
 * A network error, a 5xx answer and a request for patience may pass. Other 4xx answers end the
 * wait early.
 */
export async function waitForServerJob(
  address: string,
  { field, everyMs, limitMs, isCurrent }: WaitOptions
): Promise<Answer | null> {
  const end = Date.now() + limitMs;
  while (Date.now() < end) {
    await pause(everyMs);
    if (!isCurrent()) return null;

    const response = await Promise.race([
      fetch(address).catch(() => null),
      pause(Math.min(LONGEST_REQUEST_MS, end - Date.now())),
    ]);
    if (!response || response.status >= 500 || PASSING.includes(response.status)) continue;

    const answer = await readAnswer(response);
    const job = isRecord(answer[field]) ? answer[field] : answer;
    if (job.status === 'completed' || job.status === 'failed') return job;
  }
  const minutes = Math.round(limitMs / 60000);
  throw new ServerJobError(
    `There was no result within ${minutes} minutes. The server may still be working on it.`
  );
}
