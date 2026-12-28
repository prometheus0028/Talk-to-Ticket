import { useQueryClient } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { api } from "../services/api";
import type { ModeStatus, User } from "../services/types";

interface AuthState {
  user: User | null;
  modes: ModeStatus | null;
  loading: boolean;
  login: (email: string, password: string) => Promise<void>;
  register: (payload: {
    email: string;
    display_name: string;
    password: string;
    workspace_name: string;
  }) => Promise<void>;
  logout: () => Promise<void>;
  enterDemo: () => Promise<void>;
  refresh: () => Promise<void>;
}

const AuthContext = createContext<AuthState | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const [user, setUser] = useState<User | null>(null);
  const [modes, setModes] = useState<ModeStatus | null>(null);
  const [loading, setLoading] = useState(true);

  const refresh = useCallback(async () => {
    try {
      const cfg = await api.getPublicConfig();
      setModes(cfg);
    } catch {
      setModes(null);
    }
    try {
      const session = await api.me();
      setUser(session.user);
    } catch {
      setUser(null);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const login = useCallback(async (email: string, password: string) => {
    const res = await api.login(email, password);
    setUser(res.user);
  }, []);

  const register = useCallback(
    async (payload: { email: string; display_name: string; password: string; workspace_name: string }) => {
      const res = await api.register(payload);
      setUser(res.user);
    },
    []
  );

  const logout = useCallback(async () => {
    await api.logout();
    queryClient.clear();
    setUser(null);
  }, [queryClient]);

  const enterDemo = useCallback(async () => {
    queryClient.clear();
    const res = await api.enterDemo();
    setUser(res.user);
  }, [queryClient]);

  return (
    <AuthContext.Provider value={{ user, modes, loading, login, register, logout, enterDemo, refresh }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthState {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used inside AuthProvider");
  }
  return ctx;
}

export function useOptionalAuth(): AuthState | null {
  return useContext(AuthContext);
}
