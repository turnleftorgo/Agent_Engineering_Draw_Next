'use client';

import { useEffect, useState, useSyncExternalStore } from 'react';

export type ThemeMode = 'light' | 'dark';

export const THEME_STORAGE_KEY = 'claw-view.theme.v1';

const API_BASE = process.env.NEXT_PUBLIC_CLAW_VIEW_API ?? '';

const listeners = new Set<() => void>();

function notifyListeners() {
  listeners.forEach((listener) => listener());
}

function readClientTheme(): ThemeMode {
  if (typeof document !== 'undefined') {
    const attr = document.documentElement.getAttribute('data-theme');
    if (attr === 'dark' || attr === 'light') return attr;
  }
  if (typeof window !== 'undefined') {
    try {
      const saved = window.localStorage.getItem(THEME_STORAGE_KEY);
      if (saved === 'dark' || saved === 'light') return saved;
    } catch {
      // Ignore storage access errors.
    }
  }
  return 'light';
}

function subscribeTheme(callback: () => void) {
  listeners.add(callback);
  const onStorage = (event: StorageEvent) => {
    if (event.key !== THEME_STORAGE_KEY) return;
    const next: ThemeMode = event.newValue === 'dark' ? 'dark' : 'light';
    if (typeof document !== 'undefined') {
      document.documentElement.setAttribute('data-theme', next);
    }
    notifyListeners();
  };
  if (typeof window !== 'undefined') {
    window.addEventListener('storage', onStorage);
  }
  return () => {
    listeners.delete(callback);
    if (typeof window !== 'undefined') {
      window.removeEventListener('storage', onStorage);
    }
  };
}

function getServerTheme(): ThemeMode {
  return 'light';
}

export function setAppTheme(next: ThemeMode) {
  if (typeof document !== 'undefined') {
    document.documentElement.setAttribute('data-theme', next);
  }
  if (typeof window !== 'undefined') {
    try {
      window.localStorage.setItem(THEME_STORAGE_KEY, next);
    } catch {
      // Ignore storage write errors.
    }
  }
  notifyListeners();
}

export function useAppTheme(): [ThemeMode, (next: ThemeMode) => void] {
  const theme = useSyncExternalStore(subscribeTheme, readClientTheme, getServerTheme);
  return [theme, setAppTheme];
}

export function BrandMark({ size = 22 }: { size?: number }) {
  return (
    <svg
      className="brand-logo"
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      aria-hidden="true"
    >
      <rect x="2" y="2" width="8.5" height="8.5" rx="2" fill="currentColor" />
      <rect x="13.5" y="2" width="8.5" height="8.5" rx="2" stroke="currentColor" strokeWidth="1.65" />
      <rect x="2" y="13.5" width="8.5" height="8.5" rx="2" stroke="currentColor" strokeWidth="1.65" />
      <rect x="14.5" y="14.5" width="6.5" height="6.5" rx="1.2" className="brand-logo-accent" />
    </svg>
  );
}

export function ThemeSwitch({ compact = false }: { compact?: boolean }) {
  const [theme, setTheme] = useAppTheme();

  return (
    <div
      className={`theme-switch ${compact ? 'is-compact' : ''}`}
      role="group"
      aria-label="介面主題切換"
    >
      <button
        type="button"
        className={`theme-switch-option ${theme === 'light' ? 'is-active' : ''}`}
        aria-pressed={theme === 'light'}
        onClick={() => setTheme('light')}
        title="切換為淺色極簡"
      >
        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.85" strokeLinecap="round" aria-hidden="true">
          <circle cx="12" cy="12" r="4" />
          <path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41" />
        </svg>
        <span className="theme-switch-label">淺色極簡</span>
      </button>
      <button
        type="button"
        className={`theme-switch-option ${theme === 'dark' ? 'is-active' : ''}`}
        aria-pressed={theme === 'dark'}
        onClick={() => setTheme('dark')}
        title="切換為深邃黑藍"
      >
        <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.85" strokeLinecap="round" aria-hidden="true">
          <path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z" />
        </svg>
        <span className="theme-switch-label">深邃黑藍</span>
      </button>
    </div>
  );
}

export function ThemeIconToggle() {
  const [theme, setTheme] = useAppTheme();
  const nextLabel = theme === 'light' ? '切換為深邃黑藍' : '切換為淺色極簡';
  return (
    <button
      type="button"
      className="theme-icon-toggle"
      aria-label={nextLabel}
      title={nextLabel}
      onClick={() => setTheme(theme === 'light' ? 'dark' : 'light')}
    >
      {theme === 'light' ? (
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.85" strokeLinecap="round" aria-hidden="true">
          <path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z" />
        </svg>
      ) : (
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.85" strokeLinecap="round" aria-hidden="true">
          <circle cx="12" cy="12" r="4" />
          <path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41" />
        </svg>
      )}
    </button>
  );
}

export function EngineStatusBadge() {
  const [state, setState] = useState<'ready' | 'offline'>('ready');

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    fetch(`${API_BASE}/api/health`, { cache: 'no-store', signal: controller.signal })
      .then((res) => {
        if (!cancelled) setState(res.ok ? 'ready' : 'offline');
      })
      .catch(() => {
        if (!cancelled) setState('offline');
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, []);

  return (
    <div className="engine-status-pill" aria-live="polite">
      <span className={`engine-status-dot ${state === 'ready' ? 'is-ready' : 'is-offline'}`} aria-hidden="true" />
      <span>{state === 'ready' ? '視覺辨識引擎就緒' : '引擎連線中'}</span>
    </div>
  );
}
