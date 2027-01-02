import { act, fireEvent, render, screen } from '@testing-library/react';
import type { ReactNode } from 'react';

import ModerationPage from '../page';
import { useModerationStore } from '@/store/moderationStore';

const mockSetContext = jest.fn();
const mockClearContext = jest.fn();

jest.mock('@/context/RightSidebarContext', () => ({
  useRightSidebar: () => ({ setContext: mockSetContext, clearContext: mockClearContext }),
}));
jest.mock('@/components/MatrixRain', () => ({
  Scanlines: () => null,
  CRTVignette: () => null,
}));

const CONFIG = { block_threshold: 0.95, review_threshold: 0.6 };
const mockFetch = jest.fn();

function answer(status: number, body: string, type = 'application/json') {
  return {
    ok: status < 400,
    status,
    headers: new Headers({ 'content-type': type }),
    text: async () => body,
    json: async () => JSON.parse(body),
  };
}

const badGateway = () => answer(502, '<html>Bad gateway</html>', 'text/html');

async function renderPage() {
  const view = render(<ModerationPage />);
  await act(async () => {});
  return view;
}

function sidebarStats() {
  const last = mockSetContext.mock.calls[mockSetContext.mock.calls.length - 1];
  return render(<>{last[0].statsContent as ReactNode}</>).container;
}

describe('ModerationPage', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    useModerationStore.getState().reset();
    global.fetch = mockFetch as typeof fetch;
    mockFetch.mockImplementation(async (url: string) => {
      if (url.endsWith('/queue')) return answer(200, '{"items":[]}');
      if (url.endsWith('/config')) return answer(200, JSON.stringify(CONFIG));
      return answer(500, '{}');
    });
  });

  it('says the queue is empty when the server says so', async () => {
    await renderPage();

    expect(screen.getByText('Queue Empty')).toBeInTheDocument();
    expect(screen.getByText('Review Queue (0)')).toBeInTheDocument();
    expect(screen.getByText('0.95')).toBeInTheDocument();
  });

  it('claims nothing about the queue or the thresholds without an answer', async () => {
    mockFetch.mockImplementation(async () => badGateway());
    const { container } = await renderPage();

    expect(container).not.toHaveTextContent(/all clear|queue empty|\(0\)|0\.90|<html>/i);
    expect(screen.getByText(/Content may be waiting for review/)).toBeInTheDocument();
    expect(screen.getByText("The thresholds couldn't be loaded from the server.")).toBeInTheDocument();
    expect(screen.queryByText('SAVE THRESHOLDS')).not.toBeInTheDocument();
    expect(sidebarStats()).toHaveTextContent("Statistics couldn't be loaded.");
  });

  it('withdraws "all clear" when a refresh fails', async () => {
    await renderPage();
    mockFetch.mockImplementation(async () => badGateway());
    await act(async () => {
      fireEvent.click(screen.getByText('Refresh'));
    });

    expect(screen.queryByText('Queue Empty')).not.toBeInTheDocument();
    expect(screen.getByText('Review Queue')).toBeInTheDocument();
  });
});
