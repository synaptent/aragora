import type { ReactElement } from 'react';
import { act, screen } from '@testing-library/react';
import { SWRConfig } from 'swr';
import { renderWithProviders } from '@/test-utils';
import { BankConnectionCard } from '../BankConnectionCard';
import { DiscrepancyQueue } from '../DiscrepancyQueue';
import { PayrollStatusPanel } from '../PayrollStatusPanel';
import { QBODashboard } from '../QBODashboard';
import { ReconciliationProgress } from '../ReconciliationProgress';

const mockFetch = jest.fn();

const answer = (body: unknown, status = 200) => ({ ok: status < 400, status, json: async () => body });

const QBO_ANSWER = {
  connected: true,
  company: { name: 'Example Bakery', legalName: 'Example Bakery Ltd' },
  stats: { receivables: 120, payables: 0, revenue: 0, expenses: 30, netIncome: 0, openInvoices: 1, overdueInvoices: 0 },
  customers: [],
  transactions: [],
};

const BANK_ANSWER = {
  connected: true,
  accounts: [{ id: 'a', name: 'Everyday', mask: '0001', type: 'depository', subtype: 'checking', balanceCurrent: 75, institution: 'Example Bank' }],
};

const PAYROLL_ANSWER = { connected: true, companyName: 'Example Bakery', recentRuns: [], ytdGross: 400, ytdTaxes: 90 };

const RECONCILIATION_ANSWER = {
  status: { status: 'completed', progress: 100, totalTransactions: 9, matchedTransactions: 9, unmatchedBank: 0, unmatchedBook: 0, discrepancies: 0 },
  summaries: [{ period: 'Example period', bankBalance: 75, bookBalance: 75, difference: 0, matchRate: 100, status: 'reconciled' }],
};

const DISCREPANCIES_ANSWER = {
  discrepancies: [{
    id: 'd', type: 'missing_book', status: 'pending',
    bankTransaction: { id: 'b', date: '2027-01-01', description: 'Example purchase', amount: -12 },
  }],
};

const PANELS: Array<[string, ReactElement, unknown, string | RegExp]> = [
  ['QuickBooks', <QBODashboard key="q" />, QBO_ANSWER, 'Example Bakery'],
  ['Bank Accounts', <BankConnectionCard key="b" />, BANK_ANSWER, 'Everyday'],
  ['Payroll (Gusto)', <PayrollStatusPanel key="p" />, PAYROLL_ANSWER, /400/],
  ['Bank Reconciliation', <ReconciliationProgress key="r" />, RECONCILIATION_ANSWER, 'Example period'],
  ['Discrepancies', <DiscrepancyQueue key="d" />, DISCREPANCIES_ANSWER, /Example purchase/],
];

const signedInAs = (id: string) => ({
  isAuthenticated: true,
  user: { id, email: '', name: '', role: 'member', org_id: null, is_active: true, created_at: '' },
  tokens: { access_token: `token-${id}`, refresh_token: 'r', expires_at: '' },
});

const SIGNED_OUT = { isAuthenticated: false, user: null, tokens: null };

async function show(panel: ReactElement, authOverrides: object = signedInAs('user-1'), cache = new Map(), config = {}) {
  let view!: ReturnType<typeof renderWithProviders>;
  await act(async () => {
    view = renderWithProviders(
      <SWRConfig value={{ provider: () => cache, dedupingInterval: 0, ...config }}>
        {panel}
      </SWRConfig>,
      { authOverrides },
    );
  });
  return view;
}

function expectNothingShown(reason: string) {
  expect(screen.getByText(/Not available\./).parentElement).toHaveTextContent(reason);
  const text = document.body.textContent ?? '';
  expect(text).not.toMatch(/\$\s?\d/);
  expect(text).not.toMatch(/\bConnected\b|\bLive\b|Reconciled|All clear/i);
}

beforeEach(() => {
  mockFetch.mockReset();
  global.fetch = mockFetch as unknown as typeof fetch;
});

afterEach(() => jest.useRealTimers());

describe.each(PANELS)('%s', (title, panel, body, shown) => {
  it("shows the server's answer", async () => {
    mockFetch.mockResolvedValue(answer(body));
    await show(panel);

    expect(screen.getAllByText(shown).length).toBeGreaterThan(0);
    expect(screen.queryByText(/Not available\./)).not.toBeInTheDocument();
  });

  it.each([
    ['refuses access', () => answer({ error: 'refused' }, 403), "Your account doesn't have access to this."],
    ["doesn't know the address", () => answer({ error: 'refused' }, 404), "The server doesn't provide this."],
    ['fails', () => answer({ error: 'refused' }, 503), "The server couldn't answer this request."],
    ['is offline', () => Promise.reject(new TypeError('Failed to fetch')), "Couldn't reach the server."],
    ['answers nothing', () => answer({}), "The server's answer didn't include this."],
    ['answers only that it is connected', () => answer({ connected: true }), "The server's answer didn't include this."],
  ])('shows nothing invented when the server %s', async (_case, reply, reason) => {
    mockFetch.mockImplementation(async () => reply());
    await show(panel);

    expect(screen.getByText(title)).toBeInTheDocument();
    expectNothingShown(reason);
  });

  it('asks for a sign-in without calling the server', async () => {
    await show(panel, SIGNED_OUT);

    expectNothingShown('Sign in to see this.');
    expect(mockFetch).not.toHaveBeenCalled();
  });

  it("doesn't show one account's answer to the next", async () => {
    const cache = new Map();
    mockFetch.mockResolvedValue(answer(body));
    const first = await show(panel, signedInAs('user-1'), cache);
    expect(screen.getAllByText(shown).length).toBeGreaterThan(0);
    first.unmount();

    mockFetch.mockReturnValue(new Promise(() => {}));
    await show(panel, signedInAs('user-2'), cache);

    expect(screen.queryByText(shown)).not.toBeInTheDocument();
  });
});

it("doesn't present the server's built-in example company as a real one", async () => {
  mockFetch.mockResolvedValue(answer({ ...QBO_ANSWER, company: { name: 'Demo Company', legalName: 'Demo Company LLC' } }));
  await show(<QBODashboard />);

  expectNothingShown('The server only has its built-in example company.');
});

it('leaves out the totals for which the server always sends 0', async () => {
  mockFetch.mockResolvedValue(answer(QBO_ANSWER));
  await show(<QBODashboard />);

  expect(screen.getByText('Receivables')).toBeInTheDocument();
  for (const label of ['Payables', 'Revenue', 'Net Income']) {
    expect(screen.queryByText(label, { exact: false })).not.toBeInTheDocument();
  }
});

it.each([
  ['QuickBooks', <QBODashboard key="q" />, 'Connect to QuickBooks'],
  ['the bank', <BankConnectionCard key="b" />, 'Link Bank Account'],
])('offers to connect %s when the server says it is not connected', async (_name, panel, button) => {
  mockFetch.mockResolvedValue(answer({ connected: false }));
  await show(panel);

  expect(screen.getByRole('button', { name: button })).toBeInTheDocument();
});

it.each([
  [403, 1],
  [503, 2],
])('after an answer of %i, has asked %i time(s) in all', async (status, requests) => {
  jest.useFakeTimers();
  mockFetch.mockResolvedValue(answer({ error: 'refused' }, status));
  await show(<BankConnectionCard />, signedInAs('user-1'), new Map(), { errorRetryCount: 1 });
  await act(() => jest.advanceTimersByTimeAsync(60000));

  expect(mockFetch).toHaveBeenCalledTimes(requests);
});

it('asks again every two seconds while a reconciliation is running, and then stops', async () => {
  jest.useFakeTimers();
  const running = { status: { ...RECONCILIATION_ANSWER.status, status: 'running', progress: 40 } };
  mockFetch.mockResolvedValueOnce(answer(running)).mockResolvedValueOnce(answer(running)).mockResolvedValue(answer(RECONCILIATION_ANSWER));
  await show(<ReconciliationProgress />);
  expect(screen.getByText('40%')).toBeInTheDocument();
  await act(() => jest.advanceTimersByTimeAsync(4100));
  expect(screen.getByText('Example period')).toBeInTheDocument();
  await act(() => jest.advanceTimersByTimeAsync(60000));
  expect(mockFetch).toHaveBeenCalledTimes(3);
});
