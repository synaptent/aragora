import { act, fireEvent, screen } from '@testing-library/react';
import { renderWithProviders } from '@/test-utils';
import AccountingPage from '../page';

it.each([
  ['Payroll', ['Connected Services', 'Plaid (Banking)', 'QBO ACCOUNT MAPPING', '6000 - Wages Expense']],
  ['Banking', ['Connected Services', 'RECENT BANK TRANSACTIONS', 'Connect a bank account to view transactions']],
])('shows no fixed claims on the %s tab', async (tab, claims) => {
  global.fetch = jest.fn().mockRejectedValue(new TypeError('Failed to fetch')) as unknown as typeof fetch;
  await act(async () => {
    renderWithProviders(<AccountingPage />);
  });
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: new RegExp(tab) }));
  });

  for (const claim of claims) {
    expect(screen.queryByText(claim, { exact: false })).not.toBeInTheDocument();
  }
});
