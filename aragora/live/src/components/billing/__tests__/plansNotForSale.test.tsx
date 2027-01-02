import { render, screen, within } from '@testing-library/react';
import PricingPage from '@/app/(standalone)/pricing/page';
import { SubscriptionCard } from '../SubscriptionCard';
import { TrialStatusWidget } from '../TrialStatusWidget';

jest.mock('@/context/ThemeContext', () => ({ useTheme: () => ({ theme: 'warm', setTheme: jest.fn() }) }));
jest.mock('@/context/AuthContext', () => ({
  useAuth: () => ({ isAuthenticated: true, isLoading: false, tokens: { access_token: 'test' } }),
}));
jest.mock('@/components/landing/Header', () => ({ Header: () => null }));
jest.mock('@/components/landing/Footer', () => ({ Footer: () => null }));
jest.mock('@/hooks/useScrollReveal', () => ({ useScrollReveal: () => ({ current: null }) }));

const BUY = /upgrade|trial|subscribe|refund|money-back|buy/i;

function serverAnswers(answer: unknown) {
  global.fetch = jest.fn().mockResolvedValue({ ok: true, json: async () => answer });
}

describe('no paid plan can be bought yet', () => {
  it('shows the Pro price without a way to buy or try it', () => {
    render(<PricingPage />);

    const pro = screen.getByRole('heading', { name: 'Pro' }).closest('.flex-col') as HTMLElement;
    expect(within(pro).getByText('$49')).toBeInTheDocument();
    expect(within(pro).getByText('Not available yet')).toBeInTheDocument();
    expect(within(pro).queryByRole('link')).not.toBeInTheDocument();
    expect(within(pro).queryByRole('button')).not.toBeInTheDocument();

    expect(screen.getByText('10 debates per month')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Try it now' })).toHaveAttribute('href', '/playground');
    expect(screen.getByRole('link', { name: 'Contact sales' })).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent(BUY);
  });

  it.each([
    ['at the monthly limit', { is_trial: false, debates_used: 10, is_expired: false }, /reached your monthly debate limit/],
    ['after a trial', { is_trial: true, debates_used: 3, is_expired: true }, /trial has ended/],
  ])('offers no upgrade on the dashboard %s', async (_when, plan, message) => {
    serverAnswers({ plan: { tier: 'free', trial_days_remaining: null, debates_limit: 10, ...plan } });
    render(<TrialStatusWidget />);

    expect(await screen.findByText(message)).toBeInTheDocument();
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
    expect(document.body).not.toHaveTextContent(/upgrade/i);
  });

  it('keeps the link to billing, without an upgrade, on the Free plan', async () => {
    serverAnswers({ subscription: { tier: 'free', is_active: true } });
    render(<SubscriptionCard />);

    expect(await screen.findByRole('link', { name: 'MANAGE BILLING' })).toHaveAttribute('href', '/billing');
    expect(document.body).not.toHaveTextContent(BUY);
  });
});
