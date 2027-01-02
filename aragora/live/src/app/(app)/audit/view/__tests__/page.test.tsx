import { act, fireEvent, render, screen } from '@testing-library/react';
import { SWRConfig } from 'swr';
import type { ReactNode } from 'react';

import AuditViewPage from '../page';

const mockPush = jest.fn();
let mockSearch: URLSearchParams;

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
const finding = {
  id: 'f-1',
  document_id: 'doc-1',
  category: 'secrets',
  severity: 'high',
  confidence: 0.9,
  title: 'Key in a document',
  description: 'A key is written in the text.',
  evidence_text: '',
  evidence_location: '',
  found_by: 'agent',
  confirmed_by: [],
  disputed_by: [],
  status: 'open',
  created_at: '2026-12-01T10:00:00Z',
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
beforeEach(() => {
  replies = {};
  mockPush.mockClear();
  fetchMock.mockClear();
  global.fetch = fetchMock as unknown as typeof fetch;
  global.EventSource = class {
    close() {}
  } as unknown as typeof EventSource;
  window.confirm = () => true;
});

describe('audit detail', () => {
  const session = `audit/sessions/${listed.id}`;
  beforeEach(() => {
    mockSearch = new URLSearchParams({ id: listed.id });
    replies[`GET ${session}`] = { body: listed };
    replies[`GET ${session}/findings`] = { body: { findings: [finding], total: 250 } };
  });

  it('tells an unknown audit from a server that cannot answer', async () => {
    replies[`GET ${session}`] = { status: 500 };
    await open(<AuditViewPage />);
    expect(screen.getByRole('alert')).toHaveTextContent(/couldn't answer this request/);
    expect(screen.queryByText('Session not found')).not.toBeInTheDocument();
  });

  it('does not say that nothing was found when the findings are missing', async () => {
    replies[`GET ${session}/findings`] = { status: 500 };
    await open(<AuditViewPage />);
    expect(screen.getByRole('alert')).toHaveTextContent(/Not available/);
    expect(screen.queryByText(/No findings detected|0 findings/)).not.toBeInTheDocument();
  });

  it.each([
    ['completed', 'No findings detected'],
    ['failed', "No findings. This audit didn't finish."],
    ['paused', "No findings so far. This audit hasn't finished."],
  ])('explains an empty list for a %s audit', async (status, text) => {
    replies[`GET ${session}`] = { body: { ...listed, status } };
    replies[`GET ${session}/findings`] = { body: { findings: [], total: 0 } };
    await open(<AuditViewPage />);
    expect(screen.getByText(text)).toBeInTheDocument();
  });

  it('says when the server has more findings than it sent', async () => {
    await open(<AuditViewPage />);
    expect(screen.getByText('Key in a document')).toBeInTheDocument();
    expect(screen.getByText(/first 1 of 250/)).toBeInTheDocument();
  });

  it('shows no percentage when the server sent none', async () => {
    replies[`GET ${session}`] = { body: { ...listed, status: 'paused' } };
    await open(<AuditViewPage />);
    expect(screen.getByText('PAUSED')).toBeInTheDocument();
    expect(screen.queryByText(/NaN/)).not.toBeInTheDocument();
  });

  it('stays on the page and says so when the server refuses to cancel', async () => {
    replies[`GET ${session}`] = { body: { ...listed, status: 'paused' } };
    replies[`DELETE ${session}`] = { status: 403 };
    await open(<AuditViewPage />);
    await press(/cancel/i);
    expect(screen.getByRole('alert')).toHaveTextContent(/was not cancelled\. The server refused/);
    expect(mockPush).not.toHaveBeenCalled();
  });
});
