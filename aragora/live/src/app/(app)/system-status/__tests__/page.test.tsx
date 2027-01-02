import { act, fireEvent, render, screen } from '@testing-library/react';
import StatusPage from '../page';

jest.mock('@/components/BackendSelector', () => ({
  useBackend: () => ({ config: { api: 'http://server.test' } }),
}));

const mockFetch = jest.fn();
const originalFetch = global.fetch;

const DEGRADED = {
  status: 'degraded',
  message: 'Degraded Performance',
  uptime_seconds: 4,
  uptime_formatted: '< 1m',
  components: [
    { id: 'api', name: 'API', status: 'operational', response_time_ms: 1, message: null },
    { id: 'redis', name: 'Cache', status: 'unheard_of', response_time_ms: null, message: null },
  ],
};

function serverAnswers(answers: Record<string, unknown>) {
  mockFetch.mockImplementation(async (url: string) => {
    const path = new URL(url).pathname;
    return path in answers
      ? { ok: true, status: 200, json: async () => answers[path] }
      : { ok: false, status: 502, json: async () => ({}) };
  });
}

async function settle(ms = 0) {
  await act(async () => {
    await jest.advanceTimersByTimeAsync(ms);
  });
}

function overall() {
  return screen.getByTestId('overall-status');
}

describe('system status page', () => {
  beforeEach(() => {
    jest.useFakeTimers();
    global.fetch = mockFetch;
  });

  afterEach(() => {
    jest.useRealTimers();
    global.fetch = originalFetch;
  });

  it('never says operational without an answer, also when an earlier one was good', async () => {
    serverAnswers({ '/api/status': { ...DEGRADED, status: 'operational', message: 'All Systems Operational' } });
    render(<StatusPage />);
    await settle();
    expect(overall()).toHaveTextContent('All Systems Operational');

    serverAnswers({});
    await settle(30_000);
    expect(overall()).toHaveTextContent('Status unknown');
    expect(overall()).toHaveTextContent('It may be offline.');
    expect(overall()).not.toHaveTextContent(/operational/i);
    expect(overall().className).not.toContain('--accent');
  });

  it('shows what the server says, and an unfamiliar status without the healthy colour', async () => {
    serverAnswers({ '/api/status': DEGRADED });
    render(<StatusPage />);
    await settle();

    expect(overall()).toHaveTextContent('Degraded Performance');
    expect(overall()).toHaveTextContent('1/2 components operational');
    for (const label of screen.getAllByText('unheard of')) expect(label.className).not.toContain('--accent');
  });

  it('shows uptime figures only for periods with counted requests', async () => {
    serverAnswers({
      '/api/status': DEGRADED,
      '/api/status/history': {
        periods: {
          '24h': { uptime_percent: 99.5, incidents: 1, total_requests: 200 },
          '90d': { uptime_percent: 99.85, incidents: 2 },
        },
      },
    });
    render(<StatusPage />);
    fireEvent.click(screen.getByText('[UPTIME]'));
    await settle();

    expect(screen.getByText('99.50%')).toBeInTheDocument();
    expect(screen.queryByText('99.85%')).not.toBeInTheDocument();
    expect(screen.queryByText('2 incidents')).not.toBeInTheDocument();
    expect(screen.getByText('Not measured')).toBeInTheDocument();
  });

  it("doesn't turn an empty incident list into a statement about the whole system", async () => {
    serverAnswers({ '/api/status': DEGRADED, '/api/status/incidents': { active: [] } });
    render(<StatusPage />);
    fireEvent.click(screen.getByText('[INCIDENTS]'));
    await settle();

    expect(screen.getByText('No active incidents')).toBeInTheDocument();
    expect(screen.queryByText(/operating normally/i)).not.toBeInTheDocument();
  });
});
