import storage from '../utils/storage.js';
import { getAuthApiBaseCandidates } from './googleAuth.js';

export const MOCK_USERS = [];

const SESSION_NOTICE_KEY = 'kshetra_auth_session_notice';

function isLocalhostHost() {
  if (typeof window === 'undefined') return true;
  const host = window.location.hostname;
  return host === 'localhost' || host === '127.0.0.1' || host === '';
}

export function isMockOrMalformedToken(token) {
  if (!token || typeof token !== 'string') return true;
  const trimmed = token.trim();
  if (!trimmed) return true;
  if (
    trimmed.startsWith('landos-jwt-') ||
    trimmed.startsWith('landos-google-') ||
    trimmed.startsWith('mock-jwt-')
  ) {
    return true;
  }
  const parts = trimmed.split('.');
  return parts.length !== 3 || parts.some((p) => !p);
}

export function setSessionNotice(message) {
  try {
    if (message) {
      sessionStorage.setItem(SESSION_NOTICE_KEY, message);
    } else {
      sessionStorage.removeItem(SESSION_NOTICE_KEY);
    }
  } catch {
    // ignore storage errors
  }
}

export function consumeSessionNotice() {
  try {
    const msg = sessionStorage.getItem(SESSION_NOTICE_KEY);
    if (msg) sessionStorage.removeItem(SESSION_NOTICE_KEY);
    return msg || '';
  } catch {
    return '';
  }
}

function makeAuthError(message, { status = 0, code = 'AUTH_ERROR' } = {}) {
  const err = new Error(message);
  err.status = status;
  err.code = code;
  return err;
}

export const authService = {
  /**
   * Authenticate user with email and password against the real FastAPI backend.
   * Never fabricates mock tokens when the backend is unavailable.
   */
  login: async (emailOrParams, maybePassword) => {
    const params =
      typeof emailOrParams === 'object' && emailOrParams !== null
        ? emailOrParams
        : { email: emailOrParams, password: maybePassword };

    const { email, password, rememberMe = true } = params;
    const cleanEmail = email ? String(email).trim().toLowerCase() : '';

    if (!cleanEmail || !password) {
      throw makeAuthError('Email and password are required.', { status: 400, code: 'VALIDATION_ERROR' });
    }
    if (typeof fetch === 'undefined') {
      throw makeAuthError('Authentication requires network access to the Kshetra backend.', {
        status: 0,
        code: 'NETWORK_ERROR',
      });
    }

    let lastServerError = null;
    for (const baseUrl of getAuthApiBaseCandidates()) {
      try {
        const response = await fetch(`${baseUrl}/auth/login`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ email: cleanEmail, password }),
        });

        if (response.ok) {
          const data = await response.json();
          if (isMockOrMalformedToken(data?.token)) {
            throw makeAuthError('Backend returned an invalid session token.', {
              status: 500,
              code: 'INVALID_SERVER_TOKEN',
            });
          }
          setSessionNotice('');
          storage.setSession(data.token, data.user, rememberMe);
          return data;
        }

        const errJson = await response.json().catch(() => ({}));
        if (response.status === 400 || response.status === 401 || response.status === 403 || response.status === 422) {
          throw makeAuthError(
            errJson.detail || 'Invalid email or password. Please check your credentials.',
            { status: response.status, code: response.status === 403 ? 'FORBIDDEN' : 'UNAUTHORIZED' }
          );
        }
        lastServerError = makeAuthError(
          errJson.detail || `Authentication backend error (HTTP ${response.status}).`,
          { status: response.status, code: 'SERVER_ERROR' }
        );
      } catch (err) {
        if (err?.status && err.status !== 0) {
          throw err;
        }
      }
    }

    if (lastServerError) {
      throw lastServerError;
    }

    throw makeAuthError(
      'Unable to reach Kshetra authentication backend. Make sure the FastAPI server is running.',
      { status: 0, code: 'BACKEND_UNAVAILABLE' }
    );
  },

  /**
   * Register a new user account on the real FastAPI backend.
   * Never creates local mock accounts or mock tokens.
   */
  register: async ({ name, email, password, company = '', rememberMe = true } = {}) => {
    const cleanEmail = email ? email.trim().toLowerCase() : '';
    const cleanName = name ? name.trim() : '';

    if (!cleanName) {
      throw makeAuthError('Full name is required.', { status: 400, code: 'VALIDATION_ERROR' });
    }
    if (!cleanEmail || !cleanEmail.includes('@')) {
      throw makeAuthError('Please enter a valid email address.', { status: 400, code: 'VALIDATION_ERROR' });
    }
    if (!password || password.length < 6) {
      throw makeAuthError('Password must be at least 6 characters long.', { status: 400, code: 'VALIDATION_ERROR' });
    }
    if (typeof fetch === 'undefined') {
      throw makeAuthError('Registration requires network access to the Kshetra backend.', {
        status: 0,
        code: 'NETWORK_ERROR',
      });
    }

    let lastServerError = null;
    for (const baseUrl of getAuthApiBaseCandidates()) {
      try {
        const response = await fetch(`${baseUrl}/auth/register`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ name: cleanName, email: cleanEmail, password, company: company.trim() }),
        });
        if (response.ok) {
          const data = await response.json();
          if (isMockOrMalformedToken(data?.token)) {
            throw makeAuthError('Backend returned an invalid session token.', {
              status: 500,
              code: 'INVALID_SERVER_TOKEN',
            });
          }
          setSessionNotice('');
          storage.setSession(data.token, data.user, rememberMe);
          return data;
        }
        const errJson = await response.json().catch(() => ({}));
        if (response.status === 400 || response.status === 409 || response.status === 422) {
          throw makeAuthError(errJson.detail || 'Registration failed.', {
            status: response.status,
            code: 'REGISTRATION_ERROR',
          });
        }
        lastServerError = makeAuthError(
          errJson.detail || `Registration backend error (HTTP ${response.status}).`,
          { status: response.status, code: 'SERVER_ERROR' }
        );
      } catch (err) {
        if (err?.status && err.status !== 0) {
          throw err;
        }
      }
    }

    if (lastServerError) {
      throw lastServerError;
    }

    throw makeAuthError(
      'Unable to reach Kshetra authentication backend. Make sure the FastAPI server is running.',
      { status: 0, code: 'BACKEND_UNAVAILABLE' }
    );
  },

  /**
   * Sign in with Google OAuth.
   * Always verifies through backend (/api/v1/auth/google) on localhost so a real signed
   * Kshetra token is issued. Static hosted fallback only applies on non-localhost hosts.
   */
  loginWithGoogle: async ({ access_token, id_token, credential, email, name, avatar, rememberMe = true } = {}) => {
    if (!access_token && !id_token && !credential) {
      throw makeAuthError('Google sign-in requires a valid Google OAuth token.', {
        status: 400,
        code: 'VALIDATION_ERROR',
      });
    }

    let lastServerError = null;
    for (const baseUrl of getAuthApiBaseCandidates()) {
      try {
        const response = await fetch(`${baseUrl}/auth/google`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            access_token: access_token || null,
            id_token: id_token || null,
            credential: credential || null,
          }),
        });

        if (response.ok) {
          const data = await response.json();
          setSessionNotice('');
          storage.setSession(data.token, data.user, rememberMe);
          return data;
        }

        const errJson = await response.json().catch(() => ({}));
        if (response.status === 400 || response.status === 401 || response.status === 403) {
          throw makeAuthError(
            errJson.detail || `Google authentication failed with status ${response.status}.`,
            { status: response.status, code: 'UNAUTHORIZED' }
          );
        }
        lastServerError = makeAuthError(
          errJson.detail || `Google authentication backend error (HTTP ${response.status}).`,
          { status: response.status, code: 'SERVER_ERROR' }
        );
      } catch (err) {
        if (err?.status && err.status !== 0) {
          throw err;
        }
      }
    }

    if (lastServerError) {
      throw lastServerError;
    }

    if (isLocalhostHost()) {
      throw makeAuthError(
        'Unable to reach Kshetra backend to complete Google sign-in. Make sure the FastAPI server is running.',
        { status: 0, code: 'BACKEND_UNAVAILABLE' }
      );
    }

    // Hosted static-only fallback (no backend deployed on non-localhost static host)
    let verifiedEmail = email;
    let verifiedName = name;
    let verifiedAvatar = avatar;
    let verifiedSub = null;

    if (!verifiedEmail && access_token) {
      try {
        const infoRes = await fetch('https://www.googleapis.com/oauth2/v3/userinfo', {
          headers: { Authorization: `Bearer ${access_token}` },
        });
        if (infoRes.ok) {
          const profile = await infoRes.json();
          verifiedEmail = profile.email;
          verifiedName = profile.name || profile.given_name;
          verifiedAvatar = profile.picture;
          verifiedSub = profile.sub;
        }
      } catch {
        // handled below
      }
    }

    if (!verifiedEmail) {
      throw makeAuthError('Unable to verify Google account session. Please try again.', {
        status: 401,
        code: 'UNAUTHORIZED',
      });
    }

    const cleanEmail = verifiedEmail.trim().toLowerCase();
    const displayName =
      verifiedName && verifiedName.trim()
        ? verifiedName.trim()
        : cleanEmail.split('@')[0].replace(/[._]/g, ' ').replace(/\b\w/g, (l) => l.toUpperCase());

    const googleUser = {
      id: verifiedSub ? `usr_google_${verifiedSub}` : `usr_google_${Date.now().toString(36)}`,
      name: displayName,
      email: cleanEmail,
      role: 'admin',
      avatar: verifiedAvatar || null,
      permissions: ['*'],
      auth_provider: 'google',
      authProvider: 'google',
      createdAt: new Date().toISOString(),
    };
    const staticToken = `static-google-session-${Date.now()}`;
    storage.setSession(staticToken, googleUser, rememberMe);
    return { user: googleUser, token: staticToken };
  },

  /**
   * Log out active user and clear all session + AI conversation state.
   */
  logout: async () => {
    const token = storage.getToken();
    storage.clearSession();
    setSessionNotice('');
    if (typeof window !== 'undefined') {
      window.dispatchEvent(new CustomEvent('kshetra:logout'));
    }
    if (token && !isMockOrMalformedToken(token) && typeof fetch !== 'undefined') {
      for (const baseUrl of getAuthApiBaseCandidates()) {
        try {
          await fetch(`${baseUrl}/auth/logout`, {
            method: 'POST',
            headers: { Authorization: `Bearer ${token}` },
          });
          break;
        } catch {
          // ignore network errors on logout
        }
      }
    }
    return { success: true };
  },

  /**
   * Refresh signed session token via backend /auth/refresh.
   * Never issues mock refresh tokens.
   */
  refresh: async () => {
    const currentToken = storage.getToken();
    if (!currentToken || isMockOrMalformedToken(currentToken)) {
      storage.clearSession();
      throw makeAuthError('Session expired or invalid. Please sign in again.', {
        status: 401,
        code: 'UNAUTHORIZED',
      });
    }

    for (const baseUrl of getAuthApiBaseCandidates()) {
      try {
        const response = await fetch(`${baseUrl}/auth/refresh`, {
          method: 'POST',
          headers: { Authorization: `Bearer ${currentToken}` },
        });
        if (response.ok) {
          const data = await response.json();
          storage.setSession(data.token, data.user, storage.getRememberMe());
          return data;
        }
        if (response.status === 401 || response.status === 403) {
          storage.clearSession();
          throw makeAuthError('Session expired. Please sign in again.', {
            status: response.status,
            code: 'UNAUTHORIZED',
          });
        }
      } catch (err) {
        if (err?.status === 401 || err?.status === 403) {
          throw err;
        }
      }
    }

    throw makeAuthError('Unable to refresh session because backend is unreachable.', {
      status: 0,
      code: 'BACKEND_UNAVAILABLE',
    });
  },

  /**
   * Validate stored token against real backend GET /api/v1/auth/me.
   * Clears stale mock tokens, malformed tokens, and expired/rejected sessions.
   */
  getCurrentUser: async () => {
    const token = storage.getToken();
    const user = storage.getUser();

    if (!token || !user) {
      if (token || user) {
        storage.clearSession();
      }
      return null;
    }

    if (isMockOrMalformedToken(token)) {
      storage.clearSession();
      setSessionNotice('Your previous local session is no longer valid. Please sign in to continue.');
      return null;
    }

    if (typeof fetch === 'undefined') {
      return null;
    }

    for (const baseUrl of getAuthApiBaseCandidates()) {
      try {
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), 8000);
        const response = await fetch(`${baseUrl}/auth/me`, {
          method: 'GET',
          headers: { Authorization: `Bearer ${token}` },
          signal: controller.signal,
        });
        clearTimeout(timer);

        if (response.ok) {
          const data = await response.json();
          const verifiedUser = data?.user || user;
          storage.setSession(token, verifiedUser, storage.getRememberMe());
          return verifiedUser;
        }

        if (response.status === 401 || response.status === 403) {
          storage.clearSession();
          setSessionNotice('Your session has expired or is invalid. Please sign in again.');
          return null;
        }
      } catch {
        // Try next candidate
      }
    }

    // Backend unreachable: do not treat an unverified token as active authenticated session
    storage.clearSession();
    setSessionNotice('Could not verify your session with the Kshetra backend. Ensure the server is running and sign in.');
    return null;
  },

  /**
   * Request password reset email (not yet wired to SMTP backend)
   */
  requestPasswordReset: async (email) => {
    const cleanEmail = email ? email.trim().toLowerCase() : '';
    if (!cleanEmail || !cleanEmail.includes('@')) {
      throw makeAuthError('Please enter a valid email address.', { status: 400, code: 'VALIDATION_ERROR' });
    }
    return {
      success: true,
      message: `If an account exists for ${cleanEmail}, password reset guidance will be provided by your workspace administrator.`,
    };
  },
};

export default authService;
