import { readFileSync } from 'fs';
import path from 'path';
import { removeSavedProviderKeysScript } from '@/lib/removeSavedProviderKeys';

function memoryStorage(entries: Record<string, string>) {
  const data = new Map(Object.entries(entries));
  return {
    removeItem: (name: string) => {
      data.delete(name);
    },
    entries: () => Object.fromEntries(data),
  };
}

function loadPage(fakeWindow: object) {
  new Function('window', removeSavedProviderKeysScript)(fakeWindow);
}

describe('deleting AI provider keys saved by earlier versions', () => {
  const kept = {
    aragora_tokens: '{"access_token":"signed-in"}',
    aragora_user: '{"id":"user-1"}',
    aragora_preferences: '{"theme":"dark"}',
    'aragora-settings': '{"state":{}}',
    'aragora-theme': 'dark',
  };

  it('deletes the saved keys and nothing else', () => {
    const localStorage = memoryStorage({
      ...kept,
      aragora_provider_keys: '{"anthropic":"sk-ant-test","openrouter":"sk-or-test"}',
    });
    const sessionStorage = memoryStorage({
      aragora_pending_debate: '{"question":"kept"}',
      openrouter_pkce_verifier: 'verifier',
      openrouter_return_path: '/settings',
    });

    loadPage({ localStorage, sessionStorage });

    expect(localStorage.entries()).toEqual(kept);
    expect(sessionStorage.entries()).toEqual({ aragora_pending_debate: '{"question":"kept"}' });
  });

  it('changes nothing when no keys were saved', () => {
    const localStorage = memoryStorage(kept);

    loadPage({ localStorage, sessionStorage: memoryStorage({}) });

    expect(localStorage.entries()).toEqual(kept);
  });

  it.each(['localStorage', 'sessionStorage'])('still cleans the other store when %s is blocked', (blocked) => {
    const stores = {
      localStorage: memoryStorage({ aragora_provider_keys: '{}' }),
      sessionStorage: memoryStorage({ openrouter_pkce_verifier: 'verifier' }),
    };
    const fakeWindow = Object.defineProperty({ ...stores }, blocked, {
      get() {
        throw new Error('storage is blocked');
      },
    });

    expect(() => loadPage(fakeWindow)).not.toThrow();

    const other = blocked === 'localStorage' ? stores.sessionStorage : stores.localStorage;
    expect(other.entries()).toEqual({});
  });

  it('runs in the head of every page', () => {
    const layout = readFileSync(path.join(process.cwd(), 'src/app/layout.tsx'), 'utf8');
    const head = layout.slice(layout.indexOf('<head>'), layout.indexOf('</head>'));

    expect(head).toContain('__html: removeSavedProviderKeysScript');
  });
});
