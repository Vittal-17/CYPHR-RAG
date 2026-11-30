import React from 'react';
import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import axios from 'axios';

import AuthScreen from '../components/AuthScreen';
import ChatBox from '../components/ChatBox';
import Composer from '../components/Composer';
import FreeLLMQuotaStatus from '../components/FreeLLMQuotaStatus';
import useFreeLLMUsage from '../hooks/useFreeLLMUsage';

vi.mock('axios');

const quota = (used, overrides = {}) => ({
  account_id: 'first', availability: 'ready', tokens_used: used, tokens_limit: 10_000,
  tokens_remaining: Math.max(0, 10_000 - used), requests_used: 1, requests_limit: 100,
  requests_remaining: 99, observed_at: new Date().toISOString(), reset_at: '2026-12-01T00:00:00Z', ...overrides,
});
const deferred = () => {
  let resolve;
  const promise = new Promise((finish) => { resolve = finish; });
  return { promise, resolve };
};
const status = () => screen.getByRole('status', { name: 'FreeLLM usage' });
const tick = (ms) => act(async () => vi.advanceTimersByTimeAsync(ms));
const useClock = (date) => {
  vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout', 'performance'] });
  vi.setSystemTime(new Date(date));
};
const storageEvent = () => new StorageEvent('storage', {
  key: 'cyphr:freellm-usage-invalidated', newValue: '{"tokens_remaining":99}',
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  axios.get.mockReset();
  axios.post.mockReset();
});

it('hides registration and OAuth in invite-only mode', () => {
  render(<AuthScreen inviteOnly />);
  expect(screen.getByText(/approved beta account/)).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: /register|google|github/i })).not.toBeInTheDocument();
});

it('shows one live banner at 90%, 99.99% and 100%, then hides it after reset', () => {
  const { rerender } = render(<FreeLLMQuotaStatus usage={quota(8_999)} />);
  const banner = status();
  expect(banner).toBeEmptyDOMElement();
  for (const [used, percent] of [[9000, '90%'], [9999, '99.99%'], [10_000, '100%']]) {
    rerender(<FreeLLMQuotaStatus usage={quota(used, used === 10_000
      ? { availability: 'exhausted', limit_reason: 'account' } : {})} />);
    expect(status()).toBe(banner);
    expect(banner).toHaveTextContent(percent);
    expect(banner).toHaveAttribute('aria-atomic', 'true');
    expect(banner.querySelector('time')).toHaveAttribute('datetime', '2026-12-01T00:00:00Z');
    const localTime = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'long' })
      .format(new Date('2026-12-01T00:00:00Z'));
    expect(banner.querySelector('time').textContent).toBe(localTime);
  }
  expect(banner).toHaveTextContent('0 tokens left');
  rerender(<FreeLLMQuotaStatus usage={quota(0)} />);
  expect(banner).toBeEmptyDOMElement();
});

it('uses the configured request and token totals, including an early request cap', () => {
  const { rerender } = render(<Composer beta value="" usage={quota(1, {
    tokens_limit: 1235, tokens_remaining: 1234, requests_used: 9, requests_limit: 10, requests_remaining: 1,
  })} />);
  expect(status()).toHaveTextContent('1 / 1,235 tokens used');
  expect(status()).toHaveTextContent('9 / 10 requests used (90%)');
  rerender(<Composer beta value="" usage={quota(1, {
    availability: 'exhausted', limit_reason: 'account',
    tokens_limit: 1235, tokens_remaining: 1234, requests_used: 10, requests_limit: 10, requests_remaining: 0,
  })} />);
  expect(status()).toHaveTextContent('Account daily allowance exhausted');
  expect(status()).toHaveTextContent('1,234 tokens left');
  expect(screen.queryByLabelText(/Add a PDF/)).not.toBeInTheDocument();
});

it.each([
  [{ availability: 'disabled' }, 'Disabled'],
  [{ availability: 'unavailable' }, 'Quota service unavailable'],
  [{ availability: 'unknown' }, 'Usage data missing'],
  [{ availability: 'busy' }, 'Busy'],
  [{ availability: 'throttled', limit_reason: 'upstream' }, 'Upstream rate limit'],
  [{ availability: 'exhausted', limit_reason: 'deployment' }, 'Shared daily allowance exhausted'],
  [{ availability: 'exhausted', limit_reason: 'insufficient_reserve' }, 'cannot cover the minimum token reserve'],
])('shows distinct availability when not ready', (usage, label) => {
  render(<FreeLLMQuotaStatus usage={usage} />);
  expect(status()).toHaveTextContent(label);
  expect(status()).not.toHaveTextContent('tokens left');
});

it('keeps the draft when blocked by the send button or Enter', () => {
  const send = vi.fn();
  render(<Composer beta value="Approved question" modelAvailable={false}
    usage={quota(10_000, { availability: 'exhausted', limit_reason: 'account' })} onSubmit={send} />);
  const button = screen.getByRole('button', { name: 'Send message' });
  const input = screen.getByRole('textbox');
  expect(button).toBeDisabled();
  fireEvent.click(button);
  fireEvent.keyDown(input, { key: 'Enter' });
  expect(send).not.toHaveBeenCalled();
  expect(input).toHaveValue('Approved question');
});

it.each([429, 503])('restores the original draft and refreshes after HTTP %s', async (httpStatus) => {
  const refreshed = vi.fn();
  vi.spyOn(window, 'matchMedia').mockReturnValue({
    matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn(),
  });
  axios.post.mockRejectedValueOnce({ response: { status: httpStatus, data: { detail: 'Quota unavailable' } } });
  render(<ChatBox beta providerId="freellm" modelId="free-ai" usage={quota(0)} onGenerationSettled={refreshed} />);
  const input = screen.getByRole('textbox');
  fireEvent.change(input, { target: { value: '  Approved question  ' } });
  fireEvent.keyDown(input, { key: 'Enter' });
  await waitFor(() => expect(input).toHaveValue('  Approved question  '));
  expect(axios.post).toHaveBeenCalledTimes(1);
  expect(refreshed).toHaveBeenCalledTimes(1);
});

it('loads only authenticated quota, rejects a switched account response and ignores superseded sessions', async () => {
  const current = new Date();
  current.setUTCHours(24, 0, 0, 0);
  const old = deferred();
  axios.get.mockReturnValueOnce(old.promise)
    .mockResolvedValueOnce({ data: quota(30) })
    .mockResolvedValueOnce({ data: quota(25, { account_id: 'second', reset_at: current.toISOString() }) });
  const { result, rerender } = renderHook(({ user, session }) => useFreeLLMUsage(user, session), {
    initialProps: { user: null, session: 0 },
  });
  expect(axios.get).not.toHaveBeenCalled();
  rerender({ user: 'first', session: 1 });
  rerender({ user: 'second', session: 2 });
  expect(result.current.usage).toBeNull();
  await waitFor(() => expect(result.current.usage?.availability).toBe('unavailable'));
  await act(async () => old.resolve({ data: quota(22) }));
  expect(result.current.usage?.availability).toBe('unavailable');
  rerender({ user: 'second', session: 3 });
  expect(result.current.usage).toBeNull();
  await waitFor(() => expect(result.current.usage?.tokens_used).toBe(25));
  expect(axios.get.mock.calls.map(([url]) => url)).toEqual(Array(3).fill('/api/llm/freellm/usage'));
});

it('rejects an aborted older response and uses invalidation signals for focus, visibility and other tabs', async () => {
  useClock('2026-11-30T23:58:00Z');
  const old = deferred();
  axios.get.mockReturnValueOnce(old.promise)
    .mockResolvedValue({ data: quota(9000) });
  const { result } = renderHook(() => useFreeLLMUsage('first'));
  act(() => window.dispatchEvent(new Event('focus')));
  act(() => window.dispatchEvent(storageEvent()));
  await tick(1000);
  expect(axios.get).toHaveBeenCalledTimes(2);
  expect(axios.get.mock.calls[0][1].signal.aborted).toBe(true);
  await act(async () => old.resolve({ data: quota(22) }));
  expect(result.current.usage.tokens_used).toBe(9000);
  vi.spyOn(document, 'hidden', 'get').mockReturnValue(true);
  act(() => document.dispatchEvent(new Event('visibilitychange')));
  await tick(31_000);
  expect(axios.get).toHaveBeenCalledTimes(2);
  vi.spyOn(document, 'hidden', 'get').mockReturnValue(false);
  act(() => document.dispatchEvent(new Event('visibilitychange')));
  await tick(1);
  expect(axios.get).toHaveBeenCalledTimes(3);
  act(() => result.current.refreshUsage());
  await tick(1000);
  expect(axios.get).toHaveBeenCalledTimes(4);
  expect(localStorage.getItem('cyphr:freellm-usage-invalidated')).toMatch(/^[0-9a-f.-]+$/);
});

it('invalidates at UTC midnight and displays fresh allowance after a reload', async () => {
  useClock('2026-11-30T23:59:58Z');
  const exhausted = quota(10_000, { availability: 'exhausted', limit_reason: 'account', retry_after_seconds: 2 });
  const midnight = deferred();
  axios.get.mockResolvedValueOnce({ data: exhausted }).mockReturnValueOnce(midnight.promise);
  const { result, unmount } = renderHook(() => useFreeLLMUsage('first'));
  await tick(0);
  expect(result.current.usage.availability).toBe('exhausted');
  await tick(2001);
  expect(result.current.usage).toBeNull();
  const reset = quota(0, { reset_at: '2026-12-02T00:00:00Z' });
  await act(async () => midnight.resolve({ data: reset }));
  expect(result.current.usage.tokens_remaining).toBe(10_000);
  unmount();
  axios.get.mockResolvedValueOnce({ data: reset });
  const reloaded = renderHook(() => useFreeLLMUsage('first'));
  expect(reloaded.result.current.usage).toBeNull();
  await tick(0);
  expect(reloaded.result.current.usage.availability).toBe('ready');
});

it('bounds repeated busy polling and does not invent allowance on transport failure', async () => {
  useClock('2026-11-30T23:58:00Z');
  axios.get.mockResolvedValueOnce({ data: quota(100, { availability: 'busy', retry_after_seconds: 1 }) })
    .mockRejectedValueOnce(new Error('offline'));
  const { result } = renderHook(() => useFreeLLMUsage('first'));
  await tick(2999);
  expect(axios.get).toHaveBeenCalledTimes(1);
  await tick(1);
  expect(result.current.usage).toEqual({ availability: 'unavailable' });
});

it('marks a successful response missing quota counters as unknown', async () => {
  axios.get.mockResolvedValueOnce({ data: { availability: 'ready', account_id: 'first' } });
  const { result } = renderHook(() => useFreeLLMUsage('first'));
  await waitFor(() => expect(result.current.usage).toEqual({ availability: 'unknown' }));
});
