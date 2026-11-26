import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import axios from 'axios';

import AuthScreen from '../components/AuthScreen';
import { installAxiosInterceptors } from '../utils/axiosInterceptors';
import { resetAuthBootstrapForTest, enqueueAuthTransition } from '../utils/authBootstrap';
import {
  getAccessToken,
  resetAuthGenerationForTest,
  getAuthGeneration,
} from '../utils/token';

vi.mock('react-hot-toast', () => ({
  default: { success: vi.fn(), error: vi.fn() },
  Toaster: () => null,
}));

vi.mock('../utils/authDelay', () => ({
  withAuthDelay: (fn) => fn(),
}));

describe('Real Axios Interceptor + AuthScreen + Transition Serialization', () => {
  let ejectInterceptors;
  let origAdapter;
  let origBaseUrl;

  beforeEach(() => {
    resetAuthGenerationForTest();
    resetAuthBootstrapForTest();
    sessionStorage.clear();
    localStorage.clear();
    origAdapter = axios.defaults.adapter;
    origBaseUrl = axios.defaults.baseURL;
    axios.defaults.baseURL = 'http://localhost:5173';
  });

  afterEach(() => {
    if (ejectInterceptors) {
      ejectInterceptors();
      ejectInterceptors = null;
    }
    axios.defaults.adapter = origAdapter;
    axios.defaults.baseURL = origBaseUrl;
  });

  it('keeps visible error, resets loading, and allows subsequent login after real 401 on wrong password', async () => {
    const user = userEvent.setup();
    const expiredEvents = [];
    const onExpired = (e) => expiredEvents.push(e.detail);
    window.addEventListener('cyphr:auth-expired', onExpired);

    axios.defaults.adapter = async (config) => {
      if (config.url === '/api/csrf') {
        return { status: 200, data: { csrf_token: 'csrf-login-test' }, config };
      }
      if (config.url === '/api/login') {
        const body = typeof config.data === 'string' ? JSON.parse(config.data) : config.data;
        if (body.password === 'wrong-password') {
          const err = new Error('Request failed with status code 401');
          err.response = { status: 401, data: { detail: 'Invalid email or password' } };
          err.config = config;
          throw err;
        }
        return {
          status: 200,
          data: {
            bootstrap_proof: 'proof-ok',
            session_binding: 'bind-real-1',
            user: { email: 'user@example.com', fullname: 'Real User' },
            csrf_token: 'csrf-bound-1',
          },
          config,
        };
      }
      if (config.url === '/api/me') {
        return {
          status: 200,
          data: {
            user: { email: 'user@example.com', fullname: 'Real User' },
            session_binding: 'bind-real-1',
          },
          config,
        };
      }
      return { status: 200, data: {}, config };
    };

    const { eject } = installAxiosInterceptors(axios, {
      apiBaseUrl: 'http://localhost:5173',
      windowOrigin: 'http://localhost:5173',
    });
    ejectInterceptors = eject;

    const onAuthSuccess = vi.fn();
    const { container } = render(<AuthScreen onAuthSuccess={onAuthSuccess} />);

    try {
      await user.type(screen.getByLabelText(/Email/i), 'user@example.com');
      await user.type(screen.getByLabelText(/^Password$/i), 'wrong-password');
      await user.click(container.querySelector('button[type="submit"]'));

      await waitFor(() => {
        expect(screen.getByText('Invalid email or password')).toBeInTheDocument();
      });
      expect(expiredEvents).toHaveLength(0);
      expect(onAuthSuccess).not.toHaveBeenCalled();

      // Loading is reset so user can correct password and sign in cleanly
      const pwInput = screen.getByLabelText(/^Password$/i);
      await user.clear(pwInput);
      await user.type(pwInput, 'correct-password');
      await user.click(container.querySelector('button[type="submit"]'));

      await waitFor(() => {
        expect(onAuthSuccess).toHaveBeenCalledWith(
          { email: 'user@example.com', fullname: 'Real User' },
          getAuthGeneration()
        );
      });
      expect(getAccessToken()).toBeNull();
    } finally {
      window.removeEventListener('cyphr:auth-expired', onExpired);
    }
  });

  it('serializes conflicting cookie-mutating auth transitions so late responses never overtake later actions', async () => {
    const timeline = [];
    let releaseFirst;
    const p1 = enqueueAuthTransition(
      () =>
        new Promise((resolve) => {
          timeline.push('t1-start');
          releaseFirst = () => {
            timeline.push('t1-end');
            resolve('first');
          };
        })
    );
    const p2 = enqueueAuthTransition(async () => {
      timeline.push('t2-start');
      timeline.push('t2-end');
      return 'second';
    });

    await waitFor(() => expect(timeline).toEqual(['t1-start']));
    releaseFirst();
    await expect(Promise.all([p1, p2])).resolves.toEqual(['first', 'second']);
    expect(timeline).toEqual(['t1-start', 't1-end', 't2-start', 't2-end']);
  });

  it('attaches X-Session-Binding to authenticated requests and triggers cyphr:auth-expired on 401 mismatch', async () => {
    ejectInterceptors = installAxiosInterceptors(axios, {
      apiBaseUrl: 'http://localhost:5173',
      windowOrigin: 'http://localhost:5173',
    }).eject;
    const expiredEvents = [];
    const onExpired = (ev) => expiredEvents.push(ev.detail);
    window.addEventListener('cyphr:auth-expired', onExpired);

    const seenHeaders = [];
    axios.defaults.adapter = async (config) => {
      const url = config.url || '';
      if (url.endsWith('/api/csrf')) {
        return {
          status: 200,
          statusText: 'OK',
          headers: {},
          config,
          data: { csrf_token: 'csrf-init' },
        };
      }
      if (url.endsWith('/api/login')) {
        return {
          status: 200,
          statusText: 'OK',
          headers: {},
          config,
          data: {
            user: { email: 'alice@example.com', fullname: 'Alice' },
            session_binding: 'binding-alice-1',
            bootstrap_proof: 'proof-1',
            csrf_token: 'csrf-alice',
          },
        };
      }
      if (url.endsWith('/api/me')) {
        return {
          status: 200,
          statusText: 'OK',
          headers: {},
          config,
          data: {
            user: { email: 'alice@example.com', fullname: 'Alice' },
            session_binding: 'binding-alice-1',
          },
        };
      }
      if (url.endsWith('/api/chats')) {
        seenHeaders.push(config.headers['X-Session-Binding']);
        const err = new Error('Session identity mismatch');
        err.response = { status: 401, data: { detail: 'Session identity mismatch' }, headers: {} };
        err.config = config;
        throw err;
      }
      throw new Error(`Unexpected URL: ${url}`);
    };

    try {
      const onAuthSuccess = vi.fn();
      const user = userEvent.setup();
      const { container } = render(<AuthScreen onAuthSuccess={onAuthSuccess} />);
      await user.type(screen.getByLabelText(/Email/i), 'alice@example.com');
      await user.type(screen.getByLabelText(/^Password$/i), 'StrongPass123!');
      await user.click(container.querySelector('button[type="submit"]'));

      await waitFor(() => expect(onAuthSuccess).toHaveBeenCalled());
      await expect(axios.get('/api/chats')).rejects.toThrow();
      expect(seenHeaders).toEqual(['binding-alice-1']);
      expect(expiredEvents.length).toBe(1);
    } finally {
      window.removeEventListener('cyphr:auth-expired', onExpired);
    }
  });
});
