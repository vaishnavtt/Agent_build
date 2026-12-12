type ApiSession = Readonly<{ accessToken: string; expiresAt: number }>;
type ApiSessionReader = () => Promise<ApiSession | null>;

const base = 'https://agentforge.invalid';
let reader: ApiSessionReader | null | undefined;
let generation = new AbortController();

/**
 * The trusted host installs its authenticated session reader. Null means signed
 * out. Omitting a reader retains the current same-origin gateway transport.
 */
export function setApiSessionReader(next: ApiSessionReader | null | undefined): void {
  generation.abort();
  generation = new AbortController();
  reader = next;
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
