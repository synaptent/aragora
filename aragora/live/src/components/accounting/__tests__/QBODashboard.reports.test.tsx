import { act, fireEvent, screen } from '@testing-library/react';
import { SWRConfig } from 'swr';
import { renderWithProviders } from '@/test-utils';
import { QBODashboard } from '../QBODashboard';

const mockFetch = jest.fn();

/** What the server sends for a connected company. */
const STATUS = {
  connected: true,
  company: { name: 'Example Bakery' },
  stats: { receivables: 120, payables: 0, revenue: 0, expenses: 30, netIncome: 0, openInvoices: 1, overdueInvoices: 0 },
  customers: [{ id: '1', displayName: 'Example Cafe', balance: 120, active: true }],
  transactions: [
    { id: '1', type: 'Invoice', docNumber: 'INV-1', txnDate: '2027-01-01', totalAmount: 120, balance: 120, customerName: 'Example Cafe', status: 'Open' },
  ],
};

beforeEach(async () => {
  mockFetch.mockReset();
  mockFetch.mockResolvedValue({ ok: true, status: 200, json: async () => STATUS });
  global.fetch = mockFetch as unknown as typeof fetch;

  await act(async () => {
    renderWithProviders(
      <SWRConfig value={{ provider: () => new Map(), dedupingInterval: 0 }}>
        <QBODashboard />
      </SWRConfig>,
      {
        authOverrides: {
          isAuthenticated: true,
          user: { id: 'user-1', email: '', name: '', role: 'member', org_id: null, is_active: true, created_at: '' },
          tokens: { access_token: 'token', refresh_token: 'r', expires_at: '' },
        },
      },
    );
  });
});

it('says that reports are not available and offers none', async () => {
  fireEvent.click(await screen.findByRole('button', { name: 'Reports' }));

  expect(screen.getByText("Reports aren't available")).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: /generate|export/i })).not.toBeInTheDocument();
  expect(screen.queryByText('Profit & Loss')).not.toBeInTheDocument();
});

it("shows the company's own activity without invented insights", async () => {
  expect(await screen.findByText('INV-1')).toBeInTheDocument();
  expect(screen.getByText('Example Bakery')).toBeInTheDocument();

  const text = document.body.textContent ?? '';
  for (const invented of ['AI INSIGHTS', '$33,930', 'up 12%', 'TechStart', 'Acme Corporation']) {
    expect(text).not.toContain(invented);
  }
});
