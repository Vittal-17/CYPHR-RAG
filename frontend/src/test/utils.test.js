import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import axios from 'axios';
import {
  getAccessToken,
  setAccessToken,
  clearAccessToken,
  getAuthGeneration,
  advanceAuthGeneration,
  resetAuthGenerationForTest,
} from '../utils/token';
import {
  installAxiosInterceptors,
  resolveFirstPartyTarget,
  isFirstPartyUrl,
  isUnsafeBaseUrlOverride,
} from '../utils/axiosInterceptors';
import { withAuthDelay } from '../utils/authDelay';
import {
  createOAuthTransaction,
  consumeOAuthTransaction,
  clearOAuthTransaction,
} from '../utils/oauthTx';

describe('token utils', () => {
  beforeEach(() => {
    resetAuthGenerationForTest();
    localStorage.clear();
  });

  it('stores and retrieves access token in memory without persisting to localStorage', () => {
    expect(getAccessToken()).toBeNull();

    setAccessToken('test-jwt-token-123');
    expect(getAccessToken()).toBe('test-jwt-token-123');
    expect(localStorage.getItem('cyphr_access_token')).toBeNull();
  });

  it('clears in-memory token properly', () => {
    setAccessToken('temp-token');
    expect(getAccessToken()).toBe('temp-token');

    clearAccessToken();
    expect(getAccessToken()).toBeNull();
  });

  it('handles null or empty token passed to setAccessToken', () => {
    setAccessToken('valid-token');
    setAccessToken(null);
    expect(getAccessToken()).toBeNull();
  });

  it('scrubs legacy localStorage token and survives storage exceptions', () => {
    localStorage.setItem('cyphr_access_token', 'legacy-jwt');
    expect(getAccessToken()).toBeNull();
    expect(localStorage.getItem('cyphr_access_token')).toBeNull();

    const removeSpy = vi.spyOn(Storage.prototype, 'removeItem').mockImplementation(() => {
      throw new Error('SecurityError');
    });
    try {
      setAccessToken('mem-token');
      expect(getAccessToken()).toBe('mem-token');
      clearAccessToken();
      expect(getAccessToken()).toBeNull();
    } finally {
      removeSpy.mockRestore();
    }
  });
});

describe('oauthTx utils', () => {
  beforeEach(() => {
    sessionStorage.clear();
    clearOAuthTransaction();
  });

  it('creates Web Crypto verifier, stores in sessionStorage, and consumes once', async () => {
    const { verifier, txChallenge } = await createOAuthTransaction('github');
    expect(verifier.length).toBeGreaterThanOrEqual(32);
    expect(txChallenge).toMatch(/^[0-9a-f]{64}$/);
    expect(sessionStorage.getItem('cyphr_oauth_tx')).toContain(verifier);

    expect(consumeOAuthTransaction()).toBe(verifier);
    expect(sessionStorage.getItem('cyphr_oauth_tx')).toBeNull();
    expect(consumeOAuthTransaction()).toBeNull();
  });

  it('rejects and clears expired OAuth transactions', () => {
    sessionStorage.setItem(
      'cyphr_oauth_tx',
      JSON.stringify({ verifier: 'valid-length-verifier-1234', provider: 'google', expiresAt: Date.now() - 1000 })
    );
    expect(consumeOAuthTransaction()).toBeNull();
    expect(sessionStorage.getItem('cyphr_oauth_tx')).toBeNull();
  });

  it('fails closed when sessionStorage or Web Crypto is unavailable', async () => {
    const origStorage = globalThis.sessionStorage;
    vi.stubGlobal('sessionStorage', {
      getItem: () => null,
      setItem: () => {
        throw new Error('QuotaExceededError');
      },
      removeItem: () => {},
    });
    try {
      await expect(createOAuthTransaction('google')).rejects.toThrow(/session storage/i);
    } finally {
      vi.stubGlobal('sessionStorage', origStorage);
    }

    const origCrypto = globalThis.crypto;
    vi.stubGlobal('crypto', undefined);
    try {
      await expect(createOAuthTransaction('github')).rejects.toThrow(/cryptography/i);
    } finally {
      vi.stubGlobal('crypto', origCrypto);
    }
  });
});

describe('authDelay utils', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('resolves after at least 4000ms delay for fast actions', async () => {
    const action = vi.fn().mockResolvedValue('success-payload');

    const promise = withAuthDelay(action);
    expect(action).toHaveBeenCalled();

    // Fast-forward by 3999ms - should still be pending
    vi.advanceTimersByTime(3999);
    let resolved = false;
    promise.then(() => {
      resolved = true;
    });
    await Promise.resolve();
    expect(resolved).toBe(false);

    // Advance 1ms more to reach 4000ms
    vi.advanceTimersByTime(1);
    await Promise.resolve();
    const result = await promise;
    expect(result).toBe('success-payload');
  });

  it('waits for minDelay even when action fails', async () => {
    const actionError = new Error('Auth failed');
    const action = vi.fn().mockRejectedValue(actionError);

    const promise = withAuthDelay(action);
    let errorCaught = null;
    promise.catch((err) => {
      errorCaught = err;
    });

    vi.advanceTimersByTime(3999);
    await Promise.resolve();
    expect(errorCaught).toBeNull();

    vi.advanceTimersByTime(1);
    await Promise.resolve();
    await expect(promise).rejects.toThrow('Auth failed');
  });
});

describe('authGeneration and axiosInterceptors', () => {
  beforeEach(() => {
    resetAuthGenerationForTest();
    sessionStorage.clear();
  });

  it('ignores stale credential writes/clears from superseded auth generations', () => {
    const genA = getAuthGeneration();
    const genB = advanceAuthGeneration();
    expect(genB).toBeGreaterThan(genA);

    expect(setAccessToken('session-b-token', genB)).toBe(true);
    expect(setAccessToken('stale-session-a-token', genA)).toBe(false);
    expect(getAccessToken()).toBe('session-b-token');

    expect(clearAccessToken(genA)).toBe(false);
    expect(getAccessToken()).toBe('session-b-token');

    expect(clearAccessToken(genB)).toBe(true);
    expect(getAccessToken()).toBeNull();
  });

  it('ignores stale Session A 401 responses arriving after Session B authentication', async () => {
    let rejectSessionARequest;
    let notifyAdapterReached;
    const adapterReached = new Promise((resolve) => {
      notifyAdapterReached = resolve;
    });
    const client = axios.create({
      adapter: (config) => {
        if (config.url === '/api/stale-a') {
          return new Promise((_, reject) => {
            rejectSessionARequest = () =>
              reject({ response: { status: 401, data: { detail: 'Revoked A' } }, config });
            notifyAdapterReached();
          });
        }
        return Promise.resolve({ status: 200, data: {}, config });
      },
    });
    const { eject } = installAxiosInterceptors(client);
    const expiredEvents = [];
    const onExpired = (e) => expiredEvents.push(e.detail);
    window.addEventListener('cyphr:auth-expired', onExpired);

    try {
      const genA = advanceAuthGeneration();
      setAccessToken('token-a', genA);
      const reqA = client.get('/api/stale-a');

      // Wait until the request interceptor has captured genA and reached the adapter
      await adapterReached;

      const genB = advanceAuthGeneration();
      setAccessToken('token-b', genB);

      // Now Session A's request rejects with 401
      rejectSessionARequest();
      await expect(reqA).rejects.toBeTruthy();

      // Session B remains completely intact and no cyphr:auth-expired event fires
      expect(getAccessToken()).toBe('token-b');
      expect(expiredEvents).toHaveLength(0);

      // An active Session B 401 DOES clear Session B and fires cyphr:auth-expired
      const errClient = axios.create({
        adapter: (config) => Promise.reject({ response: { status: 401, data: { detail: 'Expired B' } }, config }),
      });
      const { eject: ejectErr } = installAxiosInterceptors(errClient);
      try {
        await expect(errClient.get('/api/active-b')).rejects.toBeTruthy();
      } finally {
        ejectErr();
      }
      expect(getAccessToken()).toBeNull();
      expect(expiredEvents).toHaveLength(1);
      expect(expiredEvents[0].generation).toBe(genB);
    } finally {
      window.removeEventListener('cyphr:auth-expired', onExpired);
      eject();
    }
  });

  it('rejects protocol-relative, backslash, deceptive-host, and off-origin baseURL targets', () => {
    const opts = { apiBaseUrl: 'https://api.cyphr.cfd', windowOrigin: 'https://app.cyphr.cfd' };
    expect(isFirstPartyUrl('/api/me', opts)).toBe(true);
    expect(isFirstPartyUrl('https://api.cyphr.cfd/api/me', opts)).toBe(true);
    expect(resolveFirstPartyTarget('https://api.cyphr.cfd/api/chats?limit=1', opts)?.origin).toBe(
      'https://api.cyphr.cfd'
    );

    expect(isFirstPartyUrl('//evil.com/api/me', opts)).toBe(false);
    expect(isFirstPartyUrl('/\\evil.com/api/me', opts)).toBe(false);
    expect(isFirstPartyUrl(' //evil.com/api/me', opts)).toBe(false);
    expect(isFirstPartyUrl('https://api.cyphr.cfd.evil.com/api/me', opts)).toBe(false);
    expect(isFirstPartyUrl('https://api.cyphr.cfd:9443/api/me', opts)).toBe(false);
    expect(isFirstPartyUrl('http://api.cyphr.cfd/api/me', opts)).toBe(false);
    expect(isFirstPartyUrl('https://user@api.cyphr.cfd/api/me', opts)).toBe(false);
    expect(isFirstPartyUrl(['javascript', ':alert(1)'].join(''), opts)).toBe(false);
    expect(isFirstPartyUrl({ url: '/api/me', baseURL: 'https://evil.com' }, opts)).toBe(false);
    // Cross-site empty or relative baseURL overrides resolve against windowOrigin, not apiBaseUrl
    expect(isFirstPartyUrl({ url: '/api/me', baseURL: '' }, opts)).toBe(false);
    expect(isFirstPartyUrl({ url: '/api/me', baseURL: '/proxy' }, opts)).toBe(false);
    expect(isUnsafeBaseUrlOverride({ url: '/api/me', baseURL: '' }, opts)).toBe(true);
    expect(isUnsafeBaseUrlOverride({ url: '/api/me', baseURL: '/proxy' }, opts)).toBe(true);
    expect(isUnsafeBaseUrlOverride({ url: '/api/me', baseURL: '//evil.com' }, opts)).toBe(true);
    // Same-origin empty and relative baseURL remain allowed
    const sameOriginOpts = { apiBaseUrl: '', windowOrigin: 'https://app.cyphr.cfd' };
    expect(isFirstPartyUrl({ url: '/api/me', baseURL: '' }, sameOriginOpts)).toBe(true);
    expect(isFirstPartyUrl({ url: '/api/me', baseURL: '/v1' }, sameOriginOpts)).toBe(true);
  });

  it('rejects unsafe empty, relative, protocol-relative, and off-origin baseURL overrides in real cross-site Axios dispatch', async () => {
    const dispatched = [];
    const crossClient = axios.create({
      baseURL: 'https://api.cyphr.cfd',
      adapter: (config) => {
        dispatched.push({
          url: config.url,
          baseURL: config.baseURL,
          auth: config.headers?.Authorization,
          csrf: config.headers?.['X-CSRF-Token'],
        });
        if (config.url === '/api/csrf') {
          return Promise.resolve({ status: 200, data: { csrf_token: 'csrf-xsite' }, config });
        }
        return Promise.resolve({ status: 200, data: {}, config });
      },
    });
    const { eject } = installAxiosInterceptors(crossClient, {
      apiBaseUrl: 'https://api.cyphr.cfd',
      windowOrigin: 'https://app.vercel.app',
    });

    try {
      setAccessToken('xsite-bearer-secret', getAuthGeneration());

      // Legitimate cross-site API call succeeds with Bearer + CSRF attached
      await crossClient.post('/api/chats', { message: 'hello' });
      expect(dispatched.some((d) => d.url === '/api/chats' && d.auth === 'Bearer xsite-bearer-secret' && d.csrf === 'csrf-xsite')).toBe(true);

      const countBeforeOverrides = dispatched.length;
      for (const badBase of ['', '/relative-proxy', '//evil.com', 'https://api.cyphr.cfd.evil.com', 'https://evil.com']) {
        await expect(
          crossClient.post('/api/chats', { message: 'leak' }, { baseURL: badBase })
        ).rejects.toMatchObject({ isUnsafeBaseUrlError: true });
      }
      // None of the unsafe baseURL overrides reached the adapter / network
      expect(dispatched).toHaveLength(countBeforeOverrides);

      // External absolute URL without unsafe baseURL gets no Bearer or CSRF headers
      await crossClient.post('https://public-cdn.example/ingest', { ok: true });
      const extCall = dispatched[dispatched.length - 1];
      expect(extCall.url).toBe('https://public-cdn.example/ingest');
      expect(extCall.auth).toBeUndefined();
      expect(extCall.csrf).toBeUndefined();
    } finally {
      eject();
    }
  });

  it('does not attach credentials or emit auth-expired for untrusted URLs and credential-attempt 401s', async () => {
    const calls = [];
    const client = axios.create({
      baseURL: 'http://localhost:5173',
      adapter: (config) => {
        calls.push({ url: config.url, baseURL: config.baseURL, headers: { ...config.headers } });
        if (config.url === '/api/login' || config.url?.includes('evil.com')) {
          return Promise.reject({
            response: { status: 401, data: { detail: 'Unauthorized' } },
            config,
          });
        }
        return Promise.resolve({ status: 200, data: {}, config });
      },
    });
    const { eject } = installAxiosInterceptors(client, {
      apiBaseUrl: 'http://localhost:5173',
      windowOrigin: 'http://localhost:5173',
    });
    const expiredEvents = [];
    const onExpired = (e) => expiredEvents.push(e.detail);
    window.addEventListener('cyphr:auth-expired', onExpired);

    try {
      setAccessToken('secret-first-party-token', getAuthGeneration());

      // Untrusted protocol-relative & deceptive URLs get NO Authorization / X-CSRF-Token and do NOT fire auth-expired on 401
      await expect(client.get('//evil.com/steal')).rejects.toBeTruthy();
      await expect(client.get('http://localhost:5173.evil.com/steal')).rejects.toBeTruthy();
      expect(calls[0].headers.Authorization).toBeUndefined();
      expect(calls[1].headers.Authorization).toBeUndefined();
      expect(getAccessToken()).toBe('secret-first-party-token');
      expect(expiredEvents).toHaveLength(0);

      // Credential establishment /api/login 401 does NOT fire auth-expired
      await expect(client.post('/api/login', { email: 'u@e.com', password: 'bad' })).rejects.toBeTruthy();
      expect(expiredEvents).toHaveLength(0);
    } finally {
      window.removeEventListener('cyphr:auth-expired', onExpired);
      eject();
    }
  });

  it('aborts queued mutating requests when auth generation advances during async CSRF fetch and isolates CSRF by generation', async () => {
    let resolveCsrfA;
    const dispatchedUrls = [];
    const client = axios.create({
      baseURL: 'http://localhost:5173',
      adapter: (config) => {
        if (config.url === '/api/csrf') {
          if (config._authGeneration === 0) {
            return new Promise((resolve) => {
              resolveCsrfA = () =>
                resolve({ status: 200, data: { csrf_token: 'csrf-gen-0' }, config });
            });
          }
          return Promise.resolve({ status: 200, data: { csrf_token: 'csrf-gen-1' }, config });
        }
        dispatchedUrls.push({ url: config.url, csrf: config.headers?.['X-CSRF-Token'], gen: config._authGeneration });
        return Promise.resolve({ status: 200, data: {}, config });
      },
    });
    const { eject } = installAxiosInterceptors(client, {
      apiBaseUrl: 'http://localhost:5173',
      windowOrigin: 'http://localhost:5173',
    });

    try {
      const stalePost = client.post('/api/chats', { message: 'stale' });
      await new Promise((r) => {
        setTimeout(r, 0);
      });

      // Advance generation while gen 0's CSRF fetch is still pending
      const gen1 = advanceAuthGeneration();
      setAccessToken('token-gen-1', gen1);

      // Now gen 0 CSRF resolves, but stalePost MUST abort before dispatching!
      resolveCsrfA();
      await expect(stalePost).rejects.toMatchObject({ isStaleAuthAbort: true });
      expect(dispatchedUrls).toHaveLength(0);

      // New request in gen 1 must fetch fresh csrf-gen-1 rather than reusing csrf-gen-0
      await client.post('/api/chats', { message: 'fresh' });
      expect(dispatchedUrls).toEqual([{ url: '/api/chats', csrf: 'csrf-gen-1', gen: gen1 }]);
    } finally {
      eject();
    }
  });
});
