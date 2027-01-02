/**
 * Earlier versions of this site kept people's AI provider keys in the browser.
 * Nothing uses them any more, so every page deletes them while it loads.
 */
export const SAVED_KEY_NAMES = {
  localStorage: ['aragora_provider_keys'],
  sessionStorage: ['openrouter_pkce_verifier', 'openrouter_return_path'],
} as const;

/**
 * Runs in the page head, so it does not depend on sign-in or on React starting.
 * Each store has its own try: reading `localStorage` can throw when a browser blocks storage.
 */
export const removeSavedProviderKeysScript = `
(function() {
  var names = ${JSON.stringify(SAVED_KEY_NAMES)};
  Object.keys(names).forEach(function(store) {
    try {
      names[store].forEach(function(name) { window[store].removeItem(name); });
    } catch (e) {}
  });
})();
`;
