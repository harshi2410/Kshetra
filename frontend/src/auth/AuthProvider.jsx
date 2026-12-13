import React, { useState, useEffect, useCallback, useMemo } from 'react';
import AuthContext from './AuthContext';
import authService, { consumeSessionNotice } from './authService';
import storage from '../utils/storage';

export function AuthProvider({ children }) {
  const [user, setUser] = useState(null);
  const [token, setToken] = useState(null);
  const [loading, setLoading] = useState(true);
  const [sessionNotice, setSessionNotice] = useState('');

  // Initialize and verify session against backend on mount
  useEffect(() => {
    let isMounted = true;

    const initAuth = async () => {
      try {
        const savedToken = storage.getToken();
        const savedUser = storage.getUser();

        if (savedToken || savedUser) {
          const verifiedUser = await authService.getCurrentUser();
          const latestToken = storage.getToken();
          if (isMounted) {
            if (verifiedUser && latestToken) {
              setToken(latestToken);
              setUser(verifiedUser);
              setSessionNotice('');
            } else {
              setToken(null);
              setUser(null);
              const notice = consumeSessionNotice();
              if (notice) setSessionNotice(notice);
            }
          }
        }
      } catch (err) {
        console.error('Error restoring auth session:', err);
        storage.clearSession();
        if (isMounted) {
          setToken(null);
          setUser(null);
          setSessionNotice('Your session could not be verified. Please sign in again.');
        }
      } finally {
        if (isMounted) {
          setLoading(false);
        }
      }
    };

    initAuth();

    const handleAuthInvalid = (event) => {
      storage.clearSession();
      if (isMounted) {
        setToken(null);
        setUser(null);
        setSessionNotice(event?.detail?.reason || 'Your session has expired. Please sign in again.');
      }
    };

    if (typeof window !== 'undefined') {
      window.addEventListener('kshetra:auth-invalid', handleAuthInvalid);
    }

    return () => {
      isMounted = false;
      if (typeof window !== 'undefined') {
        window.removeEventListener('kshetra:auth-invalid', handleAuthInvalid);
      }
    };
  }, []);

  /**
   * Perform user login
   */
  const login = useCallback(async ({ email, password, rememberMe }) => {
    const response = await authService.login({ email, password, rememberMe });
    setUser(response.user);
    setToken(response.token);
    setSessionNotice('');
    return response;
  }, []);

  /**
   * Perform user registration
   */
  const register = useCallback(async ({ name, email, password, company, rememberMe }) => {
    const response = await authService.register({ name, email, password, company, rememberMe });
    setUser(response.user);
    setToken(response.token);
    setSessionNotice('');
    return response;
  }, []);

  /**
   * Perform Google OAuth login
   */
  const loginWithGoogle = useCallback(async (params = {}) => {
    const response = await authService.loginWithGoogle(params);
    setUser(response.user);
    setToken(response.token);
    setSessionNotice('');
    return response;
  }, []);

  /**
   * Perform user logout
   */
  const logout = useCallback(async () => {
    try {
      await authService.logout();
    } finally {
      setUser(null);
      setToken(null);
      setSessionNotice('');
    }
  }, []);

  /**
   * Check if current user has a specific role or any role in a list
   */
  const hasRole = useCallback((requiredRole) => {
    if (!user || !user.role) return false;
    if (Array.isArray(requiredRole)) {
      return requiredRole.includes(user.role);
    }
    return user.role === requiredRole;
  }, [user]);

  /**
   * Check if current user has a specific permission
   */
  const hasPermission = useCallback((requiredPermission) => {
    if (!user || !user.permissions) return false;
    if (user.permissions.includes('*')) return true;

    if (Array.isArray(requiredPermission)) {
      return requiredPermission.every((perm) => user.permissions.includes(perm));
    }
    return user.permissions.includes(requiredPermission);
  }, [user]);

  const clearSessionNotice = useCallback(() => setSessionNotice(''), []);

  const value = useMemo(() => ({
    user,
    token,
    loading,
    sessionNotice,
    clearSessionNotice,
    isAuthenticated: Boolean(user && token),
    login,
    register,
    loginWithGoogle,
    logout,
    hasRole,
    hasPermission,
  }), [user, token, loading, sessionNotice, clearSessionNotice, login, register, loginWithGoogle, logout, hasRole, hasPermission]);

  return (
    <AuthContext.Provider value={value}>
      {children}
    </AuthContext.Provider>
  );
}

export default AuthProvider;
