import type { ReactNode } from 'react';

/** Explain in plain words why a value from the server can't be shown. */
export function unavailableReason(error: Error | null): string {
  if (!error) return "The server's answer didn't include this.";

  const { status } = error as Error & { status?: number };
  if (status === 401) return 'Sign in to see this.';
  if (status === 403) return "Your account doesn't have access to this.";
  if (status === 404) return "The server doesn't provide this.";
  if (status === 504 || error.name === 'AbortError') return 'The server took too long to answer.';
  if (status) return "The server couldn't answer this request.";
  if (error.name === 'SyntaxError') return "The server's answer couldn't be read.";
  return "Couldn't reach the server.";
}

export function NotAvailable({ reason }: { reason: string }) {
  return (
    <div className="text-xs font-theme-data text-[var(--text-muted)]">
      <span className="text-[var(--text)]">Not available.</span> {reason}
    </div>
  );
}

interface ServerValueProps<T> {
  /** The value read from the server's answer, or null if the answer didn't contain it. */
  value: T | null;
  isLoading: boolean;
  error: Error | null;
  children: (value: T) => ReactNode;
}

/**
 * Show a value only when the server's latest answer contained it.
 *
 * The error comes first because SWR keeps the previous value after a failed refresh.
 */
export function ServerValue<T>({ value, isLoading, error, children }: ServerValueProps<T>) {
  if (error) return <NotAvailable reason={unavailableReason(error)} />;
  if (isLoading) {
    return (
      <div className="text-xs font-theme-data text-[var(--text-muted)] animate-pulse">Loading...</div>
    );
  }
  if (value === null) return <NotAvailable reason={unavailableReason(null)} />;
  return <>{children(value)}</>;
}
