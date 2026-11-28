import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import axios from 'axios';
import { installAxiosInterceptors } from '../utils/axiosInterceptors';

const { render, createRoot, fetchCsrfToken } = vi.hoisted(() => {
  const render = vi.fn();
  return { render, createRoot: vi.fn(() => ({ render })), fetchCsrfToken: vi.fn() };
});

vi.mock('axios', () => ({ default: { defaults: {} } }));
vi.mock('react-dom/client', () => ({ default: { createRoot } }));
vi.mock('../App.jsx', () => ({ default: () => null }));
vi.mock('../utils/axiosInterceptors', () => ({
  installAxiosInterceptors: vi.fn(() => ({ fetchCsrfToken })),
}));

describe('browser entry point', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.resetModules();
    document.body.innerHTML = '<div id="root"></div>';
  });

  afterEach(() => vi.unstubAllEnvs());

  it.each([
    [undefined, ''],
    ['https://api.example.test/', 'https://api.example.test'],
  ])('configures Axios and starts the app with API origin %s', async (configured, expected) => {
    vi.stubEnv('VITE_API_BASE_URL', configured);
    await import('../main.jsx');

    expect(axios.defaults).toEqual({ withCredentials: true, baseURL: expected });
    expect(installAxiosInterceptors).toHaveBeenCalledWith(axios, { apiBaseUrl: expected });
    expect(fetchCsrfToken).toHaveBeenCalledOnce();
    expect(createRoot).toHaveBeenCalledWith(document.getElementById('root'));
    expect(render).toHaveBeenCalledOnce();
  });
});
