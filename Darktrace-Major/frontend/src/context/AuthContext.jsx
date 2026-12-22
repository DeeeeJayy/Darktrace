import { createContext, useCallback, useContext, useEffect, useState } from 'react';
import { getMe, isLoggedIn, login as apiLogin, logout as apiLogout } from '../api';
import Login from '../pages/Login';

const AuthContext = createContext(null);

export function AuthProvider({ children }) {
  const [authed, setAuthed] = useState(isLoggedIn);
  const [checking, setChecking] = useState(true);

  useEffect(() => {
    let active = true;
    const sync = () => {
      setAuthed(isLoggedIn());
      setChecking(false);
    };
    window.addEventListener('dt-auth-changed', sync);
    getMe().then(() => {
      if (active) setAuthed(true);
    }).catch(() => {
      if (active) setAuthed(isLoggedIn());
    }).finally(() => {
      if (active) setChecking(false);
    });
    return () => {
      active = false;
      window.removeEventListener('dt-auth-changed', sync);
    };
  }, []);

  const login = useCallback(async (username, password) => {
    await apiLogin(username, password);
    setAuthed(true);
  }, []);

  const logout = useCallback(() => {
    apiLogout();
    setAuthed(false);
  }, []);

  return <AuthContext.Provider value={{ authed, checking, login, logout }}>{children}</AuthContext.Provider>;
}

export const useAuth = () => useContext(AuthContext);

// Shows the login screen until there is a token
export function AuthGate({ children }) {
  const { authed, checking } = useAuth();
  if (checking) return <div role="status" aria-live="polite">Checking session…</div>;
  return authed ? children : <Login />;
}
