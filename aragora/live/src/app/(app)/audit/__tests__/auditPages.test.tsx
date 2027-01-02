import { act, fireEvent, render, screen } from '@testing-library/react';
import { SWRConfig } from 'swr';
import type { ReactNode } from 'react';

import AuditDashboardPage from '../page';
import NewAuditPage from '../new/page';
import AuditTemplatesPage from '../templates/page';

const mockPush = jest.fn();
let mockSearch = new URLSearchParams();

jest.mock('next/navigation', () => ({
  useRouter: () => ({ push: mockPush }),
  useSearchParams: () => mockSearch,
}));
jest.mock('@/components/BackendSelector', () => ({
  BackendSelector: () => null,
  useBackend: () => ({ config: { api: 'http://backend.test' } }),
}));
jest.mock('@/context/AuthContext', () => ({
  useAuth: () => ({ tokens: { access_token: 'token-123' } }),
}));
jest.mock('@/components/MatrixRain', () => ({ Scanlines: () => null, CRTVignette: () => null }));
jest.mock('@/components/AsciiBanner', () => ({ AsciiBannerCompact: () => null }));
jest.mock('@/components/ThemeToggle', () => ({ ThemeToggle: () => null }));

/** An audit as the server lists it: without a name, a model or counts. */
const listed = {
  id: 'audit-0001-listed',
  status: 'completed',
  document_ids: ['doc-1'],
  audit_types: ['security'],
  created_at: '2026-12-01T10:00:00Z',
  started_at: null,
  progress: { total_documents: 1, processed_documents: 1, findings_count: 0 },
};
const counted = {
  ...listed,
  id: 'audit-0002-counted',
  name: 'Contract review',
  findings_count: 3,
  findings_by_severity: { high: 3 },
};
type Reply = { status?: number; body?: unknown } | 'offline';
let replies: Record<string, Reply>;
const fetchMock = jest.fn(async (url: string, init?: RequestInit) => {
  const key = `${init?.method ?? 'GET'} ${url.replace('http://backend.test/api/', '')}`;
  const reply = replies[key] ?? { status: 500 };
  if (reply === 'offline') throw new TypeError('Failed to fetch');
  const { status = 200, body = {} } = reply;
  return { ok: status < 400, status, json: async () => body };
});

async function open(page: ReactNode) {
  await act(async () => {
    render(<SWRConfig value={{ provider: () => new Map(), dedupingInterval: 0 }}>{page}</SWRConfig>);
  });
}
const press = (name: RegExp) =>
  act(async () => {
    fireEvent.click(screen.getByRole('button', { name }));
  });
const card = (label: string) => screen.getByText(label).parentElement as HTMLElement;

const failures: Array<[string, Reply, RegExp]> = [
  ['the server is offline', 'offline', /Couldn't reach the server/],
  ['the server answers 500', { status: 500 }, /couldn't answer this request/],
  ['the sign-in is missing', { status: 401 }, /Sign in to see this/],
  ['the address is unknown', { status: 404 }, /doesn't provide this/],
  ['the answer has no list', { body: {} }, /didn't include this/],
];

beforeEach(() => {
  replies = {};
  mockSearch = new URLSearchParams();
  mockPush.mockClear();
  fetchMock.mockClear();
  global.fetch = fetchMock as unknown as typeof fetch;
});

describe('audit dashboard', () => {
  it.each(failures)('shows no audits and no figures when %s', async (_name, reply, reason) => {
    replies['GET audit/sessions'] = reply;
    await open(<AuditDashboardPage />);
    expect(screen.getByRole('alert')).toHaveTextContent(reason);
    expect(screen.queryByText('TOTAL AUDITS')).not.toBeInTheDocument();
    expect(screen.queryByText(/HIPAA|Q4 Security|No audit sessions yet/)).not.toBeInTheDocument();
  });

  it('says that there are no audits when the server says so', async () => {
    replies['GET audit/sessions'] = { body: { sessions: [], total: 0 } };
    await open(<AuditDashboardPage />);
    expect(screen.getByText('No audit sessions yet')).toBeInTheDocument();
    expect(card('CRITICAL')).toHaveTextContent('No finished audits');
    expect(screen.queryByText('All clear')).not.toBeInTheDocument();
  });

  it('does not count findings that the server left out', async () => {
    replies['GET audit/sessions'] = { body: { sessions: [listed, counted], total: 60 } };
    await open(<AuditDashboardPage />);
    expect(card('CRITICAL')).toHaveTextContent("Not in the server's answer");
    expect(card('TOTAL FINDINGS')).toHaveTextContent("Not in the server's answer");
    expect(card('TOTAL AUDITS')).toHaveTextContent('60');
    expect(screen.getByText(/cover the latest 2 audits/)).toBeInTheDocument();
  });

  it('shows the figures the server sent', async () => {
    replies['GET audit/sessions'] = { body: { sessions: [counted], total: 1 } };
    await open(<AuditDashboardPage />);
    expect(screen.getByText('Contract review')).toBeInTheDocument();
    expect(card('TOTAL FINDINGS')).toHaveTextContent('3');
    expect(card('CRITICAL')).toHaveTextContent('None found');
  });
});

describe('new audit', () => {
  const documents = { body: { documents: [{ id: 'doc-1', filename: 'notes.txt', word_count: 600 }] } };

  it.each(failures)('does not say that there are no documents when %s', async (_name, reply, reason) => {
    replies['GET documents'] = reply;
    await open(<NewAuditPage />);
    expect(screen.getByRole('alert')).toHaveTextContent(reason);
    expect(screen.queryByText(/No processed documents/)).not.toBeInTheDocument();
  });

  it('offers the documents as the server lists them', async () => {
    replies['GET documents'] = documents;
    await open(<NewAuditPage />);
    expect(screen.getByText('notes.txt')).toBeInTheDocument();
    expect(screen.queryByText(/NaN|undefined/)).not.toBeInTheDocument();
  });

  it('says when the audit was created but did not start', async () => {
    mockSearch = new URLSearchParams({ documents: 'doc-1' });
    replies['GET documents'] = documents;
    replies['POST audit/sessions'] = { status: 201, body: listed };
    await open(<NewAuditPage />);
    await press(/start audit/i);
    expect(screen.getByRole('alert')).toHaveTextContent(/created, but it did not start/);
    expect(screen.getByRole('link', { name: 'Open it' })).toHaveAttribute('href', `/audit/view?id=${listed.id}`);
    expect(screen.getByRole('button', { name: /start audit/i })).toBeDisabled();
    expect(mockPush).not.toHaveBeenCalled();
  });
});

describe('audit templates', () => {
  it.each(failures)('does not say that there are no presets when %s', async (_name, reply, reason) => {
    replies['GET audit/presets'] = reply;
    replies['GET audit/types'] = reply;
    await open(<AuditTemplatesPage />);
    for (const notice of screen.getAllByRole('alert')) expect(notice).toHaveTextContent(reason);
    expect(screen.getAllByRole('alert')).toHaveLength(2);
    expect(screen.queryByText('NO PRESETS AVAILABLE')).not.toBeInTheDocument();
  });
});
