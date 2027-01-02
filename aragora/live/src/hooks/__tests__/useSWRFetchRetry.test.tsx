import { act, fireEvent, render, screen } from '@testing-library/react';
import { SWRConfig } from 'swr';
import { useSWRFetch } from '../useSWRFetch';

type RefreshInterval = number | ((latest?: { value: string }) => number);

function Page({ refreshInterval }: { refreshInterval?: RefreshInterval }) {
  const { data, error, mutate } = useSWRFetch<{ value: string }>('/api/example', {
    baseUrl: '',
    refreshInterval,
  });
  return <button onClick={() => void mutate()}>{error ? 'failed' : (data?.value ?? 'loading')}</button>;
}

const fetchMock = jest.fn();
const wait = (ms: number) => act(async () => void (await jest.advanceTimersByTimeAsync(ms)));
const succeed = () => ({ ok: true, status: 200, json: async () => ({ value: 'answered' }) });
const fail = (status: number) => () => ({ ok: false, status, json: async () => ({}) });

async function open(refreshInterval?: RefreshInterval, cache = new Map()) {
  const page = render(
    <SWRConfig value={{ provider: () => cache, dedupingInterval: 0 }}>
      <Page refreshInterval={refreshInterval} />
    </SWRConfig>
  );
  await wait(0);
  return page;
}

beforeEach(() => {
  jest.useFakeTimers();
  fetchMock.mockReset();
  global.fetch = (async () => fetchMock()) as unknown as typeof fetch;
});

afterEach(() => jest.useRealTimers());

describe('useSWRFetch after errors', () => {
  it.each<[string, () => unknown, RefreshInterval]>([
    ['a server error', fail(503), 5000],
    ['a network error', () => Promise.reject(new TypeError('Failed to fetch')), 5000],
    ['a server error, with a changing interval', fail(503), (latest) => (latest ? 0 : 5000)],
  ])('shows the answer once the server is back after %s', async (_name, broken, interval) => {
    fetchMock.mockImplementation(broken);
    await open(interval);
    await wait(10 * 60000);
    expect(screen.getByText('failed')).toBeInTheDocument();

    fetchMock.mockImplementation(succeed);
    await wait(30000);
    expect(screen.getByText('answered')).toBeInTheDocument();
  });

  it('refreshes at the usual pace again after an error', async () => {
    fetchMock.mockImplementation(fail(503));
    await open(5000);
    await wait(5 * 60000);
    fetchMock.mockImplementation(succeed);
    await wait(30000);
    fetchMock.mockClear();
    await wait(20000);
    expect(fetchMock).toHaveBeenCalledTimes(4);
  });

  it('asks a failing server no more often than every 30 seconds', async () => {
    fetchMock.mockImplementation(fail(503));
    await open(5000);
    await wait(60000);
    fetchMock.mockClear();
    await wait(5 * 60000);
    expect(fetchMock).toHaveBeenCalledTimes(10);
  });

  it('does not ask more often after reloads and after the page was reopened', async () => {
    fetchMock.mockImplementation(fail(503));
    const cache = new Map();
    const page = await open(5000, cache);
    for (let i = 0; i < 5; i += 1) {
      fireEvent.click(screen.getByRole('button'));
      await wait(3000);
    }
    page.unmount();
    await open(5000, cache);
    await wait(60000);
    fetchMock.mockClear();
    await wait(5 * 60000);
    expect(fetchMock).toHaveBeenCalledTimes(10);
  });

  it('waits while the page is in the background', async () => {
    fetchMock.mockImplementation(fail(503));
    await open(5000);
    await wait(60000);
    const visibility = jest.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
    fetchMock.mockClear();
    await wait(5 * 60000);
    expect(fetchMock).not.toHaveBeenCalled();
    visibility.mockRestore();
    await wait(30000);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('keeps a slower pace when the page asked for one', async () => {
    fetchMock.mockImplementation(fail(503));
    await open(120000);
    await wait(10000);
    fetchMock.mockClear();
    await wait(6 * 60000);
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it.each([401, 403, 404])('does not repeat a request answered with %s', async (status) => {
    fetchMock.mockImplementation(fail(status));
    await open(5000);
    await wait(10 * 60000);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('stops after one more try on a page that does not refresh itself', async () => {
    fetchMock.mockImplementation(fail(503));
    await open();
    await wait(10 * 60000);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it('stops when the person leaves the page', async () => {
    fetchMock.mockImplementation(fail(503));
    const page = await open(5000);
    await wait(60000);
    page.unmount();
    fetchMock.mockClear();
    await wait(10 * 60000);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
