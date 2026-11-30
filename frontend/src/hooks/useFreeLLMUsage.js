import { useCallback, useEffect, useRef, useState } from 'react';
import axios from 'axios';

const CHANNEL = 'cyphr:freellm-usage-invalidated';
const POLL_MS = 30_000;
const RETRY_MIN_MS = 3_000;
const REFRESH_MIN_MS = 1_000;
const TIMEOUT_MS = 8_000;
const DAY_MS = 86_400_000;
const balances = ['tokens_limit', 'tokens_used', 'tokens_remaining',
  'requests_limit', 'requests_used', 'requests_remaining'];
const statesWithBalance = ['ready', 'busy', 'throttled', 'exhausted'];

function hasBalance(data, tillReset) {
  return tillReset > 0 && tillReset <= DAY_MS && data.tokens_limit > 0 && data.requests_limit > 0 &&
    balances.every((key) => Number.isSafeInteger(data[key]) && data[key] >= 0);
}

export default function useFreeLLMUsage(userId, session) {
  const [snapshot, setSnapshot] = useState(null);
  const invalidateRef = useRef(null);

  const refreshUsage = useCallback(() => {
    if (!invalidateRef.current) return;
    invalidateRef.current();
    try {
      // This is an invalidation signal only. The receiving tab fetches as its own account.
      const nonce = globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${performance.now()}`;
      localStorage.setItem(CHANNEL, nonce);
    } catch {
      // Focus and polling still work when storage is blocked.
    }
  }, []);

  useEffect(() => {
    setSnapshot(null);
    if (!userId) return undefined;

    let controller;
    let timer;
    let rollover;
    let scheduledAt = Infinity;
    let lastStart = -Infinity;
    let stopped = false;
    let lastReset = null;
    let lastObserved = -Infinity;

    function publish(data) {
      setSnapshot({ userId, session, data });
    }

    function cancelTimer() {
      clearTimeout(timer);
      scheduledAt = Infinity;
    }

    function schedule(delay) {
      if (stopped || document.hidden) return;
      const now = performance.now();
      const start = Math.max(now + delay, lastStart + REFRESH_MIN_MS);
      if (start >= scheduledAt) return;
      cancelTimer();
      scheduledAt = start;
      timer = setTimeout(load, start - now);
    }

    function invalidate() {
      if (lastReset && Date.now() >= lastReset) {
        controller?.abort();
        lastReset = null;
        publish(null);
      }
      schedule(0);
    }

    function refresh() {
      controller?.abort();
      invalidate();
    }

    async function load() {
      cancelTimer();
      if (document.hidden) return;
      lastStart = performance.now();
      controller?.abort();
      const request = new AbortController();
      controller = request;
      let delay = POLL_MS;
      try {
        const { data } = await axios.get('/api/llm/freellm/usage', { signal: request.signal, timeout: TIMEOUT_MS });
        if (request.signal.aborted) return;
        if (data?.account_id !== userId) throw new Error('Unexpected quota account');
        const observed = Date.parse(data.observed_at);
        if (observed < lastObserved) {
          schedule(RETRY_MIN_MS);
          return;
        }
        if (Number.isFinite(observed)) lastObserved = observed;
        const tillReset = Date.parse(data.reset_at) - observed;
        if (statesWithBalance.includes(data.availability) && !hasBalance(data, tillReset)) {
          publish({ availability: 'unknown' });
          schedule(POLL_MS);
          return;
        }
        // Use the server's clock to schedule rollover, even if the device clock is skewed.
        const remaining = tillReset - (performance.now() - lastStart);
        if (Number.isFinite(remaining) && remaining <= 0) {
          publish(null);
          schedule(RETRY_MIN_MS);
          return;
        }
        clearTimeout(rollover);
        lastReset = remaining > 0 && remaining <= DAY_MS ? Date.now() + remaining : null;
        if (lastReset) rollover = setTimeout(invalidate, lastReset - Date.now());
        publish(data);
        const retry = data.retry_after_seconds;
        if (Number.isSafeInteger(retry) && retry > 0) {
          delay = Math.max(RETRY_MIN_MS, Math.min(POLL_MS, 1000 * retry));
        }
      } catch {
        if (request.signal.aborted) return;
        publish({ availability: 'unavailable' });
      }
      schedule(delay);
    }

    const receive = (event) => {
      if (event.key === CHANNEL) refresh();
    };

    invalidateRef.current = refresh;
    window.addEventListener('focus', invalidate);
    window.addEventListener('storage', receive);
    document.addEventListener('visibilitychange', invalidate);
    load();

    return () => {
      stopped = true;
      controller?.abort();
      cancelTimer();
      clearTimeout(rollover);
      invalidateRef.current = null;
      window.removeEventListener('focus', invalidate);
      window.removeEventListener('storage', receive);
      document.removeEventListener('visibilitychange', invalidate);
    };
  }, [userId, session]);

  const usage = snapshot?.userId === userId && snapshot?.session === session ? snapshot?.data : null;
  return { usage, refreshUsage };
}
