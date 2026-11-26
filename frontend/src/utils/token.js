const LEGACY_TOKEN_KEY = 'cyphr_access_token';
const AUTH_CHANNEL_NAME = 'cyphr-auth';
let inMemoryToken = null;
let inMemorySessionBinding = null;
let authGeneration = 0;

const scrubLegacyToken = () => {
  try {
    if (typeof localStorage !== 'undefined') {
      localStorage.removeItem(LEGACY_TOKEN_KEY);
    }
  } catch {
    // Ignore storage exceptions in strict privacy environments
  }
};

export const getAuthGeneration = () => authGeneration;

export const advanceAuthGeneration = () => {
  authGeneration += 1;
  return authGeneration;
};

export const resetAuthGenerationForTest = () => {
  authGeneration = 0;
  inMemoryToken = null;
  inMemorySessionBinding = null;
  scrubLegacyToken();
};

export const getActiveSessionBinding = () => inMemorySessionBinding;

export const setActiveSessionBinding = (binding, expectedGeneration = null) => {
  if (expectedGeneration !== null && expectedGeneration !== authGeneration) {
    return false;
  }
  inMemorySessionBinding = typeof binding === 'string' && binding.trim() ? binding : null;
  return true;
};

export const clearActiveSessionBinding = (expectedGeneration = null) => {
  if (expectedGeneration !== null && expectedGeneration !== authGeneration) {
    return false;
  }
  inMemorySessionBinding = null;
  return true;
};

export const broadcastAuthSessionChange = (sessionBinding = inMemorySessionBinding) => {
  if (typeof BroadcastChannel !== 'function') return;
  try {
    const channel = new BroadcastChannel(AUTH_CHANNEL_NAME);
    channel.postMessage({ type: 'session-changed', sessionBinding: sessionBinding || null });
    channel.close();
  } catch {
    // Ignore BroadcastChannel errors in restricted contexts
  }
};

export const subscribeAuthSessionChange = (handler) => {
  if (typeof BroadcastChannel !== 'function') return () => {};
  try {
    const channel = new BroadcastChannel(AUTH_CHANNEL_NAME);
    channel.onmessage = (event) => {
      if (event?.data?.type === 'session-changed') {
        handler(event.data);
      }
    };
    return () => {
      try {
        channel.close();
      } catch {
        // Ignore
      }
    };
  } catch {
    return () => {};
  }
};

export const getAccessToken = () => {
  scrubLegacyToken();
  return inMemoryToken;
};

export const setAccessToken = (token, expectedGeneration = null) => {
  scrubLegacyToken();
  if (expectedGeneration !== null && expectedGeneration !== authGeneration) {
    return false;
  }
  inMemoryToken = token || null;
  return true;
};

export const clearAccessToken = (expectedGeneration = null) => {
  if (expectedGeneration !== null && expectedGeneration !== authGeneration) {
    return false;
  }
  inMemoryToken = null;
  inMemorySessionBinding = null;
  scrubLegacyToken();
  return true;
};
