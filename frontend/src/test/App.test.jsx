import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, it, expect, beforeEach, vi } from 'vitest';
import axios from 'axios';
import toast from 'react-hot-toast';

import App from '../App';
import {
  getAccessToken,
  resetAuthGenerationForTest,
  advanceAuthGeneration,
  setAccessToken,
} from '../utils/token';
import { resetAuthBootstrapForTest, completeSessionBootstrap } from '../utils/authBootstrap';
import { clearOAuthTransaction } from '../utils/oauthTx';

vi.mock('axios');
vi.mock('react-hot-toast');
vi.mock('../utils/authDelay', () => ({
  withAuthDelay: vi.fn(async (action) => action()),
}));

describe('App Integration', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    resetAuthGenerationForTest();
    clearOAuthTransaction();
    resetAuthBootstrapForTest();
    sessionStorage.clear();
    window.history.replaceState({}, document.title, '/');
  });

  it('renders loading overlay while booting and transitions to AuthScreen when unauthenticated', async () => {
    axios.get.mockImplementation((url) => {
      if (url === '/api/me') {
        return Promise.reject(new Error('Unauthenticated'));
      }
      return Promise.resolve({ data: {} });
    });

    render(<App />);

    // Initially displays auth loading overlay while booting
    expect(screen.getByRole('status', { hidden: true })).toBeInTheDocument();

    // After boot completes with 401/unauthenticated, shows AuthScreen
    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Sign in' })).toBeInTheDocument();
    });

    expect(getAccessToken()).toBeNull();
  });

  it('exchanges #oauth_code fragment with tx_verifier, cleans history, uses cookie-first auth, and renders workspace', async () => {
    sessionStorage.setItem(
      'cyphr_oauth_tx',
      JSON.stringify({
        verifier: 'valid-oauth-tx-verifier-1234',
        provider: 'google',
        expiresAt: Date.now() + 60000,
      })
    );
    window.history.replaceState({}, '', '/?other=param#oauth_code=secret-oauth-exchange-code&token=legacy-jwt-ignored');

    axios.post.mockImplementation((url, body) => {
      if (
        url === '/api/auth/oauth/exchange' &&
        body?.code === 'secret-oauth-exchange-code' &&
        body?.tx_verifier === 'valid-oauth-tx-verifier-1234' &&
        body?.include_bearer_fallback === undefined
      ) {
        return Promise.resolve({
          data: {
            bootstrap_proof: 'unused-bootstrap-proof',
            session_binding: 'oauth-binding-1',
            user: { email: 'researcher@cyphr.ai', fullname: 'Dr. Ada Lovelace' },
          },
        });
      }
      return Promise.resolve({ data: {} });
    });

    axios.get.mockImplementation((url) => {
      if (url === '/api/me') {
        return Promise.resolve({
          data: {
            user: { email: 'researcher@cyphr.ai', fullname: 'Dr. Ada Lovelace' },
            session_binding: 'oauth-binding-1',
          },
        });
      }
      if (url === '/api/chats') {
        return Promise.resolve({
          data: [{ chat_id: 'chat-alpha', title: 'Project Arch Review' }],
        });
      }
      if (url === '/api/documents') {
        return Promise.resolve({
          data: [{ filename: 'spec_v1.pdf' }],
        });
      }
      if (url === '/api/chats/chat-alpha') {
        return Promise.resolve({
          data: {
            chat_id: 'chat-alpha',
            messages: [{ id: 'm-1', role: 'user', content: 'What is the latency SLA?' }],
          },
        });
      }
      if (url === '/api/llm/providers') {
        return Promise.resolve({
          data: {
            providers: [
              {
                id: 'gemini',
                name: 'Google Gemini',
                models: [{ id: 'gemini-1.5-flash', name: 'Gemini 1.5 Flash' }],
              },
            ],
            default_provider: 'gemini',
            default_model: 'gemini-1.5-flash',
          },
        });
      }
      return Promise.resolve({ data: {} });
    });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByText('Dr. Ada Lovelace')).toBeInTheDocument();
      expect(screen.getAllByText('Project Arch Review').length).toBeGreaterThanOrEqual(1);
    });

    // Cookie-first auth succeeded so no Bearer fallback token was stored
    expect(getAccessToken()).toBeNull();
    expect(axios.post).not.toHaveBeenCalledWith('/api/auth/bearer-fallback', expect.anything(), expect.anything());
    // Fragment & legacy token were scrubbed and tx state cleared
    expect(window.location.hash).toBe('');
    expect(window.location.search).toBe('?other=param');
    expect(sessionStorage.getItem('cyphr_oauth_tx')).toBeNull();
  });

  it('deduplicates entire bootstrap (exchange, cookie probe, and atomic fallback) across React StrictMode double-mount', async () => {
    sessionStorage.setItem(
      'cyphr_oauth_tx',
      JSON.stringify({
        verifier: 'strictmode-tx-verifier-5678',
        provider: 'github',
        expiresAt: Date.now() + 60000,
      })
    );
    window.history.replaceState({}, '', '/#oauth_code=strictmode-single-use-code');

    const usedProofs = new Set();
    axios.post.mockImplementation((url, body) => {
      if (url === '/api/auth/oauth/exchange') {
        return Promise.resolve({
          data: {
            bootstrap_proof: 'strictmode-bootstrap-proof',
            session_binding: 'strict-binding-1',
            user: { email: 'strict@cyphr.ai', fullname: 'Strict Mode User' },
          },
        });
      }
      if (url === '/api/auth/bearer-fallback') {
        if (usedProofs.has(body?.bootstrap_proof)) {
          return Promise.reject({ response: { status: 401, data: { detail: 'Already used' } } });
        }
        usedProofs.add(body?.bootstrap_proof);
        return Promise.resolve({
          data: { access_token: 'fallback-bearer-jwt-15m', token_type: 'bearer' },
        });
      }
      return Promise.resolve({ data: {} });
    });

    axios.get.mockImplementation((url) => {
      if (url === '/api/me') {
        if (!getAccessToken()) {
          return Promise.reject({ response: { status: 401, data: { detail: 'Not authenticated' } } });
        }
        return Promise.resolve({
          data: { user: { email: 'strict@cyphr.ai', fullname: 'Strict Mode User' }, session_binding: 'strict-binding-1' },
        });
      }
      if (url === '/api/chats' || url === '/api/documents') {
        return Promise.resolve({ data: [] });
      }
      return Promise.resolve({ data: {} });
    });

    render(
      <React.StrictMode>
        <App />
      </React.StrictMode>
    );

    await waitFor(() => {
      expect(screen.getByText('Strict Mode User')).toBeInTheDocument();
    });

    const exchangeCalls = axios.post.mock.calls.filter(([u]) => u === '/api/auth/oauth/exchange');
    const fallbackCalls = axios.post.mock.calls.filter(([u]) => u === '/api/auth/bearer-fallback');
    const meCalls = axios.get.mock.calls.filter(([u]) => u === '/api/me');
    expect(exchangeCalls).toHaveLength(1);
    expect(fallbackCalls).toHaveLength(1);
    expect(meCalls).toHaveLength(2); // 1 initial cookie-only probe + 1 post-fallback verification
    expect(getAccessToken()).toBe('fallback-bearer-jwt-15m');
  });

  it('does not redeem Bearer fallback when /api/me rejects revoked/invalid cookie and clears provisional credentials', async () => {
    sessionStorage.setItem(
      'cyphr_oauth_tx',
      JSON.stringify({
        verifier: 'revoked-probe-verifier-1234',
        provider: 'google',
        expiresAt: Date.now() + 60000,
      })
    );
    window.history.replaceState({}, '', '/#oauth_code=revoked-probe-code');

    axios.post.mockImplementation((url) => {
      if (url === '/api/auth/oauth/exchange') {
        return Promise.resolve({
          data: {
            bootstrap_proof: 'should-not-be-redeemed',
            session_binding: 'revoked-binding-1',
            user: { email: 'revoked@cyphr.ai', fullname: 'Revoked User' },
          },
        });
      }
      return Promise.resolve({ data: {} });
    });

    axios.get.mockImplementation((url) => {
      if (url === '/api/me') {
        return Promise.reject({ response: { status: 401, data: { detail: 'Session expired or revoked' } } });
      }
      return Promise.resolve({ data: {} });
    });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Sign in' })).toBeInTheDocument();
    });
    expect(axios.post).not.toHaveBeenCalledWith('/api/auth/bearer-fallback', expect.anything(), expect.anything());
    expect(getAccessToken()).toBeNull();
    expect(sessionStorage.getItem('cyphr_oauth_tx')).toBeNull();
  });

  it('rejects malformed /api/me, missing oauth session_binding, and stale bootstrap completion', async () => {
    // 1. Missing session_binding on /api/auth/oauth/exchange fails closed
    sessionStorage.setItem(
      'cyphr_oauth_tx',
      JSON.stringify({ verifier: 'missing-bind-verifier-1234', provider: 'google', expiresAt: Date.now() + 60000 })
    );
    window.history.replaceState({}, '', '/#oauth_code=missing-bind-code');
    axios.post.mockResolvedValueOnce({
      data: { bootstrap_proof: 'p', user: { email: 'u@cyphr.ai', fullname: 'U' } },
    });
    const { unmount } = render(<App />);
    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Sign in' })).toBeInTheDocument();
    });
    expect(axios.get.mock.calls.map(([url]) => url)).toEqual(['/api/auth/policy']);
    expect(getAccessToken()).toBeNull();
    unmount();

    // 2. Malformed /api/me on reload fails closed
    vi.clearAllMocks();
    resetAuthBootstrapForTest();
    axios.get.mockImplementation((url) => Promise.resolve(url === '/api/me'
      ? { data: { user: { fullname: 'No Email' } } } : { data: { invite_only: false } }));
    const { unmount: u2 } = render(<App />);
    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Sign in' })).toBeInTheDocument();
    });
    expect(getAccessToken()).toBeNull();
    u2();

    // 3. Stale bootstrap completion after generation advance neither overwrites nor clears newer token
    vi.clearAllMocks();
    resetAuthGenerationForTest();
    let resolveStaleMe;
    axios.get.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveStaleMe = resolve;
        })
    );
    const staleGen = advanceAuthGeneration();
    const stalePromise = completeSessionBootstrap('stale-proof', 'stale-bind', {
      requireSessionBinding: true,
      generation: staleGen,
    });
    await waitFor(() => expect(resolveStaleMe).toBeDefined());
    const newerGen = advanceAuthGeneration();
    setAccessToken('newer-token', newerGen);
    resolveStaleMe({ data: { user: { email: 'stale@cyphr.ai' }, session_binding: 'stale-bind' } });
    await expect(stalePromise).rejects.toThrow(/superseded/i);
    expect(getAccessToken()).toBe('newer-token');
  });

  it('scrubs legacy URL JWT parameters without authenticating them', async () => {
    window.history.replaceState({}, '', '/?token=legacy-query-jwt#access_token=legacy-hash-jwt');
    axios.get.mockImplementation((url) => {
      if (url === '/api/me') {
        return Promise.reject({ response: { status: 401 } });
      }
      return Promise.resolve({ data: {} });
    });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Sign in' })).toBeInTheDocument();
    });
    expect(getAccessToken()).toBeNull();
    expect(window.location.search).toBe('');
    expect(window.location.hash).toBe('');
  });

  it('allows opening and closing the Knowledge Base modal from the header', async () => {
    const user = userEvent.setup();

    axios.get.mockImplementation((url) => {
      if (url === '/api/me') {
        return Promise.resolve({
          data: {
            user: { email: 'dev@cyphr.ai', fullname: 'Dev User' },
          },
        });
      }
      if (url === '/api/chats') {
        return Promise.resolve({
          data: [{ chat_id: 'chat-1', title: 'General QA' }],
        });
      }
      if (url === '/api/documents') {
        return Promise.resolve({
          data: [{ filename: 'guidelines.pdf' }],
        });
      }
      if (url === '/api/chats/chat-1') {
        return Promise.resolve({
          data: { chat_id: 'chat-1', messages: [] },
        });
      }
      if (url === '/api/llm/providers') {
        return Promise.resolve({
          data: {
            providers: [
              {
                id: 'gemini',
                name: 'Google Gemini',
                models: [{ id: 'gemini-1.5-flash', name: 'Gemini 1.5 Flash' }],
              },
            ],
            default_provider: 'gemini',
            default_model: 'gemini-1.5-flash',
          },
        });
      }
      return Promise.resolve({ data: {} });
    });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByText('Dev User')).toBeInTheDocument();
      expect(screen.getAllByText('General QA').length).toBeGreaterThanOrEqual(1);
    });

    // Open Knowledge Base
    const kbButtons = screen.getAllByLabelText('Open knowledge base, 1 document indexed');
    await user.click(kbButtons[0]);

    expect(screen.getByRole('dialog')).toBeInTheDocument();
    expect(screen.getByText('guidelines')).toBeInTheDocument();

    // Close Knowledge Base modal
    const closeBtn = screen.getByLabelText('Close dialog');
    await user.click(closeBtn);

    await waitFor(() => {
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });

    await waitFor(() => {
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });
  });

  it('signs out the user when log out is clicked and redirects to auth screen', async () => {
    const user = userEvent.setup();

    axios.get.mockImplementation((url) => {
      if (url === '/api/me') {
        return Promise.resolve({
          data: {
            user: { email: 'logout@cyphr.ai', fullname: 'Log Out Tester' },
          },
        });
      }
      if (url === '/api/chats') {
        return Promise.resolve({ data: [] });
      }
      if (url === '/api/documents') {
        return Promise.resolve({ data: [] });
      }
      if (url === '/api/llm/providers') {
        return Promise.resolve({
          data: {
            providers: [],
            default_provider: '',
            default_model: '',
          },
        });
      }
      return Promise.resolve({ data: {} });
    });

    axios.post.mockImplementation((url) => {
      if (url === '/api/logout') {
        return Promise.resolve({ data: { message: 'Logged out' } });
      }
      return Promise.resolve({ data: {} });
    });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByText('Log Out Tester')).toBeInTheDocument();
    });

    const logoutBtn = screen.getByLabelText('Log out');
    await user.click(logoutBtn);

    await waitFor(() => {
      expect(axios.post).toHaveBeenCalledWith('/api/logout');
      expect(toast.success).toHaveBeenCalledWith('Signed out');
      expect(screen.getByRole('heading', { name: 'Sign in' })).toBeInTheDocument();
    });

    expect(getAccessToken()).toBeNull();
  });

  it('keeps user in workspace when logout fails with 500 so they can retry, and signs out on 401', async () => {
    const user = userEvent.setup();
    axios.get.mockImplementation((url) => {
      if (url === '/api/me') {
        return Promise.resolve({ data: { user: { email: 'retry@cyphr.ai', fullname: 'Retry User' } } });
      }
      return Promise.resolve({ data: [] });
    });

    axios.post
      .mockRejectedValueOnce({ response: { status: 500, data: { detail: 'Server error' } } })
      .mockRejectedValueOnce({ response: { status: 401, data: { detail: 'Session expired' } } });

    render(<App />);
    await waitFor(() => {
      expect(screen.getByText('Retry User')).toBeInTheDocument();
    });

    await user.click(screen.getByLabelText('Log out'));
    await waitFor(() => {
      expect(toast.error).toHaveBeenCalledWith('Server error');
    });
    expect(screen.getByText('Retry User')).toBeInTheDocument();

    await user.click(screen.getByLabelText('Log out'));
    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Sign in' })).toBeInTheDocument();
    });
    expect(getAccessToken()).toBeNull();
  });

  it('prevents stale async workspace responses from restoring state after logout', async () => {
    const user = userEvent.setup();
    let authenticated = false;
    let resolveChats;
    axios.get.mockImplementation((url) => {
      if (url === '/api/me') {
        if (!authenticated) {
          return Promise.reject({ response: { status: 401, data: { detail: 'Not authenticated' } } });
        }
        return Promise.resolve({
          data: { user: { email: 'race@cyphr.ai', fullname: 'Race User' }, session_binding: 'race-bind' },
        });
      }
      if (url === '/api/chats') {
        return new Promise((resolve) => {
          resolveChats = resolve;
        });
      }
      return Promise.resolve({ data: [] });
    });
    axios.post.mockImplementation((url) => {
      if (url === '/api/login') {
        authenticated = true;
        return Promise.resolve({
          data: {
            bootstrap_proof: 'unused',
            session_binding: 'race-bind',
            user: { email: 'race@cyphr.ai', fullname: 'Race User' },
          },
        });
      }
      if (url === '/api/logout') {
        authenticated = false;
        return Promise.resolve({ data: { message: 'Logged out' } });
      }
      return Promise.resolve({ data: {} });
    });

    const { container } = render(<App />);
    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Sign in' })).toBeInTheDocument();
    });

    await user.type(screen.getByLabelText(/Email/i), 'race@cyphr.ai');
    await user.type(screen.getByLabelText(/^Password$/i), 'password123');
    await user.click(container.querySelector('button[type="submit"]'));

    await waitFor(() => {
      expect(screen.getByText('Race User')).toBeInTheDocument();
    });

    await user.click(screen.getByLabelText('Log out'));
    await waitFor(() => {
      expect(screen.getByRole('heading', { name: 'Sign in' })).toBeInTheDocument();
    });

    resolveChats({ data: [{ chat_id: 'stale-chat', title: 'Stale Chat After Logout' }] });
    await Promise.resolve();
    expect(screen.queryByText('Stale Chat After Logout')).not.toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Sign in' })).toBeInTheDocument();
  });
});
