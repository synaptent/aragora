'use client';

import React, { createContext, useContext, useState, useEffect, useCallback, useRef, useMemo, ReactNode } from 'react';
import { mutate } from 'swr';
import { API_BASE_URL } from '@/config';
import { logger } from '@/utils/logger';
import { normalizeReturnUrl, RETURN_URL_STORAGE_KEY } from '@/utils/returnUrl';

interface User {
  id: string;
  email: string;
  name: string;
  role: string;
  org_id: string | null;
  is_active: boolean;
  created_at: string;
}

interface Tokens {
  access_token: string;
  refresh_token: string;
  expires_at: string;
}

interface Organization {
  id: string;
  name: string;
  slug: string;
  tier: string;
  owner_id: string;
}

/**
 * Represents a user's membership in an organization (multi-org support).
 */
interface UserOrganization {
  user_id: string;
  org_id: string;
  organization: Organization;
  role: 'member' | 'admin' | 'owner';
  is_default: boolean;
  joined_at: string;
}

interface AuthState {
  user: User | null;
  /** Currently active organization */
  organization: Organization | null;
  /** All organizations the user belongs to (multi-org support) */
  organizations: UserOrganization[];
  tokens: Tokens | null;
  isLoading: boolean;
  isAuthenticated: boolean;
  /** Whether organizations are being loaded */
  isLoadingOrganizations: boolean;
}

interface AuthContextType extends AuthState {
  login: (email: string, password: string) => Promise<{ success: boolean; error?: string }>;
  register: (email: string, password: string, name?: string, organization?: string) => Promise<{ success: boolean; error?: string }>;
  logout: () => Promise<void>;
  refreshToken: () => Promise<boolean>;
  setTokens: (accessToken: string, refreshToken: string, signal?: AbortSignal, expiresIn?: number) => Promise<void>;
  /** Switch to a different organization context */
  switchOrganization: (orgId: string, setAsDefault?: boolean) => Promise<{ success: boolean; error?: string }>;
  /** Refresh the list of user's organizations */
  refreshOrganizations: () => Promise<void>;
  /** Get the user's role in the current organization */
  getCurrentOrgRole: () => 'member' | 'admin' | 'owner' | null;
}

// Exported for test-utils to provide mock values via AuthContext.Provider
// without triggering AuthProvider's side effects (fetch, localStorage).
export const AuthContext = createContext<AuthContextType | undefined>(undefined);

const API_BASE = API_BASE_URL;

// Storage keys
const TOKENS_KEY = 'aragora_tokens';
const USER_KEY = 'aragora_user';
const ACTIVE_ORG_KEY = 'aragora_active_org';
const USER_ORGS_KEY = 'aragora_user_orgs';

/** How long an opening page waits for the server before it shows the stored sign-in. */
const OPENING_WAIT_MS = 10_000;
/** A lost answer to a renewal costs the sign-in, because the old token works only once. */
const RENEWAL_TIMEOUT_MS = 30_000;
const RENEWAL_RETRY_MS = 30_000;

const SIGNED_OUT: AuthState = {
  user: null,
  organization: null,
  organizations: [],
  tokens: null,
  isLoading: false,
  isAuthenticated: false,
  isLoadingOrganizations: false,
};

function getStoredTokens(): Tokens | null {
  if (typeof window === 'undefined') return null;
  const stored = localStorage.getItem(TOKENS_KEY);
  if (!stored) return null;
  try {
    return JSON.parse(stored);
  } catch {
    return null;
  }
}

function getStoredUser(): User | null {
  if (typeof window === 'undefined') return null;
  const stored = localStorage.getItem(USER_KEY);
  if (!stored) return null;
  try {
    return JSON.parse(stored);
  } catch {
    return null;
  }
}

function storeAuth(user: User, tokens: Tokens): void {
  localStorage.setItem(TOKENS_KEY, JSON.stringify(tokens));
  localStorage.setItem(USER_KEY, JSON.stringify(user));
}

function storeActiveOrg(org: Organization | null): void {
  if (org) {
    localStorage.setItem(ACTIVE_ORG_KEY, JSON.stringify(org));
  } else {
    localStorage.removeItem(ACTIVE_ORG_KEY);
  }
}

function getStoredActiveOrg(): Organization | null {
  if (typeof window === 'undefined') return null;
  const stored = localStorage.getItem(ACTIVE_ORG_KEY);
  if (!stored) return null;
  try {
    return JSON.parse(stored);
  } catch {
    return null;
  }
}

function storeUserOrgs(orgs: UserOrganization[]): void {
  localStorage.setItem(USER_ORGS_KEY, JSON.stringify(orgs));
}

function getStoredUserOrgs(): UserOrganization[] {
  if (typeof window === 'undefined') return [];
  const stored = localStorage.getItem(USER_ORGS_KEY);
  if (!stored) return [];
  try {
    return JSON.parse(stored);
  } catch {
    return [];
  }
}

/**
 * Server answers are cached by address alone, so they have to go whenever the
 * person or organization they were fetched for changes. SWR then also ignores
 * answers that are still on their way. Call this after the stored tokens have
 * changed, because components on screen ask again right away.
 */
function clearCachedAnswers(): void {
  void mutate(() => true, undefined, { revalidate: true });
}

function clearAuth(): void {
  localStorage.removeItem(TOKENS_KEY);
  localStorage.removeItem(USER_KEY);
  localStorage.removeItem(ACTIVE_ORG_KEY);
  localStorage.removeItem(USER_ORGS_KEY);
  clearCachedAnswers();
}

const hasExpired = (tokens: Tokens) => new Date(tokens.expires_at) <= new Date();

/** Without a complete answer in time, this fails like any network error. */
async function askServer(path: string, init: RequestInit, timeoutMs: number) {
  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetch(`${API_BASE}${path}`, { ...init, signal: controller.signal });
    return { response, data: response.ok ? await response.json() : null };
  } finally {
    clearTimeout(timeoutId);
  }
}

/**
 * Only a refusal by the server ends a session. An outage, a timeout or any other
 * answer keeps it. The server refuses in JSON; a firewall sends its own 403 page.
 */
function isRefusal({ status, headers }: Response): boolean {
  return status === 401 || (status === 403 && !!headers.get('content-type')?.includes('json'));
}

type Renewal = Tokens | 'refused' | null;

let lastTurn: Promise<Renewal> = Promise.resolve(null);

/** One renewal at a time in all tabs. Pages without HTTPS have no locks, and only share a tab's turns. */
async function inTurn(work: () => Promise<Renewal>): Promise<Renewal> {
  if (navigator.locks) return navigator.locks.request('aragora_renew_sign_in', work);
  lastTurn = lastTurn.then(work);
  return lastTurn;
}

/**
 * Exchange the refresh token for new tokens. It works only once, and all tabs share it, so a
 * tab whose token is no longer the stored one takes the stored tokens. Null means: no new tokens.
 */
function renewTokens(userId: string | undefined, own: Tokens | null): Promise<Renewal> {
  const storedTokens = () => (userId && getStoredUser()?.id === userId ? getStoredTokens() : null);

  return inTurn(async () => {
    const sent = storedTokens();
    if (!sent?.refresh_token) return null;
    if (own && own.refresh_token !== sent.refresh_token) return sent;

    try {
      const { response, data } = await askServer('/api/auth/refresh', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ refresh_token: sent.refresh_token }),
      }, RENEWAL_TIMEOUT_MS);
      const tokens: Tokens | undefined = data?.tokens;

      // Signed out, or someone else signed in, while the server was answering.
      const current = storedTokens();
      if (current?.refresh_token !== sent.refresh_token) return current;

      if (isRefusal(response)) return 'refused';
      if (!tokens?.access_token) throw new Error(`status ${response.status}`);
      localStorage.setItem(TOKENS_KEY, JSON.stringify(tokens));
      return tokens;
    } catch (err) {
      logger.warn('[AuthContext] Could not renew the sign-in, keeping it:', err);
      return null;
    }
  });
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<AuthState>({
    user: null,
    organization: null,
    organizations: [],
    tokens: null,
    isLoading: true,
    isAuthenticated: false,
    isLoadingOrganizations: false,
  });

  // Track whether we've already attempted to fetch organizations this session
  // to prevent infinite refetch loops when the endpoint returns 403/empty
  const orgsFetchAttemptedRef = useRef(false);

  const endSession = useCallback((reason: string) => {
    clearAuth();
    setState(SIGNED_OUT);
    window.dispatchEvent(new CustomEvent('auth:session-expired', { detail: { reason } }));
  }, []);

  const renewSession = useCallback(async (userId: string | undefined, own: Tokens | null) => {
    const tokens = await renewTokens(userId, own);
    if (tokens === 'refused') endSession('refresh_rejected');
    if (!tokens || tokens === 'refused') return false;

    setState(prev => (prev.user?.id === userId ? { ...prev, tokens } : prev));
    // Requests made with the expired token were refused, and refused requests are not repeated.
    if (own && hasExpired(own)) void mutate(() => true);
    return true;
  }, [endSession]);

  // Fetch user's organizations
  const fetchOrganizations = useCallback(async (accessToken: string): Promise<UserOrganization[]> => {
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 10_000);

    try {
      const response = await fetch(`${API_BASE}/api/v1/user/organizations`, {
        headers: {
          'Authorization': `Bearer ${accessToken}`,
        },
        signal: controller.signal,
      });

      clearTimeout(timeoutId);

      if (response.ok) {
        const data = await response.json();
        return data.organizations || [];
      }
      return [];
    } catch {
      clearTimeout(timeoutId);
      return [];
    }
  }, []);

  // Refresh organizations list
  // NOTE: Uses getStoredTokens() instead of state.tokens to avoid
  // dependency on the tokens object reference (which changes on every state update)
  const refreshOrganizations = useCallback(async () => {
    const tokens = getStoredTokens();
    if (!tokens?.access_token) return;

    setState(prev => ({ ...prev, isLoadingOrganizations: true }));

    try {
      const orgs = await fetchOrganizations(tokens.access_token);
      storeUserOrgs(orgs);
      orgsFetchAttemptedRef.current = true;
      setState(prev => ({
        ...prev,
        organizations: orgs,
        isLoadingOrganizations: false,
      }));
    } catch {
      orgsFetchAttemptedRef.current = true;
      setState(prev => ({ ...prev, isLoadingOrganizations: false }));
    }
  }, [fetchOrganizations]);

  // Switch organization context
  const switchOrganization = useCallback(async (orgId: string, setAsDefault = false): Promise<{ success: boolean; error?: string }> => {
    const tokens = getStoredTokens();
    if (!tokens?.access_token) {
      return { success: false, error: 'Not authenticated' };
    }

    try {
      const response = await fetch(`${API_BASE}/api/v1/user/organizations/switch`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Authorization': `Bearer ${tokens.access_token}`,
        },
        body: JSON.stringify({ org_id: orgId, set_as_default: setAsDefault }),
      });

      const data = await response.json();

      if (!response.ok) {
        return { success: false, error: data.error || 'Failed to switch organization' };
      }

      const newOrg = data.organization;
      storeActiveOrg(newOrg);

      // Update organizations list if default was changed
      setState(prev => {
        if (setAsDefault && prev.organizations.length > 0) {
          const updatedOrgs = prev.organizations.map(o => ({
            ...o,
            is_default: o.org_id === orgId,
          }));
          storeUserOrgs(updatedOrgs);
          return { ...prev, organization: newOrg, organizations: updatedOrgs };
        }
        return { ...prev, organization: newOrg };
      });

      // If a new token was issued with org context, update it
      if (data.access_token) {
        const newTokens = {
          ...tokens,
          access_token: data.access_token,
        };
        localStorage.setItem(TOKENS_KEY, JSON.stringify(newTokens));
        setState(prev => ({
          ...prev,
          tokens: newTokens,
        }));
      }
      clearCachedAnswers();

      return { success: true };
    } catch {
      return { success: false, error: 'Network error. Please try again.' };
    }
  }, []);

  // Get current org role
  const getCurrentOrgRole = useCallback((): 'member' | 'admin' | 'owner' | null => {
    if (!state.organization) return null;
    const membership = state.organizations.find(o => o.org_id === state.organization?.id);
    return membership?.role || null;
  }, [state.organization, state.organizations]);

  // Check for stored auth on mount and validate tokens
  useEffect(() => {
    let active = true;

    const validateStoredSession = async () => {
      const showStored = (isLoading: boolean) => {
        const tokens = getStoredTokens();
        const user = getStoredUser();
        if (!tokens || !user) {
          setState(SIGNED_OUT);
          return null;
        }
        setState(({ tokens: shown }) => ({
          user,
          organization: getStoredActiveOrg(),
          organizations: getStoredUserOrgs(),
          // Pages load their data again when this object changes, so keep it while the tokens are the same.
          tokens: shown?.access_token === tokens.access_token ? shown : tokens,
          isLoading,
          isAuthenticated: true,
          isLoadingOrganizations: false,
        }));
        return { user, tokens };
      };

      const known = getStoredTokens();
      if (known && getStoredUser() && hasExpired(known)) {
        // Signed in and loading: the signed-out page must not appear while this runs.
        showStored(true);
        await Promise.race([
          renewSession(getStoredUser()?.id, known),
          new Promise(resolve => setTimeout(resolve, OPENING_WAIT_MS)),
        ]);
        if (!active) return;
      }

      // Optimistic: show dashboard immediately with cached data.
      // Backend validation happens in the background below.
      const shown = showStored(false);
      // The check would refuse an expired token, although it can still be renewed later.
      if (!shown || (hasExpired(shown.tokens) && shown.tokens.refresh_token)) return;
      const { user, tokens } = shown;

      try {
        const { response, data } = await askServer('/api/auth/me', {
          headers: { 'Authorization': `Bearer ${tokens.access_token}` },
        }, OPENING_WAIT_MS);

        // Ignore the answer if the sign-in was ended, renewed or replaced meanwhile.
        if (!active || getStoredTokens()?.access_token !== tokens.access_token) return;
        if (isRefusal(response)) {
          endSession('validation_failed');
          return;
        }
        if (!data) throw new Error(`status ${response.status}`);

        storeAuth(data.user || user, tokens);
        storeActiveOrg(data.organization ?? getStoredActiveOrg());
        storeUserOrgs(data.organizations || getStoredUserOrgs());
        showStored(false);
      } catch (err) {
        logger.warn('[AuthContext] Could not check the stored session, keeping it:', err);
      }
    };

    validateStoredSession();

    return () => {
      active = false;
    };
  }, [endSession, renewSession]);

  // Fetch organizations when authenticated (once per session)
  // Guard with orgsFetchAttemptedRef to prevent infinite loop when
  // the endpoint returns 403 or empty array (organizations.length stays 0)
  useEffect(() => {
    if (
      !state.isLoading
      && state.isAuthenticated
      && state.tokens?.access_token
      && state.organizations.length === 0
      && !orgsFetchAttemptedRef.current
    ) {
      refreshOrganizations();
    }
  }, [
    state.isAuthenticated,
    state.isLoading,
    state.tokens?.access_token,
    state.organizations.length,
    refreshOrganizations,
  ]);

  const login = useCallback(async (email: string, password: string) => {
    try {
      const response = await fetch(`${API_BASE}/api/auth/login`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email, password }),
      });

      const data = await response.json();

      if (!response.ok) {
        return { success: false, error: data.error || 'Login failed' };
      }

      const { user, tokens } = data;
      const organization = data.organization || null;
      const organizations = data.organizations || [];

      storeAuth(user, tokens);
      storeActiveOrg(organization);
      storeUserOrgs(organizations);
      clearCachedAnswers();

      setState({
        user,
        organization,
        organizations,
        tokens,
        isLoading: false,
        isAuthenticated: true,
        isLoadingOrganizations: false,
      });

      return { success: true };
    } catch {
      return { success: false, error: 'Network error. Please try again.' };
    }
  }, []);

  const register = useCallback(async (
    email: string,
    password: string,
    name?: string,
    organization?: string
  ) => {
    try {
      const response = await fetch(`${API_BASE}/api/auth/register`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email, password, name, organization }),
      });

      const data = await response.json();

      if (!response.ok) {
        return { success: false, error: data.error || 'Registration failed' };
      }

      const { user, tokens } = data;
      const org = data.organization || null;
      const orgs = data.organizations || [];

      storeAuth(user, tokens);
      storeActiveOrg(org);
      storeUserOrgs(orgs);
      clearCachedAnswers();

      setState({
        user,
        organization: org,
        organizations: orgs,
        tokens,
        isLoading: false,
        isAuthenticated: true,
        isLoadingOrganizations: false,
      });

      return { success: true };
    } catch {
      return { success: false, error: 'Network error. Please try again.' };
    }
  }, []);

  const logout = useCallback(async () => {
    try {
      if (state.tokens?.access_token) {
        await fetch(`${API_BASE}/api/auth/logout`, {
          method: 'POST',
          headers: {
            'Authorization': `Bearer ${state.tokens.access_token}`,
          },
        });
      }
    } catch {
      // Ignore logout errors
    }

    clearAuth();
    orgsFetchAttemptedRef.current = false;
    setState(SIGNED_OUT);
  }, [state.tokens?.access_token]);

  const userId = state.user?.id;
  const refreshToken = useCallback(
    () => renewSession(userId, state.tokens),
    [renewSession, userId, state.tokens]
  );

  // Set tokens from OAuth callback - fetches user profile from API
  const setTokens = useCallback(async (accessToken: string, refreshTokenValue: string, signal?: AbortSignal, expiresIn?: number) => {
    logger.debug('[AuthContext] setTokens called');

    // Use server-provided expiry if available, default 1 hour
    const expiresAt = new Date(Date.now() + (expiresIn || 3600) * 1000).toISOString();

    const tokens: Tokens = {
      access_token: accessToken,
      refresh_token: refreshTokenValue,
      expires_at: expiresAt,
    };

    // IMPORTANT: Store tokens IMMEDIATELY (optimistically) before validation
    // This ensures tokens survive page navigation even if validation is slow
    logger.debug('[AuthContext] Storing tokens optimistically...');
    localStorage.setItem(TOKENS_KEY, JSON.stringify(tokens));
    clearCachedAnswers();

    // Fetch user profile using the access token to validate and get user info
    try {
      logger.debug('[AuthContext] Fetching user profile to validate tokens...');
      const PROFILE_FETCH_TIMEOUT_MS = 12_000;

      // Retry logic for network and transient server errors
      let response: Response | null = null;
      let lastError: Error | null = null;

      for (let attempt = 1; attempt <= 3; attempt++) {
        if (signal?.aborted) throw new DOMException('Aborted', 'AbortError');
        const attemptController = new AbortController();
        const timeoutId = setTimeout(() => attemptController.abort(), PROFILE_FETCH_TIMEOUT_MS);
        const onOuterAbort = () => attemptController.abort();
        signal?.addEventListener('abort', onOuterAbort);

        try {
          response = await fetch(`${API_BASE}/api/auth/me`, {
            headers: {
              'Authorization': `Bearer ${accessToken}`,
            },
            signal: attemptController.signal,
          });

          clearTimeout(timeoutId);
          signal?.removeEventListener('abort', onOuterAbort);

          // Retry on 500/502/503/504 (transient server errors)
          if (response.status >= 500 && attempt < 3) {
            logger.warn(`[AuthContext] /me returned ${response.status}, retrying (attempt ${attempt}/3)...`);
            await new Promise(r => setTimeout(r, 1000 * attempt));
            continue;
          }
          break; // Success or non-retryable status, exit loop
        } catch (fetchErr) {
          clearTimeout(timeoutId);
          signal?.removeEventListener('abort', onOuterAbort);

          // External abort (unmount/navigation) should stop immediately.
          if (fetchErr instanceof DOMException && fetchErr.name === 'AbortError' && signal?.aborted) {
            throw fetchErr;
          }

          // Per-attempt timeout should retry like other transient failures.
          if (fetchErr instanceof DOMException && fetchErr.name === 'AbortError') {
            lastError = new Error(`Token validation timed out after ${PROFILE_FETCH_TIMEOUT_MS}ms`);
            logger.warn(`[AuthContext] /me fetch attempt ${attempt} timed out`);
            if (attempt < 3) {
              await new Promise(r => setTimeout(r, 1000 * attempt));
            }
            continue;
          }

          lastError = fetchErr instanceof Error ? fetchErr : new Error(String(fetchErr));
          logger.warn(`[AuthContext] /me fetch attempt ${attempt} failed:`, lastError.message);
          if (attempt < 3) {
            await new Promise(r => setTimeout(r, 1000 * attempt));
          }
        }
      }

      if (!response) {
        // All retries failed - but tokens are stored, user can retry
        logger.error('[AuthContext] All /me fetch attempts failed:', lastError?.message);
        throw new Error('Network error: Unable to validate tokens. Please try again.');
      }

      logger.debug('[AuthContext] /me response:', {
        status: response.status,
        ok: response.ok,
        contentType: response.headers.get('content-type'),
      });

      if (response.ok) {
        const data = await response.json();
        const user = data.user;
        const organization = data.organization || null;
        const organizations = data.organizations || [];

        logger.debug('[AuthContext] User profile fetched successfully:', user?.email);

        // Store user info alongside already-stored tokens
        localStorage.setItem(USER_KEY, JSON.stringify(user));
        storeActiveOrg(organization);
        storeUserOrgs(organizations);

        // Update state - use a callback to ensure state is properly merged
        setState({
          user,
          organization,
          organizations,
          tokens,
          isLoading: false,
          isAuthenticated: true,
          isLoadingOrganizations: false,
        });

        // Small delay to ensure React state update is processed
        await new Promise(r => setTimeout(r, 50));
      } else if (response.status === 401) {
        // 401 means tokens are invalid - clear optimistically stored tokens
        logger.error('[AuthContext] Token validation failed: 401 Unauthorized');
        const contentType = response.headers.get('content-type') || '';
        let errorDetail = '';
        if (contentType.includes('application/json')) {
          try {
            const errData = await response.json();
            errorDetail = errData.error || errData.message || '';
          } catch { /* ignore */ }
        }
        logger.error('[AuthContext] Error detail:', errorDetail || '(no detail)');

        // Clear the optimistically stored tokens
        clearAuth();
        throw new Error('Authentication failed: Invalid tokens');
      } else {
        // Other error (500, 404, etc.) - keep tokens but report error
        // User may be able to retry or the backend may recover
        let body = '';
        try {
          body = await response.text();
        } catch { /* ignore */ }
        logger.error('[AuthContext] /me error response:', { status: response.status, body });
        // Don't clear tokens on server errors - let user retry
        throw new Error(`Server error (${response.status}): ${body || 'No details'}. Please try again.`);
      }
    } catch (err) {
      // Re-throw abort errors without logging (clean unmount)
      if (err instanceof DOMException && err.name === 'AbortError') throw err;
      logger.error('[AuthContext] setTokens error:', err);
      // Re-throw so callback page can handle it
      throw err;
    }
  }, []);

  // Renew the sign-in one minute before it expires, and keep trying while the server is away.
  useEffect(() => {
    if (state.isLoading || !state.tokens?.expires_at) return;

    let timeout: ReturnType<typeof setTimeout>;
    let active = true;
    const renew = async () => {
      const renewed = await refreshToken();
      if (!renewed && active) timeout = setTimeout(renew, RENEWAL_RETRY_MS);
    };
    const timeLeft = new Date(state.tokens.expires_at).getTime() - Date.now();
    timeout = setTimeout(renew, timeLeft > 0 ? Math.max(0, timeLeft - 60000) : RENEWAL_RETRY_MS);
    return () => {
      active = false;
      clearTimeout(timeout);
    };
  }, [state.isLoading, state.tokens?.expires_at, refreshToken]);

  const contextValue = useMemo<AuthContextType>(() => ({
    ...state,
    login,
    register,
    logout,
    refreshToken,
    setTokens,
    switchOrganization,
    refreshOrganizations,
    getCurrentOrgRole,
  }), [
    state,
    login,
    register,
    logout,
    refreshToken,
    setTokens,
    switchOrganization,
    refreshOrganizations,
    getCurrentOrgRole,
  ]);

  return (
    <AuthContext.Provider value={contextValue}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  const context = useContext(AuthContext);
  if (context === undefined) {
    throw new Error('useAuth must be used within an AuthProvider');
  }
  return context;
}

export function useRequireAuth() {
  const auth = useAuth();

  useEffect(() => {
    if (!auth.isLoading && !auth.isAuthenticated) {
      const currentPath = normalizeReturnUrl(window.location.pathname + window.location.search);
      sessionStorage.setItem(RETURN_URL_STORAGE_KEY, currentPath);
      window.location.href = `/auth/login?returnUrl=${encodeURIComponent(currentPath)}`;
    }
  }, [auth.isLoading, auth.isAuthenticated]);

  return auth;
}

// Export types for external use
export type { User, Tokens, Organization, UserOrganization, AuthState, AuthContextType };
