import { act, fireEvent, screen } from '@testing-library/react';
import { SWRConfig } from 'swr';
import { renderWithProviders } from '@/test-utils';
import ForensicAuditPage from '../page';

jest.mock('@/components/BackendSelector', () => ({
  useBackend: () => ({ backend: 'production', config: { api: '' } }),
  BackendSelector: () => null,
}));

type Reply = { status: number; body?: unknown } | 'offline';

const EVENT = {
  id: 'evt-real',
  timestamp: '2027-01-01T10:00:00+00:00',
  category: 'security',
  action: 'key_rotated',
  actor_id: 'user-real',
  outcome: 'success',
  resource_type: 'key',
  resource_id: 'key-1',
  org_id: null,
  ip_address: null,
  user_agent: '',
  correlation_id: '',
  workspace_id: '',
  details: {},
  reason: '',
  event_hash: '0123456789abcdef0123',
};
const STATS = { total_events: 42, by_category: { security: 7, auth: 35 }, retention_days: 2555 };
const PASSED = { verified: true, errors: [], total_errors: 0, verified_range: { start_date: 'beginning', end_date: 'now' } };

const mockFetch = jest.fn();

/** Answer each address in the same way, apart from the ones given here. */
function serve(fallback: Reply, replies: Record<string, Reply> = {}) {
  mockFetch.mockImplementation(async (url: string) => {
    const { pathname } = new URL(url, window.location.origin);
    const reply = replies[pathname] ?? fallback;
    if (reply === 'offline') throw new TypeError('Failed to fetch');
    return {
      ok: reply.status < 400,
      status: reply.status,
      headers: new Headers({ 'content-type': 'application/json' }),
      json: async () => reply.body ?? {},
      blob: async () => new Blob(['{}']),
    };
  });
}

function renderPage(userId: string | null = 'user-1', cache = new Map()) {
  return renderWithProviders(
    <SWRConfig value={{ provider: () => cache, dedupingInterval: 0 }}>
      <ForensicAuditPage />
    </SWRConfig>,
    {
      authOverrides: userId
        ? {
            isAuthenticated: true,
            user: { id: userId, email: '', name: '', role: 'member', org_id: null, is_active: true, created_at: '' },
            tokens: { access_token: 'token', refresh_token: 'r', expires_at: '' },
          }
        : {},
    },
  );
}

async function press(name: string) {
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name }));
  });
}

function expectNothingInvented() {
  const text = document.body.textContent ?? '';
  for (const invented of ['15,847', '1,247', '91.6%', 'user-123', 'debate_created', 'demo data', 'VERIFIED']) {
    expect(text).not.toContain(invented);
  }
}

beforeEach(() => {
  mockFetch.mockReset();
  global.fetch = mockFetch as unknown as typeof fetch;
});

it("shows the server's events, statistics and check", async () => {
  serve(
    { status: 404 },
    {
      '/api/audit/events': { status: 200, body: { events: [EVENT], count: 1 } },
      '/api/audit/stats': { status: 200, body: STATS },
      '/api/audit/verify': { status: 200, body: PASSED },
    },
  );
  renderPage();

  expect(await screen.findByText('key_rotated')).toBeInTheDocument();
  expect(screen.getByText('42')).toBeInTheDocument();
  expect(screen.getByText('7')).toBeInTheDocument();
  expectNothingInvented();

  await press('Verify Integrity');
  expect(screen.getByText('INTEGRITY VERIFIED')).toBeInTheDocument();
  expect(screen.getByText('Checked from beginning to now')).toBeInTheDocument();
  const [, request] = mockFetch.mock.calls.find(([url]) => url.endsWith('/api/audit/verify'))!;
  expect(request.headers.Authorization).toBe('Bearer token');
});

it.each<[string, Reply, string]>([
  ['refuses', { status: 403 }, "Your account doesn't have access to this."],
  ['fails', { status: 500 }, "The server couldn't answer this request."],
  ['is offline', 'offline', "Couldn't reach the server."],
  ['answers with something else', { status: 200, body: {} }, "The server's answer didn't include this."],
])('never shows a passed check or sample data when the server %s', async (_case, reply, reason) => {
  serve(reply);
  renderPage();

  // Events and both statistics.
  expect(await screen.findAllByText(reason)).toHaveLength(3);
  expect(screen.queryByText('No audit events found matching filters')).not.toBeInTheDocument();
  expectNothingInvented();

  await press('Verify Integrity');
  expect(screen.getByText("INTEGRITY CHECK DIDN'T RUN")).toBeInTheDocument();
  expect(screen.getByRole('status')).toHaveTextContent(`${reason} The audit log has not been verified.`);
  expectNothingInvented();
});

it('asks a signed-out visitor to sign in instead of reporting a check', async () => {
  serve({ status: 401 });
  renderPage(null);

  await press('Verify Integrity');
  expect(screen.getByRole('status')).toHaveTextContent('Sign in to run it. The audit log has not been verified.');
  expect(mockFetch.mock.calls.some(([url]) => url.endsWith('/api/audit/verify'))).toBe(false);
});

it('shows the problems that the server found', async () => {
  serve({ status: 200, body: { verified: false, errors: ['broken'], total_errors: 1 } });
  renderPage();

  await press('Verify Integrity');
  expect(screen.getByText('INTEGRITY ISSUES DETECTED')).toBeInTheDocument();
  expect(screen.getByText('1 error(s) found')).toBeInTheDocument();
});

it('removes an earlier result when the next check fails', async () => {
  serve({ status: 200, body: PASSED });
  renderPage();
  await press('Verify Integrity');
  expect(screen.getByText('INTEGRITY VERIFIED')).toBeInTheDocument();

  serve({ status: 403 });
  await press('Verify Integrity');
  expect(screen.getByText("INTEGRITY CHECK DIDN'T RUN")).toBeInTheDocument();
  expect(screen.queryByText('INTEGRITY VERIFIED')).not.toBeInTheDocument();
});

it('says when an export is refused', async () => {
  serve({ status: 403 });
  const { container } = renderPage();
  const [start, end] = Array.from(container.querySelectorAll('input[type="date"]'));
  await act(async () => {
    fireEvent.change(start, { target: { value: '2026-12-01' } });
    fireEvent.change(end, { target: { value: '2026-12-31' } });
  });

  await press('Export');
  expect(screen.getByText("Nothing was exported. Your account doesn't have access to this.")).toBeInTheDocument();
});

it('keeps showing the active filter when filtered events fail to load', async () => {
  serve({ status: 200, body: { events: [EVENT] } });
  renderPage();
  await screen.findByText('key_rotated');

  serve({ status: 403 });
  await act(async () => {
    fireEvent.change(screen.getAllByRole('combobox')[0], { target: { value: 'security' } });
  });
  expect(await screen.findByText("Your account doesn't have access to this.")).toBeInTheDocument();
  expect(screen.getAllByRole('combobox')[0]).toHaveValue('security');
});

it("doesn't show one account's audit log to the next", async () => {
  const cache = new Map();
  serve({ status: 200, body: { events: [EVENT], ...STATS } });
  const { unmount } = renderPage('user-1', cache);
  await screen.findByText('key_rotated');
  unmount();

  mockFetch.mockImplementation(() => new Promise(() => {}));
  renderPage('user-2', cache);
  expect(screen.getByText('Loading audit events...')).toBeInTheDocument();
  expect(screen.queryByText('key_rotated')).not.toBeInTheDocument();
  expect(screen.queryByText('42')).not.toBeInTheDocument();
});
