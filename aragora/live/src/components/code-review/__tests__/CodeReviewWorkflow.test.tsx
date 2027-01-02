import { act, fireEvent, render, screen } from '@testing-library/react';
import { CodeReviewWorkflow } from '../CodeReviewWorkflow';

const review = {
  status: 'completed',
  verdict: 'comment',
  summary: 'One name is unclear.',
  findings: [{ id: 'f1', title: 'Unclear name', description: 'Rename it', severity: 'low' }],
  metrics: { files_reviewed: 2 },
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
    ['an error', answer({ error: 'no result' }, 500), /couldn't answer/],
    ['a refusal', answer({ error: 'no' }, 403), /refused/],
    ['a network error', Promise.reject(new TypeError('Failed to fetch')), /Couldn't reach/],
    ['an answer without a review id', answer({ success: true }), /didn't start a review/],
  ])('shows no review after %s', async (_name, response, reason) => {
    fetchMock.mockReturnValue(Promise.resolve(response));
    await startReview();
    await wait(20000);
    expectNoReview(reason);
  });

  it.each([
    ['failed', { status: 'failed' }, /failed on the server/],
    ['has no verdict', { ...review, verdict: null }, /complete review/],
    ['has no findings list', { ...review, findings: undefined }, /complete review/],
  ])('shows no review when it %s', async (_name, body, reason) => {
    fetchMock
      .mockResolvedValueOnce(started)
      .mockResolvedValue(answer({ success: true, data: { review: body } }));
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

  it('shows no percentage and no agent messages while waiting', async () => {
    fetchMock.mockReturnValue(new Promise(() => {}));
    await startReview();
    await wait(10000);
    expect(screen.getByRole('status')).toHaveTextContent('Waiting for the review');
    expect(screen.queryByText(/%/)).not.toBeInTheDocument();
    expect(screen.queryByText(/live debate/i)).not.toBeInTheDocument();
  });

  it('shows only what the server sent', async () => {
    fetchMock
      .mockResolvedValueOnce(started)
      .mockResolvedValue(answer({ success: true, data: { review } }));
    await startReview();
    await wait(2000);
    expect(screen.getByText('COMMENT')).toBeInTheDocument();
    expect(screen.getByText('Files Reviewed')).toBeInTheDocument();
    for (const label of ['Lines Analyzed', 'Agents', 'Debate Rounds', 'Duration']) {
      expect(screen.queryByText(label)).not.toBeInTheDocument();
    }
    fireEvent.click(screen.getByRole('button', { name: 'FINDINGS' }));
    expect(screen.getByText('Unclear name')).toBeInTheDocument();
    expect(screen.queryByText(/^by /)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'DEBATE' }));
    expect(screen.getByText(/didn't include a debate/)).toBeInTheDocument();
  });
});
