'use client';

import { useState, useEffect, useCallback } from 'react';
import { API_BASE_URL } from '@/config';

const POLL_INTERVAL = 30_000;
const TIMEOUT_MS = 5_000;
const HEIGHT_PROPERTY = '--offline-notice-height';

/**
 * Whether the answer came from the server itself.
 *
 * The health check uses 503 for "degraded", so the HTTP status alone can't tell a struggling
 * server from a proxy reporting that there is no server.
 */
async function isServerAnswer(response: Response): Promise<boolean> {
  if (response.status === 429) return true;
  try {
    const body = await response.json();
    return typeof body?.status === 'string';
  } catch {
    return false;
  }
}

/** Publish the notice's height, so the layout and bottom-fixed items can make room for it. */
function reserveHeight(element: HTMLDivElement) {
  const { style } = document.documentElement;
  const update = () => style.setProperty(HEIGHT_PROPERTY, `${element.offsetHeight}px`);
  const observer = new ResizeObserver(update);
  update();
  observer.observe(element);
  return () => {
    observer.disconnect();
    style.removeProperty(HEIGHT_PROPERTY);
  };
}

/**
 * Notice shown on every page while the server isn't answering.
 *
 * Checks on mount and every 30 seconds. It can't be dismissed, because pages may fall back to
 * example figures for as long as the server is away.
 */
export function ConnectionStatusBanner() {
  const [answering, setAnswering] = useState(true);

  const checkHealth = useCallback(async () => {
    try {
      const response = await fetch(`${API_BASE_URL}/api/health`, {
        signal: AbortSignal.timeout(TIMEOUT_MS),
      });
      setAnswering(await isServerAnswer(response));
    } catch {
      setAnswering(false);
    }
  }, []);

  useEffect(() => {
    checkHealth();
    const interval = setInterval(checkHealth, POLL_INTERVAL);
    return () => clearInterval(interval);
  }, [checkHealth]);

  if (answering) return null;

  return (
    <div
      ref={reserveHeight}
      className="fixed bottom-0 left-0 right-0 z-40 px-4 pt-2 pb-[calc(0.5rem+env(safe-area-inset-bottom,0px))] text-xs text-center font-theme-data"
      style={{
        backgroundColor: 'var(--surface)',
        borderTop: '1px solid var(--crimson, #dc2626)',
        color: 'var(--text)',
      }}
      role="alert"
    >
      <strong>Aragora&apos;s server isn&apos;t answering.</strong> Figures on this page may be
      examples, not real data.
    </div>
  );
}

export default ConnectionStatusBanner;
