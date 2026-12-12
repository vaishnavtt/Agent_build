type ApiSession = Readonly<{ accessToken: string; expiresAt: number }>;
type ApiSessionReader = () => Promise<ApiSession | null>;

const base = 'https://agentforge.invalid';
let reader: ApiSessionReader | null | undefined;
let generation = new AbortController();
let revision = 0;
const listeners = new Set<() => void>();
const sessionCache = new Map<string, string>();

export const getApiSessionRevision = () => revision;
export const hasHostApiSession = () => reader !== undefined;

export function subscribeApiSession(listener: () => void): () => void {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

// Opted-in hosts keep drafts and remembered run IDs in the current session only.
export const apiSessionCache = {
  getItem(key: string): string | null {
    return hasHostApiSession() ? sessionCache.get(key) ?? null : localStorage.getItem(key);
  },
  setItem(key: string, value: string): void {
    if (hasHostApiSession()) sessionCache.set(key, value);
    else localStorage.setItem(key, value);
  },
  removeItem(key: string): void {
    if (hasHostApiSession()) sessionCache.delete(key);
    else localStorage.removeItem(key);
  },
};

/**
 * The trusted host installs its authenticated session reader. Null means signed
 * out. Omitting a reader retains the current same-origin gateway transport.
 * Call on account changes or sign-out. The same reader can refresh the token
 * for its own account without replacing the UI session.
 */
export function setApiSessionReader(next: ApiSessionReader | null | undefined): void {
  generation.abort();
  generation = new AbortController();
  reader = next;
  sessionCache.clear();
  revision += 1;
  for (const listener of listeners) listener();
}

export async function fetchWithApiSession(path: string, init: RequestInit = {}): Promise<Response> {
  const currentReader = reader;
  if (currentReader === undefined) return fetch(path, init);

  const url = new URL(path, base);
  if (!path.startsWith('/api/v1/') || url.origin !== base || !url.pathname.startsWith('/api/v1/')) {
    throw new TypeError('Session transport supports only same-origin AgentForge API paths.');
  }

  const sessionSignal = generation.signal;
  const signal = init.signal ? AbortSignal.any([init.signal, sessionSignal]) : sessionSignal;
  signal.throwIfAborted();

  const session = await currentReader?.();
  signal.throwIfAborted();
  const headers = new Headers(init.headers);
  headers.delete('Authorization');
  if (session && Number.isFinite(session.expiresAt) && session.expiresAt > Date.now() / 1000) {
    if (!/^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$/.test(session.accessToken)) {
      throw new TypeError('The authenticated host returned an invalid session.');
    }
    headers.set('Authorization', `Bearer ${session.accessToken}`);
  }

  const response = await fetch(path, { ...init, headers, signal, credentials: 'omit', redirect: 'error' });
  signal.throwIfAborted();
  return response;
}
