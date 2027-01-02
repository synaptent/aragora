import { act, fireEvent, render, screen } from '@testing-library/react';
import { SecurityScanWizard } from '../SecurityScanWizard';

const finding = {
  id: 'SEC-9',
  title: 'Weak hash',
  description: 'MD5 is used for passwords',
  category: 'weak_crypto',
  severity: 'medium',
  confidence: 0.9,
  file_path: 'app.py',
  line_number: 4,
};

const completed = {
  scan_id: 'qscan_abcdef12',
  status: 'completed',
  repository: '/srv/sample',
  files_scanned: 3,
  lines_scanned: 41,
  risk_score: 9,
  summary: { critical: 0, high: 0, medium: 1, low: 0, info: 0 },
  findings: [finding],
};

const counts = { critical_count: 0, high_count: 0, medium_count: 0, low_count: 0 };

const fullScan = {
  scan_id: 'scan_1',
  repository: '/srv/sample',
  status: 'completed',
  error: null,
  dependencies: [
    {
      name: 'left-pad',
      version: '1.0.0',
      file_path: 'package-lock.json',
      vulnerabilities: [
        { id: 'GHSA-1', title: 'Slow input', description: 'A', severity: 'high', recommended_version: '1.0.1' },
        { id: 'GHSA-2', title: 'Odd input', description: 'B', severity: 'unknown', recommended_version: null },
      ],
    },
    { name: 'other', version: '2.0.0', file_path: 'package-lock.json', vulnerabilities: [] },
  ],
  vulnerabilities: [],
  summary: { total_dependencies: 2, vulnerable_dependencies: 1, ...counts, high_count: 1 },
};

const secret = {
  id: 'ab12',
  secret_type: 'github_token',
  file_path: 'deploy.env',
  line_number: 7,
  matched_text: 'gh**********xy',
  context_line: 'TOKEN=gh**********xy OTHER=in-the-clear',
  severity: 'critical',
  confidence: 0.95,
  commit_sha: null,
  is_in_history: false,
  remediation: 'Revoke the token',
};

const secretsScan = {
  scan_id: 'secrets_1',
  repository: 'sample',
  status: 'completed',
  files_scanned: 12,
  secrets: [secret, { ...secret, commit_sha: '0123456789', is_in_history: true }],
  summary: { total_secrets: 2, ...counts, critical_count: 2 },
};

const none = { critical: 0, high: 0, medium: 0, low: 0, info: 0 };

const answer = (body: unknown, status = 200) => ({
  ok: status < 400,
  status,
  json: async () => body,
});

const fetchMock = jest.fn();
const scrollIntoView = jest.fn();

async function startScan(type?: RegExp) {
  render(<SecurityScanWizard />);
  if (type) fireEvent.click(screen.getByRole('button', { name: type }));
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: /start scan/i }));
  });
}

const wait = (ms: number) => act(async () => void (await jest.advanceTimersByTimeAsync(ms)));

function expectNoResult(reason: RegExp) {
  expect(scrollIntoView).toHaveBeenCalledTimes(1);
  expect(screen.getByRole('alert')).toHaveTextContent('There is no scan result.');
  expect(screen.getByRole('alert')).toHaveTextContent(reason);
  expect(screen.queryByText(/scan complete/i)).not.toBeInTheDocument();
  expect(screen.queryByText(/export report/i)).not.toBeInTheDocument();
}

beforeEach(() => {
  jest.useFakeTimers();
  fetchMock.mockReset();
  global.fetch = fetchMock as unknown as typeof fetch;
  scrollIntoView.mockClear();
  Element.prototype.scrollIntoView = scrollIntoView;
});

afterEach(() => jest.useRealTimers());

describe('SecurityScanWizard', () => {
  it.each([
    ['an error', answer({ error: 'no result' }, 500), /couldn't answer/],
    ['a missing sign-in', answer({ error: 'sign in' }, 401), /refused/],
    ['a refusal', answer({ error: 'no' }, 403), /refused/],
    ['an unknown address', answer({}, 404), /doesn't provide/],
    ['"success: false"', answer({ success: false, error: 'x' }), /couldn't do this/],
    ['a failed scan', answer({ ...completed, success: true, status: 'failed' }), /failed on the server/],
    ['no findings list', answer({ ...completed, findings: undefined }), /didn't include/],
    ['no counts', answer({ ...completed, summary: { high_count: 1 } }), /didn't include/],
    ['no packages', answer({ ...fullScan, dependencies: [] }), /no packages to look up/],
    ['another scan', answer({ error: 'x' }, 409), /already working on one/],
    ['a path it does not accept', answer({ error: 'x' }, 400), /didn't accept/],
    ['no files', answer({ ...completed, files_scanned: 0, summary: none, findings: [] }), /no files to scan/],
    ['counts that differ', answer({ ...completed, summary: { ...none, high: 18 } }), /don't match/],
  ])('shows no result and no download after %s', async (_name, response, reason) => {
    fetchMock.mockResolvedValue(response);
    await startScan();
    await wait(3000);
    expectNoResult(reason);
  });

  it('says when the server cannot be reached', async () => {
    fetchMock.mockRejectedValue(new TypeError('Failed to fetch'));
    await startScan();
    await wait(3000);
    expectNoResult(/Couldn't reach the server/);
  });

  it('shows and offers the result the server sent', async () => {
    fetchMock.mockResolvedValue(answer({ success: true, ...completed }));
    await startScan();
    expect(screen.getByText(/scan complete/i)).toBeInTheDocument();
    expect(screen.getByText('Weak hash')).toBeInTheDocument();
    expect(screen.getByText(/medium severity and higher/)).toBeInTheDocument();
    expect(screen.getByText(/export report/i)).toBeInTheDocument();
  });

  it('shows no figures while the scan runs', async () => {
    fetchMock.mockReturnValue(new Promise(() => {}));
    await startScan();
    await wait(20000);
    expect(screen.getByRole('status')).toHaveTextContent('Scanning...');
    expect(screen.getByRole('status')).not.toHaveTextContent(/%|files scanned|findings/i);
  });

  it('asks for the scan it started, and keeps asking after a passing error', async () => {
    const running = { success: true, data: { scan_id: 'secrets_1', status: 'running' } };
    fetchMock
      .mockResolvedValueOnce(answer(running))
      .mockResolvedValueOnce(answer({}, 502))
      .mockResolvedValueOnce(answer({}, 429))
      .mockResolvedValueOnce(answer({ success: true, data: { scan_result: { status: 'running' } } }))
      .mockResolvedValueOnce(answer({ success: true, data: { scan_result: secretsScan } }));
    await startScan(/secrets scan/i);
    await wait(20000);
    expect(fetchMock).toHaveBeenLastCalledWith('/api/v1/codebase/default/scan/secrets/secrets_1');
    expect(screen.getByText(/scan complete/i)).toBeInTheDocument();
    expect(screen.getByText('Critical (2)')).toBeInTheDocument();
    fireEvent.click(screen.getByText('ab12 (01234567)'));
    expect(screen.getByText('Found in the git history.')).toBeInTheDocument();
    expect(screen.getByText('gh**********xy')).toBeInTheDocument();
    expect(screen.queryByText(/in-the-clear/)).not.toBeInTheDocument();
  });

  it('shows the vulnerable packages of a full scan', async () => {
    fetchMock.mockResolvedValue(answer({ success: true, data: { ...fullScan } }));
    await startScan(/full scan/i);
    expect(screen.getAllByText('Packages Found')[0].parentElement).toHaveTextContent('2');
    expect(screen.queryByText('Files Scanned')).not.toBeInTheDocument();
    expect(screen.getByText(/looks up the packages in lock files, not the code/)).toBeInTheDocument();
    expect(screen.getByText('High (1)')).toBeInTheDocument();
    expect(screen.getByText('Odd input (severity not rated)')).toBeInTheDocument();
    fireEvent.click(screen.getByText('GHSA-1 (left-pad 1.0.0)'));
    expect(screen.getByText('Update left-pad to 1.0.1.')).toBeInTheDocument();
    expect(screen.queryByText(/NaN|undefined|null/)).not.toBeInTheDocument();
  });

  it.each([
    ['no scan finishes', () => Promise.resolve(answer({ status: 'running' }))],
    ['no request is answered', () => new Promise(() => {})],
  ])('says when there was no result in time because %s', async (_name, reply) => {
    fetchMock.mockImplementation(reply);
    fetchMock.mockResolvedValueOnce(answer({ success: true, scan_id: 'scan_1', status: 'running' }));
    await startScan(/full scan/i);
    await wait(5 * 60 * 1000);
    expectNoResult(/no result within 5 minutes/);
  });

  it('ignores a scan the person has left', async () => {
    let finish: (value: unknown) => void = () => {};
    fetchMock.mockReturnValue(new Promise((resolve) => (finish = resolve)));
    await startScan();
    fireEvent.click(screen.getByRole('button', { name: /new scan/i }));
    await act(async () => finish(answer({ success: true, ...completed })));
    expect(screen.queryByText(/scan complete/i)).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: /start scan/i })).toBeInTheDocument();
  });
});
