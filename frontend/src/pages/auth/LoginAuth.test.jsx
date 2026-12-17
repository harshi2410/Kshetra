/**
 * @vitest-environment jsdom
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, cleanup, fireEvent } from '@testing-library/react';
import React from 'react';
import { MemoryRouter } from 'react-router-dom';
import AuthContext from '../../auth/AuthContext';
import { MOCK_USERS, authService } from '../../auth/authService';
import * as googleAuth from '../../auth/googleAuth';
import Login from './Login';

vi.mock('../../auth/googleAuth', async (importOriginal) => {
  const actual = await importOriginal();
  return {
    ...actual,
    resolveGoogleClientId: vi.fn(actual.resolveGoogleClientId),
  };
});

describe('Login & Hosted Google Auth', () => {
  const originalFetch = globalThis.fetch;

  beforeEach(() => {
    localStorage.clear();
    vi.restoreAllMocks();
  });

  afterEach(() => {
    cleanup();
    globalThis.fetch = originalFetch;
    googleAuth.setGoogleClientId('');
    vi.unstubAllEnvs();
  });

  it('does not expose any admin credentials or demo shortcuts on Login', async () => {
    vi.mocked(googleAuth.resolveGoogleClientId).mockResolvedValueOnce('');
    globalThis.fetch = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ googleClientId: '' }),
    });

    render(
      <AuthContext.Provider
        value={{
          user: null,
          token: null,
          loading: false,
          isAuthenticated: false,
          login: vi.fn(),
          register: vi.fn(),
          loginWithGoogle: vi.fn(),
          logout: vi.fn(),
          hasRole: () => false,
          hasPermission: () => false,
        }}
      >
        <MemoryRouter>
          <Login />
        </MemoryRouter>
      </AuthContext.Provider>
    );

    const html = document.body.textContent || '';
    expect(html).toContain('Kshetra');
    expect(html).not.toMatch(/LandOS/i);
    expect(html).not.toMatch(/admin@landos\.com/i);
    expect(html).not.toMatch(/admin123/i);
    expect(html).not.toMatch(/Demo Google Account/i);
    expect(html).not.toMatch(/Instant Development Mode/i);

    const googleBtn = screen.getByRole('button', { name: /Continue with Google/i });
    fireEvent.click(googleBtn);
    await screen.findByText(/Google Sign-In Configuration/i);

    const modalHtml = document.body.textContent || '';
    expect(modalHtml).not.toMatch(/Demo Google Account/i);
    expect(modalHtml).not.toMatch(/Instant Development Mode/i);
  });

  it('removes built-in MOCK_USERS and rejects default admin credentials', async () => {
    expect(MOCK_USERS).toEqual([]);
    const originalFetch = globalThis.fetch;
    globalThis.fetch = vi.fn().mockResolvedValue({
      ok: false,
      status: 401,
      json: async () => ({ detail: 'Invalid email or password.' }),
    });
    try {
      await expect(authService.login('admin@landos.com', 'admin123')).rejects.toThrow();
    } finally {
      globalThis.fetch = originalFetch;
    }
  });

  it('omits localhost backend candidates on hosted origins and authenticates via backend or Google userinfo fallback', async () => {
    const originalLocation = window.location;
    Object.defineProperty(window, 'location', {
      configurable: true,
      value: {
        ...originalLocation,
        hostname: 'landos-app.vercel.app',
        origin: 'https://landos-app.vercel.app',
        protocol: 'https:',
      },
    });

    try {
      const candidates = googleAuth.getAuthApiBaseCandidates();
      expect(candidates).toContain('/api/v1');
      expect(candidates.some((c) => c.includes('localhost:8000') || c.includes('127.0.0.1:8000'))).toBe(false);

      // Case 1: Backend /auth/google succeeds
      globalThis.fetch = vi.fn().mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({
          user: { id: 'u1', email: 'user@example.com', name: 'Hosted User', role: 'planner', authProvider: 'google' },
          token: 'backend-jwt-token',
        }),
      });

      const backendResult = await authService.loginWithGoogle({ access_token: 'mock-access-token' });
      expect(backendResult.token).toBe('backend-jwt-token');
      expect(backendResult.user.email).toBe('user@example.com');

      // Case 2: Static host without backend falls back to Google OAuth userinfo
      globalThis.fetch = vi.fn().mockImplementation((url) => {
        if (String(url).includes('googleapis.com/oauth2/v3/userinfo')) {
          return Promise.resolve({
            ok: true,
            status: 200,
            json: async () => ({
              sub: 'sub-123',
              email: 'static-user@gmail.com',
              name: 'Static User',
              picture: 'https://example.com/avatar.png',
            }),
          });
        }
        return Promise.reject(new Error('Network unreachable'));
      });

      const fallbackResult = await authService.loginWithGoogle({ access_token: 'mock-google-token' });
      expect(fallbackResult.user.email).toBe('static-user@gmail.com');
      expect(fallbackResult.user.authProvider).toBe('google');
      expect(fallbackResult.token).toBeTruthy();
    } finally {
      Object.defineProperty(window, 'location', {
        configurable: true,
        value: originalLocation,
      });
    }
  });
});
