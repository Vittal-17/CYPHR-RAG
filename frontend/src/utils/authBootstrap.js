import axios from 'axios';
import {
  setAccessToken,
  clearAccessToken,
  getAuthGeneration,
  setActiveSessionBinding,
  broadcastAuthSessionChange,
  getActiveSessionBinding,
} from './token';
import { consumeOAuthTransaction, clearOAuthTransaction } from './oauthTx';

const LEGACY_URL_CREDENTIAL_PARAMS = ['token', 'access_token', 'id_token', 'jwt'];

let activeBootstrap = null; // { generation, promise }
let authTransitionTail = Promise.resolve();
const inFlightExchangesByCode = new Map();

export const resetAuthBootstrapForTest = () => {
  activeBootstrap = null;
  authTransitionTail = Promise.resolve();
  inFlightExchangesByCode.clear();
};

/**
 * Serialize cookie-mutating auth transitions so a late Set-Cookie response from an
 * earlier transition can never overwrite cookies established or cleared by a later one.
 */
export const enqueueAuthTransition = (taskFn) => {
  const run = authTransitionTail.then(
    () => taskFn(),
    () => taskFn()
  );
  authTransitionTail = run.then(
    () => undefined,
    () => undefined
  );
  return run;
};

export const scrubUrlAuthParams = () => {
  let oauthCode = null;
  let dirty = false;

  const hashParams = window.location.hash
    ? new URLSearchParams(
        window.location.hash.startsWith('#') ? window.location.hash.slice(1) : window.location.hash
      )
    : null;

  if (hashParams) {
    if (hashParams.has('oauth_code')) {
      oauthCode = hashParams.get('oauth_code');
      hashParams.delete('oauth_code');
      dirty = true;
    }
    for (const key of LEGACY_URL_CREDENTIAL_PARAMS) {
      if (hashParams.has(key)) {
        hashParams.delete(key);
        dirty = true;
      }
    }
  }

  const searchParams = window.location.search
    ? new URLSearchParams(window.location.search)
    : null;

  if (searchParams) {
    if (!oauthCode && searchParams.has('oauth_code')) {
      oauthCode = searchParams.get('oauth_code');
      searchParams.delete('oauth_code');
      dirty = true;
    } else if (searchParams.has('oauth_code')) {
      searchParams.delete('oauth_code');
      dirty = true;
    }
    for (const key of LEGACY_URL_CREDENTIAL_PARAMS) {
      if (searchParams.has(key)) {
        searchParams.delete(key);
        dirty = true;
      }
    }
  }

  if (dirty) {
    const remainingQuery = searchParams ? searchParams.toString() : '';
    const remainingHash = hashParams ? hashParams.toString() : '';
    const cleanUrl =
      window.location.pathname +
      (remainingQuery ? `?${remainingQuery}` : '') +
      (remainingHash ? `#${remainingHash}` : '');
    window.history.replaceState({}, document.title, cleanUrl);
  }

  return oauthCode;
};

export const exchangeOAuthCodeOnce = (oauthCode, generation = getAuthGeneration()) => {
  if (!oauthCode) {
    return Promise.resolve(null);
  }
  if (inFlightExchangesByCode.has(oauthCode)) {
    return inFlightExchangesByCode.get(oauthCode);
  }

  const promise = (async () => {
    const txVerifier = consumeOAuthTransaction();
    if (!txVerifier) {
      clearOAuthTransaction();
      throw new Error('Missing or expired OAuth transaction verifier.');
    }
    const res = await axios.post(
      '/api/auth/oauth/exchange',
      { code: oauthCode, tx_verifier: txVerifier },
      { _isAuthProbe: true, _authGeneration: generation }
    );
    return res.data;
  })().finally(() => {
    inFlightExchangesByCode.delete(oauthCode);
  });

  inFlightExchangesByCode.set(oauthCode, promise);
  return promise;
};

const assertValidMeResponse = (meRes, expectedSessionBinding, requireSessionBinding) => {
  const user = meRes?.data?.user;
  if (
    !user ||
    typeof user !== 'object' ||
    Array.isArray(user) ||
    typeof user.email !== 'string' ||
    !user.email.trim()
  ) {
    throw new Error('Malformed session verification response.');
  }
  if (requireSessionBinding) {
    if (typeof expectedSessionBinding !== 'string' || !expectedSessionBinding.trim()) {
      throw new Error('Missing session binding from authentication response.');
    }
    if (
      typeof meRes?.data?.session_binding !== 'string' ||
      meRes.data.session_binding !== expectedSessionBinding
    ) {
      throw new Error('Session binding mismatch.');
    }
  } else if (
    typeof expectedSessionBinding === 'string' &&
    expectedSessionBinding.trim() &&
    meRes?.data?.session_binding !== expectedSessionBinding
  ) {
    throw new Error('Session binding mismatch.');
  }
  return user;
};

const assertSameGeneration = (generation) => {
  if (generation !== getAuthGeneration()) {
    throw new Error('Stale authentication session superseded.');
  }
};

export const completeSessionBootstrap = async (
  bootstrapProof = null,
  expectedSessionBinding = null,
  { requireSessionBinding = false, generation = getAuthGeneration() } = {}
) => {
  assertSameGeneration(generation);
  if (requireSessionBinding && (typeof expectedSessionBinding !== 'string' || !expectedSessionBinding.trim())) {
    clearAccessToken(generation);
    clearOAuthTransaction();
    throw new Error('Missing session binding from authentication response.');
  }

  // Always probe /api/me with cookie-only auth (no Authorization header) first.
  clearAccessToken(generation);
  try {
    const meRes = await axios.get('/api/me', {
      _isAuthProbe: true,
      _authGeneration: generation,
    });
    assertSameGeneration(generation);
    const verifiedUser = assertValidMeResponse(meRes, expectedSessionBinding, requireSessionBinding);
    if (typeof meRes?.data?.session_binding === 'string' && meRes.data.session_binding.trim()) {
      if (!setActiveSessionBinding(meRes.data.session_binding, generation)) {
        throw new Error('Stale authentication session superseded.');
      }
    }
    return verifiedUser;
  } catch (err) {
    if (generation !== getAuthGeneration()) {
      throw err;
    }
    const status = err?.response?.status;
    const detail = err?.response?.data?.detail;
    // Only redeem Bearer fallback when cookies are genuinely missing ("Not authenticated"),
    // never when a presented credential was revoked, expired, invalid, or conflicting.
    if (status === 401 && detail === 'Not authenticated' && bootstrapProof) {
      try {
        const fbRes = await axios.post(
          '/api/auth/bearer-fallback',
          { bootstrap_proof: bootstrapProof },
          { _isAuthProbe: true, _authGeneration: generation }
        );
        assertSameGeneration(generation);
        const token = fbRes?.data?.access_token;
        if (typeof token !== 'string' || !token.trim()) {
          clearAccessToken(generation);
          clearOAuthTransaction();
          throw new Error('Malformed Bearer fallback response.');
        }
        if (!setAccessToken(token, generation)) {
          throw new Error('Stale authentication session superseded.');
        }
        const meRetry = await axios.get('/api/me', {
          _isAuthProbe: true,
          _authGeneration: generation,
        });
        assertSameGeneration(generation);
        const verifiedUser = assertValidMeResponse(meRetry, expectedSessionBinding, requireSessionBinding);
        if (typeof meRetry?.data?.session_binding === 'string' && meRetry.data.session_binding.trim()) {
          if (!setActiveSessionBinding(meRetry.data.session_binding, generation)) {
            throw new Error('Stale authentication session superseded.');
          }
        }
        return verifiedUser;
      } catch (fallbackErr) {
        clearAccessToken(generation);
        clearOAuthTransaction();
        throw fallbackErr;
      }
    }
    clearAccessToken(generation);
    clearOAuthTransaction();
    throw err;
  }
};

export const bootstrapAuthSession = () => {
  const generation = getAuthGeneration();
  if (activeBootstrap && activeBootstrap.generation === generation) {
    return activeBootstrap.promise;
  }

  // Extract oauth_code and scrub URL synchronously on initial invocation
  const oauthCode = scrubUrlAuthParams();

  const runTask = async () => {
    assertSameGeneration(generation);
    if (oauthCode) {
      const exchangeData = await exchangeOAuthCodeOnce(oauthCode, generation);
      assertSameGeneration(generation);
      const user = await completeSessionBootstrap(
        exchangeData?.bootstrap_proof || null,
        exchangeData?.session_binding || null,
        { requireSessionBinding: true, generation }
      );
      broadcastAuthSessionChange(getActiveSessionBinding());
      return user;
    }
    return completeSessionBootstrap(null, null, {
      requireSessionBinding: false,
      generation,
    });
  };

  const promise = (oauthCode ? enqueueAuthTransition(runTask) : runTask()).finally(() => {
    if (activeBootstrap && activeBootstrap.promise === promise) {
      activeBootstrap = null;
    }
  });

  activeBootstrap = { generation, promise };
  return promise;
};
