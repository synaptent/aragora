import { screen, waitFor, within } from '@testing-library/react';
import { SWRConfig } from 'swr';
import CompliancePage from '../page';
import { renderWithProviders } from '@/test-utils';

jest.mock('@/components/MatrixRain', () => ({
  Scanlines: () => null,
  CRTVignette: () => null,
}));

type Answer = { status?: number; body?: unknown } | Error;

const mockFetch = jest.fn();

const COVERAGE = '/api/v1/compliance/rbac-coverage';
const DEFINITIONS = '/api/v2/security/rbac-coverage';
const ENCRYPTION = '/api/v2/security/encryption-status';
const HEALTH = '/api/health';
const AUDIT = '/api/v2/compliance/audit-events';

const ANSWERS: Record<string, Answer> = {
  [COVERAGE]: { body: { data: { covered_endpoints: 150, total_endpoints: 200, coverage_pct: 75 } } },
  [DEFINITIONS]: {
    body: {
      data: {
        roles_defined: 9,
        permissions_defined: 412,
        assignments_active: 77,
        unprotected_endpoints: 5,
        total_endpoints: 6543,
        coverage_percent: 98.7,
      },
    },
  },
  [ENCRYPTION]: {
    body: {
      data: {
        at_rest: {
          algorithm: 'AES-256-GCM',
          status: 'active',
          key_rotation_days: 90,
          last_rotation: '2026-12-31T00:00:00Z',
        },
        in_transit: { protocol: 'TLS 1.3', status: 'active', certificate_expiry: null, min_version: '1.2' },
      },
    },
  },
  [HEALTH]: { body: { status: 'healthy', db_mode: 'postgres' } },
  [AUDIT]: {
    body: {
      events: [
        {
          id: 12,
          timestamp: new Date(Date.now() - 5 * 60_000).toISOString(),
          user_id: 'user-42',
          action: 'organization.created',
          resource_type: 'organization',
          resource_id: 'org-7',
        },
      ],
      count: 1,
    },
  },
};

/** Figures and claims that the old page or its sample data could show. */
const OLD_CLAIMS = [
  '99.8',
  '1847',
  '87%',
  '82%',
  '42/51',
  '18/18',
  '4/6',
  '8/12',
  '12/12',
  'acme.com',
  'RCP-2026-0215',
  'TLS 1.3',
  'every 90 days',
  'Last audit',
  'Next due',
  'COMPLIANT',
  'PARTIAL',
  'In progress',
  'hashes are anchored',
];

function expectNoOldClaims() {
  const text = document.body.textContent ?? '';
  expect(OLD_CLAIMS.filter((claim) => text.includes(claim))).toEqual([]);
}

/** On a local machine the page asks for addresses without a host. */
function pathOf(url: string): string {
  return new URL(url, window.location.origin).pathname;
}

function serve(answers: Record<string, Answer>) {
  mockFetch.mockImplementation(async (url: string) => {
    const answer = answers[pathOf(url)] ?? { status: 404, body: {} };
    if (answer instanceof Error) throw answer;
    const status = answer.status ?? 200;
    return { ok: status < 400, status, json: async () => answer.body };
  });
}

function everyAddress(answer: Answer): Record<string, Answer> {
  return Object.fromEntries(Object.keys(ANSWERS).map((path) => [path, answer]));
}

function renderPage() {
  return renderWithProviders(
    <SWRConfig value={{ provider: () => new Map(), dedupingInterval: 0 }}>
      <CompliancePage />
    </SWRConfig>,
  );
}

function panel(title: string) {
  const heading = screen.getByRole('heading', { name: `> ${title.toUpperCase()}` });
  return within(heading.closest('section') as HTMLElement);
}

beforeEach(() => {
  mockFetch.mockReset();
  global.fetch = mockFetch as unknown as typeof fetch;
});

describe('when the server answers', () => {
  it('shows the figures it measured and leaves out the ones it fills in', async () => {
    serve(ANSWERS);
    renderPage();

    expect(await screen.findByText('150 of 200 (75%)')).toBeInTheDocument();
    expect(await screen.findByText('9 roles, 412 permissions')).toBeInTheDocument();
    expect(await screen.findByText('Started (AES-256-GCM)')).toBeInTheDocument();
    expect(await screen.findByText('postgres')).toBeInTheDocument();

    const text = document.body.textContent ?? '';
    expect(text).not.toContain('98.7');
    expect(text).not.toContain('6543');
    expect(text).not.toContain('77');
    expectNoOldClaims();
  });

  it("doesn't ask for the overall compliance status", async () => {
    serve(ANSWERS);
    renderPage();
    await screen.findByText('postgres');

    const paths = mockFetch.mock.calls.map(([url]) => pathOf(url));
    expect(paths).not.toContain('/api/v2/compliance/status');
    expect(
      panel('Compliance frameworks').getByText(/no measured assessment to show/),
    ).toBeInTheDocument();
  });

  it('shows audit entries without inventing an outcome', async () => {
    serve(ANSWERS);
    renderPage();

    expect(await screen.findByText('organization.created')).toBeInTheDocument();
    const audit = panel('Recent audit trail');
    expect(audit.getByText(/user-42/)).toHaveTextContent('user-42 → organization org-7');
    expect(audit.getByText('5m ago')).toBeInTheDocument();
    expect(audit.queryByText('success')).not.toBeInTheDocument();
  });

  it('reads audit entries from the FastAPI answer', async () => {
    serve({
      ...ANSWERS,
      [AUDIT]: {
        body: {
          data: {
            entries: [
              { id: 'a1', timestamp: '', event_type: 'auth.login', actor: 'user-9', resource: 'session', outcome: 'denied' },
            ],
            total: 1,
          },
        },
      },
    });
    renderPage();

    expect(await screen.findByText('auth.login')).toBeInTheDocument();
    expect(panel('Recent audit trail').getByText('denied')).toBeInTheDocument();
    expect(panel('Recent audit trail').getByText('no time')).toBeInTheDocument();
  });

  it('says when there are no audit entries', async () => {
    serve({ ...ANSWERS, [AUDIT]: { body: { events: [], count: 0 } } });
    renderPage();
    expect(await screen.findByText('The server returned no audit entries.')).toBeInTheDocument();
  });

  it('treats a failed scan as not available', async () => {
    serve({
      ...ANSWERS,
      [COVERAGE]: { body: { data: { covered_endpoints: 0, total_endpoints: 0, coverage_pct: 0 } } },
    });
    renderPage();
    await screen.findByText('9 roles, 412 permissions');

    const missing = "The server's answer didn't include this.";
    expect(panel('Permission checks').getByText(missing)).toBeInTheDocument();
    expect(document.body.textContent).not.toContain('0 of 0');
  });

  it("says when the encryption service didn't start", async () => {
    serve({
      ...ANSWERS,
      [ENCRYPTION]: { body: { data: { at_rest: { algorithm: 'AES-256-GCM', status: 'inactive' } } } },
    });
    renderPage();
    expect(await screen.findByText('Not started')).toBeInTheDocument();
  });
});

describe("when the server doesn't answer", () => {
  const timeout = Object.assign(new Error('The operation was aborted.'), { name: 'AbortError' });

  it.each<[string, Answer, string]>([
    ['asks for a sign-in', { status: 401, body: {} }, 'Sign in to see this.'],
    ['refuses', { status: 403, body: {} }, "Your account doesn't have access to this."],
    ["doesn't have the address", { status: 404, body: {} }, "The server doesn't provide this."],
    ['fails', { status: 500, body: {} }, "The server couldn't answer this request."],
    ['takes too long', { status: 504, body: {} }, 'The server took too long to answer.'],
    ['never answers', timeout, 'The server took too long to answer.'],
    ['is offline', new TypeError('Failed to fetch'), "Couldn't reach the server."],
    ['answers with something else', { body: [] }, "The server's answer didn't include this."],
  ])('shows no figures when it %s', async (_case, answer, reason) => {
    serve(everyAddress(answer));
    renderPage();

    await waitFor(() => expect(screen.getAllByText(reason)).toHaveLength(4));
    expectNoOldClaims();
  });
});
