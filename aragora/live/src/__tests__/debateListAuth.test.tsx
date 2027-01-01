import { fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import type { ComponentType } from 'react';
import ArenaPage from '@/app/(app)/arena/page';
import BroadcastPage from '@/app/(app)/broadcast/page';
import DebatesPage from '@/app/(app)/debates/page';
import ForksPage from '@/app/(app)/forks/page';
import PortalPage from '@/app/(app)/portal/page';
import SocialPage from '@/app/(app)/social/page';
import { BatchExplainabilityPanel } from '@/components/BatchExplainabilityPanel';
import { useCommandPaletteSearch } from '@/hooks/useCommandPaletteSearch';
import { useCommandPaletteStore } from '@/store/commandPaletteStore';

jest.mock('next/navigation', () => ({
  useRouter: () => ({ push: jest.fn(), replace: jest.fn(), prefetch: jest.fn() }),
  useSearchParams: () => new URLSearchParams(),
  usePathname: () => '/',
}));

jest.mock('@/components/BackendSelector', () => {
  const { API_BASE_URL } = jest.requireActual('@/config');
  return {
    BackendSelector: () => null,
    useBackend: () => ({ backend: 'production', config: { api: API_BASE_URL, ws: 'ws://localhost' } }),
  };
});

jest.mock('@/context/RightSidebarContext', () => ({
  useRightSidebar: () => ({ setContext: jest.fn(), clearContext: jest.fn() }),
}));

jest.mock('@/context/ToastContext', () => {
  const toast = () => ({ showToast: jest.fn(), showSuccess: jest.fn(), showError: jest.fn() });
  return { useToast: toast, useToastContext: toast };
});

jest.mock('@/context/AdaptiveModeContext', () => ({
  useAdaptiveMode: () => ({ mode: 'simple', isAdvanced: false, setMode: jest.fn() }),
}));

jest.mock('@/components/ThemeToggle', () => ({ ThemeToggle: () => null }));
jest.mock('@/components/DebateInput', () => ({ DebateInput: () => null }));
jest.mock('@/utils/supabase', () => ({ fetchRecentDebates: () => Promise.resolve([]) }));

const mockFetch = jest.fn();
global.fetch = mockFetch;

function sentAuthorization(): string | null {
  const call = mockFetch.mock.calls.find(([url]) => /\/api\/(v1\/)?debates\?/.test(String(url)));
  if (!call) throw new Error('the debate list was not requested');
  return new Headers(call[1]?.headers).get('Authorization');
}

function renderPage(Page: ComponentType) {
  return () => render(<Page />);
}

describe('debate list requests carry the signed-in user', () => {
  beforeEach(() => {
    localStorage.clear();
    mockFetch.mockReset();
    mockFetch.mockResolvedValue({ ok: true, status: 200, json: () => Promise.resolve({ debates: [] }) });
  });

  const requests: [string, () => void | Promise<void>][] = [
    ['arena', renderPage(ArenaPage)],
    [
      'broadcast',
      async () => {
        render(<BroadcastPage />);
        fireEvent.click(await screen.findByText('[+ GENERATE NEW EPISODE]'));
      },
    ],
    ['debates', renderPage(DebatesPage)],
    ['forks', renderPage(ForksPage)],
    ['portal', renderPage(PortalPage)],
    ['social', renderPage(SocialPage)],
    ['batch explainability', renderPage(BatchExplainabilityPanel)],
    [
      'command palette',
      () => {
        useCommandPaletteStore.setState({ query: 'rate limiter', isOpen: true });
        renderHook(() => useCommandPaletteSearch());
      },
    ],
  ];

  it.each(requests)('%s sends the token when signed in', async (_name, run) => {
    localStorage.setItem('aragora_tokens', JSON.stringify({ access_token: 'user-token' }));
    await run();
    await waitFor(() => expect(sentAuthorization()).toBe('Bearer user-token'));
  });

  it.each(requests)('%s sends no token when signed out', async (_name, run) => {
    await run();
    await waitFor(() => expect(sentAuthorization()).toBeNull());
  });
});
