/**
 * Only the server's own refusal ends a session. An outage must not sign anyone out,
 * and a late answer must not bring a session back or replace another one.
 */

import React from 'react';
import { act, cleanup, render, screen } from '@testing-library/react';
import { mutate } from 'swr';
import { AuthProvider, useAuth } from '../AuthContext';
import { useAuthenticatedFetch } from '@/hooks/useAuthenticatedFetch';
import { useSWRFetch } from '@/hooks/useSWRFetch';

type Reply = { status?: number; body?: unknown; page?: string } | 'offline' | 'silent';
type Handler = (token: string | undefined) => Reply | Promise<Reply>;

const CHECK = '/api/auth/me';
const RENEW = '/api/auth/refresh';
const NOTES = '/api/v1/notes';
const HOUR = 3_600_000;

const person = (name: string) => ({
  id: `user-${name}`, email: `${name}@example.com`, name, role: 'member',
  org_id: 'org-1', is_active: true, created_at: '2026-01-01T00:00:00Z',
});
const tokensOf = (name: string, lifetime = HOUR) => ({
  access_token: `access-${name}`,
  refresh_token: `refresh-${name}`,
  expires_at: new Date(Date.now() + lifetime).toISOString(),
});

let routes: Record<string, Handler>;
let sent: string[];
let auth: ReturnType<typeof useAuth>;
let wasSignedOut: boolean;
let expired: jest.Mock;

const stored = () => JSON.parse(localStorage.getItem('aragora_tokens') ?? 'null')?.access_token ?? null;
const timesSent = (path: string) => sent.filter(p => p === path).length;
const pass = (ms: number) => act(async () => { await jest.advanceTimersByTimeAsync(ms); });

/** What any tab does when it stores a sign-in: all tabs share this storage. */
function store(name: string, lifetime?: number, owner = name) {
  localStorage.setItem('aragora_tokens', JSON.stringify(tokensOf(name, lifetime)));
  localStorage.setItem('aragora_user', JSON.stringify(person(owner)));
}
function signOutInAnotherTab() {
  localStorage.removeItem('aragora_tokens');
  localStorage.removeItem('aragora_user');
}

function Page() {
  auth = useAuth();
  wasSignedOut ||= !auth.isLoading && !auth.isAuthenticated;
  return null;
}
function Notes() {
  const { data } = useSWRFetch<{ text: string }>(NOTES);
  return <p>{data?.text ?? 'nothing yet'}</p>;
}

async function open(children: React.ReactNode = null) {
  const view = render(<AuthProvider><Page />{children}</AuthProvider>);
  await pass(0);
  return view;
}

/** Holds the answer back until the test lets it go. */
function answerLater(path: string) {
  let answer: (reply: Reply) => void = () => undefined;
  routes[path] = () => new Promise(resolve => { answer = resolve; });
  return (reply: Reply) => act(async () => {
    answer(reply);
    await jest.advanceTimersByTimeAsync(0);
  });
}

beforeEach(async () => {
  jest.useFakeTimers();
  await mutate(() => true, undefined, { revalidate: false });
  const values = new Map<string, string>();
  Object.defineProperty(window, 'localStorage', {
    configurable: true,
    value: {
      getItem: (key: string) => values.get(key) ?? null,
      setItem: (key: string, value: string) => void values.set(key, value),
      removeItem: (key: string) => void values.delete(key),
    },
  });
  sent = [];
  wasSignedOut = false;
  expired = jest.fn();
  window.addEventListener('auth:session-expired', expired);
  routes = {
    [CHECK]: () => ({ body: { user: person('ana'), organizations: [{ org_id: 'org-1' }] } }),
    [RENEW]: () => ({ body: { tokens: tokensOf('ana-2') } }),
    '/api/auth/login': () => ({ body: { user: person('ben'), tokens: tokensOf('ben') } }),
    '/api/auth/logout': () => ({ body: {} }),
    '/api/v1/user/organizations': () => ({ body: { organizations: [] } }),
  };
  (global.fetch as jest.Mock).mockReset().mockImplementation(async (url: string, init: RequestInit = {}) => {
    const path = new URL(url, 'http://localhost').pathname;
    sent.push(path);
    const header = (init.headers as Record<string, string> | undefined)?.Authorization;
    const reply = await routes[path](header?.replace('Bearer ', ''));
    if (reply === 'offline') throw new TypeError('Failed to fetch');
    if (reply === 'silent') {
      return new Promise((_resolve, reject) => {
        init.signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')));
      });
    }
    const { status = 200, body = {}, page } = reply;
    return {
      ok: status < 400,
      status,
      headers: new Headers({ 'Content-Type': page ? 'text/html' : 'application/json; charset=utf-8' }),
      json: async () => JSON.parse(page ?? JSON.stringify(body)),
      text: async () => page ?? JSON.stringify(body),
    };
  });
});

afterEach(async () => {
  cleanup();
  // A renewal without an answer holds up the next one until it times out.
  await jest.advanceTimersByTimeAsync(30_000);
  window.removeEventListener('auth:session-expired', expired);
  jest.useRealTimers();
});

const refusals: [string, Reply][] = [['401', { status: 401 }], ['403', { status: 403 }]];
const outages: [string, Reply][] = [
  ['403 from a firewall', { status: 403, page: '<html>Blocked</html>' }],
  ['404', { status: 404 }],
  ['429', { status: 429 }],
  ['500', { status: 500 }],
  ['502 with a web page', { status: 502, page: '<html>Bad gateway</html>' }],
  ['503', { status: 503 }],
  ['200 with a web page', { page: '<html>Maintenance</html>' }],
  ['no connection', 'offline'],
  ['no answer in time', 'silent'],
];

describe.each([
  ['the check of a stored sign-in', CHECK, HOUR, 'validation_failed'],
  ['the renewal of an expired sign-in', RENEW, -HOUR, 'refresh_rejected'],
])('%s', (_name, path, lifetime, reason) => {
  it.each(refusals)('ends the session at %s', async (_status, reply) => {
    store('ana', lifetime);
    routes[path] = () => reply;
    await open();
    expect(auth.isAuthenticated).toBe(false);
    expect(auth.isLoading).toBe(false);
    expect(stored()).toBeNull();
    expect(expired).toHaveBeenCalledTimes(1);
    expect(expired.mock.calls[0][0].detail).toEqual({ reason });
  });

  it.each(outages)('keeps the session at: %s', async (_status, reply) => {
    store('ana', lifetime);
    routes[path] = () => reply;
    await open();
    await pass(10_000);
    expect(timesSent(path)).toBe(1);
    expect(auth.user?.name).toBe('ana');
    expect(auth.isLoading).toBe(false);
    expect(stored()).toBe('access-ana');
    expect(wasSignedOut).toBe(false);
    expect(expired).not.toHaveBeenCalled();
  });
});

describe('opening a page with an expired access token', () => {
  it('renews it first and never shows the signed-out page', async () => {
    store('ana', -HOUR);
    const answer = answerLater(RENEW);
    await open();
    expect([auth.isLoading, auth.isAuthenticated]).toEqual([true, true]);
    await answer({ body: { tokens: tokensOf('ana-2') } });
    expect([auth.isLoading, auth.isAuthenticated]).toEqual([false, true]);
    expect(auth.tokens?.access_token).toBe('access-ana-2');
    expect(stored()).toBe('access-ana-2');
    expect(wasSignedOut).toBe(false);
  });

  it('repeats the requests that were refused with the expired token', async () => {
    store('ana', -HOUR);
    routes[NOTES] = token => (token === 'access-ana-2' ? { body: { text: 'my notes' } } : { status: 401 });
    const answer = answerLater(RENEW);
    await open(<Notes />);
    expect(screen.getByText('nothing yet')).toBeInTheDocument();
    await answer({ body: { tokens: tokensOf('ana-2') } });
    expect(screen.getByText('my notes')).toBeInTheDocument();
  });

  it('tries again until the server is back', async () => {
    store('ana', -HOUR);
    routes[RENEW] = () => ({ status: 503 });
    await open();
    await pass(65_000);
    expect(timesSent(RENEW)).toBe(3);
    routes[RENEW] = () => ({ body: { tokens: tokensOf('ana-2') } });
    await pass(30_000);
    expect(stored()).toBe('access-ana-2');
    await pass(120_000);
    expect(timesSent(RENEW)).toBe(4);
    expect(wasSignedOut).toBe(false);
  });

  it('ends the session when the server is back and refuses', async () => {
    store('ana', -HOUR);
    routes[RENEW] = () => 'offline';
    await open();
    routes[RENEW] = () => ({ status: 401 });
    await pass(30_000);
    expect(auth.isAuthenticated).toBe(false);
    expect(stored()).toBeNull();
    await pass(120_000);
    expect(timesSent(RENEW)).toBe(2);
  });
});

it('renews the sign-in a minute before it expires, and keeps it when that fails', async () => {
  store('ana', 120_000);
  routes[RENEW] = () => ({ status: 500 });
  await open();
  await pass(59_000);
  expect(timesSent(RENEW)).toBe(0);
  await pass(2_000);
  expect(timesSent(RENEW)).toBe(1);
  routes[RENEW] = () => ({ body: { tokens: tokensOf('ana-2') } });
  await pass(30_000);
  expect(auth.tokens?.access_token).toBe('access-ana-2');
});

it('sends the refresh token once when several parts of a page renew at the same time', async () => {
  store('ana');
  await open();
  await act(async () => {
    expect(await Promise.all([auth.refreshToken(), auth.refreshToken()])).toEqual([true, true]);
  });
  expect(timesSent(RENEW)).toBe(1);
  expect(auth.tokens?.access_token).toBe('access-ana-2');
});

describe('an answer that comes too late', () => {
  const renewed: Reply = { body: { tokens: tokensOf('ana-2') } };

  async function renewing() {
    store('ana');
    await open();
    const answer = answerLater(RENEW);
    await act(async () => { void auth.refreshToken(); });
    return answer;
  }

  it.each([['success', renewed], ['refusal', { status: 401 }]] as [string, Reply][])(
    'is thrown away after a sign-out (%s)', async (_name, reply) => {
      const answer = await renewing();
      await act(() => auth.logout());
      await answer(reply);
      expect(auth.isAuthenticated).toBe(false);
      expect(auth.tokens).toBeNull();
      expect(stored()).toBeNull();
      expect(expired).not.toHaveBeenCalled();
    });

  it.each([['success', renewed], ['refusal', { status: 401 }]] as [string, Reply][])(
    'is thrown away after someone else signed in (%s)', async (_name, reply) => {
      const answer = await renewing();
      await act(async () => { await auth.login('ben@example.com', 'x'); });
      await answer(reply);
      expect(auth.user?.name).toBe('ben');
      expect(auth.tokens?.access_token).toBe('access-ben');
      expect(stored()).toBe('access-ben');
      expect(expired).not.toHaveBeenCalled();
    });

  it('does not bring the sign-in back after a sign-out in another tab', async () => {
    const answer = await renewing();
    signOutInAnotherTab();
    await answer(renewed);
    expect(stored()).toBeNull();
  });

  it.each([['success', renewed], ['refusal', { status: 401 }]] as [string, Reply][])(
    'leaves the sign-in of someone else in another tab alone (%s)', async (_name, reply) => {
      const answer = await renewing();
      store('ben');
      await answer(reply);
      expect(stored()).toBe('access-ben');
      expect(expired).not.toHaveBeenCalled();
    });

  it('does not end the session when another tab has renewed it meanwhile', async () => {
    const answer = await renewing();
    store('ana-3', HOUR, 'ana');
    await answer({ status: 401 });
    expect(auth.tokens?.access_token).toBe('access-ana-3');
    expect(stored()).toBe('access-ana-3');
  });

  it.each([['success', { body: { user: person('ana') } }], ['refusal', { status: 401 }]] as [string, Reply][])(
    'from the check of a stored sign-in is thrown away after a sign-out (%s)', async (_name, reply) => {
      store('ana');
      const answer = answerLater(CHECK);
      await open();
      await act(() => auth.logout());
      await answer(reply);
      expect(auth.isAuthenticated).toBe(false);
      expect(stored()).toBeNull();
      expect(expired).not.toHaveBeenCalled();
    });

  it('from the check of the old token does not end a renewed session', async () => {
    store('ana');
    const answer = answerLater(CHECK);
    await open();
    await act(async () => { await auth.refreshToken(); });
    await answer({ status: 401 });
    expect(auth.isAuthenticated).toBe(true);
    expect(stored()).toBe('access-ana-2');
  });
});

it('does not load a page\'s data again when the check finds nothing new', async () => {
  function Report() {
    useAuthenticatedFetch(NOTES);
    return null;
  }
  routes[NOTES] = () => ({ body: {} });
  const answer = answerLater(CHECK);
  store('ana');
  await open(<Report />);
  expect(timesSent(NOTES)).toBe(1);

  await answer({ body: { user: person('ana') } });
  await pass(1000);

  expect(timesSent(CHECK)).toBe(1);
  expect(timesSent(NOTES)).toBe(1);
});

it('takes the tokens that another tab has renewed without asking the server again', async () => {
  store('ana');
  await open();
  store('ana-3', HOUR, 'ana');
  await act(async () => { expect(await auth.refreshToken()).toBe(true); });
  expect(timesSent(RENEW)).toBe(0);
  expect(auth.tokens?.access_token).toBe('access-ana-3');
});
