import { act, fireEvent, render, screen } from '@testing-library/react';
import { SWRConfig } from 'swr';

import CodebaseAuditPage from '../page';

jest.mock('@/components/BackendSelector', () => ({
  useBackend: () => ({ config: { api: 'http://backend.test' } }),
}));
let mockAuth: { tokens: { access_token: string } | null };
jest.mock('@/context/AuthContext', () => ({ useAuth: () => mockAuth }));

// Shortened from what the server's own audit code produced for a small example project.
const scan = {
  id: 'scan_6ef10d491117',
  scan_type: 'comprehensive',
  status: 'completed',
  started_at: '2027-01-02T08:53:10.308880+00:00',
  files_scanned: 0,
  findings_count: 16,
  duration_seconds: 0.023395,
};
const finding = {
  id: 'sast_8a410a242c09',
  scan_type: 'sast',
  severity: 'critical',
  title: 'Potential SQL injection via f-string',
  description: 'User input in a query',
  file_path: 'app.py',
  code_snippet: 'return db.execute(f"SELECT {u}")',
  remediation: 'Use parameterized queries or an ORM.',
  status: 'open',
};
const noFindings = { critical: 0, high: 0, medium: 0, low: 0, info: 0 };
const dashboard = {
  summary: {
    total_findings: 16,
    severity_counts: { ...noFindings, critical: 2, high: 4, medium: 3, low: 7 },
    type_counts: { sast: 5, bugs: 10, secrets: 1, dependencies: 0 },
  },
  recent_scans: [scan],
};
const metrics = {
  total_lines: 35,
  files_analyzed: 2,
  average_complexity: 2.8,
  maintainability_index: 68.1,
  hotspots: [{ file_path: 'app.py', complexity: 12, lines_of_code: 20 }],
};

type Reply = { status?: number; data?: unknown } | 'offline';
let replies: Record<string, Reply>;
const fetchMock = jest.fn(async (url: string, init?: RequestInit) => {
  const path = url.replace('http://backend.test/api/v1/codebase/', '').split('?')[0];
  const reply = replies[`${init?.method ?? 'GET'} ${path}`] ?? { status: 500 };
  if (reply === 'offline') throw new TypeError('Failed to fetch');
  const { status = 200, data } = reply;
  return { ok: status < 400, status, json: async () => ({ success: true, data }) };
});

const press = (name: string) =>
  act(async () => void fireEvent.click(screen.getByRole('button', { name })));

async function open(tab: 'dashboard' | 'findings' | 'scans' | 'metrics') {
  await act(async () => {
    render(
      <SWRConfig value={{ provider: () => new Map(), dedupingInterval: 0 }}>
        <CodebaseAuditPage />
      </SWRConfig>
    );
  });
  if (tab !== 'dashboard') await press(tab);
}
const figure = (label: string) =>
  screen.getAllByText(label).find((element) => element.tagName === 'DIV')?.parentElement;

beforeEach(() => {
  replies = {};
  mockAuth = { tokens: { access_token: 'token-123' } };
  fetchMock.mockClear();
  global.fetch = fetchMock as unknown as typeof fetch;
});

describe('codebase audit without an answer', () => {
  const failures: Array<[string, Reply, RegExp]> = [
    ['the server is offline', 'offline', /Couldn't reach the server/],
    ['the server answers 500', { status: 500 }, /couldn't answer this request/],
    ['the server refuses the request', { status: 401 }, /didn't accept your sign-in/],
    ['the answer is empty', { data: {} }, /didn't include this/],
  ];
  const tabs = [
    ['dashboard', 'GET dashboard', /Total Findings|Open Findings|^\d+$|\d+ findings/],
    ['findings', 'GET findings', /SQL Injection|Hardcoded|no findings|No findings/],
    ['scans', 'GET scans', /No scans found|\d+ findings/],
    ['metrics', 'POST metrics', /^[\d,.]+$|Languages|orchestrator/],
  ] as const;
  const cases = tabs.flatMap(([tab, ...expected]) =>
    failures.map(([name, ...answer]) => [tab, name, ...expected, ...answer] as const)
  );

  it.each(cases)(
    'shows nothing invented on the %s tab when %s',
    async (tab, _name, address, invented, reply, reason) => {
      replies[address] = reply;
      await open(tab);
      expect(screen.getByText('Not available.').parentElement).toHaveTextContent(reason);
      expect(screen.queryByText(invented)).not.toBeInTheDocument();
    }
  );

  it('asks a person to sign in only when they are not signed in', async () => {
    mockAuth = { tokens: null };
    replies['GET dashboard'] = { status: 401 };
    await open('dashboard');
    expect(screen.getByText(/Sign in to see this/)).toBeInTheDocument();
  });

  it('still offers a new scan, and says when it failed', async () => {
    await open('dashboard');
    await press('Start Scan');
    expect(screen.getByText('Failed to start scan')).toBeInTheDocument();
  });
});

describe('codebase audit with the answers the server makes', () => {
  it('shows the open findings that the server counted', async () => {
    replies['GET dashboard'] = { data: dashboard };
    await open('dashboard');
    expect(figure('Open Findings')).toHaveTextContent('16');
    expect(screen.getByText(/doesn't say when one of its scanners failed/)).toBeInTheDocument();
    expect(figure('High')).toHaveTextContent('4');
    expect(figure('Bugs')).toHaveTextContent('10');
    expect(screen.queryByText(/0 files/)).not.toBeInTheDocument();
  });

  it('does not show zero findings before a scan has looked for any', async () => {
    const types = { sast: 0, bugs: 0, secrets: 0, dependencies: 0 };
    const summary = { total_findings: 0, severity_counts: noFindings, type_counts: types };
    const measured = { ...scan, scan_type: 'metrics', findings_count: 0 };
    replies['GET dashboard'] = { data: { summary, recent_scans: [measured] } };
    await open('dashboard');
    expect(screen.getByText('No recent scan has looked for findings.')).toBeInTheDocument();
    expect(screen.queryByText('Critical')).not.toBeInTheDocument();
  });

  it('shows a finding with its remedy, and offers no issue that is never created', async () => {
    replies['GET findings'] = { data: { findings: [finding], total: 30 } };
    await open('findings');
    expect(fetchMock.mock.calls.at(-1)?.[0]).toMatch(/findings\?status=open$/);
    expect(screen.getByText(/The first 1 of 30 findings/)).toBeInTheDocument();
    fireEvent.click(screen.getByText(finding.title));
    expect(screen.getByText(finding.remediation)).toBeInTheDocument();
    expect(screen.getByText(finding.code_snippet)).toBeInTheDocument();
    expect(screen.queryByText('Create Issue')).not.toBeInTheDocument();
  });

  it('does not show the code line of a secret', async () => {
    const secret = { ...finding, scan_type: 'secrets', title: 'Hardcoded secret' };
    replies['GET findings'] = { data: { findings: [secret], total: 1 } };
    await open('findings');
    fireEvent.click(screen.getByText(secret.title));
    expect(screen.getByText(finding.remediation)).toBeInTheDocument();
    expect(screen.queryByText(finding.code_snippet)).not.toBeInTheDocument();
  });

  it('sends a decision that the server accepts', async () => {
    replies['GET findings'] = { data: { findings: [finding], total: 1 } };
    replies[`POST findings/${finding.id}/dismiss`] = { data: { status: 'dismissed' } };
    await open('findings');
    fireEvent.click(screen.getByText(finding.title));
    await press('Accept Risk');
    const sent = fetchMock.mock.calls.find(([url]) => url.endsWith('/dismiss'));
    expect(JSON.parse(sent?.[1]?.body as string)).toMatchObject({ status: 'accepted_risk' });
  });

  it('lists the scans without a file count, which the server never fills in', async () => {
    replies['GET scans'] = { data: { scans: [scan], total: 1 } };
    await open('scans');
    expect(screen.getByText('16 findings')).toBeInTheDocument();
    expect(screen.queryByText(/files scanned/)).not.toBeInTheDocument();
  });

  it('shows the measurements', async () => {
    replies['POST metrics'] = { data: { metrics } };
    await open('metrics');
    expect(figure('Files Analyzed')).toHaveTextContent('2');
    expect(screen.getByText('20 lines')).toBeInTheDocument();
  });
});
