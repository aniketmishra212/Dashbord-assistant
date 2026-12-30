import React, { createContext, useCallback, useContext, useEffect, useState } from 'react';
import { apiFetch, clearTokens, getAccessToken, getRefreshToken, saveTokens } from '../lib/api';
import { User } from '../types';

interface AuthContextValue {
  user: User | null;
  loading: boolean;
  login: (email: string, password: string) => Promise<void>;
  register: (email: string, password: string, fullName: string, orgName?: string) => Promise<{ devVerificationToken?: string | null }>;
  logout: () => Promise<void>;
  refreshUser: () => Promise<void>;
  switchOrg: (orgId: string) => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export const AuthProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState(true);

  const refreshUser = useCallback(async () => {
    const token = getAccessToken();
    if (!token) {
      setUser(null);
      setLoading(false);
      return;
    }
    try {
      const me = await apiFetch<User>('/auth/me');
      setUser(me);
      if (me.active_organization_id) localStorage.setItem('dv_active_org', me.active_organization_id);
    } catch {
      clearTokens();
      setUser(null);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    refreshUser();
  }, [refreshUser]);

  const login = async (email: string, password: string) => {
    const res = await apiFetch('/auth/login', {
      method: 'POST',
      body: JSON.stringify({ email, password }),
    });
    saveTokens(res.access_token, res.refresh_token, res.user?.active_organization_id);
    setUser(res.user);
  };

  const register = async (email: string, password: string, fullName: string, orgName?: string) => {
    const res = await apiFetch('/auth/register', {
      method: 'POST',
      body: JSON.stringify({ email, password, full_name: fullName, organization_name: orgName || undefined }),
    });
    saveTokens(res.access_token, res.refresh_token, res.user?.active_organization_id);
    setUser(res.user);
    return { devVerificationToken: res.dev_verification_token };
  };

  const logout = async () => {
    const rf = getRefreshToken();
    if (rf) {
      try {
        await apiFetch('/auth/logout', { method: 'POST', body: JSON.stringify({ refresh_token: rf }) }, false);
      } catch {
        // ignore network error on signout
      }
    }
    clearTokens();
    setUser(null);
  };

  const switchOrg = async (orgId: string) => {
    const res = await apiFetch('/auth/switch-org', {
      method: 'POST',
      body: JSON.stringify({ organization_id: orgId }),
    });
    saveTokens(res.access_token, res.refresh_token, orgId);
    setUser(res.user);
  };

  return (
    <AuthContext.Provider value={{ user, loading, login, register, logout, refreshUser, switchOrg }}>
      {children}
    </AuthContext.Provider>
  );
};

export function useAuth() {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error('useAuth must be used inside AuthProvider');
  return ctx;
}
