import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, it, expect, beforeEach, vi } from 'vitest';
import axios from 'axios';
import toast from 'react-hot-toast';

import AuthScreen from '../components/AuthScreen';
import {
  getAccessToken,
  resetAuthGenerationForTest,
  advanceAuthGeneration,
  setAccessToken,
} from '../utils/token';

vi.mock('axios');
vi.mock('react-hot-toast');
vi.mock('../utils/authDelay', () => ({
  withAuthDelay: (fn) => fn(),
}));

describe('components/AuthScreen', () => {
  beforeEach(() => {
    resetAuthGenerationForTest();
    sessionStorage.clear();
    vi.clearAllMocks();
    window.history.replaceState({}, document.title, '/');
  });

  it('renders sign in screen by default with accessible inputs', () => {
    render(<AuthScreen onAuthSuccess={vi.fn()} />);

    expect(screen.getByRole('heading', { name: 'Sign in' })).toBeInTheDocument();
    expect(screen.getByLabelText(/Email/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/^Password$/i)).toBeInTheDocument();
    expect(screen.queryByLabelText(/Full name/i)).not.toBeInTheDocument();
    expect(screen.queryByLabelText(/Confirm password/i)).not.toBeInTheDocument();
  });

  it('switches between Sign In and Register modes', async () => {
    const user = userEvent.setup();
    render(<AuthScreen onAuthSuccess={vi.fn()} />);

    const registerTab = screen.getByRole('button', { name: 'Register' });
    await user.click(registerTab);

    expect(screen.getByRole('heading', { name: 'Create your account' })).toBeInTheDocument();
    expect(screen.getByLabelText(/Full name/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/Confirm password/i)).toBeInTheDocument();

    const signInTab = screen.getByRole('button', { name: 'Sign in' });
    await user.click(signInTab);
    expect(screen.getByRole('heading', { name: 'Sign in' })).toBeInTheDocument();
    expect(screen.queryByLabelText(/Full name/i)).not.toBeInTheDocument();
  });

  it('toggles password visibility between text and password types', async () => {
    const user = userEvent.setup();
    render(<AuthScreen onAuthSuccess={vi.fn()} />);

    const passwordInput = screen.getByLabelText(/^Password$/i);
    expect(passwordInput).toHaveAttribute('type', 'password');

    const toggleBtn = screen.getByLabelText('Show password');
    await user.click(toggleBtn);

    expect(passwordInput).toHaveAttribute('type', 'text');
    expect(screen.getByLabelText('Hide password')).toBeInTheDocument();

    await user.click(screen.getByLabelText('Hide password'));
    expect(passwordInput).toHaveAttribute('type', 'password');
  });

  it('validates email and password requirements on login', async () => {
    const user = userEvent.setup();
    const { container } = render(<AuthScreen onAuthSuccess={vi.fn()} />);
    const submitBtn = container.querySelector('button[type="submit"]');

    // Empty submission
    await user.click(submitBtn);

    expect(screen.getByText('That email address does not look complete.')).toBeInTheDocument();

    // Invalid email
    await user.type(screen.getByLabelText(/Email/i), 'not-an-email');
    await user.click(submitBtn);
    expect(screen.getByText('That email address does not look complete.')).toBeInTheDocument();

    // Missing password
    await user.clear(screen.getByLabelText(/Email/i));
    await user.type(screen.getByLabelText(/Email/i), 'user@example.com');
    await user.click(submitBtn);
    expect(screen.getByText('Enter your password.')).toBeInTheDocument();
  });

  it('validates fullname and password match on registration', async () => {
    const user = userEvent.setup();
    render(<AuthScreen onAuthSuccess={vi.fn()} />);

    await user.click(screen.getByRole('button', { name: 'Register' }));
    const submitBtn = screen.getByRole('button', { name: 'Create account' });

    // Missing name
    await user.click(submitBtn);
    expect(screen.getByText('Enter the name you would like to be called by.')).toBeInTheDocument();

    await user.type(screen.getByLabelText(/Full name/i), 'Marie Curie');
    await user.type(screen.getByLabelText(/Email/i), 'marie@example.com');
    await user.type(screen.getByLabelText(/^Password$/i), 'secret123');
    await user.type(screen.getByLabelText(/Confirm password/i), 'differentpassword');
    await user.click(submitBtn);

    expect(screen.getByText('Those two passwords do not match.')).toBeInTheDocument();
  });

  it('executes cookie-first login without Bearer fallback when /api/me succeeds', async () => {
    const user = userEvent.setup();
    const onAuthSuccess = vi.fn();
    axios.post.mockResolvedValueOnce({
      data: {
        bootstrap_proof: 'proof-should-not-be-used',
        session_binding: 'bind-login-1',
        user: { email: 'user@example.com', fullname: 'John Doe' },
      },
    });
    axios.get.mockResolvedValueOnce({
      data: { user: { email: 'user@example.com', fullname: 'John Doe' }, session_binding: 'bind-login-1' },
    });

    const { container } = render(<AuthScreen onAuthSuccess={onAuthSuccess} />);

    await user.type(screen.getByLabelText(/Email/i), 'user@example.com');
    await user.type(screen.getByLabelText(/^Password$/i), 'correct-password');
    await user.click(container.querySelector('button[type="submit"]'));

    await waitFor(() => {
      expect(axios.post).toHaveBeenCalledWith('/api/login', {
        email: 'user@example.com',
        password: 'correct-password',
      });
      expect(axios.get).toHaveBeenCalledWith(
        '/api/me',
        expect.objectContaining({ _isAuthProbe: true, _authGeneration: expect.any(Number) })
      );
      expect(axios.post).toHaveBeenCalledTimes(1);
      expect(getAccessToken()).toBeNull();
      expect(onAuthSuccess).toHaveBeenCalledWith(
        { email: 'user@example.com', fullname: 'John Doe' },
        expect.any(Number)
      );
      expect(toast.success).toHaveBeenCalledWith('Welcome back');
    });
  });

  it('requests Bearer fallback only when cookie-only /api/me probe returns 401 Not authenticated', async () => {
    const user = userEvent.setup();
    const onAuthSuccess = vi.fn();
    const usedProofs = new Set();
    axios.post.mockImplementation((url, body) => {
      if (url === '/api/login') {
        return Promise.resolve({
          data: {
            bootstrap_proof: 'bootstrap-proof-xyz',
            session_binding: 'bind-fb-1',
            user: { email: 'user@example.com', fullname: 'John Doe' },
          },
        });
      }
      if (url === '/api/auth/bearer-fallback') {
        if (usedProofs.has(body?.bootstrap_proof)) {
          return Promise.reject({ response: { status: 401, data: { detail: 'Already used' } } });
        }
        usedProofs.add(body?.bootstrap_proof);
        return Promise.resolve({
          data: { access_token: 'short-lived-bearer-900s', token_type: 'bearer' },
        });
      }
      return Promise.resolve({ data: {} });
    });
    axios.get
      .mockRejectedValueOnce({ response: { status: 401, data: { detail: 'Not authenticated' } } })
      .mockResolvedValueOnce({
        data: { user: { email: 'user@example.com', fullname: 'John Doe' }, session_binding: 'bind-fb-1' },
      });

    const { container } = render(<AuthScreen onAuthSuccess={onAuthSuccess} />);

    await user.type(screen.getByLabelText(/Email/i), 'user@example.com');
    await user.type(screen.getByLabelText(/^Password$/i), 'correct-password');
    await user.click(container.querySelector('button[type="submit"]'));

    await waitFor(() => {
      expect(axios.post).toHaveBeenNthCalledWith(
        2,
        '/api/auth/bearer-fallback',
        { bootstrap_proof: 'bootstrap-proof-xyz' },
        expect.objectContaining({ _isAuthProbe: true, _authGeneration: expect.any(Number) })
      );
      expect(getAccessToken()).toBe('short-lived-bearer-900s');
      expect(onAuthSuccess).toHaveBeenCalledWith(
        { email: 'user@example.com', fullname: 'John Doe' },
        expect.any(Number)
      );
    });
  });

  it('fails closed on mismatched session_binding without redeeming Bearer fallback', async () => {
    const user = userEvent.setup();
    const onAuthSuccess = vi.fn();
    axios.post.mockResolvedValueOnce({
      data: {
        bootstrap_proof: 'proof-unused-on-mismatch',
        session_binding: 'expected-new-sid-binding',
        user: { email: 'new@example.com', fullname: 'New User' },
      },
    });
    axios.get.mockResolvedValueOnce({
      data: { user: { email: 'stale@example.com', fullname: 'Stale User' }, session_binding: 'stale-old-sid-binding' },
    });

    const { container } = render(<AuthScreen onAuthSuccess={onAuthSuccess} />);
    await user.type(screen.getByLabelText(/Email/i), 'new@example.com');
    await user.type(screen.getByLabelText(/^Password$/i), 'correct-password');
    await user.click(container.querySelector('button[type="submit"]'));

    await waitFor(() => {
      expect(screen.getByText('Those credentials were not accepted.')).toBeInTheDocument();
    });
    expect(axios.post).toHaveBeenCalledTimes(1);
    expect(getAccessToken()).toBeNull();
    expect(onAuthSuccess).not.toHaveBeenCalled();
  });

  it('rejects empty session_binding and malformed /api/me responses without substituting unverified user', async () => {
    const user = userEvent.setup();
    const onAuthSuccess = vi.fn();

    // Missing/empty session_binding
    axios.post.mockResolvedValueOnce({
      data: {
        bootstrap_proof: 'proof-no-binding',
        session_binding: '',
        user: { email: 'unverified@example.com', fullname: 'Unverified' },
      },
    });
    const { container, unmount } = render(<AuthScreen onAuthSuccess={onAuthSuccess} />);
    await user.type(screen.getByLabelText(/Email/i), 'unverified@example.com');
    await user.type(screen.getByLabelText(/^Password$/i), 'correct-password');
    await user.click(container.querySelector('button[type="submit"]'));

    await waitFor(() => {
      expect(screen.getByText('Those credentials were not accepted.')).toBeInTheDocument();
    });
    expect(axios.get).not.toHaveBeenCalled();
    expect(onAuthSuccess).not.toHaveBeenCalled();
    unmount();

    // Malformed /api/me response (missing user.email) must never substitute /api/login user
    vi.clearAllMocks();
    axios.post.mockResolvedValueOnce({
      data: {
        bootstrap_proof: 'proof-valid-binding',
        session_binding: 'bind-malformed',
        user: { email: 'unverified@example.com', fullname: 'Unverified' },
      },
    });
    axios.get.mockResolvedValueOnce({
      data: { user: { fullname: 'Missing Email' }, session_binding: 'bind-malformed' },
    });

    const { container: c2 } = render(<AuthScreen onAuthSuccess={onAuthSuccess} />);
    await user.type(screen.getByLabelText(/Email/i), 'unverified@example.com');
    await user.type(screen.getByLabelText(/^Password$/i), 'correct-password');
    await user.click(c2.querySelector('button[type="submit"]'));

    await waitFor(() => {
      expect(screen.getByText('Those credentials were not accepted.')).toBeInTheDocument();
    });
    expect(onAuthSuccess).not.toHaveBeenCalled();
    expect(getAccessToken()).toBeNull();
  });

  it('ignores stale login completion when auth generation advances before response settles', async () => {
    const user = userEvent.setup();
    const onAuthSuccess = vi.fn();
    let resolveLogin;
    axios.post.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveLogin = resolve;
        })
    );

    const { container } = render(<AuthScreen onAuthSuccess={onAuthSuccess} />);
    await user.type(screen.getByLabelText(/Email/i), 'stale@example.com');
    await user.type(screen.getByLabelText(/^Password$/i), 'correct-password');
    await user.click(container.querySelector('button[type="submit"]'));

    await waitFor(() => expect(resolveLogin).toBeDefined());
    const newerGen = advanceAuthGeneration();
    setAccessToken('newer-session-token', newerGen);

    resolveLogin({
      data: {
        bootstrap_proof: 'stale-proof',
        session_binding: 'stale-bind',
        user: { email: 'stale@example.com', fullname: 'Stale User' },
      },
    });
    await Promise.resolve();
    await Promise.resolve();

    expect(onAuthSuccess).not.toHaveBeenCalled();
    expect(getAccessToken()).toBe('newer-session-token');
  });

  it('initiates GitHub and Google OAuth with sessionStorage verifier and SHA-256 tx_challenge', async () => {
    const user = userEvent.setup();
    const originalLocation = window.location;
    let assignedHref = '';
    Object.defineProperty(window, 'location', {
      configurable: true,
      value: {
        origin: 'http://localhost:5173',
        pathname: '/',
        search: '',
        hash: '',
        get href() {
          return assignedHref;
        },
        set href(val) {
          assignedHref = val;
        },
      },
    });

    try {
      const { unmount } = render(<AuthScreen onAuthSuccess={vi.fn()} />);
      await user.click(screen.getByRole('button', { name: /GitHub/i }));

      await waitFor(() => {
        expect(assignedHref).toContain('/api/auth/github/login?');
        expect(assignedHref).toMatch(/tx_challenge=[0-9a-f]{64}/);
      });
      expect(JSON.parse(sessionStorage.getItem('cyphr_oauth_tx')).provider).toBe('github');
      unmount();

      assignedHref = '';
      render(<AuthScreen onAuthSuccess={vi.fn()} />);
      await user.click(screen.getByRole('button', { name: /Google/i }));

      await waitFor(() => {
        expect(assignedHref).toContain('/api/auth/google/login?');
        expect(assignedHref).toMatch(/tx_challenge=[0-9a-f]{64}/);
      });
      expect(JSON.parse(sessionStorage.getItem('cyphr_oauth_tx')).provider).toBe('google');
    } finally {
      Object.defineProperty(window, 'location', { configurable: true, value: originalLocation });
    }
  });

  it('fails closed on OAuth initiation when sessionStorage throws', async () => {
    const user = userEvent.setup();
    const origStorage = globalThis.sessionStorage;
    vi.stubGlobal('sessionStorage', {
      getItem: () => null,
      setItem: () => {
        throw new Error('SecurityError');
      },
      removeItem: () => {},
    });
    try {
      render(<AuthScreen onAuthSuccess={vi.fn()} />);
      await user.click(screen.getByRole('button', { name: /Google/i }));

      await waitFor(() => {
        expect(screen.getByText(/session storage is unavailable/i)).toBeInTheDocument();
      });
    } finally {
      vi.stubGlobal('sessionStorage', origStorage);
    }
  });

  it('displays API error detail on authentication failure', async () => {
    const user = userEvent.setup();
    axios.post.mockRejectedValueOnce({
      response: { data: { detail: 'Account locked due to too many attempts' } },
    });

    const { container } = render(<AuthScreen onAuthSuccess={vi.fn()} />);

    await user.type(screen.getByLabelText(/Email/i), 'locked@example.com');
    await user.type(screen.getByLabelText(/^Password$/i), 'password');
    await user.click(container.querySelector('button[type="submit"]'));

    await waitFor(() => {
      expect(screen.getByText('Account locked due to too many attempts')).toBeInTheDocument();
    });
  });

  it('extracts error from URL query parameter on OAuth redirect failure and clears tx state', () => {
    sessionStorage.setItem(
      'cyphr_oauth_tx',
      JSON.stringify({ verifier: 'stale-verifier-12345678', provider: 'google', expiresAt: Date.now() + 60000 })
    );
    window.history.replaceState({}, document.title, '/?error=OAuth+authentication+cancelled');
    render(<AuthScreen onAuthSuccess={vi.fn()} />);

    expect(screen.getByText('OAuth authentication cancelled')).toBeInTheDocument();
    expect(sessionStorage.getItem('cyphr_oauth_tx')).toBeNull();
  });
});
