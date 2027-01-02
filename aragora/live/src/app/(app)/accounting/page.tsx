'use client';

import { Suspense, useState } from 'react';
import { Scanlines, CRTVignette } from '@/components/MatrixRain';
import { PanelErrorBoundary } from '@/components/PanelErrorBoundary';
import { QBODashboard } from '@/components/accounting/QBODashboard';
import { BankConnectionCard } from '@/components/accounting/BankConnectionCard';
import { ReconciliationProgress } from '@/components/accounting/ReconciliationProgress';
import { DiscrepancyQueue } from '@/components/accounting/DiscrepancyQueue';
import { PayrollStatusPanel } from '@/components/accounting/PayrollStatusPanel';

type AccountingTab = 'overview' | 'banking' | 'reconciliation' | 'payroll';

function LoadingFallback() {
  return (
    <div className="animate-pulse space-y-4">
      <div className="h-8 bg-[var(--surface)] rounded w-1/3" />
      <div className="grid grid-cols-4 gap-4">
        <div className="h-24 bg-[var(--surface)] rounded" />
        <div className="h-24 bg-[var(--surface)] rounded" />
        <div className="h-24 bg-[var(--surface)] rounded" />
        <div className="h-24 bg-[var(--surface)] rounded" />
      </div>
      <div className="h-64 bg-[var(--surface)] rounded" />
    </div>
  );
}

export default function AccountingPage() {
  const [activeTab, setActiveTab] = useState<AccountingTab>('overview');

  const tabs: Array<{ id: AccountingTab; label: string; icon: string }> = [
    { id: 'overview', label: 'QuickBooks', icon: '📊' },
    { id: 'banking', label: 'Banking', icon: '🏦' },
    { id: 'reconciliation', label: 'Reconciliation', icon: '🔄' },
    { id: 'payroll', label: 'Payroll', icon: '💰' },
  ];

  return (
    <div className="min-h-screen bg-background">
      <Scanlines />
      <CRTVignette />

      <div className="container mx-auto px-4 py-6 max-w-7xl">
        {/* Page Header */}
        <div className="flex items-center justify-between mb-6">
          <h1 className="text-xl font-theme-data text-[var(--acid-green)]">
            {'>'} ACCOUNTING
          </h1>
        </div>

        {/* Tab Navigation */}
        <div className="flex border-b border-[var(--border)] mb-6">
          {tabs.map(tab => (
            <button
              key={tab.id}
              onClick={() => setActiveTab(tab.id)}
              className={`px-4 py-3 text-sm font-theme-data transition-colors flex items-center gap-2 ${
                activeTab === tab.id
                  ? 'text-[var(--acid-green)] border-b-2 border-[var(--acid-green)] -mb-px'
                  : 'text-[var(--text-muted)] hover:text-[var(--text)]'
              }`}
            >
              <span>{tab.icon}</span>
              {tab.label}
            </button>
          ))}
        </div>

        {/* Tab Content */}
        <Suspense fallback={<LoadingFallback />}>
          {activeTab === 'overview' && (
            <PanelErrorBoundary panelName="QuickBooks Dashboard">
              <QBODashboard />
            </PanelErrorBoundary>
          )}

          {activeTab === 'banking' && (
            <PanelErrorBoundary panelName="Bank Connection">
              <BankConnectionCard />
            </PanelErrorBoundary>
          )}

          {activeTab === 'reconciliation' && (
            <div className="space-y-6">
              <PanelErrorBoundary panelName="Reconciliation Progress">
                <ReconciliationProgress />
              </PanelErrorBoundary>

              <PanelErrorBoundary panelName="Discrepancy Queue">
                <DiscrepancyQueue />
              </PanelErrorBoundary>
            </div>
          )}

          {activeTab === 'payroll' && (
            <PanelErrorBoundary panelName="Payroll Status">
              <PayrollStatusPanel />
            </PanelErrorBoundary>
          )}
        </Suspense>
      </div>
    </div>
  );
}
