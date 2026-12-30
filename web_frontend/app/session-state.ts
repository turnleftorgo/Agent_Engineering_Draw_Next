export type Identity = {
  context_id: string;
  is_guest: boolean;
  username: string | null;
  display_name: string | null;
  email: string | null;
  groups: string[];
  is_admin: boolean;
  theme: 'light' | 'dark' | null;
  auth_source: string;
};

export type EntryPayload = {
  jwt?: string;
  username?: string;
  user_name?: string;
  display_name?: string;
  email?: string;
  groups?: string;
  user?: string;
  theme?: 'light' | 'dark';
};

const ENTRY_QUERY_KEYS = [
  'jwt',
  'username',
  'user_name',
  'display_name',
  'email',
  'groups',
  'user',
  'theme',
] as const;

export function parseEntryFromUrl(url: URL): {
  input: EntryPayload;
  runId: string | null;
  hasAuthParams: boolean;
} {
  const input: EntryPayload = {};
  const params = url.searchParams;
  const hasJwt = params.has('jwt');
  const rawTheme = params.get('theme')?.trim().toLowerCase();
  if (rawTheme === 'light' || rawTheme === 'dark') {
    input.theme = rawTheme;
  }

  if (hasJwt) {
    // Preserve even an empty jwt so the backend rejects it explicitly instead of downgrading.
    input.jwt = params.get('jwt') ?? '';
  } else {
    const username = params.get('username')?.trim();
    const userName = params.get('user_name')?.trim();
    if (username) input.username = username;
    else if (userName) input.user_name = userName;

    if (input.username || input.user_name) {
      const displayName = params.get('display_name')?.trim();
      const email = params.get('email')?.trim();
      const groups = params.get('groups');
      const user = params.get('user')?.trim();
      if (displayName) input.display_name = displayName;
      if (email) input.email = email;
      if (groups !== null && groups.trim() !== '') input.groups = groups;
      if (user) input.user = user;
    }
  }

  const rawRunId = params.get('run_id')?.trim() ?? '';
  const runId = /^[A-Za-z0-9_-]{1,64}$/.test(rawRunId) ? rawRunId : null;
  const hasAuthParams = ENTRY_QUERY_KEYS.some((key) => params.has(key));
  return { input, runId, hasAuthParams };
}

export function cleanUrlAfterExchange(url: URL): string {
  const cleaned = new URL(url.toString());
  for (const key of ENTRY_QUERY_KEYS) {
    cleaned.searchParams.delete(key);
  }
  cleaned.searchParams.delete('run_id');
  const query = cleaned.searchParams.toString();
  return `${cleaned.pathname}${query ? `?${query}` : ''}`;
}

export function resourcePath(path: string, contextId: string): string {
  if (!path.startsWith('/api/')) throw new Error('Invalid API path');
  const sep = path.includes('?') ? '&' : '?';
  return `${path}${sep}ctx=${encodeURIComponent(contextId)}`;
}

export function requestOptions(contextId: string, init: RequestInit = {}): RequestInit {
  const headers = new Headers(init.headers);
  headers.set('X-Claw-Context', contextId);
  return {
    ...init,
    headers,
    credentials: 'include',
    cache: 'no-store',
    referrerPolicy: 'no-referrer',
  };
}
