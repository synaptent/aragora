import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import MissionControlPage from '../page';

const mockPush = jest.fn();
const mockShowToast = jest.fn();
const mockUseSWRFetch = jest.fn();
const mockUseSystemHealth = jest.fn();
const mockUseCircuitBreakers = jest.fn();
const mockUseAgentPoolHealth = jest.fn();
const mockUseBudgetStatus = jest.fn();
const mockUseAuth = jest.fn();
const mockFetch = jest.fn();

jest.mock('next/navigation', () => ({
  useRouter: () => ({ push: mockPush }),
}));

jest.mock('@/components/BackendSelector', () => ({
  useBackend: () => ({ config: { api: 'http://backend.test' } }),
}));

jest.mock('@/context/ToastContext', () => ({
  useToastContext: () => ({ showToast: mockShowToast }),
}));

jest.mock('@/context/AuthContext', () => ({
  useAuth: () => mockUseAuth(),
}));

jest.mock('@/hooks/useSystemHealth', () => ({
  useSystemHealth: () => mockUseSystemHealth(),
  useCircuitBreakers: () => mockUseCircuitBreakers(),
  useAgentPoolHealth: () => mockUseAgentPoolHealth(),
  useBudgetStatus: () => mockUseBudgetStatus(),
}));

jest.mock('@/hooks/useSWRFetch', () => ({
  useSWRFetch: (...args: unknown[]) => mockUseSWRFetch(...args),
}));

jest.mock('@/components/MatrixRain', () => ({
  Scanlines: () => <div data-testid="scanlines" />,
  CRTVignette: () => <div data-testid="crt-vignette" />,
}));

const answered = { error: null, isLoading: false };
const failed = { data: null, error: new TypeError('Failed to fetch'), isLoading: false };

function breaker(name: string, state: string) {
  return { name, state, failure_count: 0, failure_threshold: 3, cooldown_seconds: 60, success_rate: 1, last_failure: null };
}

/** Find the card or section that holds a label, to read what stands next to it. */
function around(label: string) {
  return screen.getByText(label).parentElement as HTMLElement;
}

describe('MissionControlPage', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    global.fetch = mockFetch as typeof global.fetch;

    mockUseAuth.mockReturnValue({
      tokens: { access_token: 'token-123' },
    });

    mockUseSystemHealth.mockReturnValue({
      health: {
        overall_status: 'healthy',
        subsystems: { slos: 'healthy' },
        last_check: '2026-03-25T00:00:00Z',
        collection_time_ms: 18,
      },
      ...answered,
    });
    mockUseCircuitBreakers.mockReturnValue({
      breakers: [breaker('openai', 'closed')],
      available: true,
      ...answered,
    });
    mockUseAgentPoolHealth.mockReturnValue({
      available: true,
      ...answered,
      agents: [],
      total: 4,
      active: 3,
    });
    mockUseBudgetStatus.mockReturnValue({
      budget: {
        utilization: 0.42,
        forecast: { eom: 321, trend: 'stable' },
      },
      available: true,
      ...answered,
    });

    mockUseSWRFetch.mockImplementation((endpoint: string) => {
      if (endpoint === '/api/v1/debates/active') {
        return {
          data: {
            debates: [
              { id: 'deb-1', topic: 'Test debate', status: 'running', agents: ['a', 'b'], round: 1, total_rounds: 3 },
              { id: 'deb-2', topic: 'Older debate', status: 'completed', agents: ['a', 'b'], round: 3, total_rounds: 3 },
            ],
          },
          error: null,
          isLoading: false,
        };
      }
      if (endpoint === '/api/control-plane/queue/metrics') {
        return {
          data: { pending: 2, running: 1, completed_today: 5, failed_today: 1 },
          error: null,
          isLoading: false,
        };
      }
      if (endpoint === '/api/history/events?limit=10') {
        return {
          data: {
            events: [
              {
                id: 'evt-1',
                event_type: 'debate_completed',
                agent: 'codex',
                timestamp: '2026-03-25T00:00:00Z',
                event_data: { message: 'Debate completed successfully' },
              },
            ],
          },
          error: null,
          isLoading: false,
        };
      }
      return { data: null, error: null, isLoading: false };
    });

    mockFetch.mockResolvedValue({
      ok: true,
      json: async () => ({}),
    });
  });

  it('reads queue metrics and history events from current endpoints', () => {
    render(<MissionControlPage />);

    expect(mockUseSWRFetch).toHaveBeenCalledWith(
      '/api/control-plane/queue/metrics',
      expect.objectContaining({ refreshInterval: 10000 }),
    );
    expect(mockUseSWRFetch).toHaveBeenCalledWith(
      '/api/history/events?limit=10',
      expect.objectContaining({ refreshInterval: 15000 }),
    );
    expect(screen.getByText('Debate completed successfully')).toBeInTheDocument();
    expect(screen.getByText('codex')).toBeInTheDocument();
  });

  it('routes setup-heavy quick actions to the correct workflow pages', async () => {
    const user = userEvent.setup();
    render(<MissionControlPage />);

    await user.click(screen.getByRole('button', { name: /\[START DEBATE\]/i }));
    await user.click(screen.getByRole('button', { name: /\[RUN GAUNTLET\]/i }));
    await user.click(screen.getByRole('button', { name: /\[SELF-IMPROVE SCAN\]/i }));

    expect(mockPush).toHaveBeenNthCalledWith(1, '/arena');
    expect(mockPush).toHaveBeenNthCalledWith(2, '/gauntlet');
    expect(mockPush).toHaveBeenNthCalledWith(3, '/self-improve');
  });

  it('resets breakers through the admin nomic endpoint with auth', async () => {
    const user = userEvent.setup();
    jest.spyOn(window, 'confirm').mockReturnValue(true);

    render(<MissionControlPage />);

    await user.click(screen.getByRole('button', { name: /\[RESET BREAKERS\]/i }));

    await waitFor(() => {
      expect(mockFetch).toHaveBeenCalledWith(
        'http://backend.test/api/v1/admin/nomic/circuit-breakers/reset',
        expect.objectContaining({
          method: 'POST',
          headers: expect.objectContaining({
            Authorization: 'Bearer token-123',
            'Content-Type': 'application/json',
          }),
        }),
      );
    });
    expect(mockShowToast).toHaveBeenCalledWith('Circuit breaker reset initiated successfully', 'success');
  });

  it('counts the debates that are still running', () => {
    render(<MissionControlPage />);

    expect(around('Debates Running')).toHaveTextContent(/^1Debates Running$/);
    expect(screen.getByText('Test debate')).toBeInTheDocument();
    expect(screen.queryByText('Older debate')).not.toBeInTheDocument();
  });

  it('reports the status and breakers the server sent', () => {
    render(<MissionControlPage />);

    expect(screen.getByText('HEALTHY')).toBeInTheDocument();
    expect(screen.getByText('All circuit breakers closed.')).toBeInTheDocument();
    expect(screen.getByText('1/1')).toBeInTheDocument();
    expect(screen.getByText('No failing agents.')).toBeInTheDocument();
  });

  it('makes no claim about anything when the server does not answer', () => {
    mockUseSystemHealth.mockReturnValue({ ...failed, health: null });
    mockUseCircuitBreakers.mockReturnValue({ ...failed, breakers: [], available: false });
    mockUseAgentPoolHealth.mockReturnValue({ ...failed, agents: [], total: 0, active: 0, available: false });
    mockUseBudgetStatus.mockReturnValue({ ...failed, budget: null, available: false });
    mockUseSWRFetch.mockReturnValue(failed);
    const { container } = render(<MissionControlPage />);

    expect(screen.getByText('STATUS UNKNOWN')).toBeInTheDocument();
    for (const label of ['Agents Active', 'Debates Running', 'Queue Depth', 'Budget Used', 'Subsystems']) {
      expect(around(label)).toHaveTextContent(`--${label}Couldn't reach the server.`);
    }
    expect(around('> Resource Utilization')).toHaveTextContent('Not available.');
    expect(container).not.toHaveTextContent(
      /healthy|nominal|operational\.|all closed|all circuit|no active|no recent|no failing|0\/0/i,
    );
  });

  it('does not show an old answer as current after a failed refresh', () => {
    const old = mockUseSWRFetch.getMockImplementation() as (endpoint: string) => object;
    mockUseSWRFetch.mockImplementation((endpoint: string) => ({ ...old(endpoint), error: failed.error }));
    render(<MissionControlPage />);

    expect(around('Debates Running')).toHaveTextContent('--');
    expect(around('Queue Depth')).toHaveTextContent('--');
    expect(screen.queryByText('Debate completed successfully')).not.toBeInTheDocument();
  });

  it('says so when no circuit breakers or agents are registered', () => {
    mockUseCircuitBreakers.mockReturnValue({ ...answered, breakers: [], available: true });
    mockUseAgentPoolHealth.mockReturnValue({ ...answered, agents: [], total: 0, active: 0, available: false });
    render(<MissionControlPage />);

    expect(screen.getByText('none registered')).toBeInTheDocument();
    expect(screen.getByText('No circuit breakers registered.')).toBeInTheDocument();
    expect(around('Agents Active')).toHaveTextContent("--Agents ActiveThe server's answer didn't include this.");
    expect(screen.queryByText('Agent Pool')).not.toBeInTheDocument();
  });

  it('does not colour a subsystem the server could not check as a failure', () => {
    mockUseSystemHealth.mockReturnValue({
      health: {
        overall_status: 'healthy',
        subsystems: { agents: 'unknown', budget: 'critical' },
        last_check: '2026-03-25T00:00:00Z',
        collection_time_ms: 18,
      },
      ...answered,
    });
    render(<MissionControlPage />);

    expect(around('agents').className).not.toContain('crimson');
    expect(around('budget').className).toContain('crimson');
  });

  it('calls the status unknown when the server could not check anything', () => {
    mockUseSystemHealth.mockReturnValue({
      health: {
        overall_status: 'healthy',
        subsystems: { agents: 'unknown', budget: 'unknown' },
        last_check: '2026-03-25T00:00:00Z',
        collection_time_ms: 18,
      },
      ...answered,
    });
    render(<MissionControlPage />);

    expect(screen.getByText('STATUS UNKNOWN')).toBeInTheDocument();
  });

  it('does not call everything healthy when some parts were not checked', () => {
    const answer = mockUseSystemHealth();
    answer.health.subsystems.agents = 'unknown';
    mockUseSystemHealth.mockReturnValue(answer);
    render(<MissionControlPage />);

    expect(screen.getByText('NO PROBLEMS FOUND')).toBeInTheDocument();
    expect(screen.queryByText('HEALTHY')).not.toBeInTheDocument();
  });

  it.each([
    ['closed', '2 / 2', '--accent'],
    ['half-open', '1 / 2', '--acid-yellow'],
    ['open', '1 / 2', '--crimson'],
  ])('colours the circuit breaker bar by the state of a breaker that is %s', (state, text, colour) => {
    mockUseCircuitBreakers.mockReturnValue({
      breakers: [breaker('openai', 'closed'), breaker('gemini', state)],
      available: true,
      ...answered,
    });
    render(<MissionControlPage />);

    expect(screen.getByText(text).className).toContain(colour);
  });

  it.each([
    ['signed in', { access_token: 'token-123' }, "The server didn't accept your sign-in for this."],
    ['signed out', null, 'Sign in to see this.'],
  ])('says why the queue was refused when %s', (_, tokens, reason) => {
    mockUseAuth.mockReturnValue({ tokens });
    mockUseSWRFetch.mockReturnValue({
      data: null,
      error: Object.assign(new Error('Unauthorized'), { status: 401 }),
      isLoading: false,
    });

    render(<MissionControlPage />);

    expect(around('Queue Depth')).toHaveTextContent(reason);
  });
});
