'use client';

import { useEffect, useState, useCallback } from 'react';
import Link from 'next/link';
import { Scanlines, CRTVignette } from '@/components/MatrixRain';
import { useAuth } from '@/context/AuthContext';
import { ProtectedRoute } from '@/components/auth/ProtectedRoute';
import { PanelErrorBoundary } from '@/components/PanelErrorBoundary';
import { API_BASE_URL } from '@/config';
import {
  BillingUsage,
  BillingSubscription,
  BillingInvoice,
  UsageForecast as ForecastType,
} from '@/lib/aragora-client';

const API_BASE = API_BASE_URL;

// Use SDK types where available, keeping backward compat aliases
type UsageData = BillingUsage;
type SubscriptionData = BillingSubscription;
type Invoice = BillingInvoice;
type UsageForecast = ForecastType;

export default function BillingPage() {
  const { isAuthenticated, tokens, isLoading: authLoading } = useAuth();
  const [usage, setUsage] = useState<UsageData | null>(null);
  const [subscription, setSubscription] = useState<SubscriptionData | null>(null);
  const [invoices, setInvoices] = useState<Invoice[]>([]);
  const [forecast, setForecast] = useState<UsageForecast | null>(null);
  const [loading, setLoading] = useState(true);
  const [portalLoading, setPortalLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [activeTab, setActiveTab] = useState<'overview' | 'invoices'>('overview');
  const accessToken = tokens?.access_token;

  const fetchBillingData = useCallback(async () => {
    try {
      const headers = {
        'Content-Type': 'application/json',
        'Authorization': `Bearer ${accessToken}`,
      };

      const [usageRes, subRes, invoicesRes, forecastRes] = await Promise.all([
        fetch(`${API_BASE}/api/billing/usage`, { headers }),
        fetch(`${API_BASE}/api/billing/subscription`, { headers }),
        fetch(`${API_BASE}/api/billing/invoices?limit=10`, { headers }),
        fetch(`${API_BASE}/api/billing/usage/forecast`, { headers }),
      ]);

      if (usageRes.ok) {
        const usageData = await usageRes.json();
        setUsage(usageData.usage);
      }

      if (subRes.ok) {
        const subData = await subRes.json();
        setSubscription(subData.subscription);
      }

      if (invoicesRes.ok) {
        const invoicesData = await invoicesRes.json();
        setInvoices(invoicesData.invoices || []);
      }

      if (forecastRes.ok) {
        const forecastData = await forecastRes.json();
        setForecast(forecastData.forecast);
      }
    } catch {
      setError('Failed to load billing data');
    } finally {
      setLoading(false);
    }
  }, [accessToken]);

  useEffect(() => {
    if (!authLoading && isAuthenticated && accessToken) {
      fetchBillingData();
    } else if (!authLoading && !isAuthenticated) {
      setLoading(false);
    }
  }, [authLoading, isAuthenticated, accessToken, fetchBillingData]);

  const handleManageBilling = async () => {
    setPortalLoading(true);
    try {
      const response = await fetch(`${API_BASE}/api/billing/portal`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Authorization': `Bearer ${tokens?.access_token}`,
        },
        body: JSON.stringify({
          return_url: window.location.href,
        }),
      });

      const data = await response.json();
      if (data.portal?.url) {
        window.location.href = data.portal.url;
      }
    } catch {
      setError('Failed to open billing portal');
    } finally {
      setPortalLoading(false);
    }
  };

  const usagePercent = usage
    ? Math.min(100, (usage.debates_used / usage.debates_limit) * 100)
    : 0;
  const forecastProjection = forecast?.projection ?? (forecast ? {
    debates_end_of_cycle: (forecast as { projected_debates?: number }).projected_debates ?? 0,
    cost_end_of_cycle_usd: (forecast as { cost_end_of_cycle_usd?: number }).cost_end_of_cycle_usd ?? 0,
  } : null);

  // Calculate trial days remaining
  const trialDaysRemaining = subscription?.trial_end
    ? Math.max(0, Math.ceil((new Date(subscription.trial_end).getTime() - Date.now()) / (1000 * 60 * 60 * 24)))
    : 0;
  const isInTrial = subscription?.is_trialing && trialDaysRemaining > 0;

  return (
    <ProtectedRoute>
      <Scanlines opacity={0.02} />
      <CRTVignette />

      <main className="min-h-screen bg-bg text-text relative z-10">
        <PanelErrorBoundary panelName="Billing">
          <div className="max-w-4xl mx-auto px-4 py-8">
            <h1 className="text-2xl font-theme-data text-[var(--accent)] mb-6">
              BILLING & SUBSCRIPTION
            </h1>

          {/* Tab Navigation */}
          <div className="flex gap-4 mb-6 border-b border-[var(--accent)]/30">
            <button
              onClick={() => setActiveTab('overview')}
              className={`pb-2 font-theme-data text-sm transition-colors ${
                activeTab === 'overview'
                  ? 'text-[var(--accent)] border-b-2 border-[var(--accent)]'
                  : 'text-text-muted hover:text-text'
              }`}
            >
              OVERVIEW
            </button>
            <button
              onClick={() => setActiveTab('invoices')}
              className={`pb-2 font-theme-data text-sm transition-colors ${
                activeTab === 'invoices'
                  ? 'text-[var(--accent)] border-b-2 border-[var(--accent)]'
                  : 'text-text-muted hover:text-text'
              }`}
            >
              INVOICES ({invoices.length})
            </button>
          </div>

          {error && (
            <div className="mb-6 p-4 border border-warning/50 bg-warning/10 text-warning text-sm font-theme-data">
              {error}
            </div>
          )}

          {/* Trial Banner */}
          {isInTrial && (
            <div className="mb-6 p-4 border border-[var(--acid-cyan)]/50 bg-[var(--acid-cyan)]/10 text-[var(--acid-cyan)] text-sm font-theme-data">
              <span className="font-bold">TRIAL PERIOD ACTIVE</span>
              <span className="ml-2">
                {trialDaysRemaining} {trialDaysRemaining === 1 ? 'day' : 'days'} remaining
              </span>
            </div>
          )}

          {/* Payment Failed Banner */}
          {subscription?.payment_failed && (
            <div className="mb-6 p-4 border border-warning/50 bg-warning/10 text-warning text-sm font-theme-data">
              <div className="flex items-center justify-between">
                <div>
                  <span className="font-bold">PAYMENT FAILED</span>
                  <span className="ml-2">Please update your payment method to avoid service interruption.</span>
                </div>
                <button
                  onClick={handleManageBilling}
                  disabled={portalLoading}
                  className="px-3 py-1 bg-warning/20 hover:bg-warning/30 border border-warning/50 transition-colors disabled:opacity-50"
                >
                  UPDATE PAYMENT
                </button>
              </div>
            </div>
          )}

          {/* Past Due Status */}
          {subscription?.status === 'past_due' && !subscription?.payment_failed && (
            <div className="mb-6 p-4 border border-warning/50 bg-warning/10 text-warning text-sm font-theme-data">
              <div className="flex items-center justify-between">
                <div>
                  <span className="font-bold">PAYMENT PAST DUE</span>
                  <span className="ml-2">Your subscription payment is overdue.</span>
                </div>
                <button
                  onClick={handleManageBilling}
                  disabled={portalLoading}
                  className="px-3 py-1 bg-warning/20 hover:bg-warning/30 border border-warning/50 transition-colors disabled:opacity-50"
                >
                  RESOLVE NOW
                </button>
              </div>
            </div>
          )}

          {loading ? (
            <div className="text-center py-12 font-theme-data text-text-muted">
              Loading billing data...
            </div>
          ) : activeTab === 'overview' ? (
            <div className="grid gap-6 md:grid-cols-2">
              {/* Subscription Card */}
              <div className="border border-[var(--accent)]/30 bg-surface/30 p-6">
                <h2 className="text-lg font-theme-data text-[var(--acid-cyan)] mb-4">
                  CURRENT PLAN
                </h2>
                <div className="mb-4">
                  <div className="text-2xl font-theme-data text-[var(--accent)] uppercase">
                    {subscription?.tier || 'FREE'}
                    {isInTrial && (
                      <span className="ml-2 text-sm text-[var(--acid-cyan)]">(TRIAL)</span>
                    )}
                  </div>
                  <div className="text-sm font-theme-data text-text-muted">
                    Status: {isInTrial ? (
                      <span className="text-[var(--acid-cyan)]">Trialing</span>
                    ) : subscription?.status === 'past_due' ? (
                      <span className="text-warning">Past Due</span>
                    ) : subscription?.is_active ? (
                      <span className="text-[var(--accent)]">Active</span>
                    ) : (
                      <span className="text-warning">Inactive</span>
                    )}
                  </div>
                  {isInTrial && (
                    <div className="text-sm font-theme-data text-[var(--acid-cyan)] mt-1">
                      Trial ends: {new Date(subscription!.trial_end!).toLocaleDateString()}
                    </div>
                  )}
                  {subscription?.cancel_at_period_end && (
                    <div className="text-sm font-theme-data text-warning mt-1">
                      Cancels at period end
                    </div>
                  )}
                </div>

                <div className="space-y-2">
                  {subscription?.tier !== 'free' && (
                    <button
                      onClick={handleManageBilling}
                      disabled={portalLoading}
                      className="w-full py-2 font-theme-data text-sm border border-[var(--accent)]/50 text-[var(--accent)] hover:bg-[var(--accent)]/10 transition-colors disabled:opacity-50"
                    >
                      {portalLoading ? 'LOADING...' : 'MANAGE SUBSCRIPTION'}
                    </button>
                  )}
                  <Link
                    href="/pricing"
                    className="block w-full py-2 font-theme-data text-sm text-center border border-[var(--acid-cyan)]/50 text-[var(--acid-cyan)] hover:bg-[var(--acid-cyan)]/10 transition-colors"
                  >
                    VIEW PLANS
                  </Link>
                </div>
              </div>

              {/* Usage Card */}
              <div className="border border-[var(--accent)]/30 bg-surface/30 p-6">
                <h2 className="text-lg font-theme-data text-[var(--acid-cyan)] mb-4">
                  USAGE THIS MONTH
                </h2>

                <div className="mb-4">
                  <div className="flex justify-between text-sm font-theme-data mb-1">
                    <span>Debates</span>
                    <span>
                      {usage?.debates_used || 0} / {usage?.debates_limit || 10}
                    </span>
                  </div>
                  <div className="h-2 bg-surface border border-[var(--accent)]/20">
                    <div
                      className={`h-full transition-all ${
                        usagePercent >= 90
                          ? 'bg-warning'
                          : usagePercent >= 75
                          ? 'bg-[var(--acid-cyan)]'
                          : 'bg-[var(--accent)]'
                      }`}
                      style={{ width: `${usagePercent}%` }}
                    />
                  </div>
                  <div className="text-xs font-theme-data text-text-muted mt-1">
                    {usage?.debates_remaining || 0} remaining
                  </div>
                </div>

                {usage?.tokens_used ? (
                  <div className="text-sm font-theme-data text-text-muted">
                    <div>Tokens used: {usage.tokens_used.toLocaleString()}</div>
                    <div>Est. cost: ${usage.estimated_cost_usd.toFixed(2)}</div>
                  </div>
                ) : null}
              </div>

              {/* Usage Forecast Card */}
              {forecast && forecastProjection && (
                <div className="border border-[var(--accent)]/30 bg-surface/30 p-6">
                  <h2 className="text-lg font-theme-data text-[var(--acid-cyan)] mb-4">
                    USAGE FORECAST
                  </h2>
                  <div className="space-y-3 text-sm font-theme-data">
                    <div className="flex justify-between">
                      <span className="text-text-muted">Projected debates:</span>
                      <span className={forecast.will_hit_limit ? 'text-warning' : 'text-[var(--accent)]'}>
                        {forecastProjection.debates_end_of_cycle}
                      </span>
                    </div>
                    <div className="flex justify-between">
                      <span className="text-text-muted">Est. end-of-cycle cost:</span>
                      <span className="text-text">${forecastProjection.cost_end_of_cycle_usd.toFixed(2)}</span>
                    </div>
                    <div className="flex justify-between">
                      <span className="text-text-muted">Days remaining:</span>
                      <span className="text-text">{forecast.days_remaining}</span>
                    </div>
                    {forecast.will_hit_limit && (
                      <div className="mt-3 p-2 border border-warning/50 bg-warning/10 text-warning text-xs">
                        You may exceed your limit before the cycle ends.
                      </div>
                    )}
                  </div>
                </div>
              )}

              {/* Features Card */}
              {subscription?.limits && (
                <div className="border border-[var(--accent)]/30 bg-surface/30 p-6">
                  <h2 className="text-lg font-theme-data text-[var(--acid-cyan)] mb-4">
                    PLAN FEATURES
                  </h2>
                  <div className="grid grid-cols-2 gap-4 text-sm font-theme-data">
                    <div>
                      <div className="text-text-muted">Debates/Month</div>
                      <div className="text-[var(--accent)]">
                        {subscription.limits.debates_per_month >= 999999
                          ? 'Unlimited'
                          : subscription.limits.debates_per_month}
                      </div>
                    </div>
                    <div>
                      <div className="text-text-muted">Team Members</div>
                      <div className="text-[var(--accent)]">
                        {subscription.limits.users_per_org >= 999999
                          ? 'Unlimited'
                          : subscription.limits.users_per_org}
                      </div>
                    </div>
                    <div>
                      <div className="text-text-muted">API Access</div>
                      <div className={subscription.limits.api_access ? 'text-[var(--accent)]' : 'text-text-muted'}>
                        {subscription.limits.api_access ? 'Enabled' : 'Disabled'}
                      </div>
                    </div>
                  </div>
                </div>
              )}
            </div>
          ) : (
            /* Invoices Tab */
            <div className="border border-[var(--accent)]/30 bg-surface/30 p-6">
              <h2 className="text-lg font-theme-data text-[var(--acid-cyan)] mb-4">
                INVOICE HISTORY
              </h2>
              {invoices.length === 0 ? (
                <div className="text-center py-8 text-text-muted font-theme-data">
                  No invoices found
                </div>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-sm font-theme-data">
                    <thead>
                      <tr className="border-b border-[var(--accent)]/20">
                        <th className="text-left py-2 text-text-muted">Invoice</th>
                        <th className="text-left py-2 text-text-muted">Date</th>
                        <th className="text-left py-2 text-text-muted">Status</th>
                        <th className="text-right py-2 text-text-muted">Amount</th>
                        <th className="text-right py-2 text-text-muted">Actions</th>
                      </tr>
                    </thead>
                    <tbody>
                      {invoices.map((invoice) => (
                        <tr key={invoice.id} className="border-b border-[var(--accent)]/10">
                          <td className="py-3 text-text">{invoice.number || invoice.id.slice(0, 12)}</td>
                          <td className="py-3 text-text-muted">
                            {new Date(invoice.created).toLocaleDateString()}
                          </td>
                          <td className="py-3">
                            <span
                              className={`px-2 py-0.5 text-xs rounded ${
                                invoice.status === 'paid'
                                  ? 'bg-[var(--accent)]/20 text-[var(--accent)]'
                                  : invoice.status === 'open'
                                  ? 'bg-[var(--acid-cyan)]/20 text-[var(--acid-cyan)]'
                                  : 'bg-warning/20 text-warning'
                              }`}
                            >
                              {invoice.status.toUpperCase()}
                            </span>
                          </td>
                          <td className="py-3 text-right text-text">
                            ${invoice.amount_paid.toFixed(2)} {invoice.currency}
                          </td>
                          <td className="py-3 text-right">
                            <div className="flex gap-2 justify-end">
                              {invoice.hosted_invoice_url && (
                                <a
                                  href={invoice.hosted_invoice_url}
                                  target="_blank"
                                  rel="noopener noreferrer"
                                  className="text-[var(--acid-cyan)] hover:text-[var(--accent)] text-xs"
                                >
                                  [VIEW]
                                </a>
                              )}
                              {invoice.invoice_pdf && (
                                <a
                                  href={invoice.invoice_pdf}
                                  target="_blank"
                                  rel="noopener noreferrer"
                                  className="text-[var(--acid-cyan)] hover:text-[var(--accent)] text-xs"
                                >
                                  [PDF]
                                </a>
                              )}
                            </div>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}
          </div>
        </PanelErrorBoundary>
      </main>
    </ProtectedRoute>
  );
}
