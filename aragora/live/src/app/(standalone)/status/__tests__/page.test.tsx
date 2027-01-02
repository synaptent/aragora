import { act, render, screen, within } from '@testing-library/react';
import PublicStatusPage from '../page';

const mockFetch = jest.fn();
const originalFetch = global.fetch;

const COMPONENTS = [
  {
    id: 'api',
    name: 'API',
    description: 'Core API endpoints',
    status: 'operational',
    response_time_ms: 0.4,
    last_check: '2027-01-02T05:44:03Z',
    message: null,
  },
  {
    id: 'redis',
    name: 'Cache',
    description: 'Redis cache layer',
    status: 'degraded',
    response_time_ms: null,
    last_check: '2027-01-02T05:44:03Z',
    message: 'Cache unavailable (using fallback)',
  },
];

const NO_INCIDENTS = { active: [], recent: [], scheduled_maintenance: [] };

function status(value: string | undefined, message?: string) {
  return {
    status: value,
    message,
    uptime_seconds: 4.48,
    uptime_formatted: '< 1m',
    timestamp: '2027-01-02T05:44:03Z',
    components: COMPONENTS,
  };
}

function ok(body: unknown) {
  return { ok: true, status: 200, json: async () => body };
}

const SERVER_ERROR = { ok: false, status: 500, json: async () => ({ error: 'No result' }) };

/** Answer each status address; an address that isn't listed answers 500, like the real server. */
function serverAnswers(answers: Record<string, unknown>) {
  mockFetch.mockImplementation(async (url: string) => {
    const name = url.replace(/^.*\/api\/v1\/status\/?/, '') || 'status';
    return name in answers ? ok(answers[name]) : SERVER_ERROR;
  });
}

function serverIsGone() {
  mockFetch.mockRejectedValue(new TypeError('Failed to fetch'));
}

async function showPage() {
  render(<PublicStatusPage />);
  await act(async () => {
    await jest.advanceTimersByTimeAsync(0);
  });
}

async function waitForRefresh() {
  await act(async () => {
    await jest.advanceTimersByTimeAsync(30_000);
  });
}

function overall() {
  return screen.getByTestId('overall-status');
}

describe('PublicStatusPage', () => {
  beforeEach(() => {
    jest.useFakeTimers();
    mockFetch.mockReset();
    global.fetch = mockFetch;
  });

  afterEach(() => {
    jest.useRealTimers();
    global.fetch = originalFetch;
  });

  it.each([
    ['the server is gone', serverIsGone],
    ['every request fails', () => serverAnswers({})],
    ['the answer has no status', () => serverAnswers({ status: status(undefined) })],
    ["the answer isn't an object", () => serverAnswers({ status: 'ok' })],
  ])('never says operational when %s', async (_case, arrange) => {
    arrange();
    await showPage();

    expect(overall()).toHaveTextContent('Status unknown');
    expect(overall()).not.toHaveTextContent(/operational/i);
    expect(overall().className).not.toContain('green');
  });

  it("says which parts it couldn't read instead of leaving them empty", async () => {
    serverIsGone();
    await showPage();

    for (const name of ['Components', 'Uptime', 'Incidents']) {
      const section = screen.getByRole('region', { name });
      expect(within(section).getByText("The server didn't send this.")).toBeInTheDocument();
    }
    expect(screen.queryByText('No active incidents')).not.toBeInTheDocument();
  });

  it.each([
    ['directly', (body: unknown) => body],
    ['wrapped in data', (body: unknown) => ({ data: body })],
  ])('shows the answer when it comes %s', async (_shape, wrap) => {
    serverAnswers({
      status: wrap(status('degraded', 'Degraded Performance')),
      components: wrap({ components: COMPONENTS }),
      incidents: wrap(NO_INCIDENTS),
    });
    await showPage();

    expect(overall()).toHaveTextContent('Degraded Performance');
    expect(overall()).toHaveTextContent('1/2 operational');
    expect(overall().className).toContain('yellow');
    expect(screen.getByText('Cache')).toBeInTheDocument();
    expect(screen.getByText('No active incidents')).toBeInTheDocument();
    expect(screen.queryByText(/operating normally/i)).not.toBeInTheDocument();
  });

  it('uses the summary when the server sends one', async () => {
    serverAnswers({
      status: {
        ...status('operational', 'All Systems Operational'),
        components_summary: { total: 9, operational: 9, degraded: 0, down: 0 },
      },
    });
    await showPage();

    expect(overall()).toHaveTextContent('All Systems Operational');
    expect(overall()).toHaveTextContent('9/9 operational');
    expect(overall().className).toContain('green');
  });

  it.each([
    ['partial_outage', 'partial outage', 'orange'],
    ['major_outage', 'major outage', 'red'],
    ['something_new', 'something new', 'slate'],
  ])('shows %s in its own words and colour', async (value, words, colour) => {
    serverAnswers({ status: status(value) });
    await showPage();

    expect(overall()).toHaveTextContent(words);
    expect(overall().className).toContain(colour);
    expect(overall().className).not.toContain('green');
  });

  it('drops an old answer when a later check gets none', async () => {
    serverAnswers({
      status: status('operational', 'All Systems Operational'),
      components: { components: COMPONENTS },
      incidents: NO_INCIDENTS,
    });
    await showPage();
    expect(overall()).toHaveTextContent('All Systems Operational');

    serverIsGone();
    await waitForRefresh();
    expect(overall()).toHaveTextContent('Status unknown');
    expect(screen.queryByText('Cache')).not.toBeInTheDocument();
    expect(screen.queryByText('No active incidents')).not.toBeInTheDocument();

    serverAnswers({ status: status('operational', 'All Systems Operational') });
    await waitForRefresh();
    expect(overall()).toHaveTextContent('All Systems Operational');
  });

  it('shows an uptime percentage only when requests were counted', async () => {
    serverAnswers({
      status: status('operational'),
      uptime: {
        periods: {
          '24h': { uptime_percent: 99.5, total_requests: 200, error_count: 1, incidents: 0 },
          '7d': { uptime_percent: 99.95, total_requests: 0, error_count: 0, incidents: 0 },
        },
      },
    });
    await showPage();

    expect(screen.getByText('99.50%')).toBeInTheDocument();
    expect(screen.queryByText('99.95%')).not.toBeInTheDocument();
    expect(screen.getByText('No data yet')).toBeInTheDocument();
  });
});
