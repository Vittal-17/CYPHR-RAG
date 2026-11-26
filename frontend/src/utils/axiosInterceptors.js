import {
  getAccessToken,
  getActiveSessionBinding,
  clearAccessToken,
  getAuthGeneration,
} from './token';

const CREDENTIAL_ESTABLISHMENT_PATHS = new Set([
  '/api/login',
  '/api/register',
  '/api/auth/oauth/exchange',
  '/api/auth/bearer-fallback',
]);

const AXIOS_ABSOLUTE_URL_RE = /^([a-z][a-z\d+\-.]*:)?\/\//i;
const EXPLICIT_SCHEME_RE = /^[a-z][a-z\d+\-.]*:/i;

const hasControlChars = (value) => {
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i);
    if (code <= 0x1f || code === 0x7f) return true;
  }
  return false;
};

const getRuntimeWindowOrigin = () => {
  if (typeof window !== 'undefined' && window.location?.origin && window.location.origin !== 'null') {
    return window.location.origin;
  }
  return 'http://localhost';
};

export const resolveTrustedOrigin = (apiBaseUrl = '', windowOrigin = getRuntimeWindowOrigin()) => {
  const candidate = apiBaseUrl ? String(apiBaseUrl).trim() : String(windowOrigin || '').trim();
  if (!candidate || hasControlChars(candidate) || candidate.includes('\\')) return null;
  try {
    const parsed = new URL(candidate);
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
      return null;
    }
    if (parsed.username || parsed.password) {
      return null;
    }
    return parsed.origin;
  } catch {
    return null;
  }
};

/**
 * Mirror Axios buildFullPath + combineURLs semantics accurately.
 */
export const combineAxiosUrl = (baseURL, requestedURL, allowAbsoluteUrls = true) => {
  const url = typeof requestedURL === 'string' ? requestedURL : '';
  const base = typeof baseURL === 'string' ? baseURL : '';
  const isRelativeUrl = !AXIOS_ABSOLUTE_URL_RE.test(url);
  if (base && (isRelativeUrl || allowAbsoluteUrls === false)) {
    if (!url) return base;
    return `${base.replace(/\/+$/, '')}/${url.replace(/^\/+/, '')}`;
  }
  return url;
};

const hasUnsafeRawSyntax = (value) => {
  if (typeof value !== 'string') return true;
  if (hasControlChars(value) || value.includes('\\')) return true;
  if (/^\s/.test(value)) return true;
  const trimmed = value.trim();
  if (trimmed.startsWith('//')) return true;
  if (EXPLICIT_SCHEME_RE.test(trimmed) && !/^https?:\/\//i.test(trimmed)) return true;
  return false;
};

export const isUnsafeBaseUrlOverride = (
  configOrBase,
  { apiBaseUrl = '', windowOrigin = getRuntimeWindowOrigin() } = {}
) => {
  const trustedOrigin = resolveTrustedOrigin(apiBaseUrl, windowOrigin);
  if (!trustedOrigin) return false;

  const isObj = Boolean(configOrBase && typeof configOrBase === 'object');
  if (!isObj || !('baseURL' in configOrBase)) return false;
  const cfgBase = configOrBase.baseURL;
  if (cfgBase === undefined || cfgBase === null) return false;
  if (typeof cfgBase !== 'string') return true;

  const trimmed = cfgBase.trim();
  if (trimmed === '') {
    // Empty baseURL forces browser-relative resolution against windowOrigin, which is off-origin in cross-site mode
    return windowOrigin !== trustedOrigin;
  }
  if (hasUnsafeRawSyntax(cfgBase)) {
    return true;
  }
  try {
    const parsed = new URL(trimmed, windowOrigin);
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return true;
    if (parsed.username || parsed.password) return true;
    return parsed.origin !== trustedOrigin;
  } catch {
    return true;
  }
};

export const resolveFirstPartyTarget = (
  configOrUrl,
  { apiBaseUrl = '', windowOrigin = getRuntimeWindowOrigin() } = {}
) => {
  const trustedOrigin = resolveTrustedOrigin(apiBaseUrl, windowOrigin);
  if (!trustedOrigin) return null;

  const isString = typeof configOrUrl === 'string';
  const rawUrl = isString ? configOrUrl : configOrUrl?.url;
  const allowAbsoluteUrls = isString ? true : configOrUrl?.allowAbsoluteUrls;

  if (typeof rawUrl !== 'string' || !rawUrl.trim() || hasUnsafeRawSyntax(rawUrl)) {
    return null;
  }

  let effectiveBase = '';
  if (isString) {
    effectiveBase = apiBaseUrl ? String(apiBaseUrl).trim() : '';
  } else if (configOrUrl && typeof configOrUrl === 'object') {
    if (isUnsafeBaseUrlOverride(configOrUrl, { apiBaseUrl, windowOrigin })) {
      return null;
    }
    if ('baseURL' in configOrUrl) {
      effectiveBase = typeof configOrUrl.baseURL === 'string' ? configOrUrl.baseURL.trim() : '';
    } else {
      effectiveBase = apiBaseUrl ? String(apiBaseUrl).trim() : '';
    }
  }

  const combined = combineAxiosUrl(effectiveBase, rawUrl.trim(), allowAbsoluteUrls);
  if (!combined || hasUnsafeRawSyntax(combined)) {
    return null;
  }

  try {
    // Browser resolves combined URL against windowOrigin (location.href), never apiBaseUrl
    const resolved = new URL(combined, windowOrigin);
    if (resolved.protocol !== 'http:' && resolved.protocol !== 'https:') {
      return null;
    }
    if (resolved.username || resolved.password) {
      return null;
    }
    if (resolved.origin !== trustedOrigin) {
      return null;
    }
    return resolved;
  } catch {
    return null;
  }
};

export const isFirstPartyUrl = (configOrUrl, opts = {}) =>
  resolveFirstPartyTarget(configOrUrl, opts) !== null;

export const installAxiosInterceptors = (
  axiosInstance,
  { apiBaseUrl = '', windowOrigin } = {}
) => {
  const getOriginOpts = () => ({
    apiBaseUrl: apiBaseUrl || axiosInstance.defaults?.baseURL || '',
    windowOrigin: windowOrigin ?? getRuntimeWindowOrigin(),
  });

  let csrfState = {
    generation: getAuthGeneration(),
    token: null,
    promise: null,
  };

  try {
    csrfState.token = sessionStorage.getItem('cyphr_csrf_token') || null;
  } catch {
    // Ignore sessionStorage access errors in restricted contexts
  }

  const syncCsrfGeneration = () => {
    const currentGen = getAuthGeneration();
    if (csrfState.generation !== currentGen) {
      csrfState = {
        generation: currentGen,
        token: null,
        promise: null,
      };
      try {
        sessionStorage.removeItem('cyphr_csrf_token');
      } catch {
        // Ignore
      }
    }
  };

  const fetchCsrfToken = (force = false, expectedGeneration = getAuthGeneration()) => {
    syncCsrfGeneration();
    if (expectedGeneration !== getAuthGeneration()) {
      return Promise.resolve(null);
    }
    if (force) {
      csrfState = {
        generation: expectedGeneration,
        token: null,
        promise: null,
      };
    }
    if (!csrfState.promise) {
      const fetchGen = expectedGeneration;
      const p = axiosInstance
        .get('/api/csrf', { _authGeneration: fetchGen, _isAuthProbe: true })
        .then((response) => {
          if (fetchGen === getAuthGeneration() && response?.data?.csrf_token) {
            csrfState.generation = fetchGen;
            csrfState.token = response.data.csrf_token;
            try {
              sessionStorage.setItem('cyphr_csrf_token', csrfState.token);
            } catch {
              // Ignore
            }
            return csrfState.token;
          }
          return null;
        })
        .catch(() => {
          if (csrfState.promise === p) {
            csrfState.promise = null;
          }
          return null;
        });
      csrfState.promise = p;
    }
    return csrfState.promise;
  };

  const reqInterceptorId = axiosInstance.interceptors.request.use(async (config) => {
    config.headers = config.headers || {};
    if (config._authGeneration === undefined) {
      config._authGeneration = getAuthGeneration();
    }
    const reqGen = config._authGeneration;
    const opts = getOriginOpts();

    if (isUnsafeBaseUrlOverride(config, opts)) {
      const unsafeErr = new Error('Unsafe baseURL override rejected before credential attachment or dispatch.');
      unsafeErr.isUnsafeBaseUrlError = true;
      return Promise.reject(unsafeErr);
    }

    const resolvedTarget = resolveFirstPartyTarget(config, opts);
    if (!resolvedTarget) {
      return config;
    }

    if (reqGen !== getAuthGeneration()) {
      const staleErr = new Error('Stale request aborted after auth generation change.');
      staleErr.isStaleAuthAbort = true;
      return Promise.reject(staleErr);
    }

    if (resolvedTarget.pathname !== '/api/csrf') {
      const methods = ['post', 'put', 'patch', 'delete'];
      if (methods.includes(config.method?.toLowerCase())) {
        syncCsrfGeneration();
        if (!csrfState.token) {
          await fetchCsrfToken(false, reqGen);
        }
        // Revalidate generation after async CSRF wait and before dispatch
        if (reqGen !== getAuthGeneration()) {
          const staleErr = new Error('Stale request aborted after CSRF wait.');
          staleErr.isStaleAuthAbort = true;
          return Promise.reject(staleErr);
        }
        if (csrfState.token && csrfState.generation === reqGen) {
          config.headers['X-CSRF-Token'] = csrfState.token;
        }
      }
    }

    if (reqGen !== getAuthGeneration()) {
      const staleErr = new Error('Stale request aborted before dispatch.');
      staleErr.isStaleAuthAbort = true;
      return Promise.reject(staleErr);
    }

    const token = getAccessToken();
    if (token) {
      config.headers.Authorization = `Bearer ${token}`;
    }

    const isCredentialEstablishment = CREDENTIAL_ESTABLISHMENT_PATHS.has(resolvedTarget.pathname);
    if (!isCredentialEstablishment && (!config._isAuthProbe || resolvedTarget.pathname === '/api/csrf')) {
      const sessionBinding = getActiveSessionBinding();
      if (sessionBinding) {
        config.headers['X-Session-Binding'] = sessionBinding;
      }
    }

    return config;
  });

  const resInterceptorId = axiosInstance.interceptors.response.use(
    (response) => {
      const reqGen = response?.config?._authGeneration;
      const isFirstParty =
        resolveFirstPartyTarget(response?.config, getOriginOpts()) !== null;

      if (
        isFirstParty &&
        response?.data?.csrf_token &&
        (reqGen === undefined || reqGen === getAuthGeneration())
      ) {
        csrfState = {
          generation: getAuthGeneration(),
          token: response.data.csrf_token,
          promise: null,
        };
        try {
          sessionStorage.setItem('cyphr_csrf_token', csrfState.token);
        } catch {
          // Ignore
        }
      }
      return response;
    },
    async (error) => {
      const reqGen = error?.config?._authGeneration;
      const currentGen = getAuthGeneration();
      const isStaleGeneration = reqGen !== undefined && reqGen !== currentGen;
      const resolvedTarget = error?.config
        ? resolveFirstPartyTarget(error.config, getOriginOpts())
        : null;
      const isFirstParty = resolvedTarget !== null;

      if (
        isFirstParty &&
        !isStaleGeneration &&
        error.response &&
        error.response.status === 403 &&
        typeof error.response.data?.detail === 'string' &&
        error.response.data.detail.includes('CSRF validation failed') &&
        error.config &&
        !error.config._csrfRetry
      ) {
        error.config._csrfRetry = true;
        try {
          sessionStorage.removeItem('cyphr_csrf_token');
        } catch {
          // Ignore
        }
        const retryGen = reqGen ?? currentGen;
        const freshToken = await fetchCsrfToken(true, retryGen);
        if (freshToken && retryGen === getAuthGeneration()) {
          error.config.headers = error.config.headers || {};
          error.config.headers['X-CSRF-Token'] = freshToken;
          return axiosInstance(error.config);
        }
      }

      if (error.response && error.response.status === 429) {
        const headers = error.response.headers;
        let retryAfter;
        if (headers && typeof headers.get === 'function') {
          retryAfter = headers.get('retry-after') || headers.get('Retry-After');
        } else if (headers) {
          retryAfter = headers['retry-after'] || headers['Retry-After'];
        }

        if (retryAfter && !isNaN(retryAfter)) {
          const seconds = parseInt(retryAfter, 10);
          if (seconds > 0) {
            let durationStr;
            if (seconds < 60) {
              durationStr = `${seconds} second${seconds !== 1 ? 's' : ''}`;
            } else if (seconds === 60) {
              durationStr = '1 minute';
            } else if (seconds < 3600) {
              const minutes = Math.round(seconds / 60);
              durationStr = `about ${minutes} minute${minutes !== 1 ? 's' : ''}`;
            } else {
              const hours = Math.round(seconds / 3600);
              durationStr = `about ${hours} hour${hours !== 1 ? 's' : ''}`;
            }

            if (error.response.data && typeof error.response.data.detail === 'string') {
              if (!error.response.data.detail.includes('Try again in')) {
                error.response.data.detail = `${error.response.data.detail} Try again in ${durationStr}.`;
              }
            }
          }
        }
      }

      const isCredentialAttempt =
        Boolean(error?.config?._isAuthProbe) ||
        Boolean(error?.config?._skipAuthExpiredEvent) ||
        (resolvedTarget !== null && CREDENTIAL_ESTABLISHMENT_PATHS.has(resolvedTarget.pathname));

      if (
        isFirstParty &&
        !isStaleGeneration &&
        !isCredentialAttempt &&
        error.response &&
        error.response.status === 401
      ) {
        clearAccessToken(currentGen);
        if (typeof window !== 'undefined') {
          window.dispatchEvent(
            new CustomEvent('cyphr:auth-expired', { detail: { generation: currentGen } })
          );
        }
      }
      return Promise.reject(error);
    }
  );

  return {
    fetchCsrfToken,
    eject: () => {
      axiosInstance.interceptors.request.eject(reqInterceptorId);
      axiosInstance.interceptors.response.eject(resInterceptorId);
    },
  };
};
