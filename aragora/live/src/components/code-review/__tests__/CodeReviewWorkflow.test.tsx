import { act, fireEvent, render, screen } from '@testing-library/react';
import { CodeReviewWorkflow } from '../CodeReviewWorkflow';

const comment = (severity: string | undefined, category: string, line: number, body: string) => ({
  id: `comment_${line}`,
  file_path: 'app/users.py',
  line,
  body,
  side: 'RIGHT',
  suggestion: null as string | null,
  severity,
  category,
});

const review = {
  review_id: 'review_1',
  pr_number: 7,
  repository: 'example/repo',
  status: 'completed',
  verdict: 'REQUEST_CHANGES',
  summary: 'Bug detector found critical issues (exception handling).',
  comments: [
    {
      ...comment('error', 'bug_detection', 11, '**Exception Handling**: Bare except\n\n**Suggested fix:** Use Exception'),
      suggestion: 'Use Exception',
    },
    { ...comment('warning', 'quality', 4, 'Debug logging detected.'), suggestion: 'Use a logger' },
    comment('info', 'debate_review', 1, 'Consider adding tests.'),
    comment('blocker', 'licensing', 2, 'Unknown kind of comment.'),
  ],
  error: null,
  metrics: { files_reviewed: 2, comments_generated: 4, review_type: 'quick' },
};

const answer = (body: unknown, status = 200) => ({
  ok: status < 400,
  status,
  json: async () => body,
});

const started = answer({ success: true, data: { review_id: 'review_1', status: 'in_progress' } });
const fetchMock = jest.fn();
const scrollIntoView = jest.fn();

const wait = (ms: number) => act(async () => void (await jest.advanceTimersByTimeAsync(ms)));

async function startReview() {
  render(<CodeReviewWorkflow />);
  fireEvent.change(screen.getByPlaceholderText(/github.com/), {
    target: { value: 'https://github.com/example/repo/pull/7' },
  });
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: /start multi-agent review/i }));
  });
}

function expectNoReview(reason: RegExp) {
  expect(scrollIntoView).toHaveBeenCalledTimes(1);
  expect(screen.getByRole('alert')).toHaveTextContent('There is no review.');
  expect(screen.getByRole('alert')).toHaveTextContent(reason);
  expect(screen.queryByText('REQUEST CHANGES')).not.toBeInTheDocument();
  expect(screen.getByPlaceholderText(/github.com/)).toHaveValue(
    'https://github.com/example/repo/pull/7'
  );
}

beforeEach(() => {
  jest.useFakeTimers();
  fetchMock.mockReset();
  global.fetch = fetchMock as unknown as typeof fetch;
  scrollIntoView.mockClear();
  Element.prototype.scrollIntoView = scrollIntoView;
});

afterEach(() => jest.useRealTimers());

describe('CodeReviewWorkflow', () => {
  it.each([
    ['an error', () => answer({ error: 'no result' }, 500), /couldn't answer/],
    ['a request it rejects', () => answer({ error: 'missing' }, 400), /didn't accept/],
    ['a refusal', () => answer({ error: 'no' }, 403), /refused/],
    ['a network error', () => Promise.reject(new TypeError('Failed to fetch')), /Couldn't reach/],
    ['an answer without a review id', () => answer({ success: true }), /didn't start a review/],
  ])('shows no review after %s', async (_name, respond, reason) => {
    fetchMock.mockImplementation(async () => respond());
    await startReview();
    await wait(20000);
    expectNoReview(reason);
  });

  it.each([
    ['failed', { ...review, status: 'failed', verdict: null, summary: null, comments: [] }, /failed on the server/],
    ['has no verdict', { ...review, verdict: null }, /complete review/],
    ['has no list of comments', { ...review, comments: undefined }, /complete review/],
    ['has an unreadable comment', { ...review, comments: [null] }, /complete review/],
    ['covers no files', { ...review, comments: [], metrics: { files_reviewed: 0 } }, /no changed files/],
  ])('shows no review when it %s', async (_name, body, reason) => {
    fetchMock
      .mockResolvedValueOnce(started)
      .mockResolvedValue(answer({ success: true, data: { success: true, review: body } }));
    await startReview();
    await wait(20000);
    expectNoReview(reason);
  });

  it('says when there was no review in time', async () => {
    fetchMock.mockResolvedValue(started);
    await startReview();
    await wait(140000);
    expectNoReview(/no result within 2 minutes/);
  });

  it('says that it is waiting, without invented progress, until the person stops', async () => {
    fetchMock.mockReturnValue(new Promise(() => {}));
    await startReview();
    await wait(10000);
    expect(screen.getByRole('status')).toHaveTextContent('Waiting for the review');
    expect(screen.queryByText(/%|live debate/i)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Stop waiting' }));
    expect(screen.getByPlaceholderText(/github.com/)).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('shows the review that the server sent', async () => {
    fetchMock
      .mockResolvedValueOnce(started)
      .mockResolvedValue(answer({ success: true, data: { success: true, review } }));
    await startReview();
    await wait(2000);
    expect(screen.getByText('REQUEST CHANGES')).toBeInTheDocument();
    expect(screen.getByText('Files reviewed: 2')).toBeInTheDocument();
    for (const severity of ['error', 'warning', 'info', 'blocker']) {
      expect(screen.getByText(severity).parentElement).toHaveTextContent(`${severity}1`);
    }
    fireEvent.click(screen.getByRole('button', { name: 'FINDINGS' }));
    expect(screen.getByText('app/users.py:11')).toBeInTheDocument();
    expect(screen.getByText('Unknown kind of comment.')).toBeInTheDocument();
    fireEvent.click(screen.getByText('Exception Handling: Bare except'));
    expect(screen.getByText('Suggested fix: Use Exception')).toBeInTheDocument();
    expect(screen.queryByText('Suggestion:')).not.toBeInTheDocument();
    fireEvent.click(screen.getByText('Debug logging detected.'));
    expect(screen.getByText('Use a logger')).toBeInTheDocument();
  });
});
