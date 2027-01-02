import { act, render, screen } from '@testing-library/react';
import { ConnectionStatusBanner } from '../ConnectionStatusBanner';

const NOTICE =
  "Aragora's server isn't answering. Figures on this page may be examples, not real data.";

const mockFetch = jest.fn();
const originalFetch = global.fetch;
const originalResizeObserver = global.ResizeObserver;

function answer(status: number, body: unknown) {
  return { ok: status < 400, status, json: async () => body };
}

/** What a proxy sends when there is no server behind it. */
function errorPage(status: number) {
  return {
    ok: status < 400,
    status,
    json: async () => {
      throw new SyntaxError('Unexpected token <');
    },
  };
}

async function showBanner() {
  const view = render(<ConnectionStatusBanner />);
  await act(async () => {
    await jest.advanceTimersByTimeAsync(0);
  });
  return view;
}

async function waitForNextCheck() {
  await act(async () => {
    await jest.advanceTimersByTimeAsync(30_000);
  });
}

function reservedHeight() {
  return document.documentElement.style.getPropertyValue('--offline-notice-height');
}

describe('ConnectionStatusBanner', () => {
  beforeEach(() => {
    jest.useFakeTimers();
    mockFetch.mockReset();
    global.fetch = mockFetch;
  });

  afterEach(() => {
    jest.useRealTimers();
    global.fetch = originalFetch;
    global.ResizeObserver = originalResizeObserver;
  });

  it('says in plain words that the server is not answering', async () => {
    mockFetch.mockRejectedValue(new TypeError('Failed to fetch'));
    await showBanner();

    expect(screen.getByRole('alert')).toHaveTextContent(NOTICE);
  });

  it('cannot be dismissed while the server is not answering', async () => {
    mockFetch.mockRejectedValue(new TypeError('Failed to fetch'));
    await showBanner();

    expect(screen.queryByRole('button')).not.toBeInTheDocument();
    await waitForNextCheck();
    expect(screen.getByRole('alert')).toBeInTheDocument();
  });

  it.each([
    ['healthy', answer(200, { status: 'healthy' })],
    ['degraded, which the health check reports with 503', answer(503, { status: 'degraded' })],
    ['limiting requests', answer(429, { error: 'Rate limit exceeded' })],
  ])('stays hidden when the server is %s', async (_state, response) => {
    mockFetch.mockResolvedValue(response);
    await showBanner();

    expect(mockFetch).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it.each([
    ['a proxy error page', errorPage(522)],
    ["a proxy's own JSON error", answer(502, { message: 'Internal server error' })],
    ['the website itself instead of the server', errorPage(200)],
  ])('appears when the answer is %s', async (_source, response) => {
    mockFetch.mockResolvedValue(response);
    await showBanner();

    expect(screen.getByRole('alert')).toHaveTextContent(NOTICE);
  });

  it('follows the server when it stops and comes back', async () => {
    mockFetch.mockResolvedValueOnce(answer(200, { status: 'healthy' }));
    await showBanner();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();

    mockFetch.mockRejectedValueOnce(new TypeError('Failed to fetch'));
    await waitForNextCheck();
    expect(screen.getByRole('alert')).toBeInTheDocument();

    mockFetch.mockResolvedValueOnce(answer(200, { status: 'healthy' }));
    await waitForNextCheck();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('reserves its own height on the page, and gives it back when it goes', async () => {
    let resize = () => {};
    global.ResizeObserver = jest.fn().mockImplementation((callback: () => void) => {
      resize = callback;
      return { observe: jest.fn(), unobserve: jest.fn(), disconnect: jest.fn() };
    });
    mockFetch.mockRejectedValueOnce(new TypeError('Failed to fetch'));
    await showBanner();

    jest.spyOn(screen.getByRole('alert'), 'offsetHeight', 'get').mockReturnValue(53);
    act(() => resize());
    expect(reservedHeight()).toBe('53px');

    mockFetch.mockResolvedValueOnce(answer(200, { status: 'healthy' }));
    await waitForNextCheck();
    expect(reservedHeight()).toBe('');
  });
});
