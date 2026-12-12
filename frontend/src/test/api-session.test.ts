import { readExecutionHistory } from '../utils/executionHistoryApi';
import { loadHistory } from '../components/activity/repairHistoryApi';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { apiSessionCache, fetchWithApiSession, getApiSessionRevision, setApiSessionReader, subscribeApiSession } from '../utils/apiSession';

const url = '/api/v1/workflows';
const token = { accessToken: 'fake.local.token', expiresAt: Date.now() / 1000 + 600 };

afterEach(() => {
  setApiSessionReader(undefined);
  vi.unstubAllGlobals();
});

describe('verified host session transport', () => {
  it('preserves the existing gateway and request options when no host reader is configured', async () => {
    const fetch = vi.fn(async () => new Response('{}'));
    vi.stubGlobal('fetch', fetch);
    await fetchWithApiSession(url, { credentials: 'same-origin' });
    expect(fetch).toHaveBeenCalledWith(url, { credentials: 'same-origin' });
  });

  it('uses only current bearer credentials and prevents redirects and off-origin requests', async () => {
    const fetch = vi.fn(async (_path, _options: RequestInit) => new Response('{}'));
    vi.stubGlobal('fetch', fetch);
    setApiSessionReader(async () => token);
    await fetchWithApiSession(url, { headers: { Authorization: 'obsolete', 'Content-Type': 'application/json' } });
    const options = fetch.mock.calls[0][1];
    expect(new Headers(options.headers).get('Authorization')).toBe('Bearer fake.local.token');
    expect(new Headers(options.headers).get('Content-Type')).toBe('application/json');
    expect(options.redirect).toBe('error');
    expect(options.credentials).toBe('omit');
    await expect(fetchWithApiSession('https://elsewhere.invalid/api/v1/workflows')).rejects.toThrow('same-origin');
    await expect(fetchWithApiSession('/api/v1/../../private')).rejects.toThrow('same-origin');
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it('suppresses bearer credentials for expired and signed-out sessions', async () => {
    const fetch = vi.fn(async (_path, _options: RequestInit) => new Response('{}'));
    vi.stubGlobal('fetch', fetch);
    setApiSessionReader(async () => ({ ...token, expiresAt: 1 }));
    await fetchWithApiSession(url);
    setApiSessionReader(null);
    await fetchWithApiSession(url);
    for (const [, options] of fetch.mock.calls) {
      expect(new Headers(options.headers).has('Authorization')).toBe(false);
      expect(options.credentials).toBe('omit');
    }
  });

  it('cancels an old session read and drops an old response after a session switch', async () => {
    const fetch = vi.fn();
    vi.stubGlobal('fetch', fetch);
    let finishRead!: (value: typeof token) => void;
    setApiSessionReader(() => new Promise(resolve => { finishRead = resolve; }));
    const pendingRead = fetchWithApiSession(url);
    setApiSessionReader(null);
    finishRead(token);
    await expect(pendingRead).rejects.toHaveProperty('name', 'AbortError');
    expect(fetch).not.toHaveBeenCalled();

    let finishResponse!: (value: Response) => void;
    fetch.mockImplementation(() => new Promise(resolve => { finishResponse = resolve; }));
    setApiSessionReader(async () => token);
    const pendingResponse = fetchWithApiSession(url);
    await Promise.resolve();
    const oldSignal = fetch.mock.calls[0][1].signal as AbortSignal;
    setApiSessionReader(async () => ({ ...token, accessToken: 'other.local.token' }));
    expect(oldSignal.aborted).toBe(true);
    finishResponse(new Response('{}'));
    await expect(pendingResponse).rejects.toHaveProperty('name', 'AbortError');
  });
});


it('keeps authenticated run and draft cache out of shared storage across accounts', () => {
  localStorage.setItem('agentforge_last_exec', 'legacy-gateway');
  const listener = vi.fn();
  const unsubscribe = subscribeApiSession(listener);
  const before = getApiSessionRevision();
  setApiSessionReader(async () => token);
  expect(getApiSessionRevision()).toBe(before + 1);
  expect(apiSessionCache.getItem('agentforge_last_exec')).toBeNull();
  apiSessionCache.setItem('agentforge_last_exec', 'first-account');
  apiSessionCache.setItem('agentforge_active_workflow', 'private-draft');
  expect(localStorage.getItem('agentforge_last_exec')).toBe('legacy-gateway');
  expect(localStorage.getItem('agentforge_active_workflow')).toBeNull();
  setApiSessionReader(async () => ({ ...token, accessToken: 'other.local.token' }));
  expect(apiSessionCache.getItem('agentforge_last_exec')).toBeNull();
  expect(apiSessionCache.getItem('agentforge_active_workflow')).toBeNull();
  expect(listener).toHaveBeenCalledTimes(2);
  unsubscribe();
  localStorage.removeItem('agentforge_last_exec');
});

it('sends a bearer header to history and repair routes without adding it to the route or payload', async () => {
  const fetch = vi.fn(async (_path: string, _options: RequestInit) => new Response('{}', { status: 403 }));
  vi.stubGlobal('fetch', fetch);
  setApiSessionReader(async () => token);
  const scope = { workflow_id: 'workflow-a', workflow_revision_id: 'revision-a', execution_run_id: 'run-a' };
  await readExecutionHistory(new AbortController().signal);
  await loadHistory(scope, 0, new AbortController().signal);
  for (const [path, init] of fetch.mock.calls) {
    expect(new Headers(init.headers).get('Authorization')).toBe('Bearer fake.local.token');
    expect(path).not.toContain(token.accessToken);
    expect(String(init.body)).not.toContain(token.accessToken);
  }
  expect(fetch.mock.calls.map(([path]) => path)).toEqual([
    '/api/v1/executions?limit=20', expect.stringMatching(/^\/api\/v1\/repair\/history\?/),
  ]);
});
