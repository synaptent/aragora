'use client';

import { useState } from 'react';
import { unavailableReason } from '@/components/shared/ServerValue';
import { TransactionList } from './TransactionList';
import { AccountingUnavailable, useAccountingData } from './accountingData';

type DashboardTab = 'overview' | 'transactions' | 'customers' | 'reports';

interface CompanyInfo {
  name: string;
  legalName?: string;
  country?: string;
  email?: string;
}

interface DashboardStats {
  receivables: number;
  openInvoices: number;
  overdueInvoices: number;
}

interface Customer {
  id: string;
  displayName: string;
  companyName?: string;
  email?: string;
  balance: number;
  active: boolean;
}

interface Transaction {
  id: string;
  type: string;
  docNumber?: string;
  txnDate?: string;
  dueDate?: string;
  totalAmount: number;
  balance: number;
  customerName?: string;
  vendorName?: string;
  status: string;
}

interface AccountingStatus {
  connected?: boolean;
  company?: CompanyInfo;
  stats?: DashboardStats;
  customers?: Customer[];
  transactions?: Transaction[];
}

const REFRESH_INTERVAL_MS = 300000;

/** A server without a QuickBooks connection can answer as this connected company, without saying that it's an example. */
const SERVER_EXAMPLE_COMPANY = 'Demo Company LLC';

export function QBODashboard() {
  const { data, loading, unavailable, reload } = useAccountingData<AccountingStatus>(
    '/api/accounting/status',
    REFRESH_INTERVAL_MS,
  );

  const handleConnect = () => {
    // In production, this would redirect to OAuth flow
    window.open('/api/accounting/connect', '_blank');
  };

  if (unavailable) return <AccountingUnavailable title="QuickBooks" reason={unavailable} />;

  if (loading) {
    return (
      <div className="animate-pulse space-y-6">
        <div className="h-8 bg-[var(--surface)] rounded w-1/3" />
        <div className="grid grid-cols-4 gap-4">
          {[1, 2, 3, 4].map(i => (
            <div key={i} className="h-24 bg-[var(--surface)] rounded" />
          ))}
        </div>
      </div>
    );
  }

  if (typeof data?.connected !== 'boolean' || (data.connected && !data.stats)) {
    return <AccountingUnavailable title="QuickBooks" reason={unavailableReason(null)} />;
  }

  if (data.company?.legalName === SERVER_EXAMPLE_COMPANY) {
    return <AccountingUnavailable title="QuickBooks" reason="The server only has its built-in example company." />;
  }

  if (!data.connected) {
    return (
      <div className="bg-[var(--surface)] border border-[var(--border)] rounded p-8 text-center">
        <div className="text-4xl mb-4">📊</div>
        <h2 className="text-xl font-theme-data text-[var(--acid-green)] mb-2">
          Connect QuickBooks Online
        </h2>
        <p className="text-[var(--text-muted)] mb-6 max-w-md mx-auto">
          Connect your QuickBooks Online account to see your invoices and customers here.
        </p>
        <button
          onClick={handleConnect}
          className="px-6 py-3 bg-[#2CA01C] text-white font-theme-data rounded hover:bg-[#238A17] transition-colors"
        >
          Connect to QuickBooks
        </button>
        <p className="text-xs text-[var(--text-muted)] mt-4">
          Secure OAuth 2.0 connection • Read-only access available
        </p>
      </div>
    );
  }

  return <ConnectedDashboard status={data} onSync={reload} />;
}

function ConnectedDashboard({ status, onSync }: { status: AccountingStatus; onSync: () => void }) {
  const [activeTab, setActiveTab] = useState<DashboardTab>('overview');
  const { company, stats, customers = [], transactions = [] } = status;

  const tabs: Array<{ id: DashboardTab; label: string }> = [
    { id: 'overview', label: 'Overview' },
    { id: 'transactions', label: 'Transactions' },
    { id: 'customers', label: 'Customers' },
    { id: 'reports', label: 'Reports' },
  ];

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-xl font-theme-data text-[var(--acid-green)]">
            {'>'} QUICKBOOKS
          </h1>
          {company && (
            <p className="text-sm text-[var(--text-muted)] mt-1">
              Connected to <span className="text-[var(--acid-cyan)]">{company.name}</span>
            </p>
          )}
        </div>
        <div className="flex items-center gap-3">
          <span className="flex items-center gap-2 text-xs text-green-400">
            <span className="w-2 h-2 bg-green-400 rounded-full" />
            Connected
          </span>
          <button
            onClick={onSync}
            className="px-3 py-2 text-sm font-theme-data text-[var(--text-muted)] hover:text-[var(--text)] border border-[var(--border)] rounded hover:border-[var(--acid-green)]/30 transition-colors"
          >
            Sync
          </button>
        </div>
      </div>

      {/* Tabs */}
      <div className="flex border-b border-[var(--border)]">
        {tabs.map(tab => (
          <button
            key={tab.id}
            onClick={() => setActiveTab(tab.id)}
            className={`px-4 py-2 text-sm font-theme-data transition-colors relative ${
              activeTab === tab.id
                ? 'text-[var(--acid-green)] border-b-2 border-[var(--acid-green)]'
                : 'text-[var(--text-muted)] hover:text-[var(--text)]'
            }`}
          >
            {tab.label}
          </button>
        ))}
      </div>

      {/* Overview Tab */}
      {activeTab === 'overview' && stats && (
        <div className="space-y-6">
          {/* Stats Grid */}
          <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
            <StatCard
              label="Receivables"
              value={`$${stats.receivables.toLocaleString()}`}
              color="text-[var(--acid-green)]"
            />
            <StatCard label="Open Invoices" value={String(stats.openInvoices)} color="text-[var(--acid-cyan)]" />
            <StatCard label="Overdue Invoices" value={String(stats.overdueInvoices)} color="text-red-400" />
          </div>

          {/* Alerts */}
          {stats.overdueInvoices > 0 && (
            <div className="bg-red-500/10 border border-red-500/30 rounded p-4">
              <div className="flex items-center gap-3">
                <span className="text-2xl">⚠️</span>
                <div>
                  <h3 className="text-sm font-theme-data text-red-400">Overdue Invoices</h3>
                  <p className="text-xs text-[var(--text-muted)]">
                    You have {stats.overdueInvoices} overdue invoice{stats.overdueInvoices !== 1 ? 's' : ''} requiring attention.
                  </p>
                </div>
                <button className="ml-auto px-3 py-1 text-xs font-theme-data border border-red-500/30 text-red-400 rounded hover:bg-red-500/10 transition-colors">
                  View Overdue
                </button>
              </div>
            </div>
          )}

          {/* Recent Activity */}
          <div className="bg-[var(--surface)] border border-[var(--border)] rounded p-4">
            <h3 className="text-sm font-theme-data text-[var(--acid-green)] mb-4">
              {'>'} RECENT ACTIVITY
            </h3>
            <div className="space-y-3">
              {transactions.slice(0, 5).map(txn => (
                <div
                  key={txn.id}
                  className="flex items-center justify-between p-3 bg-[var(--bg)] rounded"
                >
                  <div className="flex items-center gap-3">
                    <span className={`w-2 h-2 rounded-full ${
                      txn.status === 'Paid' ? 'bg-green-400' :
                      txn.status === 'Overdue' ? 'bg-red-400' : 'bg-yellow-400'
                    }`} />
                    <div>
                      <div className="text-sm font-theme-data">
                        {txn.docNumber || txn.type}
                      </div>
                      <div className="text-xs text-[var(--text-muted)]">
                        {txn.customerName || txn.vendorName}
                      </div>
                    </div>
                  </div>
                  <div className="text-right">
                    <div className={`text-sm font-theme-data ${
                      txn.type === 'Invoice' ? 'text-[var(--acid-green)]' : 'text-red-400'
                    }`}>
                      {txn.type === 'Invoice' ? '+' : '-'}${txn.totalAmount.toLocaleString()}
                    </div>
                    <div className="text-xs text-[var(--text-muted)]">{txn.txnDate}</div>
                  </div>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}

      {/* Transactions Tab */}
      {activeTab === 'transactions' && (
        <TransactionList transactions={transactions} />
      )}

      {/* Customers Tab */}
      {activeTab === 'customers' && (
        <div className="bg-[var(--surface)] border border-[var(--border)] rounded overflow-hidden">
          <div className="p-4 border-b border-[var(--border)]">
            <h3 className="text-sm font-theme-data text-[var(--acid-green)]">
              {'>'} CUSTOMERS ({customers.length})
            </h3>
          </div>
          <div className="divide-y divide-[var(--border)]">
            {customers.map(customer => (
              <div
                key={customer.id}
                className="p-4 flex items-center justify-between hover:bg-[var(--bg)] transition-colors"
              >
                <div>
                  <div className="font-theme-data text-sm">{customer.displayName}</div>
                  <div className="text-xs text-[var(--text-muted)]">
                    {customer.email || 'No email'}
                  </div>
                </div>
                <div className="text-right">
                  <div className={`font-theme-data ${customer.balance > 0 ? 'text-[var(--acid-green)]' : 'text-[var(--text-muted)]'}`}>
                    ${customer.balance.toLocaleString()}
                  </div>
                  <div className="text-xs text-[var(--text-muted)]">Balance</div>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Reports Tab */}
      {activeTab === 'reports' && (
        <div className="bg-[var(--surface)] border border-[var(--border)] rounded p-8 text-center">
          <h3 className="text-sm font-theme-data text-[var(--acid-green)] mb-2">Reports aren&apos;t available</h3>
          <p className="text-xs text-[var(--text-muted)]">
            Aragora can&apos;t create financial reports here yet. You can run them in QuickBooks.
          </p>
        </div>
      )}
    </div>
  );
}

interface StatCardProps {
  label: string;
  value: string;
  color: string;
}

function StatCard({ label, value, color }: StatCardProps) {
  return (
    <div className="bg-[var(--surface)] border border-[var(--border)] rounded p-4">
      <div className={`text-2xl font-theme-data font-bold ${color}`}>{value}</div>
      <div className="text-xs text-[var(--text-muted)] mt-1">{label}</div>
    </div>
  );
}

export default QBODashboard;
