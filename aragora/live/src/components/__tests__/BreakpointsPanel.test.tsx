import { act, fireEvent, render, screen } from '@testing-library/react';

import { BreakpointsPanel } from '../BreakpointsPanel';

jest.mock('@/context/AuthContext', () => ({
  useAuth: () => ({ tokens: { access_token: 'token' } }),
}));

const waiting = {
  id: 'bp-1',
  debate_id: 'debate-1',
  type: 'hollow_consensus',
  reason: 'The agents agree without reasons',
  severity: 'high',
  created_at: '2026-03-25T00:00:00Z',
};

const mockFetch = jest.fn();

function answer(status: number, body: unknown) {
  return { ok: status < 400, status, json: async () => body };
}

async function renderPanel() {
  render(<BreakpointsPanel apiBase="http://backend.test" />);
  await act(async () => {});
}

describe('BreakpointsPanel', () => {
  beforeEach(() => {
    mockFetch.mockReset();
    global.fetch = mockFetch as typeof fetch;
  });

  it('says that nothing is waiting when the server says so', async () => {
    mockFetch.mockResolvedValue(answer(200, { breakpoints: [], count: 0 }));
    await renderPanel();

    expect(screen.getByText('No pending breakpoints')).toBeInTheDocument();
  });

  it.each([
    ['a server error', () => Promise.resolve(answer(502, null)), "The server couldn't answer this request."],
    ['no connection', () => Promise.reject(new TypeError('Failed to fetch')), "Couldn't reach the server."],
    ['an answer without a list', () => Promise.resolve(answer(200, {})), "The server's answer couldn't be read."],
  ])('does not claim that nothing is waiting after %s', async (_name, respond, reason) => {
    mockFetch.mockImplementation(respond);
    await renderPanel();

    expect(screen.queryByText('No pending breakpoints')).not.toBeInTheDocument();
    expect(screen.queryByText(/running smoothly/)).not.toBeInTheDocument();
    expect(screen.getByText(reason, { exact: false })).toBeInTheDocument();
    expect(screen.getByText('A debate may be waiting for your decision.')).toBeInTheDocument();
  });

  it('keeps the list, marked as old, when a refresh fails', async () => {
    mockFetch.mockResolvedValueOnce(answer(200, { breakpoints: [waiting], count: 1 }));
    await renderPanel();
    mockFetch.mockResolvedValue(answer(503, null));
    await act(async () => {
      fireEvent.click(screen.getByText('[REFRESH]'));
    });

    expect(screen.getByText(waiting.reason)).toBeInTheDocument();
    expect(screen.getByText('This list may be out of date.')).toBeInTheDocument();
  });

  it('reports a failed decision without calling the list out of date', async () => {
    mockFetch.mockImplementation(async (_url: string, init?: RequestInit) =>
      init?.method === 'POST' ? answer(500, null) : answer(200, { breakpoints: [waiting], count: 1 }),
    );
    await renderPanel();
    await act(async () => {
      fireEvent.click(screen.getByText('CONTINUE'));
    });

    expect(screen.getByText('Error: HTTP 500')).toBeInTheDocument();
    expect(screen.queryByText('This list may be out of date.')).not.toBeInTheDocument();
  });
});
