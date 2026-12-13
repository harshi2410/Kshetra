import React, { useState, useEffect } from 'react';
import { useNavigate, useLocation } from 'react-router-dom';
import { AlertCircle, Eye, EyeOff, Map, TrendingUp, Users, Shield, X, ExternalLink, Key, Check } from 'lucide-react';
import useAuth from '../../auth/useAuth';
import { resolveGoogleClientId, setGoogleClientId, triggerGoogleBrowserAuth } from '../../auth/googleAuth';

export default function Login() {
  const navigate = useNavigate();
  const location = useLocation();
  const { login, loginWithGoogle, isAuthenticated, sessionNotice, clearSessionNotice } = useAuth();

  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [rememberMe, setRememberMe] = useState(true);
  const [showPassword, setShowPassword] = useState(false);
  const [errors, setErrors] = useState({});
  const [authError, setAuthError] = useState('');
  const [loading, setLoading] = useState(false);
  const [googleLoading, setGoogleLoading] = useState(false);
  const [showConfigModal, setShowConfigModal] = useState(false);
  const [modalClientId, setModalClientId] = useState('');
  const [modalSaved, setModalSaved] = useState(false);

  const from = location.state?.from?.pathname || '/dashboard';

  useEffect(() => {
    if (isAuthenticated) navigate(from, { replace: true });
  }, [isAuthenticated, navigate, from]);

  const validate = () => {
    const e = {};
    if (!email.trim()) e.email = 'Email is required';
    else if (!/\S+@\S+\.\S+/.test(email)) e.email = 'Enter a valid email';
    if (!password) e.password = 'Password is required';
    setErrors(e);
    return Object.keys(e).length === 0;
  };

  const handleSubmit = async (ev) => {
    ev.preventDefault();
    setAuthError('');
    if (!validate()) return;
    setLoading(true);
    try {
      await login({ email, password, rememberMe });
      navigate(from, { replace: true });
    } catch (err) {
      setAuthError(err.message || 'Invalid credentials. Please try again.');
    } finally {
      setLoading(false);
    }
  };

  const handleGoogleSignIn = async (overrideClientId = null) => {
    setAuthError('');
    setGoogleLoading(true);
    try {
      const explicitClientId =
        typeof overrideClientId === 'string' && overrideClientId.trim()
          ? overrideClientId.trim()
          : null;
      const clientId = explicitClientId || (await resolveGoogleClientId());
      if (!clientId) {
        setShowConfigModal(true);
        return;
      }

      const account = await triggerGoogleBrowserAuth(clientId);
      await loginWithGoogle({
        access_token: account.access_token,
        email: account.email,
        name: account.name,
        avatar: account.avatar,
        rememberMe,
      });
      navigate(from, { replace: true });
    } catch (err) {
      if (err.message === 'NO_CLIENT_ID') {
        setShowConfigModal(true);
      } else {
        setAuthError(err.message || 'Google sign-in was cancelled or failed.');
      }
    } finally {
      setGoogleLoading(false);
    }
  };

  const handleSaveAndConnect = async (e) => {
    e.preventDefault();
    if (!modalClientId.trim()) return;
    setGoogleClientId(modalClientId.trim());
    setModalSaved(true);
    setTimeout(() => {
      setShowConfigModal(false);
      handleGoogleSignIn(modalClientId.trim());
    }, 400);
  };

  /* ── shared input style ── */
  const inputStyle = (hasError) => ({
    width: '100%',
    height: '48px',
    padding: '0 16px',
    border: `1px solid ${hasError ? 'var(--df-danger)' : 'var(--df-border-input)'}`,
    borderRadius: '8px',
    fontSize: '14px',
    backgroundColor: 'var(--df-input-bg)',
    color: 'var(--df-text)',
    outline: 'none',
    boxSizing: 'border-box',
    transition: 'border-color 0.15s, box-shadow 0.15s',
    fontFamily: 'var(--font-sans)',
  });

  const features = [
    { icon: Map, text: 'Manage all your real estate projects' },
    { icon: Users, text: 'Track customers & broker networks' },
    { icon: TrendingUp, text: 'Monitor revenue & plot sales in real-time' },
    { icon: Shield, text: 'Secure, role-based access control' },
  ];

  return (
    <div className="grid grid-cols-1 lg:grid-cols-2 min-h-screen" style={{
      fontFamily: 'var(--font-sans)',
    }}>

      {/* ══════════════════════════════════════════
          LEFT — Brand Panel
      ══════════════════════════════════════════ */}
      <div className="hidden lg:flex" style={{
        background: 'linear-gradient(145deg, #7A1E3A 0%, #5E152C 60%, #4A0F22 100%)',
        flexDirection: 'column',
        justifyContent: 'center',
        padding: '3rem 3.5rem',
        position: 'relative',
        overflow: 'hidden',
      }}>
        {/* Decorative blobs */}
        <div style={{
          position: 'absolute', top: '-80px', right: '-80px',
          width: '320px', height: '320px', borderRadius: '50%',
          backgroundColor: 'rgba(255,255,255,0.06)', pointerEvents: 'none',
        }} />
        <div style={{
          position: 'absolute', bottom: '-60px', left: '-60px',
          width: '240px', height: '240px', borderRadius: '50%',
          backgroundColor: 'rgba(255,255,255,0.04)', pointerEvents: 'none',
        }} />

        {/* Brand mark */}
        <div style={{ marginBottom: '3rem', position: 'relative', zIndex: 1 }}>
          <span style={{
            fontSize: '13px', fontWeight: 700, letterSpacing: '0.18em',
            textTransform: 'uppercase', color: 'rgba(255,255,255,0.5)',
          }}>
            ENTERPRISE
          </span>
          <h1 style={{
            fontSize: '3.5rem', fontWeight: 700, lineHeight: 1.15,
            letterSpacing: '-0.03em', color: '#FFFFFF',
            margin: '8px 0 0', fontFamily: 'var(--font-display)',
          }}>
            Kshetra
          </h1>
          <p style={{
            fontSize: '1.05rem', color: 'rgba(255,255,255,0.65)',
            lineHeight: 1.6, marginTop: '12px', maxWidth: '360px',
          }}>
            Real estate portfolio & operations command center for modern developers.
          </p>
        </div>

        {/* Feature list */}
        <div style={{ display: 'flex', flexDirection: 'column', gap: '14px', position: 'relative', zIndex: 1 }}>
          {features.map(({ icon: Icon, text }, i) => (
            <div key={i} style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
              <div style={{
                width: '32px', height: '32px', borderRadius: '8px',
                backgroundColor: 'rgba(255,255,255,0.12)',
                display: 'flex', alignItems: 'center', justifyContent: 'center', flexShrink: 0,
              }}>
                <Icon style={{ width: '15px', height: '15px', color: 'rgba(255,255,255,0.85)' }} />
              </div>
              <span style={{ fontSize: '13.5px', color: 'rgba(255,255,255,0.75)', lineHeight: 1.4 }}>
                {text}
              </span>
            </div>
          ))}
        </div>

        {/* Bottom meta */}
        <div style={{
          position: 'absolute', bottom: '2rem', left: '3.5rem', right: '3.5rem',
          display: 'flex', alignItems: 'center', justifyContent: 'space-between',
        }}>
          <span style={{ fontSize: '11px', color: 'rgba(255,255,255,0.35)' }}>
            © 2025 Kshetra. All rights reserved.
          </span>
          <span style={{
            fontSize: '10px', fontWeight: 700, letterSpacing: '0.12em',
            textTransform: 'uppercase', color: 'rgba(255,255,255,0.3)',
          }}>
            v2.0
          </span>
        </div>
      </div>

      {/* ══════════════════════════════════════════
          RIGHT — Form Panel
      ══════════════════════════════════════════ */}
      <div style={{
        backgroundColor: 'var(--df-bg)',
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        justifyContent: 'center',
        padding: '2rem 1.5rem',
        minHeight: '100dvh',
      }}>
        <div style={{ width: '100%', maxWidth: '380px' }}>

          {/* Form header */}
          <div style={{ marginBottom: '2rem' }}>
            <h2 style={{
              fontSize: '2rem', fontWeight: 400, color: 'var(--df-text)',
              letterSpacing: '-0.02em', lineHeight: 1.2,
              fontFamily: 'var(--font-display)', margin: '0 0 8px',
            }}>
              Welcome back
            </h2>
            <p style={{ fontSize: '14px', color: 'var(--df-text-muted)', margin: 0 }}>
              Sign in to your Kshetra workspace
            </p>
          </div>

          {/* Google SSO Button */}
          <button
            id="login-google"
            type="button"
            disabled={loading || googleLoading}
            onClick={() => handleGoogleSignIn()}
            style={{
              width: '100%',
              height: '46px',
              backgroundColor: '#FFFFFF',
              color: '#374151',
              border: '1px solid #E5E7EB',
              borderRadius: '8px',
              fontSize: '14px',
              fontWeight: 500,
              cursor: loading || googleLoading ? 'not-allowed' : 'pointer',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              gap: '10px',
              boxShadow: '0 1px 2px rgba(0,0,0,0.05)',
              transition: 'all 0.15s ease',
              fontFamily: 'var(--font-sans)',
              marginBottom: '16px',
            }}
            onMouseEnter={e => { if (!googleLoading && !loading) { e.currentTarget.style.backgroundColor = '#F9FAFB'; e.currentTarget.style.borderColor = '#D1D5DB'; } }}
            onMouseLeave={e => { if (!googleLoading && !loading) { e.currentTarget.style.backgroundColor = '#FFFFFF'; e.currentTarget.style.borderColor = '#E5E7EB'; } }}
          >
            {googleLoading ? (
              <span style={{
                width: '16px', height: '16px', border: '2px solid rgba(122,30,58,0.2)',
                borderTopColor: 'var(--df-accent)', borderRadius: '50%',
                animation: 'landos-spin 0.7s linear infinite',
                display: 'inline-block',
              }} />
            ) : (
              <svg width="18" height="18" viewBox="0 0 24 24" style={{ display: 'block' }}>
                <path fill="#4285F4" d="M23.745 12.27c0-.7-.06-1.4-.19-2.07H12v4.51h6.6c-.29 1.52-1.14 2.82-2.4 3.68v3.05h3.88c2.27-2.09 3.66-5.17 3.66-9.17z" />
                <path fill="#34A853" d="M12 24c3.24 0 5.95-1.08 7.93-2.91l-3.88-3.05c-1.08.72-2.45 1.16-4.05 1.16-3.12 0-5.77-2.1-6.72-4.93H1.24v3.15C3.26 21.36 7.34 24 12 24z" />
                <path fill="#FBBC05" d="M5.28 14.27c-.25-.72-.38-1.49-.38-2.27s.13-1.55.38-2.27V6.58H1.24C.45 8.15 0 9.99 0 12s.45 3.85 1.24 5.42l4.04-3.15z" />
                <path fill="#EA4335" d="M12 4.75c1.77 0 3.35.61 4.6 1.8l3.42-3.42C17.95 1.19 15.24 0 12 0 7.34 0 3.26 2.64 1.24 6.58l4.04 3.15c.95-2.83 3.6-4.98 6.72-4.98z" />
              </svg>
            )}
            <span>{googleLoading ? 'Signing in with Google…' : 'Continue with Google'}</span>
          </button>

          {/* Divider */}
          <div style={{ display: 'flex', alignItems: 'center', margin: '0 0 18px', gap: '12px' }}>
            <div style={{ flex: 1, height: '1px', backgroundColor: 'var(--df-border)' }} />
            <span style={{ fontSize: '12px', color: 'var(--df-text-muted)', textTransform: 'lowercase' }}>or continue with email</span>
            <div style={{ flex: 1, height: '1px', backgroundColor: 'var(--df-border)' }} />
          </div>

          {/* Error / Session Notice */}
          {(authError || sessionNotice) && (
            <div style={{
              padding: '10px 12px', borderRadius: '6px', marginBottom: '16px',
              backgroundColor: 'rgba(185,28,28,0.06)',
              border: '1px solid rgba(185,28,28,0.2)',
              fontSize: '12.5px', color: 'var(--df-danger)',
              display: 'flex', alignItems: 'flex-start', gap: '8px',
            }}>
              <AlertCircle style={{ width: '14px', height: '14px', flexShrink: 0, marginTop: '2px' }} />
              <div style={{ flex: 1 }}>
                <span>{authError || sessionNotice}</span>
                {authError.includes('VITE_GOOGLE_CLIENT_ID') && (
                  <button
                    type="button"
                    onClick={() => setShowConfigModal(true)}
                    style={{
                      display: 'block', marginTop: '6px', fontSize: '12px',
                      fontWeight: 600, color: 'var(--df-accent)', background: 'transparent',
                      border: 'none', padding: 0, cursor: 'pointer', textDecoration: 'underline'
                    }}
                  >
                    Configure Google OAuth Client ID →
                  </button>
                )}
              </div>
              {!authError && sessionNotice && clearSessionNotice && (
                <button
                  type="button"
                  onClick={clearSessionNotice}
                  aria-label="Dismiss session notice"
                  style={{ background: 'transparent', border: 'none', color: 'inherit', cursor: 'pointer', padding: 0 }}
                >
                  <X style={{ width: '13px', height: '13px' }} />
                </button>
              )}
            </div>
          )}

          {/* Form */}
          <form onSubmit={handleSubmit} noValidate style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>

            {/* Email */}
            <div>
              <label style={{ display: 'block', fontSize: '13px', fontWeight: 500, color: 'var(--df-text-soft)', marginBottom: '6px' }}>
                Email address
              </label>
              <input
                id="login-email"
                type="email"
                value={email}
                onChange={e => { setEmail(e.target.value); setErrors(p => ({ ...p, email: '' })); }}
                placeholder="you@company.com"
                autoComplete="email"
                style={inputStyle(errors.email)}
                onFocus={e => { e.target.style.borderColor = 'var(--df-accent)'; e.target.style.boxShadow = '0 0 0 3px var(--df-accent-soft)'; }}
                onBlur={e => { e.target.style.borderColor = errors.email ? 'var(--df-danger)' : 'var(--df-border-input)'; e.target.style.boxShadow = 'none'; }}
              />
              {errors.email && (
                <p style={{ fontSize: '11.5px', color: 'var(--df-danger)', marginTop: '4px' }}>{errors.email}</p>
              )}
            </div>

            {/* Password */}
            <div>
              <label style={{ display: 'block', fontSize: '13px', fontWeight: 500, color: 'var(--df-text-soft)', marginBottom: '6px' }}>
                Password
              </label>
              <div style={{ position: 'relative' }}>
                <input
                  id="login-password"
                  type={showPassword ? 'text' : 'password'}
                  value={password}
                  onChange={e => { setPassword(e.target.value); setErrors(p => ({ ...p, password: '' })); }}
                  placeholder="••••••••"
                  autoComplete="current-password"
                  style={{ ...inputStyle(errors.password), paddingRight: '44px' }}
                  onFocus={e => { e.target.style.borderColor = 'var(--df-accent)'; e.target.style.boxShadow = '0 0 0 3px var(--df-accent-soft)'; }}
                  onBlur={e => { e.target.style.borderColor = errors.password ? 'var(--df-danger)' : 'var(--df-border-input)'; e.target.style.boxShadow = 'none'; }}
                />
                <button
                  type="button"
                  onClick={() => setShowPassword(v => !v)}
                  style={{
                    position: 'absolute', right: '12px', top: '50%', transform: 'translateY(-50%)',
                    background: 'transparent', border: 'none', cursor: 'pointer',
                    color: 'var(--df-text-muted)', display: 'flex', padding: '4px',
                  }}
                >
                  {showPassword
                    ? <EyeOff style={{ width: '15px', height: '15px' }} />
                    : <Eye style={{ width: '15px', height: '15px' }} />}
                </button>
              </div>
              {errors.password && (
                <p style={{ fontSize: '11.5px', color: 'var(--df-danger)', marginTop: '4px' }}>{errors.password}</p>
              )}
            </div>

            {/* Remember me */}
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
              <label style={{ display: 'flex', alignItems: 'center', gap: '8px', cursor: 'pointer' }}>
                <input
                  type="checkbox"
                  checked={rememberMe}
                  onChange={e => setRememberMe(e.target.checked)}
                  style={{ width: '14px', height: '14px', accentColor: 'var(--df-accent)', cursor: 'pointer' }}
                />
                <span style={{ fontSize: '13px', color: 'var(--df-text-muted)' }}>Remember me</span>
              </label>
              <button
                type="button"
                onClick={() => navigate('/forgot-password')}
                style={{ fontSize: '13px', color: 'var(--df-accent)', background: 'transparent', border: 'none', cursor: 'pointer', padding: 0, fontWeight: 500 }}
              >
                Forgot password?
              </button>
            </div>

            {/* Submit */}
            <button
              id="login-submit"
              type="submit"
              disabled={loading || googleLoading}
              style={{
                width: '100%', height: '48px',
                backgroundColor: loading ? 'rgba(122,30,58,0.6)' : 'var(--df-accent)',
                color: '#FFFFFF',
                border: 'none', borderRadius: '8px',
                fontSize: '14px', fontWeight: 600,
                cursor: loading || googleLoading ? 'not-allowed' : 'pointer',
                display: 'flex', alignItems: 'center', justifyContent: 'center', gap: '8px',
                transition: 'background-color 0.15s, box-shadow 0.15s',
                boxShadow: '0 4px 14px rgba(122,30,58,0.25)',
                fontFamily: 'var(--font-sans)',
              }}
              onMouseEnter={e => { if (!loading && !googleLoading) e.currentTarget.style.backgroundColor = 'var(--df-accent-alt)'; }}
              onMouseLeave={e => { if (!loading && !googleLoading) e.currentTarget.style.backgroundColor = 'var(--df-accent)'; }}
            >
              {loading ? (
                <>
                  <span style={{
                    width: '16px', height: '16px', border: '2px solid rgba(255,255,255,0.3)',
                    borderTopColor: '#fff', borderRadius: '50%',
                    animation: 'landos-spin 0.7s linear infinite',
                    display: 'inline-block',
                  }} />
                  Signing in…
                </>
              ) : 'Sign in to Kshetra'}
            </button>

          </form>

          {/* Create Account Link */}
          <div style={{ textAlign: 'center', marginTop: '1.25rem' }}>
            <span style={{ fontSize: '13.5px', color: 'var(--df-text-muted)' }}>
              Don't have an account?{' '}
            </span>
            <button
              type="button"
              id="go-to-register"
              onClick={() => navigate('/register')}
              style={{
                fontSize: '13.5px',
                color: 'var(--df-accent)',
                background: 'transparent',
                border: 'none',
                fontWeight: 600,
                cursor: 'pointer',
                padding: 0,
              }}
              onMouseEnter={e => e.currentTarget.style.textDecoration = 'underline'}
              onMouseLeave={e => e.currentTarget.style.textDecoration = 'none'}
            >
              Create an account
            </button>
          </div>

          {/* Footer note */}
          <p style={{ fontSize: '11.5px', color: 'var(--df-text-muted)', textAlign: 'center', marginTop: '1.75rem' }}>
            Protected by enterprise-grade security.
            <br />Sign in with Google or your Kshetra account.
          </p>
        </div>
      </div>

      {/* ══════════════════════════════════════════
          MODAL — Google OAuth Setup & Dev Mode
      ══════════════════════════════════════════ */}
      {showConfigModal && (
        <div style={{
          position: 'fixed', inset: 0, zIndex: 9999,
          backgroundColor: 'rgba(0, 0, 0, 0.65)',
          backdropFilter: 'blur(6px)',
          display: 'flex', alignItems: 'center', justifyContent: 'center',
          padding: '16px',
        }}>
          <div style={{
            backgroundColor: 'var(--df-card-bg, #1e2433)',
            color: 'var(--df-text, #ffffff)',
            borderRadius: '12px',
            border: '1px solid var(--df-border, rgba(255,255,255,0.15))',
            maxWidth: '520px',
            width: '100%',
            boxShadow: '0 20px 40px rgba(0,0,0,0.4)',
            overflow: 'hidden',
            fontFamily: 'var(--font-sans)',
          }}>
            {/* Modal Header */}
            <div style={{
              padding: '18px 22px',
              borderBottom: '1px solid var(--df-border, rgba(255,255,255,0.1))',
              display: 'flex', alignItems: 'center', justifyContent: 'space-between',
              background: 'rgba(255,255,255,0.02)',
            }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
                <div style={{
                  width: '32px', height: '32px', borderRadius: '8px',
                  backgroundColor: '#ffffff', display: 'flex',
                  alignItems: 'center', justifyContent: 'center',
                }}>
                  <svg width="18" height="18" viewBox="0 0 24 24">
                    <path fill="#4285F4" d="M23.745 12.27c0-.7-.06-1.4-.19-2.07H12v4.51h6.6c-.29 1.52-1.14 2.82-2.4 3.68v3.05h3.88c2.27-2.09 3.66-5.17 3.66-9.17z" />
                    <path fill="#34A853" d="M12 24c3.24 0 5.95-1.08 7.93-2.91l-3.88-3.05c-1.08.72-2.45 1.16-4.05 1.16-3.12 0-5.77-2.1-6.72-4.93H1.24v3.15C3.26 21.36 7.34 24 12 24z" />
                    <path fill="#FBBC05" d="M5.28 14.27c-.25-.72-.38-1.49-.38-2.27s.13-1.55.38-2.27V6.58H1.24C.45 8.15 0 9.99 0 12s.45 3.85 1.24 5.42l4.04-3.15z" />
                    <path fill="#EA4335" d="M12 4.75c1.77 0 3.35.61 4.6 1.8l3.42-3.42C17.95 1.19 15.24 0 12 0 7.34 0 3.26 2.64 1.24 6.58l4.04 3.15c.95-2.83 3.6-4.98 6.72-4.98z" />
                  </svg>
                </div>
                <div>
                  <h3 style={{ margin: 0, fontSize: '16px', fontWeight: 600 }}>Google Sign-In Configuration</h3>
                  <p style={{ margin: 0, fontSize: '12px', color: 'var(--df-text-muted, #9ca3af)' }}>OAuth 2.0 Web Client Setup</p>
                </div>
              </div>
              <button
                type="button"
                onClick={() => setShowConfigModal(false)}
                style={{ background: 'transparent', border: 'none', color: 'var(--df-text-muted, #9ca3af)', cursor: 'pointer', padding: '4px' }}
              >
                <X style={{ width: '18px', height: '18px' }} />
              </button>
            </div>

            {/* Modal Body */}
            <div style={{ padding: '22px' }}>
              <form onSubmit={handleSaveAndConnect} style={{ display: 'flex', flexDirection: 'column', gap: '12px' }}>
                <div>
                  <label style={{ display: 'block', fontSize: '12.5px', fontWeight: 500, marginBottom: '6px', color: 'var(--df-text-soft, #d1d5db)' }}>
                    Paste your Google OAuth Client ID
                  </label>
                  <input
                    type="text"
                    value={modalClientId}
                    onChange={(e) => setModalClientId(e.target.value)}
                    placeholder="xxxxxxxxxxxx-xxxxxxxxxxxxxxxx.apps.googleusercontent.com"
                    style={{
                      width: '100%', height: '42px',
                      padding: '0 12px',
                      borderRadius: '6px',
                      border: '1px solid var(--df-border, rgba(255,255,255,0.2))',
                      backgroundColor: 'var(--df-input-bg, #111827)',
                      color: 'var(--df-text, #ffffff)',
                      fontSize: '12.5px',
                      outline: 'none',
                      boxSizing: 'border-box',
                    }}
                  />
                </div>

                <button
                  type="submit"
                  disabled={!modalClientId.trim()}
                  style={{
                    width: '100%', height: '42px',
                    backgroundColor: modalSaved ? '#10B981' : '#ffffff',
                    color: modalSaved ? '#ffffff' : '#111827',
                    border: 'none', borderRadius: '6px',
                    fontSize: '13px', fontWeight: 600,
                    cursor: modalClientId.trim() ? 'pointer' : 'not-allowed',
                    opacity: modalClientId.trim() ? 1 : 0.6,
                    display: 'flex', alignItems: 'center', justifyContent: 'center', gap: '8px',
                    transition: 'all 0.2s ease',
                  }}
                >
                  {modalSaved ? (
                    <>
                      <Check style={{ width: '15px', height: '15px' }} />
                      Saved! Opening Google Sign-In…
                    </>
                  ) : (
                    <>
                      <Key style={{ width: '15px', height: '15px' }} />
                      Save & Continue with Google
                    </>
                  )}
                </button>
              </form>

              {/* Quick instructions */}
              <div style={{
                marginTop: '16px',
                padding: '10px 12px',
                borderRadius: '6px',
                backgroundColor: 'rgba(255,255,255,0.03)',
                border: '1px solid var(--df-border, rgba(255,255,255,0.08))',
                fontSize: '11px',
                color: 'var(--df-text-muted, #9ca3af)',
                lineHeight: 1.5,
              }}>
                <div style={{ fontWeight: 600, color: 'var(--df-text-soft, #d1d5db)', marginBottom: '4px', display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                  <span>How to get a Client ID from Google Cloud:</span>
                  <a
                    href="https://console.cloud.google.com/apis/credentials"
                    target="_blank"
                    rel="noreferrer"
                    style={{ color: 'var(--df-accent, #c93b67)', display: 'inline-flex', alignItems: 'center', gap: '3px', textDecoration: 'none' }}
                  >
                    Console <ExternalLink style={{ width: '10px', height: '10px' }} />
                  </a>
                </div>
                <ol style={{ margin: 0, paddingLeft: '16px' }}>
                  <li>In Google Cloud Console, click <strong>Create Credentials &gt; OAuth client ID</strong>.</li>
                  <li>Select <strong>Web application</strong>.</li>
                  <li>Under <strong>Authorized JavaScript origins</strong>, add <code>{typeof window !== 'undefined' ? window.location.origin : 'https://your-domain.com'}</code>.</li>
                  <li>Paste the generated Client ID above or in <code>frontend/.env</code>.</li>
                </ol>
              </div>
            </div>
          </div>
        </div>
      )}

    </div>
  );
}
