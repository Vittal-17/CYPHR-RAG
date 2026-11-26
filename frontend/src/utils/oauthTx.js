const OAUTH_TX_KEY = 'cyphr_oauth_tx';
const LEGACY_OAUTH_TX_VERIFIER_KEY = 'cyphr_oauth_tx_verifier';
const OAUTH_TX_TTL_MS = 5 * 60 * 1000;

const toBase64Url = (bytes) => {
  let binary = '';
  for (let i = 0; i < bytes.length; i += 1) {
    binary += String.fromCharCode(bytes[i]);
  }
  return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
};

const toHex = (buffer) =>
  Array.from(new Uint8Array(buffer))
    .map((b) => b.toString(16).padStart(2, '0'))
    .join('');

export const clearOAuthTransaction = () => {
  try {
    if (typeof sessionStorage !== 'undefined') {
      sessionStorage.removeItem(OAUTH_TX_KEY);
      sessionStorage.removeItem(LEGACY_OAUTH_TX_VERIFIER_KEY);
    }
  } catch {
    // Ignore storage exceptions during cleanup
  }
};

export const createOAuthTransaction = async (provider) => {
  const cryptoObj = globalThis.crypto;
  if (
    !cryptoObj ||
    typeof cryptoObj.getRandomValues !== 'function' ||
    !cryptoObj.subtle ||
    typeof cryptoObj.subtle.digest !== 'function' ||
    typeof sessionStorage === 'undefined'
  ) {
    throw new Error('Secure browser cryptography or session storage is unavailable.');
  }

  const randomBytes = new Uint8Array(32);
  cryptoObj.getRandomValues(randomBytes);
  const verifier = toBase64Url(randomBytes);

  const encoded = new TextEncoder().encode(verifier);
  const digestBuffer = await cryptoObj.subtle.digest('SHA-256', encoded);
  const txChallenge = toHex(digestBuffer);

  try {
    sessionStorage.removeItem(LEGACY_OAUTH_TX_VERIFIER_KEY);
    sessionStorage.setItem(
      OAUTH_TX_KEY,
      JSON.stringify({
        verifier,
        provider: provider || '',
        expiresAt: Date.now() + OAUTH_TX_TTL_MS,
      })
    );
  } catch {
    clearOAuthTransaction();
    throw new Error('Secure session storage is unavailable for OAuth sign-in.');
  }

  return { verifier, txChallenge };
};

export const consumeOAuthTransaction = () => {
  try {
    if (typeof sessionStorage === 'undefined') {
      return null;
    }
    const raw = sessionStorage.getItem(OAUTH_TX_KEY);
    if (!raw) {
      return null;
    }
    const parsed = JSON.parse(raw);
    if (
      !parsed ||
      typeof parsed.verifier !== 'string' ||
      parsed.verifier.length < 16 ||
      typeof parsed.expiresAt !== 'number' ||
      parsed.expiresAt <= Date.now()
    ) {
      return null;
    }
    return parsed.verifier;
  } catch {
    return null;
  } finally {
    clearOAuthTransaction();
  }
};
