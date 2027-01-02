/**
 * Server answers are cached by address, so an answer fetched for one person
 * must not outlive that person's session or organization.
 */

import React from 'react';
import { act, render, screen, waitFor } from '@testing-library/react';
import { mutate } from 'swr';
import { AuthProvider, useAuth } from '../AuthContext';
import { useSWRFetch } from '@/hooks/useSWRFetch';

type Reply = { status?: number; body: unknown };
type Handler = (token: string | null, body: Record<string, unknown>) => Reply | Promise<Reply>;

const PRIVATE = '/api/v1/private-notes';
const inOneHour = () => new Date(Date.now() + 3_600_000).toISOString();
const user = (name: string) => ({
  id: `user-${name}`, email: `${name}@example.com`, name, role: 'member',
  org_id: 'org-1', is_active: true, created_at: '2026-01-01T00:00:00Z',
});
const session = (name: string) => ({
  user: user(name),
  tokens: { access_token: `token-${name}`, refresh_token: `refresh-${name}`, expires_at: inOneHour() },
});

let routes: Record<string, Handler>;
let auth: ReturnType<typeof useAuth>;
let shown: { person: string | null; text: string }[];

function Notes() {
  const current = useAuth();
  const { data } = useSWRFetch<{ owner: string }>(PRIVATE);
  const text = data ? `notes of ${data.owner}` : 'nothing yet';
  shown.push({ person: current.user?.name ?? null, text });
  return <p>{text}</p>;
}

function App({ showNotes }: { showNotes: boolean }) {
  auth = useAuth();
  return showNotes ? <Notes /> : null;
}

const ui = (showNotes: boolean) => <AuthProvider><App showNotes={showNotes} /></AuthProvider>;
const notesShownTo = (person: string | null) => shown.filter(s => s.person === person).map(s => s.text);

async function signedInWithNotes(name = 'ana') {
  const { tokens, user: account } = session(name);
  localStorage.setItem('aragora_tokens', JSON.stringify(tokens));
  localStorage.setItem('aragora_user', JSON.stringify(account));
  const view = render(ui(true));
  await screen.findByText(`notes of ${name}`);
  return view;
}

beforeEach(async () => {
  await mutate(() => true, undefined, { revalidate: true });
  const stored = new Map<string, string>();
  Object.defineProperty(window, 'localStorage', {
    configurable: true,
    value: {
      getItem: (key: string) => stored.get(key) ?? null,
      setItem: (key: string, value: string) => void stored.set(key, value),
      removeItem: (key: string) => void stored.delete(key),
    },
  });
  shown = [];
  const owner = (token: string | null) => token?.replace('token-', '');
  routes = {
    '/api/auth/me': token => ({ body: { user: user(owner(token) ?? ''), organizations: [{ org_id: 'org-1' }] } }),
    '/api/auth/login': (_token, body) => ({ body: session(String(body.email).split('@')[0]) }),
    '/api/auth/register': (_token, body) => ({ body: session(String(body.email).split('@')[0]) }),
    '/api/auth/logout': () => ({ body: {} }),
    '/api/v1/user/organizations': () => ({ body: { organizations: [] } }),
    [PRIVATE]: token => (token ? { body: { owner: owner(token) } } : { status: 401, body: {} }),
  };
  (global.fetch as jest.Mock).mockReset().mockImplementation(async (url: string, init: RequestInit = {}) => {
    const header = (init.headers as Record<string, string> | undefined)?.Authorization;
    const handler = routes[new URL(url, 'http://localhost').pathname];
    const { status = 200, body } = await handler(
      header?.replace('Bearer ', '') ?? null,
      init.body ? JSON.parse(String(init.body)) : {},
    );
    const headers = new Headers({ 'Content-Type': 'application/json' });
    return { ok: status < 400, status, headers, json: async () => body, text: async () => '' };
  });
});

describe('cached answers and the session', () => {
  it('does not show the next person what the previous one saw', async () => {
    const view = await signedInWithNotes();
    await act(() => auth.logout());
    view.rerender(ui(false));
    await act(async () => { await auth.login('ben@example.com', 'x'); });
    view.rerender(ui(true));
    await screen.findByText('notes of ben');
    expect(notesShownTo('ben')).not.toContain('notes of ana');
    expect(notesShownTo(null)).not.toContain('notes of ana');
  });

  it('ignores an answer that was still on its way at sign-out', async () => {
    let answerAna: () => void = () => undefined;
    routes[PRIVATE] = token =>
      token === 'token-ana'
        ? new Promise(resolve => { answerAna = () => resolve({ body: { owner: 'ana' } }); })
        : { body: { owner: token?.replace('token-', '') ?? 'nobody' } };
    const { tokens, user: account } = session('ana');
    localStorage.setItem('aragora_tokens', JSON.stringify(tokens));
    localStorage.setItem('aragora_user', JSON.stringify(account));
    const view = render(ui(true));
    await waitFor(() => expect(auth.isAuthenticated).toBe(true));
    await act(() => auth.logout());
    view.rerender(ui(false));
    await act(async () => { await auth.login('ben@example.com', 'x'); });
    view.rerender(ui(true));
    await screen.findByText('notes of ben');
    await act(async () => { answerAna(); });
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)); });
    expect(screen.getByText('notes of ben')).toBeInTheDocument();
    expect(shown.map(s => s.text)).not.toContain('notes of ana');
  });

  it('ignores a late answer when nobody signs in afterwards', async () => {
    let answerAna: () => void = () => undefined;
    const view = await signedInWithNotes();
    routes[PRIVATE] = token =>
      token ? new Promise(resolve => { answerAna = () => resolve({ body: { owner: 'ana' } }); }) : { status: 401, body: {} };
    await act(async () => { void mutate(key => String(key).endsWith(PRIVATE)); });
    view.rerender(ui(false));
    await act(() => auth.logout());
    await act(async () => { answerAna(); });
    view.rerender(ui(true));
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)); });
    expect(screen.getByText('nothing yet')).toBeInTheDocument();
    expect(notesShownTo(null)).not.toContain('notes of ana');
  });

  it.each([401, 403])('clears the answers when the server refuses to renew the session (%i)', async status => {
    await signedInWithNotes();
    routes['/api/auth/refresh'] = () => ({ status, body: {} });
    await act(async () => { await auth.refreshToken(); });
    expect(auth.isAuthenticated).toBe(false);
    expect(screen.getByText('nothing yet')).toBeInTheDocument();
  });

  it('keeps the answers when renewing the session only fails for the moment', async () => {
    await signedInWithNotes();
    routes['/api/auth/refresh'] = () => ({ status: 503, body: {} });
    await act(async () => { await auth.refreshToken(); });
    expect(auth.isAuthenticated).toBe(true);
    expect(screen.getByText('notes of ana')).toBeInTheDocument();
  });

  it('clears the answers when the server rejects a stored session', async () => {
    let reject: () => void = () => undefined;
    routes['/api/auth/me'] = () => new Promise(resolve => { reject = () => resolve({ status: 401, body: {} }); });
    await signedInWithNotes();
    await act(async () => { reject(); });
    await waitFor(() => expect(auth.isAuthenticated).toBe(false));
    expect(screen.getByText('nothing yet')).toBeInTheDocument();
  });

  it('clears the answers when a stored session has expired and is not renewed', async () => {
    routes['/api/auth/refresh'] = () => ({ status: 401, body: {} });
    const first = await signedInWithNotes();
    first.unmount();
    localStorage.setItem('aragora_tokens', JSON.stringify({ ...session('ana').tokens, expires_at: '2020-01-01T00:00:00Z' }));
    const second = render(ui(false));
    await waitFor(() => expect(auth.isLoading).toBe(false));
    second.rerender(ui(true));
    expect(auth.isAuthenticated).toBe(false);
    expect(screen.getByText('nothing yet')).toBeInTheDocument();
  });

  it('clears the answers when new sign-in tokens turn out to be invalid', async () => {
    await signedInWithNotes();
    routes['/api/auth/me'] = () => ({ status: 401, body: {} });
    routes[PRIVATE] = () => ({ status: 401, body: {} });
    await act(async () => { await expect(auth.setTokens('token-bad', 'refresh-bad')).rejects.toThrow('Invalid tokens'); });
    expect(screen.getByText('nothing yet')).toBeInTheDocument();
  });

  it.each([
    ['signs in', () => auth.login('ben@example.com', 'x')],
    ['registers', () => auth.register('ben@example.com', 'x')],
    ['returns from an outside sign-in', () => auth.setTokens('token-ben', 'refresh-ben')],
  ])('replaces the answers when someone else %s without a sign-out', async (_how, begin) => {
    await signedInWithNotes();
    await act(async () => { await begin(); });
    await screen.findByText('notes of ben');
    expect(notesShownTo('ben')).not.toContain('notes of ana');
  });

  it.each([true, false])('asks again after an organization switch (new token: %s)', async withToken => {
    await signedInWithNotes();
    routes['/api/v1/user/organizations/switch'] = () => ({
      body: { organization: { id: 'org-2', name: 'Two' }, ...(withToken ? { access_token: 'token-ana-in-two' } : {}) },
    });
    routes[PRIVATE] = token => ({ body: { owner: `${token?.replace('token-', '')}, second organization` } });
    await act(async () => { await auth.switchOrganization('org-2'); });
    await screen.findByText(`notes of ${withToken ? 'ana-in-two' : 'ana'}, second organization`);
    expect(auth.organization?.id).toBe('org-2');
  });

  it('keeps the answers when an organization switch is refused', async () => {
    await signedInWithNotes();
    routes['/api/v1/user/organizations/switch'] = () => ({ status: 403, body: { error: 'no' } });
    await act(async () => { await auth.switchOrganization('org-2'); });
    expect(screen.getByText('notes of ana')).toBeInTheDocument();
  });
});
