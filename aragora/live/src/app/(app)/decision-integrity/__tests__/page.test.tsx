import { fireEvent, render, screen } from '@testing-library/react';

import DecisionIntegrityPage from '../page';
import { useSWRFetch } from '@/hooks/useSWRFetch';

jest.mock('@/hooks/useSWRFetch', () => ({ useSWRFetch: jest.fn() }));
jest.mock('@/components/MatrixRain', () => ({
  Scanlines: () => null,
  CRTVignette: () => null,
}));

const mockUseSWRFetch = useSWRFetch as jest.Mock;

type Answer = { data: unknown; error: Error | null; isLoading: boolean };

const COMPLETE: Record<string, unknown> = {
  '/api/v1/debates/active': {
    debates: [
      { id: 'd1', status: 'running' },
      { id: 'd2', status: 'completed' },
    ],
  },
  '/api/v1/consensus/metrics': {
    total_topics: 4,
    avg_confidence: 0.8,
    by_strength: { strong: 4 },
  },
  '/api/v1/compliance/status': { frameworks: [{ name: 'GDPR', status: 'compliant', score: 0.5 }] },
  '/api/v1/memory/stats': { memory_pressure: 0.25 },
  '/api/v2/receipts/stats': { stats: { total: 10, delivered: 9, failed: 1 } },
  '/api/v1/receipts/deliveries?limit=20': { deliveries: [] },
  '/api/v1/audit/events?limit=20': { events: [] },
  '/api/v1/leaderboard': { rankings: [{ name: 'claude', elo: 1510 }] },
  '/api/v1/consensus/settled?limit=10': { topics: [] },
};

/** Answer with the complete data, except for the endpoints given here. */
function serverAnswers(overrides: Record<string, Partial<Answer>> = {}) {
  mockUseSWRFetch.mockImplementation((endpoint: string) => ({
    data: COMPLETE[endpoint] ?? null,
    error: null,
    isLoading: false,
    ...overrides[endpoint],
  }));
}

function failure(status?: number): Partial<Answer> {
  return { data: null, error: Object.assign(new TypeError('Failed to fetch'), { status }) };
}

function card(label: string) {
  return screen.getByText(label, { selector: 'span' }).parentElement?.parentElement as HTMLElement;
}

function openTab(name: string) {
  fireEvent.click(screen.getByRole('button', { name: `[${name}]` }));
}

describe('DecisionIntegrityPage', () => {
  it('shows the figures the server sent', () => {
    serverAnswers();
    render(<DecisionIntegrityPage />);

    expect(card('Active Debates')).toHaveTextContent(/Debates1$/);
    expect(card('Consensus Health')).toHaveTextContent('80%');
    expect(card('Compliance')).toHaveTextContent('100%');
    expect(card('Memory Pressure')).toHaveTextContent('25%');
    expect(card('Receipt Delivery')).toHaveTextContent('90%');
    expect(card('System Integrity')).toHaveTextContent('87%');
  });

  it('shows no figure at all when the server does not answer', () => {
    mockUseSWRFetch.mockReturnValue({ ...failure(), isLoading: false });
    const { container } = render(<DecisionIntegrityPage />);

    expect(container).not.toHaveTextContent('%');
    expect(screen.getAllByText("Couldn't reach the server.", { exact: false })).toHaveLength(5);
    expect(card('System Integrity')).toHaveTextContent('Not available.');
  });

  it('gives no overall score while one of its figures is missing', () => {
    serverAnswers({ '/api/v1/memory/stats': { data: { stats: { insights_db: true } } } });
    render(<DecisionIntegrityPage />);

    expect(card('Memory Pressure')).toHaveTextContent("The server's answer didn't include this.");
    expect(card('System Integrity')).toHaveTextContent('Not available.');
  });

  it('counts a real zero in the overall score', () => {
    serverAnswers({ '/api/v1/consensus/metrics': { data: { avg_confidence: 0 } } });
    render(<DecisionIntegrityPage />);

    expect(card('Consensus Health')).toHaveTextContent('0%');
    expect(card('System Integrity')).toHaveTextContent('63%');
  });

  it('hides an old answer after a failed refresh', () => {
    serverAnswers({
      '/api/v1/consensus/metrics': {
        ...failure(503),
        data: COMPLETE['/api/v1/consensus/metrics'],
      },
    });
    render(<DecisionIntegrityPage />);

    expect(card('Consensus Health')).toHaveTextContent("The server couldn't answer this request.");
    expect(card('System Integrity')).toHaveTextContent('Not available.');
  });

  it('says when no receipt was delivered yet, rather than giving a rate', () => {
    serverAnswers({ '/api/v2/receipts/stats': { data: { stats: { total: 0, signed: 0 } } } });
    render(<DecisionIntegrityPage />);

    expect(card('Receipt Delivery')).toHaveTextContent('No receipts have been delivered yet.');
  });

  it('opens when the compliance answer has an object instead of a list', () => {
    serverAnswers({
      '/api/v1/compliance/status': { data: { frameworks: { gdpr: { status: 'supported' } } } },
    });
    render(<DecisionIntegrityPage />);
    expect(card('Compliance')).toHaveTextContent('Not available.');

    openTab('COMPLIANCE');
    expect(screen.getByText('Not available.')).toBeInTheDocument();
  });

  it.each([
    ['CONSENSUS', /no settled topics|no strength data/i, 2],
    ['COMPLIANCE', /no compliance frameworks/i, 1],
    ['AUDIT', /no audit events|no receipts/i, 2],
    ['AGENTS', /no agent rankings/i, 1],
  ])('does not call the %s tab empty without an answer', (tab, emptyText, parts) => {
    mockUseSWRFetch.mockReturnValue({ ...failure(), isLoading: false });
    const { container } = render(<DecisionIntegrityPage />);
    openTab(tab);

    expect(container).not.toHaveTextContent(emptyText);
    expect(screen.getAllByText('Not available.')).toHaveLength(parts);
  });

  it('still says what is empty when the server says so', () => {
    serverAnswers({ '/api/v1/leaderboard': { data: { rankings: [] } } });
    render(<DecisionIntegrityPage />);

    openTab('CONSENSUS');
    expect(screen.getByText('No settled topics yet.')).toBeInTheDocument();
    openTab('AUDIT');
    expect(screen.getByText('No audit events recorded yet.')).toBeInTheDocument();
    openTab('AGENTS');
    expect(screen.getByText('No agent rankings available yet.')).toBeInTheDocument();
  });

  it('waits for its own answers before calling a tab unavailable', () => {
    serverAnswers({ '/api/v1/leaderboard': { data: null, isLoading: true } });
    render(<DecisionIntegrityPage />);
    expect(card('System Integrity')).toHaveTextContent('87%');

    openTab('AGENTS');
    expect(screen.getByText('Loading...')).toBeInTheDocument();
  });
});
