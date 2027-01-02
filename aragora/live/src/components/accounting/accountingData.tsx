'use client';

import useSWR from 'swr';
import { useBackend } from '@/components/BackendSelector';
import { NotAvailable, unavailableReason } from '@/components/shared/ServerValue';
import { useAuth } from '@/context/AuthContext';
import { swrFetcher } from '@/hooks/useSWRFetch';

interface AccountingData<T> {
  /** The server's latest answer, or null while loading and when there is none to show. */
  data: T | null;
  loading: boolean;
  /** Why there is nothing to show, in plain words. */
  unavailable: string | null;
  reload: () => void;
}

/** Asking again doesn't change a refusal, so only other failures are tried again. */
const isNotRefusal = ({ status }: Error & { status?: number }) => ![401, 403, 404].includes(status ?? 0);

/** Read accounting data from the server, separately for each account. */
export function useAccountingData<T>(
  path: string,
  refreshInterval: number | ((latest?: T) => number) = 0,
): AccountingData<T> {
  const { config } = useBackend();
  const { user, isAuthenticated, isLoading: authLoading } = useAuth();
  const url = `${config.api}${path}`;
  const { data, error, isLoading, mutate } = useSWR<T, Error>(
    isAuthenticated ? [url, user?.id] : null,
    () => swrFetcher<T>(url),
    {
      revalidateOnFocus: false,
      // SWR reads the interval from the latest answer only when it gets a new function.
      refreshInterval: typeof refreshInterval === 'number' ? refreshInterval : latest => refreshInterval(latest),
      shouldRetryOnError: isNotRefusal,
    },
  );

  let unavailable: string | null = null;
  if (!authLoading && !isAuthenticated) unavailable = 'Sign in to see this.';
  else if (error) unavailable = unavailableReason(error);

  return {
    data: unavailable ? null : data ?? null,
    loading: authLoading || isLoading,
    unavailable,
    reload: () => void mutate(),
  };
}

export function AccountingUnavailable({ title, reason }: { title: string; reason: string }) {
  return (
    <div className="bg-[var(--surface)] border border-[var(--border)] rounded p-6 text-center">
      <h3 className="text-sm font-theme-data text-[var(--acid-green)] mb-2">{title}</h3>
      <NotAvailable reason={reason} />
    </div>
  );
}
