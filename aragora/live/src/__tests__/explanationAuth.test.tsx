import { render, renderHook, screen, fireEvent, waitFor } from '@testing-library/react';
import { BatchExplainabilityPanel } from '@/components/BatchExplainabilityPanel';
import { EvidenceLinkGraph } from '@/components/debate-viewer/EvidenceLinkGraph';
import { API_BASE_URL } from '@/config';
import { useEvidence } from '@/hooks/useEvidence';
import { useExplanation } from '@/hooks/useExplanation';
import { withAuthHeaders } from '@/utils/retry';

const mockFetch = jest.fn();
global.fetch = mockFetch;

function sentAuthorization(pathPart: string): string | null {
  const call = mockFetch.mock.calls.find(([url]) => String(url).includes(pathPart));
  if (!call) throw new Error(`no request for ${pathPart}`);
  return new Headers(call[1]?.headers).get('Authorization');
}

describe('explanation requests carry the signed-in user', () => {
  beforeEach(() => {
    localStorage.clear();
    mockFetch.mockReset();
    mockFetch.mockResolvedValue({ ok: false, status: 404, json: () => Promise.resolve({}) });
  });

  const requests: [string, string, () => void][] = [
    ['useEvidence', '/api/debates/d1/evidence', () => renderHook(() => useEvidence('d1'))],
    ['useExplanation', '/api/v1/debates/d1/explanation', () => renderHook(() => useExplanation('d1'))],
    ['EvidenceLinkGraph', '/api/debates/d1/evidence', () => render(<EvidenceLinkGraph debateId="d1" />)],
  ];

  it.each(requests)('%s sends the token when signed in', async (_name, path, run) => {
    localStorage.setItem('aragora_tokens', JSON.stringify({ access_token: 'user-token' }));
    run();
    await waitFor(() => expect(sentAuthorization(path)).toBe('Bearer user-token'));
  });

  it.each(requests)('%s sends no token when signed out', async (_name, path, run) => {
    run();
    await waitFor(() => expect(sentAuthorization(path)).toBeNull());
  });

  it('BatchExplainabilityPanel sends the token when creating a batch', async () => {
    localStorage.setItem('aragora_tokens', JSON.stringify({ access_token: 'user-token' }));
    mockFetch.mockResolvedValueOnce({
      ok: true,
      json: () => Promise.resolve({ debates: [{ id: 'd1', question: 'Made-up question', status: 'completed' }] }),
    });
    render(<BatchExplainabilityPanel />);

    fireEvent.click(await screen.findByText('Made-up question'));
    fireEvent.click(screen.getByRole('button', { name: /generate|start|explain/i }));

    await waitFor(() => expect(sentAuthorization('/api/v1/explainability/batch')).toBe('Bearer user-token'));
  });

  it('never sends the token to another site', () => {
    localStorage.setItem('aragora_tokens', JSON.stringify({ access_token: 'user-token' }));
    expect(withAuthHeaders('https://elsewhere.example/api/debates/d1/evidence')).toEqual({});
    expect(withAuthHeaders(`${API_BASE_URL}/api/debates/d1/evidence`)).not.toEqual({});
  });
});
