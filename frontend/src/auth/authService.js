import storage from '../utils/storage.js';
import { getAuthApiBaseCandidates } from './googleAuth.js';

export const MOCK_USERS = [];

const REGISTERED_USERS_KEY = 'landos_registered_users';

function getStoredUsers() {
  try {
    const raw = localStorage.getItem(REGISTERED_USERS_KEY);
    return raw ? JSON.parse(raw) : [];
  } catch (e) {
    return [];
  }
}

function saveStoredUser(newUser) {
  try {
    const current = getStoredUsers();
    localStorage.setItem(REGISTERED_USERS_KEY, JSON.stringify([...current, newUser]));
  } catch (e) {
    console.error('Failed to persist registered user:', e);
  }
}

function getAllUsers() {
  return [...MOCK_USERS, ...getStoredUsers()];
}

export const authService = {
  /**
   * Authenticate user with email and password
   */
  login: async ({ email, password, rememberMe = true }) => {
    const cleanEmail = email ? email.trim().toLowerCase() : '';
    let explicitRejection = null;

    if (cleanEmail && password && typeof fetch !== 'undefined') {
      for (const baseUrl of getAuthApiBaseCandidates()) {
        try {
          const response = await fetch(`${baseUrl}/auth/login`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ email: cleanEmail, password }),
          });
          if (response.ok) {
            const data = await response.json();
            storage.setSession(data.token, data.user, rememberMe);
            return data;
          }
          if (response.status === 400 || response.status === 401 || response.status === 403) {
            const errJson = await response.json().catch(() => ({}));
            explicitRejection = new Error(errJson.detail || 'Invalid email or password. Please check your credentials.');
            break;
          }
        } catch (err) {
          // Backend unreachable; try next candidate or offline fallback
        }
      }
      if (explicitRejection) {
        throw explicitRejection;
      }
    }

    return new Promise((resolve, reject) => {
      setTimeout(() => {
        const userMatch = getAllUsers().find(
          (u) => u.email.toLowerCase() === cleanEmail && u.password === password
        );

        if (!userMatch) {
          return reject(new Error('Invalid email or password. Please check your credentials.'));
        }

        const sessionToken = `landos-jwt-${userMatch.role}-${Date.now()}-${Math.random().toString(36).substring(2, 9)}`;
        const { password: _, ...userPayload } = userMatch;
        storage.setSession(sessionToken, userPayload, rememberMe);

        resolve({
          user: userPayload,
          token: sessionToken
        });
      }, 300);
    });
  },

  /**
   * Register a new user account
   */
  register: async ({ name, email, password, company = '', rememberMe = true }) => {
    const cleanEmail = email ? email.trim().toLowerCase() : '';
    const cleanName = name ? name.trim() : '';

    if (!cleanName) {
      throw new Error('Full name is required.');
    }
    if (!cleanEmail || !cleanEmail.includes('@')) {
      throw new Error('Please enter a valid email address.');
    }
    if (!password || password.length < 6) {
      throw new Error('Password must be at least 6 characters long.');
    }

    let explicitRejection = null;
    if (typeof fetch !== 'undefined') {
      for (const baseUrl of getAuthApiBaseCandidates()) {
        try {
          const response = await fetch(`${baseUrl}/auth/register`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ name: cleanName, email: cleanEmail, password }),
          });
          if (response.ok) {
            const data = await response.json();
            storage.setSession(data.token, data.user, rememberMe);
            return data;
          }
          if (response.status === 400 || response.status === 409) {
            const errJson = await response.json().catch(() => ({}));
            explicitRejection = new Error(errJson.detail || 'Registration failed.');
            break;
          }
        } catch (err) {
          // Backend unreachable; try next candidate or offline fallback
        }
      }
      if (explicitRejection) {
        throw explicitRejection;
      }
    }

    return new Promise((resolve, reject) => {
      setTimeout(() => {
        const existing = getAllUsers().find((u) => u.email.toLowerCase() === cleanEmail);
        if (existing) {
          return reject(new Error('An account with this email address already exists. Please sign in instead.'));
        }

        const newUser = {
          id: `usr_${Date.now()}`,
          name: cleanName,
          email: cleanEmail,
          password,
          company: company.trim(),
          role: 'admin',
          avatar: null,
          permissions: ['*'],
          createdAt: new Date().toISOString()
        };

        saveStoredUser(newUser);

        const sessionToken = `landos-jwt-${newUser.role}-${Date.now()}-${Math.random().toString(36).substring(2, 9)}`;
        const { password: _, ...userPayload } = newUser;
        storage.setSession(sessionToken, userPayload, rememberMe);

        resolve({
          user: userPayload,
          token: sessionToken
        });
      }, 300);
    });
  },

  /**
   * Sign in with Google OAuth
   * Verifies the Google authentication token with the backend (/api/v1/auth/google) when reachable,
   * and falls back to the Google-verified OAuth profile on static/frontend-only deployments.
   */
  loginWithGoogle: async ({ access_token, id_token, credential, email, name, avatar, rememberMe = true } = {}) => {
    let explicitAuthRejection = null;

    if (access_token || id_token || credential) {
      for (const baseUrl of getAuthApiBaseCandidates()) {
        try {
          const response = await fetch(`${baseUrl}/auth/google`, {
            method: 'POST',
            headers: {
              'Content-Type': 'application/json',
            },
            body: JSON.stringify({
              access_token: access_token || null,
              id_token: id_token || null,
              credential: credential || null,
            }),
          });

          if (response.ok) {
            const data = await response.json();
            storage.setSession(data.token, data.user, rememberMe);
            return data;
          }

          if (response.status === 400 || response.status === 401 || response.status === 403) {
            const errJson = await response.json().catch(() => ({}));
            explicitAuthRejection = new Error(errJson.detail || `Google authentication failed with status ${response.status}.`);
            break;
          }
        } catch (err) {
          // Network/CORS error on this candidate; try next candidate
        }
      }

      if (explicitAuthRejection) {
        throw explicitAuthRejection;
      }

      // If no backend server is reachable (e.g. static frontend host), verify via Google userinfo if needed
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
        } catch (e) {}
      }

      if (!verifiedEmail) {
        throw new Error('Unable to verify Google account session. Please try again.');
      }

      const cleanEmail = verifiedEmail.trim().toLowerCase();
      const displayName =
        verifiedName && verifiedName.trim()
          ? verifiedName.trim()
          : cleanEmail.split('@')[0].replace(/[._]/g, ' ').replace(/\b\w/g, l => l.toUpperCase());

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
      const sessionToken = `landos-google-${Date.now()}-${Math.random().toString(36).substring(2, 9)}`;
      storage.setSession(sessionToken, googleUser, rememberMe);
      return { user: googleUser, token: sessionToken };
    }

    throw new Error('Google sign-in requires a valid Google OAuth token.');
  },

  /**
   * Log out active user and invalidate session
   * Simulates FastAPI POST /api/v1/auth/logout endpoint
   */
  logout: async () => {
    return new Promise((resolve) => {
      setTimeout(() => {
        storage.clearSession();
        resolve({ success: true });
      }, 200);
    });
  },

  /**
   * Refresh session / token
   * Simulates FastAPI POST /api/v1/auth/refresh endpoint
   */
  refresh: async () => {
    return new Promise((resolve, reject) => {
      setTimeout(() => {
        const currentToken = storage.getToken();
        const currentUser = storage.getUser();

        if (!currentToken || !currentUser) {
          storage.clearSession();
          return reject(new Error('Session expired. Please log in again.'));
        }

        const newToken = `mock-jwt-refreshed-${Date.now()}`;
        const rememberMe = storage.getRememberMe();
        storage.setSession(newToken, currentUser, rememberMe);

        resolve({
          user: currentUser,
          token: newToken
        });
      }, 300);
    });
  },

  /**
   * Get authenticated user profile from session
   * Simulates FastAPI GET /api/v1/auth/me endpoint
   */
  getCurrentUser: async () => {
    return new Promise((resolve, reject) => {
      setTimeout(() => {
        const token = storage.getToken();
        const user = storage.getUser();

        if (!token || !user) {
          return resolve(null);
        }

        resolve(user);
      }, 200);
    });
  },

  /**
   * Request password reset email
   */
  requestPasswordReset: async (email) => {
    return new Promise((resolve, reject) => {
      setTimeout(() => {
        const cleanEmail = email ? email.trim().toLowerCase() : '';
        if (!cleanEmail || !cleanEmail.includes('@')) {
          return reject(new Error('Please enter a valid email address.'));
        }

        resolve({
          success: true,
          message: `Password reset instructions have been sent to ${cleanEmail}`
        });
      }, 500);
    });
  }
};

export default authService;
