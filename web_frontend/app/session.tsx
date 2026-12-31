'use client';

import Link from 'next/link';
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { applySessionTheme, BrandMark } from './theme';
import {
  cleanUrlAfterExchange,
  parseEntryFromUrl,
  requestOptions,
  resourcePath,
  type Identity,
} from './session-state';

const API_BASE = process.env.NEXT_PUBLIC_CLAW_VIEW_API ?? '';

export type SessionContextValue = {
  identity: Identity;
  request: (path: string, options?: RequestInit) => Promise<Response>;
  resource: (path: string) => string;
  activeRunIdRef: { current: string | null };
};

const SessionContext = createContext<SessionContextValue | null>(null);

async function exchangeInitialSession(): Promise<{
  identity: Identity;
  runId: string | null;
}> {
  const url = new URL(window.location.href);
  const { input, runId, hasAuthParams } = parseEntryFromUrl(url);

  // Immediately clear sensitive query parameters (jwt/username/email) from the address bar.
  if (hasAuthParams || url.searchParams.has('run_id')) {
    window.history.replaceState(window.history.state, '', cleanUrlAfterExchange(url));
  }

  // Retire legacy unscoped browser storage pointers so shared machines never cross-load tasks.
  try {
    window.localStorage.removeItem('claw-view.active-run.v1');
    window.sessionStorage.removeItem('claw-view.active-run.v1');
  } catch {
    // Ignore storage errors in private mode.
  }

  const response = await fetch(`${API_BASE}/api/auth/session`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(input),
    credentials: 'include',
    referrerPolicy: 'no-referrer',
    cache: 'no-store',
  });

  if (!response.ok) {
    let detail = '身分驗證失敗，請從企業入口重新開啟。';
    try {
      const data = (await response.json()) as { detail?: string };
      if (typeof data?.detail === 'string' && data.detail.trim()) {
        detail = data.detail.trim();
      }
    } catch {
      // Keep default failure message.
    }
    throw new Error(detail);
  }

  const identity = (await response.json()) as Identity;
  if (!identity?.context_id || typeof identity.is_guest !== 'boolean') {
    throw new Error('伺服器回傳的工作階段資料無效。');
  }
  return { identity, runId };
}

export function SessionProvider({ children }: { children: ReactNode }) {
  const pendingRef = useRef<ReturnType<typeof exchangeInitialSession> | null>(null);
  const activeRunIdRef = useRef<string | null>(null);
  const [identity, setIdentity] = useState<Identity | null>(null);
  const [failure, setFailure] = useState('');

  useEffect(() => {
    let disposed = false;
    pendingRef.current ??= exchangeInitialSession();
    pendingRef.current
      .then(({ identity: nextIdentity, runId }) => {
        if (disposed) return;
        if (nextIdentity.theme === 'light' || nextIdentity.theme === 'dark') {
          applySessionTheme(nextIdentity.theme);
        }
        activeRunIdRef.current = runId;
        setIdentity(nextIdentity);
      })
      .catch((err: unknown) => {
        if (disposed) return;
        setFailure(err instanceof Error ? err.message : '無法建立工作階段，請重新整理或從原入口開啟。');
      });
    return () => {
      disposed = true;
    };
  }, []);

  const expire = useCallback(() => {
    activeRunIdRef.current = null;
    setIdentity(null);
    setFailure('本次工作階段已失效或已於其他分頁切換帳號，請重新整理或從企業入口進入。');
  }, []);

  const session = useMemo<SessionContextValue | null>(() => {
    if (!identity) return null;
    const controller = new AbortController();
    return {
      identity,
      activeRunIdRef,
      resource: (path: string) => API_BASE + resourcePath(path, identity.context_id),
      request: async (path: string, options?: RequestInit) => {
        if (!path.startsWith('/api/')) throw new Error('Invalid API request');
        const init = requestOptions(identity.context_id, options);
        init.signal = init.signal
          ? AbortSignal.any([controller.signal, init.signal])
          : controller.signal;
        const response = await fetch(API_BASE + path, init);
        if (response.status === 401) {
          expire();
        }
        return response;
      },
    };
  }, [identity, expire]);

  useEffect(() => {
    if (!session) return;
    let disposed = false;
    const verify = async () => {
      try {
        const res = await session.request('/api/auth/me');
        if (disposed) return;
        if (!res.ok) {
          expire();
          return;
        }
        const current = (await res.json()) as Identity;
        if (!disposed && current.context_id !== session.identity.context_id) {
          expire();
        }
      } catch {
        // Ignore transient network errors when tab wakes up.
      }
    };
    const onVisible = () => {
      if (!document.hidden) void verify();
    };
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      disposed = true;
      document.removeEventListener('visibilitychange', onVisible);
    };
  }, [session, expire]);

  if (!session) {
    return (
      <main className="session-gate">
        <div className="session-gate-card">
          <div className="brand">
            <BrandMark size={24} />
            <span>Claw View</span>
          </div>
          {failure ? (
            <>
              <p className="session-gate-error" role="alert">
                {failure}
              </p>
              <div className="session-gate-actions">
                <button
                  className="btn-hairline"
                  type="button"
                  onClick={() => window.location.replace('/')}
                >
                  以訪客身分進入
                </button>
              </div>
            </>
          ) : (
            <p className="session-gate-status" role="status">
              正在初始化工作階段…
            </p>
          )}
        </div>
      </main>
    );
  }

  return <SessionContext.Provider value={session}>{children}</SessionContext.Provider>;
}

export function useSession(): SessionContextValue {
  const value = useContext(SessionContext);
  if (!value) throw new Error('useSession must be used inside SessionProvider');
  return value;
}

export function IdentityBadge({ compact = false }: { compact?: boolean }) {
  const { identity, request } = useSession();
  const [loggingOut, setLoggingOut] = useState(false);
  const label = identity.is_guest
    ? '訪客'
    : identity.display_name || identity.username || '使用者';

  const handleLogout = async () => {
    setLoggingOut(true);
    try {
      await request('/api/auth/logout', { method: 'POST' });
    } finally {
      window.location.replace('/');
    }
  };

  return (
    <span
      className={`identity-badge ${compact ? 'is-compact' : ''} ${identity.is_guest ? 'is-guest' : ''}`}
      title={
        identity.is_guest
          ? '訪客模式僅於本次工作階段暫時處理'
          : `${identity.username ?? ''}${identity.email ? ` · ${identity.email}` : ''}`
      }
    >
      <span className="identity-badge-dot" aria-hidden="true" />
      <span className="identity-badge-greeting">
        <span className="identity-badge-greeting-prefix">Have a nice day, </span>
        <bdi className="identity-badge-name">{label}</bdi>
      </span>
      {identity.is_admin && <span className="identity-badge-role">Admin</span>}
      {!identity.is_guest && (
        <button
          type="button"
          className="identity-logout-btn"
          title="登出工作階段"
          aria-label="登出工作階段"
          disabled={loggingOut}
          onClick={() => void handleLogout()}
        >
          <svg
            viewBox="0 0 24 24"
            width="13"
            height="13"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.8"
            strokeLinecap="round"
            strokeLinejoin="round"
            aria-hidden="true"
          >
            <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" />
            <polyline points="16 17 21 12 16 7" />
            <line x1="21" y1="12" x2="9" y2="12" />
          </svg>
        </button>
      )}
    </span>
  );
}

export function AdminOpsNavLink({
  className,
  active = false,
  label = '運維日誌',
}: {
  className: string;
  active?: boolean;
  label?: string;
}) {
  const { identity } = useSession();
  if (!identity.is_admin) return null;
  return (
    <Link
      className={`${className}${active ? ' is-active' : ''}`}
      href="/ops-logs"
      aria-current={active ? 'page' : undefined}
    >
      {label}
    </Link>
  );
}
