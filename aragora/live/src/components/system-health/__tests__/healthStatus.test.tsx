import { render, screen } from '@testing-library/react';

import { CircuitBreakerGrid } from '../CircuitBreakerGrid';
import { ResilienceDashboard } from '../ResilienceDashboard';
import { SystemHealthSummary } from '../SystemHealthSummary';
import { BudgetTracker } from '@/components/self-improve/BudgetTracker';
import { useSWRFetch } from '@/hooks/useSWRFetch';

jest.mock('@/hooks/useSWRFetch', () => ({ useSWRFetch: jest.fn() }));

const mockUseSWRFetch = useSWRFetch as jest.Mock;

const OVERVIEW = '/api/admin/system-health';
const BREAKERS = '/api/admin/system-health/circuit-breakers';
const BUDGET = '/api/admin/system-health/budget';
const offline = new TypeError('Failed to fetch');

function serverAnswers(answers: Record<string, unknown>, error: Error | null = null) {
  mockUseSWRFetch.mockImplementation((endpoint: string) => ({
    data: answers[endpoint] ? { data: answers[endpoint] } : null,
    error,
    isLoading: false,
  }));
}

function overview(overall_status: string, subsystems: Record<string, string>) {
  return { [OVERVIEW]: { overall_status, subsystems, collection_time_ms: 5 } };
}

function breakers(...states: string[]) {
  return {
    [BREAKERS]: {
      available: true,
      breakers: states.map((state, i) => ({
        name: `breaker-${i}`,
        state,
        failure_count: 0,
        failure_threshold: 3,
        cooldown_seconds: 60,
        success_rate: 1,
        last_failure: null,
      })),
    },
  };
}

describe('SystemHealthSummary', () => {
  it('says all systems are operational when each of them was checked', () => {
    serverAnswers(overview('healthy', { slos: 'healthy', budget: 'healthy' }));
    render(<SystemHealthSummary />);
    expect(screen.getByText('ALL SYSTEMS OPERATIONAL')).toBeInTheDocument();
  });

  it('does not say so when some were not checked', () => {
    serverAnswers(overview('healthy', { slos: 'healthy', agents: 'unknown' }));
    render(<SystemHealthSummary />);
    expect(screen.getByText('NO PROBLEMS FOUND')).toBeInTheDocument();
    expect(screen.getByText('1 not checked')).toBeInTheDocument();
  });

  it.each([
    ['none was checked', overview('healthy', { slos: 'unknown', agents: 'unknown' })],
    ['the status is not one it knows', overview('starting', { slos: 'healthy' })],
  ])('calls the status unknown when %s', (_name, answer) => {
    serverAnswers(answer);
    render(<SystemHealthSummary />);
    expect(screen.getByText('STATUS UNKNOWN')).toBeInTheDocument();
  });

  it('still shows a problem when other systems were not checked', () => {
    serverAnswers(overview('critical', { slos: 'critical', agents: 'unknown' }));
    render(<SystemHealthSummary />);
    expect(screen.getByText('CRITICAL ISSUES DETECTED')).toBeInTheDocument();
  });

  it('does not show an old answer as current after a failed refresh', () => {
    serverAnswers(overview('healthy', { slos: 'healthy' }), offline);
    render(<SystemHealthSummary />);
    expect(screen.getByText('Unable to load system health data.')).toBeInTheDocument();
  });
});

describe('ResilienceDashboard', () => {
  it('reports healthy circuits when all of them are closed', () => {
    serverAnswers(breakers('closed', 'closed'));
    render(<ResilienceDashboard />);
    expect(screen.getByText('RESILIENCE: ALL CIRCUITS HEALTHY')).toBeInTheDocument();
    expect(screen.getAllByText('100.0%').length).toBeGreaterThan(0);
  });

  it.each([
    ['the server does not answer', {}, offline, "Couldn't reach the server."],
    ['the registry is unavailable', { [BREAKERS]: { available: false } }, null, 'Resilience registry unavailable.'],
    ['a refresh failed', breakers('closed'), offline, "Couldn't reach the server."],
  ])('claims nothing when %s', (_name, answers, error, reason) => {
    serverAnswers(answers, error);
    const { container } = render(<ResilienceDashboard />);
    expect(container).toHaveTextContent(reason);
    expect(container).not.toHaveTextContent(/healthy|100\.0%|registered/i);
  });

  it('gives no success rate without circuits', () => {
    serverAnswers(breakers());
    const { container } = render(<ResilienceDashboard />);
    expect(screen.getByText('RESILIENCE: NO CIRCUITS TO CHECK')).toBeInTheDocument();
    expect(container).not.toHaveTextContent(/healthy|100\.0%/i);
  });

  it('does not count a circuit in an unknown state as healthy', () => {
    serverAnswers(breakers('closed', 'unknown'));
    render(<ResilienceDashboard />);
    expect(screen.getByText('RESILIENCE: STATE OF SOME CIRCUITS UNKNOWN')).toBeInTheDocument();
    expect(screen.getByText('UNKNOWN').className).toContain('text-text-muted');
  });

  it('puts an open circuit first', () => {
    serverAnswers(breakers('unknown', 'open'));
    render(<ResilienceDashboard />);
    expect(
      screen.getByText('RESILIENCE: CRITICAL - OPEN CIRCUITS DETECTED'),
    ).toBeInTheDocument();
  });
});

it('CircuitBreakerGrid does not colour an unknown state as closed', () => {
  serverAnswers(breakers('unknown'));
  render(<CircuitBreakerGrid />);
  expect(screen.getByText('UNKNOWN').className).toContain('text-text-muted');
});

describe('BudgetTracker', () => {
  const budget = { total_budget: 100, spent: 40, utilization: 0.4, forecast: null, available: true };

  it('does not say that budgets are not set up when a refresh failed', () => {
    serverAnswers({ [BUDGET]: budget }, offline);
    const { container } = render(<BudgetTracker />);
    expect(container).toHaveTextContent("Couldn't reach the server.");
    expect(container).not.toHaveTextContent(/not configured|\$/);
  });

  it('shows no budget of zero when the server has no budget tracking', () => {
    serverAnswers({ [BUDGET]: { ...budget, total_budget: 0, spent: 0, available: false } });
    const { container } = render(<BudgetTracker />);
    expect(container).toHaveTextContent(/^Budget tracking unavailable\.$/);
  });
});
