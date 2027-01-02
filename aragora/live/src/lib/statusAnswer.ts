/** Read one status answer, which the server sends either directly or wrapped in `data`. */
export async function fetchStatusAnswer<T>(url: string): Promise<Partial<T> | null> {
  try {
    const response = await fetch(url, { signal: AbortSignal.timeout(10_000) });
    if (!response.ok) return null;
    const json = await response.json();
    const answer = json?.data ?? json;
    return answer && typeof answer === 'object' ? answer : null;
  } catch {
    return null;
  }
}
