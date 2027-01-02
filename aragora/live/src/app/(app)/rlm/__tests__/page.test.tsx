import { act, fireEvent, render, screen } from '@testing-library/react';
import { SWRConfig } from 'swr';
import RLMDashboard from '../page';

const mockFetch = jest.fn();

/** Figures that the old page or the server's fixed averages could show. */
const OLD_FIGURES = ['1.2K', '2.8M', '5.6K', '94', '34%', '1.24', '85.7', '128.0 MB', '4.8K', '2.3', '91%'];

function expectNoOldFigures() {
  const text = document.body.textContent ?? '';
  expect(OLD_FIGURES.filter((figure) => text.includes(figure))).toEqual([]);
  expect(text).not.toContain('ONLINE');
  expect(text).toContain("The server doesn't report measured figures");
}

function serve(status: number, body: unknown) {
  mockFetch.mockResolvedValue({ ok: status < 400, status, json: async () => body });
}

function renderPage() {
  return render(
    <SWRConfig value={{ provider: () => new Map(), dedupingInterval: 0 }}>
      <RLMDashboard />
    </SWRConfig>,
  );
}

beforeEach(() => {
  mockFetch.mockReset();
  global.fetch = mockFetch as unknown as typeof fetch;
});

it("shows the server's status and no usage figures", async () => {
  serve(200, { available: true, provider: 'built-in', version: '1.0.0', features: ['compression', 'training'] });
  renderPage();

  expect(await screen.findByText('RLM AVAILABLE')).toBeInTheDocument();
  expect(screen.getByText('Provider: built-in')).toBeInTheDocument();
  expect(screen.getByText('training')).toBeInTheDocument();
  expect(mockFetch.mock.calls.map(([url]) => new URL(url, window.location.origin).pathname)).toEqual(['/api/rlm/status']);
  expectNoOldFigures();
});

it('says when the server reports that RLM is unavailable', async () => {
  serve(200, { available: false, provider: 'unknown', version: 'unknown', features: [] });
  renderPage();
  expect(await screen.findByText('RLM NOT AVAILABLE')).toBeInTheDocument();
});

it.each<[string, () => void, string]>([
  ['refuses', () => serve(403, {}), "Your account doesn't have access to this."],
  ['takes too long', () => serve(504, {}), 'The server took too long to answer.'],
  ['is offline', () => mockFetch.mockRejectedValue(new TypeError('Failed to fetch')), "Couldn't reach the server."],
  ['answers with something else', () => serve(200, {}), "The server's answer didn't include this."],
])("doesn't claim RLM is available when the server %s", async (_case, arrange, reason) => {
  arrange();
  renderPage();

  expect(await screen.findByText(reason)).toBeInTheDocument();
  expect(screen.queryByText(/^RLM (NOT )?AVAILABLE$/)).not.toBeInTheDocument();
  expectNoOldFigures();
});

it('stops showing an earlier status when a refresh fails', async () => {
  serve(200, { available: true, provider: 'built-in', version: '1.0.0', features: [] });
  renderPage();
  await screen.findByText('RLM AVAILABLE');

  serve(403, {});
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: 'REFRESH' }));
  });

  expect(await screen.findByText("Your account doesn't have access to this.")).toBeInTheDocument();
  expect(screen.queryByText('RLM AVAILABLE')).not.toBeInTheDocument();
});
