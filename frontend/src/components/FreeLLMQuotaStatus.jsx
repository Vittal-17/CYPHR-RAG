import React from 'react';

const labels = {
  ready: 'Available',
  busy: 'Busy',
  throttled: 'Upstream rate limit',
  disabled: 'Disabled',
  unavailable: 'Quota service unavailable',
  unknown: 'Usage data missing',
};

const limits = {
  account: 'Account daily allowance exhausted',
  deployment: 'Shared daily allowance exhausted',
  insufficient_reserve: 'Remaining allowance cannot cover the minimum token reserve',
};

const formatter = new Intl.NumberFormat();
const percentFormatter = new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 });
const resetFormatter = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'long' });
const count = (value) => Number.isSafeInteger(value) && value >= 0;

function usedBasisPoints(used, limit) {
  if (!count(used) || !count(limit) || limit === 0) return null;
  return Math.floor(Math.min(used, limit) * 10_000 / limit);
}

export default function FreeLLMQuotaStatus({ usage }) {
  const tokenUsage = usedBasisPoints(usage?.tokens_used, usage?.tokens_limit);
  const requestUsage = usedBasisPoints(usage?.requests_used, usage?.requests_limit);
  const utilization = Math.max(tokenUsage ?? 0, requestUsage ?? 0);
  const show = utilization >= 9_000 || usage?.availability !== 'ready';
  const reset = Date.parse(usage?.reset_at);
  const status = usage?.availability === 'exhausted'
    ? limits[usage.limit_reason] || 'Daily allowance exhausted'
    : labels[usage?.availability] || (usage ? labels.unavailable : 'Checking availability');

  return (
    <div role="status" aria-live="polite" aria-atomic="true" aria-label="FreeLLM usage"
      className={show ? 'mt-2 rounded-md border border-ink-faint/20 px-3 py-2 text-center text-label text-ink-dim' : 'sr-only'}>
      {show && (
        <>
          <span>FreeLLM · {status}</span>
          {tokenUsage !== null && count(usage.tokens_remaining) && (
            <span> · {formatter.format(usage.tokens_used)} / {formatter.format(usage.tokens_limit)} tokens used ({percentFormatter.format(tokenUsage / 100)}%) · {formatter.format(usage.tokens_remaining)} tokens left</span>
          )}
          {requestUsage !== null && count(usage.requests_remaining) && (
            <span> · {formatter.format(usage.requests_used)} / {formatter.format(usage.requests_limit)} requests used ({percentFormatter.format(requestUsage / 100)}%) · {formatter.format(usage.requests_remaining)} requests left</span>
          )}
          {Number.isFinite(reset) && (
            <span> · Resets <time dateTime={usage.reset_at}>{resetFormatter.format(reset)}</time></span>
          )}
        </>
      )}
    </div>
  );
}
