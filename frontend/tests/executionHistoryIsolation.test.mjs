/**
 * M4-25 Regression Tests: Demo-to-Live Execution History Isolation
 *
 * Verifies against the real WorkflowContext.tsx and executionHistoryMode.ts:
 *  1. Pure helper invariants (isSimulatedRecord / resolveHistoryForLiveMode).
 *  2. Exact demo -> connected transition when /api/v1/executions fails with 503:
 *     never exposes seeded demo records while backendStatus === 'connected'.
 *  3. Exact demo -> connected transition when /api/v1/executions fails with a
 *     network error (both relative and localhost:8000 fallback reject).
 *  4. Genuine server-fetched history is preserved across subsequent failed
 *     refreshExecutionHistory() calls, and demo history remains available in
 *     explicit demo mode.
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import React from 'react';
import { createRoot } from 'react-dom/client';
import { createServer } from 'vite';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const frontendRoot = path.resolve(__dirname, '..');

function installDomShims() {
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const store = new Map();
  globalThis.localStorage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => {
      store.set(k, String(v));
    },
    removeItem: (k) => {
      store.delete(k);
    },
  };
  const fakeWindow = {
    location: { href: 'http://localhost:5173' },
    addEventListener: () => {},
    removeEventListener: () => {},
    HTMLIFrameElement: function HTMLIFrameElement() {},
  };
  globalThis.window = fakeWindow;
  globalThis.document = {
    defaultView: fakeWindow,
    activeElement: null,
    createElement: () => ({
      style: {},
      setAttribute: () => {},
      addEventListener: () => {},
      removeEventListener: () => {},
      appendChild: () => {},
      removeChild: () => {},
    }),
    createTextNode: () => ({}),
    addEventListener: () => {},
    removeEventListener: () => {},
  };
  return {
    nodeType: 1,
    tagName: 'DIV',
    nodeName: 'DIV',
    namespaceURI: 'http://www.w3.org/1999/xhtml',
    ownerDocument: globalThis.document,
    style: {},
    childNodes: [],
    appendChild() {},
    removeChild() {},
    insertBefore() {},
    addEventListener() {},
    removeEventListener() {},
  };
}

let viteServer;
let WorkflowProvider;
let useWorkflow;
let isSimulatedRecord;
let resolveHistoryForLiveMode;
let MOCK_EXECUTION_HISTORY;

test.before(async () => {
  installDomShims();
  viteServer = await createServer({
    root: frontendRoot,
    server: { middlewareMode: true },
    appType: 'custom',
    optimizeDeps: { noDiscovery: true },
  });
  ({ WorkflowProvider, useWorkflow } = await viteServer.ssrLoadModule('/src/context/WorkflowContext.tsx'));
  ({ isSimulatedRecord, resolveHistoryForLiveMode } = await viteServer.ssrLoadModule('/src/utils/executionHistoryMode.ts'));
  ({ MOCK_EXECUTION_HISTORY } = await viteServer.ssrLoadModule('/src/data/mockData.ts'));
});

test.after(async () => {
  if (viteServer) {
    await viteServer.close();
  }
});

async function mountProvider(fetchImpl) {
  const container = installDomShims();
  globalThis.fetch = fetchImpl;

  const snapshots = [];
  let latest = null;
  function Probe() {
    latest = useWorkflow();
    snapshots.push({
      backendStatus: latest.backendStatus,
      historyIds: latest.executionHistory.map((r) => r.id),
      historyRecords: latest.executionHistory,
      currentId: latest.currentExecution?.id ?? null,
    });
    return null;
  }

  let root;
  await React.act(async () => {
    root = createRoot(container);
    root.render(React.createElement(WorkflowProvider, null, React.createElement(Probe)));
  });

  return {
    get latest() {
      return latest;
    },
    snapshots,
    unmount: async () => {
      await React.act(async () => {
        root.unmount();
      });
    },
  };
}

test('pure helpers: identify simulated records and isolate live history on fetch failure', () => {
  for (const rec of MOCK_EXECUTION_HISTORY) {
    assert.equal(isSimulatedRecord(rec), true);
  }
  assert.equal(isSimulatedRecord({ id: 'exec-demo-42', triggerType: 'Manual' }), true);
  assert.equal(
    isSimulatedRecord({ id: 'abc-123', triggerType: 'Simulated In-Browser Demo (Backend Offline)' }),
    true,
  );

  const liveRec = {
    id: 'run-server-001',
    agentId: 'wf-1',
    agentName: 'wf-1',
    startedAt: 'now',
    duration: '0.42s',
    status: 'completed',
    triggerType: 'Live Backend Execution (FastAPI)',
    steps: [],
  };
  assert.equal(isSimulatedRecord(liveRec), false);

  // On failed fetch (null), simulated leftovers are stripped while live records survive.
  const mixed = [...MOCK_EXECUTION_HISTORY, liveRec];
  assert.deepEqual(resolveHistoryForLiveMode(mixed, null), [liveRec]);
  assert.deepEqual(resolveHistoryForLiveMode(MOCK_EXECUTION_HISTORY, null), []);
});

test('demo -> connected transition with 503 history API failure leaves zero simulated history', async () => {
  let backendOnline = false;
  const harness = await mountProvider(async (url) => {
    const u = String(url);
    if (u.includes('/api/v1/health')) {
      if (!backendOnline) throw new Error('ECONNREFUSED');
      return { ok: true, status: 200, json: async () => ({ status: 'ok' }) };
    }
    if (u.includes('/api/v1/executions')) {
      await new Promise((r) => setTimeout(r, 25));
      return {
        ok: false,
        status: 503,
        statusText: 'Service Unavailable',
        json: async () => ({ detail: 'history service unavailable' }),
      };
    }
    throw new Error(`Unexpected fetch URL: ${u}`);
  });

  try {
    // 1. Start in demo mode & 2. Confirm simulated history is present
    assert.equal(harness.latest.backendStatus, 'demo');
    assert.deepEqual(
      harness.latest.executionHistory.map((r) => r.id),
      MOCK_EXECUTION_HISTORY.map((r) => r.id),
    );
    assert.equal(harness.latest.currentExecution?.id, MOCK_EXECUTION_HISTORY[0].id);

    // 3. Change backend status to connected & 4. History API returns 503
    backendOnline = true;
    await React.act(async () => {
      await harness.latest.checkBackendHealth();
    });

    // 5. Verify no simulated history remains visible in live mode
    assert.equal(harness.latest.backendStatus, 'connected');
    assert.deepEqual(harness.latest.executionHistory, []);
    assert.equal(harness.latest.currentExecution, null);

    // Invariant across EVERY render frame while connected: no seeded/simulated records
    for (const snap of harness.snapshots) {
      if (snap.backendStatus === 'connected') {
        assert.equal(
          snap.historyRecords.some((r) => isSimulatedRecord(r)),
          false,
          `Simulated record leaked into connected render: ${JSON.stringify(snap.historyIds)}`,
        );
        assert.equal(snap.currentId, null);
      }
    }
  } finally {
    await harness.unmount();
  }
});

test('demo -> connected transition with network error on history API leaves zero simulated history', async () => {
  let healthOk = false;
  const harness = await mountProvider(async (url) => {
    const u = String(url);
    if (u.includes('/api/v1/health')) {
      if (!healthOk) {
        return { ok: false, status: 503, json: async () => ({ status: 'down' }) };
      }
      return { ok: true, status: 200, json: async () => ({ status: 'ok' }) };
    }
    if (u.includes('/api/v1/executions')) {
      throw new TypeError('Failed to fetch');
    }
    throw new Error(`Unexpected fetch URL: ${u}`);
  });

  try {
    assert.equal(harness.latest.backendStatus, 'demo');
    assert.ok(harness.latest.executionHistory.length > 0);

    healthOk = true;
    await React.act(async () => {
      await harness.latest.checkBackendHealth();
    });

    assert.equal(harness.latest.backendStatus, 'connected');
    assert.deepEqual(harness.latest.executionHistory, []);
    assert.equal(harness.latest.currentExecution, null);

    // Explicit demo mode restores demo history if backend goes offline again while empty
    healthOk = false;
    await React.act(async () => {
      await harness.latest.checkBackendHealth();
    });
    assert.equal(harness.latest.backendStatus, 'demo');
    assert.deepEqual(
      harness.latest.executionHistory.map((r) => r.id),
      MOCK_EXECUTION_HISTORY.map((r) => r.id),
    );
  } finally {
    await harness.unmount();
  }
});

test('preserves genuine server-fetched history when a subsequent live refresh fails with 503', async () => {
  let executionsStatus = 200;
  const harness = await mountProvider(async (url) => {
    const u = String(url);
    if (u.includes('/api/v1/health')) {
      return { ok: true, status: 200, json: async () => ({ status: 'ok' }) };
    }
    if (u.includes('/api/v1/executions')) {
      if (executionsStatus !== 200) {
        return { ok: false, status: executionsStatus, statusText: 'Service Unavailable', json: async () => ({}) };
      }
      return {
        ok: true,
        status: 200,
        json: async () => [
          {
            execution_id: 'live-exec-991',
            workflow_id: 'wf-live',
            status: 'SUCCESS',
            started_at: '2026-12-03T10:00:00Z',
            metrics: { total_duration_ms: 1250 },
          },
        ],
      };
    }
    throw new Error(`Unexpected fetch URL: ${u}`);
  });

  try {
    assert.equal(harness.latest.backendStatus, 'connected');
    assert.deepEqual(harness.latest.executionHistory.map((r) => r.id), ['live-exec-991']);

    executionsStatus = 503;
    await React.act(async () => {
      await harness.latest.refreshExecutionHistory();
    });

    assert.equal(harness.latest.backendStatus, 'connected');
    assert.deepEqual(harness.latest.executionHistory.map((r) => r.id), ['live-exec-991']);
  } finally {
    await harness.unmount();
  }
});

const health = () => Response.json({status: 'ok'});
const record = (id) => ({id, workflow_id: 'workflow', status: 'completed', metrics: {total_duration_ms: 123}});

test('history distinguishes loading, authorized records, empty success and every protected failure; retries recover', async () => {
  let respond = () => Response.json([record('protected-one')]);
  const harness = await mountProvider(async (url) => String(url).includes('/health') ? health() : respond());
  try {
    assert.equal(harness.latest.executionHistoryStatus, 'ready');
    assert.equal(harness.latest.executionHistory[0].id, 'protected-one');
    assert.equal(harness.latest.executionHistory[0].status, 'completed');

    for (const [status, detail, state] of [
      [401, 'Missing bearer authentication token.', 'sign-in'],
      [403, 'Access denied.', 'denied'],
      [503, 'Authentication service is not configured.', 'auth-unavailable'],
      [503, 'Another service is unavailable.', 'unavailable'],
      [500, 'Internal error.', 'failed'],
      [0, '', 'unreachable'],
    ]) {
      respond = () => Response.json([record('protected-one')]);
      await React.act(() => harness.latest.refreshExecutionHistory());
      respond = () => {
        if (!status) throw new TypeError('offline');
        return Response.json({detail}, {status});
      };
      await React.act(() => harness.latest.refreshExecutionHistory());
      assert.equal(harness.latest.backendStatus, 'connected');
      assert.equal(harness.latest.executionHistoryStatus, state);
      if (['sign-in', 'denied', 'auth-unavailable'].includes(state)) {
        assert.deepEqual(harness.latest.executionHistory, []);
      }
    }
    let fulfill;
    respond = () => new Promise(resolve => { fulfill = resolve; });
    let pending;
    await React.act(async () => { pending = harness.latest.refreshExecutionHistory(); });
    assert.equal(harness.latest.executionHistoryStatus, 'loading');
    await React.act(async () => { fulfill(Response.json([])); await pending; });
    assert.equal(harness.latest.executionHistoryStatus, 'ready');
    assert.deepEqual(harness.latest.executionHistory, []);
  } finally {
    await harness.unmount();
  }
});

test('switching workflow invalidates late history even when abort is ignored', async () => {
  const pending = [];
  let initial = true;
  const harness = await mountProvider(async (url, init) => {
    if (String(url).includes('/health')) return health();
    if (initial) return Response.json([]);
    return new Promise(resolve => pending.push({resolve, signal: init.signal}));
  });
  try {
    initial = false;
    let old;
    await React.act(async () => { old = harness.latest.refreshExecutionHistory(); });
    await React.act(async () => { harness.latest.resetWorkflow(); });
    assert.equal(pending[0].signal.aborted, true);
    assert.equal(harness.latest.executionHistoryStatus, 'loading');
    await React.act(async () => {
      pending[1].resolve(Response.json({detail:'Access denied.'}, {status:403}));
    });
    await React.act(async () => {
      pending[0].resolve(Response.json([record('previous-context')]));
      await old;
    });
    assert.equal(harness.latest.executionHistoryStatus, 'denied');
    assert.deepEqual(harness.latest.executionHistory, []);
  } finally {
    await harness.unmount();
  }
});

test('saved revision execution rejects edits and retries only the exact authorized intent', async () => {
  const id = 'saved-one';
  const calls = [];
  const snapshot = { id, name: 'Saved Echo', nodes: [{id:'in1', type:'Input', name:'Input', position:{x:0,y:0}, config:{}}], edges:[] };
  const harness = await mountProvider(async (url, init) => {
    const path = String(url);
    if (path.endsWith('/health')) return health();
    if (path.includes('executions?')) return Response.json([]);
    if (path.endsWith('/workflows/' + id)) return Response.json({id, active_revision_id:'rev-one'});
    if (path.endsWith('/revisions/rev-one')) return Response.json({
      id:'rev-one', workflow_id:id, is_active:true, is_candidate:false, graph_digest:'a'.repeat(64), snapshot,
    });
    if (path.endsWith('/workflows/' + id + '/executions')) {
      const request = JSON.parse(init.body);
      calls.push(request);
      return Response.json({execution_id:'run-one', status:'SUCCESS', receipt:{
        workflow_id:id, workflow_revision_id:request.workflow_revision_id, idempotency_key:request.idempotency_key,
        execution_id:'run-one', status:'SUCCESS', node_logs:[], metrics:{total_duration_ms:200}, output_result:request.inputs,
      }});
    }
    throw new Error('Unexpected API request');
  });
  try {
    await React.act(() => harness.latest.runAuthorizedWorkflow('{}'));
    assert.equal(calls.length, 0);
    await React.act(() => harness.latest.openAuthorizedWorkflow(id));
    assert.equal(harness.latest.canRunSavedRevision, true);
    await React.act(() => harness.latest.runAuthorizedWorkflow('{"in1":"മലയാളം 🚀","empty":null}'));
    assert.deepEqual(Object.keys(calls[0]).sort(), ['idempotency_key','inputs','workflow_revision_id']);
    assert.equal(calls[0].workflow_revision_id, 'rev-one');
    assert.equal(harness.latest.currentExecution.output.in1, 'മലയാളം 🚀');
    await React.act(() => harness.latest.runAuthorizedWorkflow('{"empty":null,"in1":"മലയാളം 🚀"}', true));
    assert.equal(calls[1].idempotency_key, calls[0].idempotency_key);
    await React.act(() => harness.latest.runAuthorizedWorkflow('{"in1":"different"}', true));
    assert.equal(calls.length, 2);
    await React.act(async () => harness.latest.setActiveAgentName('unsaved edit'));
    await React.act(() => harness.latest.runAuthorizedWorkflow('{}'));
    assert.equal(calls.length, 2);
  } finally {
    await harness.unmount();
  }
});
