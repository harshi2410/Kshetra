/**
 * Google Identity Services (GIS) Integration
 *
 * Works across localhost and any hosted origin by resolving the OAuth Client ID
 * from Vite build env, localStorage, or the backend /api/v1/auth/config endpoint.
 */

function isLocalhostHost() {
  if (typeof window === 'undefined') return true;
  const host = window.location.hostname;
  return host === 'localhost' || host === '127.0.0.1' || host === '';
}

export function getAuthApiBaseCandidates() {
  const candidates = [];
  const envUrl = (import.meta.env.VITE_API_BASE_URL || '').trim().replace(/\/+$/, '');
  const localOrigin = isLocalhostHost();

  if (envUrl && (localOrigin || (!envUrl.includes('localhost') && !envUrl.includes('127.0.0.1')))) {
    candidates.push(envUrl);
  }
  candidates.push('/api/v1');
  if (localOrigin) {
    candidates.push('http://127.0.0.1:8000/api/v1', 'http://localhost:8000/api/v1');
  }
  return [...new Set(candidates)];
}

/**
 * Get configured Google Client ID from Vite environment or localStorage
 */
export function getGoogleClientId() {
  return (
    import.meta.env.VITE_GOOGLE_CLIENT_ID ||
    localStorage.getItem('landos_google_client_id') ||
    ''
  );
}

/**
 * Resolve Google Client ID from env, localStorage, or backend /auth/config
 */
export async function resolveGoogleClientId() {
  const direct = getGoogleClientId();
  if (direct) return direct;

  for (const base of getAuthApiBaseCandidates()) {
    try {
      const res = await fetch(`${base}/auth/config`);
      if (res.ok) {
        const data = await res.json();
        if (data?.googleClientId) {
          setGoogleClientId(data.googleClientId);
          return data.googleClientId;
        }
      }
    } catch (e) {
      // Try next candidate
    }
  }
  return '';
}

/**
 * Save custom Google Client ID into localStorage
 */
export function setGoogleClientId(clientId) {
  if (clientId) {
    localStorage.setItem('landos_google_client_id', clientId.trim());
  } else {
    localStorage.removeItem('landos_google_client_id');
  }
}

/**
 * Check if the Google Identity Services SDK script has loaded in the browser
 */
export function isGoogleGsiLoaded() {
  return typeof window !== 'undefined' && Boolean(window.google?.accounts?.oauth2);
}

async function ensureGoogleGsiLoaded() {
  if (isGoogleGsiLoaded()) return true;

  if (typeof document !== 'undefined' && !document.querySelector('script[src*="accounts.google.com/gsi/client"]')) {
    const script = document.createElement('script');
    script.src = 'https://accounts.google.com/gsi/client';
    script.async = true;
    script.defer = true;
    document.head.appendChild(script);
  }

  await new Promise((resolve, reject) => {
    let attempts = 0;
    const interval = setInterval(() => {
      attempts++;
      if (isGoogleGsiLoaded()) {
        clearInterval(interval);
        resolve(true);
      } else if (attempts > 50) {
        clearInterval(interval);
        reject(new Error('Google Identity Services SDK failed to load. Please check your internet connection.'));
      }
    }, 100);
  });
  return true;
}

/**
 * Trigger authentic Google OAuth popup to select an account signed into the browser.
 * Fetches user profile (email, name, picture) directly from Google's userinfo endpoint.
 */
export async function triggerGoogleBrowserAuth(overrideClientId = null) {
  const clientId = overrideClientId || (await resolveGoogleClientId());

  if (!clientId) {
    throw new Error('NO_CLIENT_ID');
  }

  await ensureGoogleGsiLoaded();

  const currentOrigin = typeof window !== 'undefined' ? window.location.origin : '';

  return new Promise((resolve, reject) => {
    try {
      const client = window.google.accounts.oauth2.initTokenClient({
        client_id: clientId,
        scope: 'openid email profile',
        prompt: 'select_account',
        callback: async (tokenResponse) => {
          if (tokenResponse.error) {
            const rawMsg = tokenResponse.error_description || tokenResponse.error;
            if (/origin|redirect_uri_mismatch/i.test(rawMsg)) {
              return reject(
                new Error(
                  `Google OAuth origin not authorized for ${currentOrigin}. Add ${currentOrigin} under Authorized JavaScript origins in Google Cloud Console.`
                )
              );
            }
            return reject(new Error(rawMsg));
          }

          if (!tokenResponse.access_token) {
            return reject(new Error('No access token received from Google.'));
          }

          try {
            let profile = {};
            try {
              const res = await fetch('https://www.googleapis.com/oauth2/v3/userinfo', {
                headers: {
                  Authorization: `Bearer ${tokenResponse.access_token}`,
                },
              });
              if (res.ok) {
                profile = await res.json();
              }
            } catch (e) {
              // Backend performs authoritative token verification when reachable
            }

            resolve({
              access_token: tokenResponse.access_token,
              email: profile.email,
              name: profile.name || profile.given_name,
              avatar: profile.picture,
              sub: profile.sub,
            });
          } catch (fetchErr) {
            resolve({
              access_token: tokenResponse.access_token,
            });
          }
        },
        error_callback: (err) => {
          if (err?.type === 'popup_closed') {
            reject(new Error('Google sign-in was cancelled (popup closed).'));
          } else if (err?.type === 'popup_blocked') {
            reject(new Error('Google sign-in popup was blocked by your browser. Please allow popups for this site.'));
          } else {
            const detail = err?.message || 'Google authentication was cancelled or failed.';
            if (/origin/i.test(detail)) {
              reject(
                new Error(
                  `Google OAuth origin not authorized for ${currentOrigin}. Add ${currentOrigin} under Authorized JavaScript origins in Google Cloud Console.`
                )
              );
            } else {
              reject(new Error(detail));
            }
          }
        },
      });

      client.requestAccessToken({ prompt: 'select_account' });
    } catch (err) {
      reject(err);
    }
  });
}
