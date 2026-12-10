/**
 * M4-25 / M4-26 Regression Tests: Truthful Execution Monitoring & Approval State
 *
 * Tests real WorkflowContext.tsx + ExecutionMonitorPage.tsx behaviour via
 * Vite SSR + React act():
 *  1. No fabricated execution ID displayed before a run starts.
 *  2. Idle monitor does not display Completed / 100% verified / Today at 14:22 / 2.1s.
 *  3. Live HTTP failure does not create an exec-err-* ID or persist to localStorage.
 *  4. Live network failure does not create a synthetic execution.
 *  5. Demo mode cannot submit approval or rejection requests.
 *  6. Connected mode rejects synthetic execution IDs (exec-demo-*, exec-err-*).
 *  7. Successful approval updates execution steps from report.node_logs.
 *  8. Successful rejection updates execution steps from report.node_logs.
 *  9. Failed approval preserves previous waiting state without false update.
 * 10. Simulate Failure is unavailable in connected mode.
 * 11. Demo-to-live transition clears simulated diagnosis and repair state.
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

function makeNode(tagName = 'DIV') {
  let _text = '';
  const node = {
    nodeType: 1,
    tagName: String(tagName).toUpperCase(),
    nodeName: String(tagName).toUpperCase(),
    namespaceURI: 'http://www.w3.org/1999/xhtml',
    style: {},
    childNodes: [],
    parentNode: null,
    dataset: {},
    get textContent() {
      if (this.childNodes.length === 0) return _text;
      return this.childNodes.map(getText).join(' ');
    },
    set textContent(v) {
      _text = v == null ? '' : String(v);
      this.childNodes.length = 0;
    },
    setAttribute() {},
    removeAttribute() {},
    addEventListener() {},
    removeEventListener() {},
    appendChild(child) {
      _text = '';
      if (child.parentNode && child.parentNode !== this) {
        child.parentNode.removeChild(child);
      }
      child.parentNode = this;
      this.childNodes.push(child);
      return child;
    },
    removeChild(child) {
      const idx = this.childNodes.indexOf(child);
      if (idx !== -1) this.childNodes.splice(idx, 1);
      child.parentNode = null;
      return child;
    },
    insertBefore(newChild, refChild) {
      _text = '';
      if (newChild.parentNode) newChild.parentNode.removeChild(newChild);
      newChild.parentNode = this;
      const idx = refChild ? this.childNodes.indexOf(refChild) : -1;
      if (idx === -1) this.childNodes.push(newChild);
      else this.childNodes.splice(idx, 0, newChild);
      return newChild;
    },
  };
  return node;
}

function getText(node) {
  if (!node) return '';
  if (node.nodeType === 3) return node.nodeValue ?? '';
  if (node.childNodes && node.childNodes.length > 0) {
    return node.childNodes.map(getText).join(' ');
  }
  return node.textContent ?? '';
}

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
  const doc = {
    defaultView: fakeWindow,
    activeElement: null,
    createElement: (tag) => {
      const el = makeNode(tag);
      el.ownerDocument = doc;
      return el;
    },
    createElementNS: (_ns, tag) => {
      const el = makeNode(tag);
      el.ownerDocument = doc;
      return el;
    },
    createTextNode: (text) => ({
      nodeType: 3,
      nodeValue: String(text),
      parentNode: null,
      ownerDocument: doc,
    }),
    addEventListener: () => {},
    removeEventListener: () => {},
  };
  globalThis.document = doc;
  const root = makeNode('DIV');
  root.ownerDocument = doc;
  return root;
}

let viteServer;
let WorkflowProvider;
let useWorkflow;
let ExecutionMonitorPage;

test.before(async () => {
  installDomShims();
  viteServer = await createServer({
    root: frontendRoot,
    server: { middlewareMode: true },
    appType: 'custom',
    optimizeDeps: { noDiscovery: true },
  });
  ({ WorkflowProvider, useWorkflow } = await viteServer.ssrLoadModule('/src/context/WorkflowContext.tsx'));
  ({ ExecutionMonitorPage } = await viteServer.ssrLoadModule('/src/components/activity/ExecutionMonitorPage.tsx'));
});

test.after(async () => {
  if (viteServer) {
    await viteServer.close();
  }
});

async function mountMonitor(fetchImpl) {
  const container = installDomShims();
  globalThis.fetch = fetchImpl;

  let latest = null;
  function Probe() {
    latest = useWorkflow();
    return null;
  }

  let root;
  await React.act(async () => {
    root = createRoot(container);
    root.render(
      React.createElement(
        WorkflowProvider,
        null,
        React.createElement(Probe),
        React.createElement(ExecutionMonitorPage),
      ),
    );
  });

  return {
    get latest() {
      return latest;
    },
    get text() {
      return getText(container).replace(/\s+/g, ' ').trim();
    },
    unmount: async () => {
      await React.act(async () => {
        root.unmount();
      });
    },
  };
}

function connectedEmptyFetch(extraHandler) {
  return async (url, opts) => {
    const u = String(url);
    if (u.includes('/api/v1/health')) {
      return { ok: true, status: 200, json: async () => ({ status: 'ok' }) };
    }
    if (u === '/api/v1/executions?limit=20' || u.endsWith('/api/v1/executions?limit=20')) {
      return { ok: true, status: 200, json: async () => [] };
    }
    if (extraHandler) return extraHandler(u, opts);
    throw new Error(`Unexpected fetch URL: ${u}`);
  };
}

test('1 & 2: idle monitor before execution shows Not started / Idle and never exec-9821 or Completed', async () => {
  const harness = await mountMonitor(connectedEmptyFetch());
  try {
    assert.equal(harness.latest.backendStatus, 'connected');
    assert.equal(harness.latest.currentExecution, null);

    const text = harness.text;
    assert.ok(text.includes('Not started'), `Expected Not started in idle monitor: ${text}`);
    assert.ok(text.includes('Idle'), `Expected Idle status in idle monitor: ${text}`);
    assert.equal(text.includes('exec-9821'), false);
    assert.equal(text.includes('Completed'), false);
    assert.equal(text.includes('100% verified'), false);
    assert.equal(text.includes('Today at 14:22'), false);
    assert.equal(text.includes('2.1s'), false);
  } finally {
    await harness.unmount();
  }
});

test('3: live HTTP 503 failure does not create exec-err-* ID or persist to localStorage', async () => {
  const harness = await mountMonitor(
    connectedEmptyFetch(async (u) => {
      if (u.endsWith('/api/v1/executions/run')) {
        return {
          ok: false,
          status: 503,
          statusText: 'Service Unavailable',
          json: async () => ({ detail: 'Engine unavailable' }),
        };
      }
      throw new Error(`Unexpected URL: ${u}`);
    }),
  );

  try {
    await React.act(async () => {
      await harness.latest.runAgentExecution();
    });

    assert.equal(harness.latest.currentExecution, null);
    assert.equal(harness.latest.executionError, 'Engine unavailable');
    assert.equal(globalThis.localStorage.getItem('agentforge_last_exec'), null);
    assert.equal(harness.text.includes('exec-err-'), false);
    assert.ok(harness.text.includes('Engine unavailable'));
  } finally {
    await harness.unmount();
  }
});

test('4: live network failure does not create a synthetic execution record', async () => {
  const harness = await mountMonitor(
    connectedEmptyFetch(async (u) => {
      if (u.endsWith('/api/v1/executions/run')) {
        throw new TypeError('Failed to fetch');
      }
      throw new Error(`Unexpected URL: ${u}`);
    }),
  );

  try {
    await React.act(async () => {
      await harness.latest.runAgentExecution();
    });

    assert.equal(harness.latest.currentExecution, null);
    assert.ok((harness.latest.executionError || '').includes('Failed to fetch'));
    assert.equal(globalThis.localStorage.getItem('agentforge_last_exec'), null);
    assert.equal(harness.text.includes('exec-err-'), false);
    assert.equal(harness.text.includes('exec-demo-'), false);
  } finally {
    await harness.unmount();
  }
});

test('5: demo mode cannot submit approve or reject requests', async () => {
  const calls = [];
  const harness = await mountMonitor(async (url) => {
    const u = String(url);
    calls.push(u);
    if (u.includes('/api/v1/health')) {
      throw new Error('offline');
    }
    throw new Error(`Should not have called ${u}`);
  });

  try {
    assert.equal(harness.latest.backendStatus, 'demo');
    assert.ok(harness.latest.currentExecution !== null);

    await React.act(async () => {
      await harness.latest.approveCurrentExecution('try approve in demo');
      await harness.latest.rejectCurrentExecution('try reject in demo');
    });

    assert.equal(
      calls.some((u) => u.includes('/approve') || u.includes('/reject')),
      false,
    );
  } finally {
    await harness.unmount();
  }
});

test('6: connected mode rejects synthetic execution IDs (exec-err-1 and exec-demo-1) without calling /approve or /reject', async () => {
  const calls = [];
  let returnedExecId = 'exec-err-1';
  const harness = await mountMonitor(
    connectedEmptyFetch(async (u) => {
      calls.push(u);
      if (u.endsWith('/api/v1/executions/run')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            execution_id: returnedExecId,
            status: 'WAITING_FOR_APPROVAL',
            waiting_node_id: 'n_approve',
            total_duration_ms: 10,
            node_logs: [
              { node_id: 'n_approve', node_name: 'SignOff', node_type: 'Human Approval', status: 'WAITING_FOR_APPROVAL', duration_ms: 5 },
            ],
          }),
        };
      }
      throw new Error(`Unexpected URL: ${u}`);
    }),
  );

  try {
    assert.equal(harness.latest.backendStatus, 'connected');

    // Case 1: exec-err-1 active in connected mode
    returnedExecId = 'exec-err-1';
    await React.act(async () => {
      await harness.latest.runAgentExecution();
    });
    assert.equal(harness.latest.currentExecution?.id, 'exec-err-1');
    await React.act(async () => {
      await harness.latest.approveCurrentExecution();
      await harness.latest.rejectCurrentExecution();
    });

    // Case 2: exec-demo-1 active in internal state in connected mode
    returnedExecId = 'exec-demo-1';
    await React.act(async () => {
      await harness.latest.runAgentExecution();
    });
    await React.act(async () => {
      await harness.latest.approveCurrentExecution();
      await harness.latest.rejectCurrentExecution();
    });

    assert.equal(
      calls.some((u) => u.includes('/approve') || u.includes('/reject')),
      false,
    );
  } finally {
    await harness.unmount();
  }
});

test('7 & 9: failed approval preserves waiting state; successful approval updates steps from node_logs', async () => {
  let approveShouldFail = true;
  const harness = await mountMonitor(
    connectedEmptyFetch(async (u) => {
      if (u.endsWith('/api/v1/executions/run')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            execution_id: 'run-srv-wait-1',
            status: 'WAITING_FOR_APPROVAL',
            waiting_node_id: 'n_approve',
            total_duration_ms: 120,
            node_logs: [
              { node_id: 'n_in', node_name: 'Input', node_type: 'Input', status: 'SUCCESS', duration_ms: 10 },
              { node_id: 'n_approve', node_name: 'SignOff', node_type: 'Human Approval', status: 'WAITING_FOR_APPROVAL', duration_ms: 5 },
            ],
          }),
        };
      }
      if (u.includes('/api/v1/executions/run-srv-wait-1/approve')) {
        if (approveShouldFail) {
          return { ok: false, status: 500, json: async () => ({ detail: 'Approval DB conflict' }) };
        }
        return {
          ok: true,
          status: 200,
          json: async () => ({
            execution_id: 'run-srv-wait-1',
            status: 'SUCCESS',
            total_duration_ms: 340,
            node_logs: [
              { node_id: 'n_in', node_name: 'Input', node_type: 'Input', status: 'SUCCESS', duration_ms: 10 },
              { node_id: 'n_approve', node_name: 'SignOff', node_type: 'Human Approval', status: 'SUCCESS', duration_ms: 20 },
              { node_id: 'n_out', node_name: 'Output', node_type: 'Output', status: 'SUCCESS', duration_ms: 15 },
            ],
          }),
        };
      }
      throw new Error(`Unexpected URL: ${u}`);
    }),
  );

  try {
    await React.act(async () => {
      await harness.latest.runAgentExecution();
    });

    assert.equal(harness.latest.currentExecution?.id, 'run-srv-wait-1');
    assert.equal(harness.latest.currentExecution?.status, 'running');
    assert.ok(harness.text.includes('Sign-Off Required'));

    // 9. Failed approval must NOT update status or clear waiting banner
    await React.act(async () => {
      await harness.latest.approveCurrentExecution('approved');
    });
    assert.equal(harness.latest.currentExecution?.status, 'running');
    assert.ok(harness.latest.currentExecution?.steps.some((s) => s.status === 'waiting'));
    assert.ok(harness.text.includes('Sign-Off Required'));

    // 7. Successful approval updates status and steps from report.node_logs, clearing banner
    approveShouldFail = false;
    await React.act(async () => {
      await harness.latest.approveCurrentExecution('approved');
    });
    assert.equal(harness.latest.currentExecution?.status, 'completed');
    assert.equal(harness.latest.currentExecution?.steps.length, 3);
    assert.equal(harness.latest.currentExecution?.steps.some((s) => s.status === 'waiting'), false);
    assert.equal(harness.text.includes('Sign-Off Required'), false);
  } finally {
    await harness.unmount();
  }
});

test('8: successful rejection updates steps from report.node_logs and clears waiting banner', async () => {
  const harness = await mountMonitor(
    connectedEmptyFetch(async (u) => {
      if (u.endsWith('/api/v1/executions/run')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            execution_id: 'run-srv-wait-2',
            status: 'WAITING_FOR_APPROVAL',
            waiting_node_id: 'n_approve',
            total_duration_ms: 80,
            node_logs: [
              { node_id: 'n_approve', node_name: 'SignOff', node_type: 'Human Approval', status: 'WAITING_FOR_APPROVAL', duration_ms: 5 },
            ],
          }),
        };
      }
      if (u.includes('/api/v1/executions/run-srv-wait-2/reject')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            execution_id: 'run-srv-wait-2',
            status: 'REJECTED',
            total_duration_ms: 110,
            error_message: 'Rejected by reviewer',
            node_logs: [
              { node_id: 'n_approve', node_name: 'SignOff', node_type: 'Human Approval', status: 'FAILED', duration_ms: 10, error_message: 'Rejected by reviewer' },
            ],
          }),
        };
      }
      throw new Error(`Unexpected URL: ${u}`);
    }),
  );

  try {
    await React.act(async () => {
      await harness.latest.runAgentExecution();
    });
    assert.ok(harness.text.includes('Sign-Off Required'));

    await React.act(async () => {
      await harness.latest.rejectCurrentExecution('Rejected by reviewer');
    });

    assert.equal(harness.latest.currentExecution?.status, 'failed');
    assert.equal(harness.latest.currentExecution?.steps[0]?.status, 'failed');
    assert.equal(harness.text.includes('Sign-Off Required'), false);
  } finally {
    await harness.unmount();
  }
});

test('10 & 11: Simulate Failure unavailable in connected mode and demo->live clears simulated diagnosis', async () => {
  let backendOnline = false;
  const harness = await mountMonitor(async (url) => {
    const u = String(url);
    if (u.includes('/api/v1/health')) {
      if (!backendOnline) throw new Error('offline');
      return { ok: true, status: 200, json: async () => ({ status: 'ok' }) };
    }
    if (u.includes('/api/v1/executions?limit=20')) {
      return { ok: true, status: 200, json: async () => [] };
    }
    throw new Error(`Unexpected URL: ${u}`);
  });

  try {
    // In demo mode, Simulate Failure is available and populates simulated repairState
    assert.equal(harness.latest.backendStatus, 'demo');
    assert.ok(harness.text.includes('Simulate Failure'));

    await React.act(async () => {
      harness.latest.triggerFailureScenario();
    });
    assert.equal(harness.latest.repairState.isActive, true);
    assert.ok(harness.text.includes('Autonomous Workflow Self-Repair'));

    // 11. Transition to connected clears simulated diagnosis and repair state
    backendOnline = true;
    await React.act(async () => {
      await harness.latest.checkBackendHealth();
    });
    assert.equal(harness.latest.backendStatus, 'connected');
    assert.equal(harness.latest.repairState.isActive, false);
    assert.equal(harness.latest.repairReport, null);
    assert.equal(harness.latest.currentExecution, null);
    assert.equal(harness.text.includes('Autonomous Workflow Self-Repair'), false);

    // 10. Simulate Failure button is not rendered and calling triggerFailureScenario is a no-op in connected mode
    assert.equal(harness.text.includes('Simulate Failure'), false);
    await React.act(async () => {
      harness.latest.triggerFailureScenario();
    });
    assert.equal(harness.latest.repairState.isActive, false);
    assert.equal(harness.latest.currentExecution, null);
  } finally {
    await harness.unmount();
  }
});

test('Race A: stale approval response arriving after currentExecution changes does not overwrite newer run', async () => {
  let runSeq = 0;
  let resolveApproveOld;
  const approveOldPromise = new Promise((resolve) => {
    resolveApproveOld = resolve;
  });

  const harness = await mountMonitor(
    connectedEmptyFetch(async (u) => {
      if (u.endsWith('/api/v1/executions/run')) {
        runSeq += 1;
        const id = runSeq === 1 ? 'run-old-1' : 'run-new-2';
        return {
          ok: true,
          status: 200,
          json: async () => ({
            execution_id: id,
            status: 'WAITING_FOR_APPROVAL',
            waiting_node_id: 'n_approve',
            total_duration_ms: 50,
            node_logs: [
              { node_id: 'n_approve', node_name: `SignOff-${id}`, node_type: 'Human Approval', status: 'WAITING_FOR_APPROVAL', duration_ms: 5 },
            ],
          }),
        };
      }
      if (u.includes('/api/v1/executions/run-old-1/approve')) {
        return approveOldPromise;
      }
      throw new Error(`Unexpected URL: ${u}`);
    }),
  );

  try {
    await React.act(async () => {
      await harness.latest.runAgentExecution();
    });
    assert.equal(harness.latest.currentExecution?.id, 'run-old-1');

    // Start approval for run-old-1 (held pending)
    let approvePromise;
    await React.act(async () => {
      approvePromise = harness.latest.approveCurrentExecution('ok');
    });

    // Switch to a newer run before run-old-1 approval resolves
    await React.act(async () => {
      await harness.latest.runAgentExecution();
    });
    assert.equal(harness.latest.currentExecution?.id, 'run-new-2');
    assert.equal(harness.latest.currentExecution?.status, 'running');

    // Now resolve the stale approval response for run-old-1
    await React.act(async () => {
      resolveApproveOld({
        ok: true,
        status: 200,
        json: async () => ({
          execution_id: 'run-old-1',
          status: 'SUCCESS',
          total_duration_ms: 999,
          node_logs: [
            { node_id: 'n_approve', node_name: 'SignOff-run-old-1', node_type: 'Human Approval', status: 'SUCCESS', duration_ms: 99 },
          ],
        }),
      });
      await approvePromise;
    });

    assert.equal(harness.latest.currentExecution?.id, 'run-new-2');
    assert.equal(harness.latest.currentExecution?.status, 'running');
    assert.equal(harness.latest.currentExecution?.steps[0]?.componentName, 'SignOff-run-new-2');
    assert.equal(harness.latest.currentExecution?.steps[0]?.status, 'waiting');
  } finally {
    await harness.unmount();
  }
});

test('Race B: stale rejection response arriving after currentExecution changes does not overwrite newer run', async () => {
  let runSeq = 0;
  let resolveRejectOld;
  const rejectOldPromise = new Promise((resolve) => {
    resolveRejectOld = resolve;
  });

  const harness = await mountMonitor(
    connectedEmptyFetch(async (u) => {
      if (u.endsWith('/api/v1/executions/run')) {
        runSeq += 1;
        if (runSeq === 1) {
          return {
            ok: true,
            status: 200,
            json: async () => ({
              execution_id: 'run-old-rej-1',
              status: 'WAITING_FOR_APPROVAL',
              waiting_node_id: 'n_approve',
              total_duration_ms: 40,
              node_logs: [
                { node_id: 'n_approve', node_name: 'SignOff-old', node_type: 'Human Approval', status: 'WAITING_FOR_APPROVAL', duration_ms: 5 },
              ],
            }),
          };
        }
        return {
          ok: true,
          status: 200,
          json: async () => ({
            execution_id: 'run-new-ok-2',
            status: 'SUCCESS',
            total_duration_ms: 75,
            node_logs: [
              { node_id: 'n_out', node_name: 'NewOutput', node_type: 'Output', status: 'SUCCESS', duration_ms: 10 },
            ],
          }),
        };
      }
      if (u.includes('/api/v1/executions/run-old-rej-1/reject')) {
        return rejectOldPromise;
      }
      throw new Error(`Unexpected URL: ${u}`);
    }),
  );

  try {
    await React.act(async () => {
      await harness.latest.runAgentExecution();
    });
    assert.equal(harness.latest.currentExecution?.id, 'run-old-rej-1');

    let rejectPromise;
    await React.act(async () => {
      rejectPromise = harness.latest.rejectCurrentExecution('deny');
    });

    await React.act(async () => {
      await harness.latest.runAgentExecution();
    });
    assert.equal(harness.latest.currentExecution?.id, 'run-new-ok-2');
    assert.equal(harness.latest.currentExecution?.status, 'completed');

    await React.act(async () => {
      resolveRejectOld({
        ok: true,
        status: 200,
        json: async () => ({
          execution_id: 'run-old-rej-1',
          status: 'REJECTED',
          total_duration_ms: 500,
          error_message: 'Old rejection',
          node_logs: [
            { node_id: 'n_approve', node_name: 'SignOff-old', node_type: 'Human Approval', status: 'FAILED', duration_ms: 10 },
          ],
        }),
      });
      await rejectPromise;
    });

    assert.equal(harness.latest.currentExecution?.id, 'run-new-ok-2');
    assert.equal(harness.latest.currentExecution?.status, 'completed');
    assert.equal(harness.latest.currentExecution?.steps[0]?.componentName, 'NewOutput');
  } finally {
    await harness.unmount();
  }
});

test('Race C: stale reload response arriving after currentExecution changes does not overwrite newer run', async () => {
  let resolveOldReload;
  const oldReloadPromise = new Promise((resolve) => {
    resolveOldReload = resolve;
  });

  const harness = await mountMonitor(
    connectedEmptyFetch(async (u) => {
      if (u.includes('/api/v1/executions/run-reload-old/logs')) {
        return { ok: true, status: 200, json: async () => [] };
      }
      if (u.endsWith('/api/v1/executions/run-reload-old')) {
        return oldReloadPromise;
      }
      if (u.endsWith('/api/v1/executions/run')) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            execution_id: 'run-newer-3',
            status: 'SUCCESS',
            total_duration_ms: 90,
            node_logs: [
              { node_id: 'n_out', node_name: 'FreshOutput', node_type: 'Output', status: 'SUCCESS', duration_ms: 15 },
            ],
          }),
        };
      }
      throw new Error(`Unexpected URL: ${u}`);
    }),
  );

  try {
    globalThis.localStorage.setItem('agentforge_last_exec', 'run-reload-old');
    let reloadPromise;
    await React.act(async () => {
      reloadPromise = harness.latest.reloadCurrentExecution();
    });

    await React.act(async () => {
      await harness.latest.runAgentExecution();
    });
    assert.equal(harness.latest.currentExecution?.id, 'run-newer-3');
    assert.equal(harness.latest.currentExecution?.status, 'completed');

    await React.act(async () => {
      resolveOldReload({
        ok: true,
        status: 200,
        json: async () => ({
          execution_id: 'run-reload-old',
          workflow_id: 'wf-old',
          status: 'FAILED',
          error_message: 'Old failure',
          metrics: { total_duration_ms: 200 },
          started_at: '2026-12-09T10:00:00Z',
        }),
      });
      await reloadPromise;
    });

    assert.equal(harness.latest.currentExecution?.id, 'run-newer-3');
    assert.equal(harness.latest.currentExecution?.status, 'completed');
    assert.equal(harness.latest.currentExecution?.steps[0]?.componentName, 'FreshOutput');
  } finally {
    await harness.unmount();
  }
});

test('Race D: demo auto-repair interrupted by switching to connected mode performs no simulated mutation', async () => {
  const realSetTimeout = globalThis.setTimeout;
  const pendingTimers = [];
  globalThis.setTimeout = (fn, ms, ...args) => {
    if (ms === 650 || ms === 700 || ms === 750) {
      pendingTimers.push(() => fn(...args));
      return pendingTimers.length;
    }
    return realSetTimeout(fn, ms, ...args);
  };

  let backendOnline = false;
  const harness = await mountMonitor(async (url) => {
    const u = String(url);
    if (u.includes('/api/v1/health')) {
      if (!backendOnline) throw new Error('offline');
      return { ok: true, status: 200, json: async () => ({ status: 'ok' }) };
    }
    if (u.includes('/api/v1/executions?limit=20')) {
      return { ok: true, status: 200, json: async () => [] };
    }
    throw new Error(`Unexpected URL: ${u}`);
  });

  try {
    assert.equal(harness.latest.backendStatus, 'demo');
    await React.act(async () => {
      harness.latest.triggerFailureScenario();
    });
    const llmBefore = harness.latest.nodes.find((n) => n.data?.componentType === 'LLM');
    assert.equal(llmBefore?.data?.config?.instructions, '');

    let repairPromise;
    await React.act(async () => {
      repairPromise = harness.latest.executeAutoRepair();
    });
    assert.ok(pendingTimers.length > 0);

    // Switch to connected while demo repair is paused on its first await
    backendOnline = true;
    await React.act(async () => {
      await harness.latest.checkBackendHealth();
    });
    assert.equal(harness.latest.backendStatus, 'connected');

    // Flush any pending repair timers
    await React.act(async () => {
      while (pendingTimers.length > 0) {
        const cb = pendingTimers.shift();
        cb();
        await Promise.resolve();
      }
      await repairPromise;
    });

    const llmAfter = harness.latest.nodes.find((n) => n.data?.componentType === 'LLM');
    assert.equal(llmAfter?.data?.config?.instructions, '');
    assert.equal(harness.latest.repairState.stage, 'idle');
    assert.equal(harness.latest.repairReport, null);
    assert.equal(harness.latest.currentExecution, null);
  } finally {
    globalThis.setTimeout = realSetTimeout;
    await harness.unmount();
  }
});

test('Phase 2C Tests A & F: overlapping live runAgentExecution calls are rejected synchronously and isExecuting tracks lifecycle', async () => {
  let runRequestCount = 0;
  let resolveRun;
  const runPromise = new Promise((resolve) => {
    resolveRun = resolve;
  });

  const harness = await mountMonitor(
    connectedEmptyFetch(async (u) => {
      if (u.endsWith('/api/v1/executions/run')) {
        runRequestCount += 1;
        return runPromise;
      }
      return { ok: false, status: 404, json: async () => ({}) };
    })
  );

  try {
    assert.equal(harness.latest.backendStatus, 'connected');
    assert.equal(harness.latest.isExecuting, false);

    let first;
    let second;
    await React.act(async () => {
      // Fire two overlapping calls before any await settles
      first = harness.latest.runAgentExecution();
      second = harness.latest.runAgentExecution();
      // Synchronous guard must reject the second call immediately
      await second;
    });

    assert.equal(runRequestCount, 1);
    assert.equal(harness.latest.isExecuting, true);

    await React.act(async () => {
      resolveRun({
        ok: true,
        status: 200,
        json: async () => ({
          execution_id: 'exec-live-1',
          status: 'SUCCESS',
          output: { text: 'done' },
          node_logs: [],
        }),
      });
      await first;
    });

    assert.equal(runRequestCount, 1);
    assert.equal(harness.latest.isExecuting, false);
    assert.equal(harness.latest.currentExecution?.id, 'exec-live-1');
    assert.equal(harness.latest.currentExecution?.status, 'completed');
  } finally {
    await harness.unmount();
  }
});

test('Phase 2C Test B: stale older live 200 response cannot overwrite a newer live execution', async () => {
  let healthOk = true;
  let runCall = 0;
  let resolveOldRun;
  const oldRunPromise = new Promise((resolve) => {
    resolveOldRun = resolve;
  });

  const harness = await mountMonitor(async (url) => {
    const u = String(url);
    if (u.endsWith('/api/v1/health')) {
      if (healthOk) {
        return { ok: true, status: 200, json: async () => ({ status: 'ok' }) };
      }
      throw new TypeError('Backend offline');
    }
    if (u.includes('/api/v1/executions?limit=20')) {
      return { ok: true, status: 200, json: async () => [] };
    }
    if (u.endsWith('/api/v1/executions/run')) {
      runCall += 1;
      if (runCall === 1) return oldRunPromise;
      return {
        ok: true,
        status: 200,
        json: async () => ({
          execution_id: 'exec-new-2',
          status: 'SUCCESS',
          output: { text: 'new' },
          node_logs: [],
        }),
      };
    }
    return { ok: false, status: 404, json: async () => ({}) };
  });

  try {
    // Start Run 1 (remains pending)
    let run1;
    await React.act(async () => {
      run1 = harness.latest.runAgentExecution();
      await Promise.resolve();
    });
    assert.equal(harness.latest.isExecuting, true);

    // Mode switch connected -> demo -> connected invalidates Run 1 and releases lock
    healthOk = false;
    await React.act(async () => {
      await harness.latest.checkBackendHealth();
    });
    assert.equal(harness.latest.backendStatus, 'demo');
    assert.equal(harness.latest.isExecuting, false);

    healthOk = true;
    await React.act(async () => {
      await harness.latest.checkBackendHealth();
    });
    assert.equal(harness.latest.backendStatus, 'connected');

    // Run 2 completes cleanly
    await React.act(async () => {
      await harness.latest.runAgentExecution();
    });
    assert.equal(harness.latest.currentExecution?.id, 'exec-new-2');
    assert.equal(globalThis.localStorage.getItem('agentforge_last_exec'), 'exec-new-2');
    assert.equal(harness.latest.isExecuting, false);

    // Now stale Run 1 resolves 200 OK
    await React.act(async () => {
      resolveOldRun({
        ok: true,
        status: 200,
        json: async () => ({
          execution_id: 'exec-old-1',
          status: 'failed',
          error: 'stale error',
          node_logs: [],
        }),
      });
      await run1;
    });

    assert.equal(harness.latest.currentExecution?.id, 'exec-new-2');
    assert.equal(harness.latest.currentExecution?.status, 'completed');
    assert.equal(globalThis.localStorage.getItem('agentforge_last_exec'), 'exec-new-2');
    assert.equal(harness.latest.executionError, null);
    assert.equal(harness.latest.isExecuting, false);
  } finally {
    await harness.unmount();
  }
});

test('Phase 2C Test C: stale older HTTP 503 failure cannot clear a newer successful execution', async () => {
  let healthOk = true;
  let runCall = 0;
  let resolveOldRun;
  const oldRunPromise = new Promise((resolve) => {
    resolveOldRun = resolve;
  });

  const harness = await mountMonitor(async (url) => {
    const u = String(url);
    if (u.endsWith('/api/v1/health')) {
      if (healthOk) {
        return { ok: true, status: 200, json: async () => ({ status: 'ok' }) };
      }
      throw new TypeError('Backend offline');
    }
    if (u.includes('/api/v1/executions?limit=20')) {
      return { ok: true, status: 200, json: async () => [] };
    }
    if (u.endsWith('/api/v1/executions/run')) {
      runCall += 1;
      if (runCall === 1) return oldRunPromise;
      return {
        ok: true,
        status: 200,
        json: async () => ({
          execution_id: 'exec-new-503-guard',
          status: 'SUCCESS',
          node_logs: [],
        }),
      };
    }
    return { ok: false, status: 404, json: async () => ({}) };
  });

  try {
    let run1;
    await React.act(async () => {
      run1 = harness.latest.runAgentExecution();
      await Promise.resolve();
    });

    healthOk = false;
    await React.act(async () => {
      await harness.latest.checkBackendHealth();
    });
    healthOk = true;
    await React.act(async () => {
      await harness.latest.checkBackendHealth();
    });

    await React.act(async () => {
      await harness.latest.runAgentExecution();
    });
    assert.equal(harness.latest.currentExecution?.id, 'exec-new-503-guard');

    const toastsBefore = harness.latest.toasts.length;
    await React.act(async () => {
      resolveOldRun({
        ok: false,
        status: 503,
        json: async () => ({ detail: 'Service Unavailable' }),
      });
      await run1;
    });

    assert.equal(harness.latest.currentExecution?.id, 'exec-new-503-guard');
    assert.equal(harness.latest.currentExecution?.status, 'completed');
    assert.equal(harness.latest.executionError, null);
    assert.equal(harness.latest.isExecuting, false);
    assert.equal(harness.latest.toasts.length, toastsBefore);
  } finally {
    await harness.unmount();
  }
});

test('Phase 2C Test D: stale older network failure cannot clear a newer successful execution', async () => {
  let healthOk = true;
  let runCall = 0;
  let rejectOldRun;
  const oldRunPromise = new Promise((_, reject) => {
    rejectOldRun = reject;
  });

  const harness = await mountMonitor(async (url) => {
    const u = String(url);
    if (u.endsWith('/api/v1/health')) {
      if (healthOk) {
        return { ok: true, status: 200, json: async () => ({ status: 'ok' }) };
      }
      throw new TypeError('Backend offline');
    }
    if (u.includes('/api/v1/executions?limit=20')) {
      return { ok: true, status: 200, json: async () => [] };
    }
    if (u.endsWith('/api/v1/executions/run')) {
      runCall += 1;
      if (runCall === 1) return oldRunPromise;
      return {
        ok: true,
        status: 200,
        json: async () => ({
          execution_id: 'exec-new-net-guard',
          status: 'SUCCESS',
          node_logs: [],
        }),
      };
    }
    return { ok: false, status: 404, json: async () => ({}) };
  });

  try {
    let run1;
    await React.act(async () => {
      run1 = harness.latest.runAgentExecution();
      await Promise.resolve();
    });

    healthOk = false;
    await React.act(async () => {
      await harness.latest.checkBackendHealth();
    });
    healthOk = true;
    await React.act(async () => {
      await harness.latest.checkBackendHealth();
    });

    await React.act(async () => {
      await harness.latest.runAgentExecution();
    });
    assert.equal(harness.latest.currentExecution?.id, 'exec-new-net-guard');

    const toastsBefore = harness.latest.toasts.length;
    await React.act(async () => {
      rejectOldRun(new TypeError('Failed to fetch'));
      await run1;
    });

    assert.equal(harness.latest.currentExecution?.id, 'exec-new-net-guard');
    assert.equal(harness.latest.currentExecution?.status, 'completed');
    assert.equal(harness.latest.executionError, null);
    assert.equal(harness.latest.isExecuting, false);
    assert.equal(harness.latest.toasts.length, toastsBefore);
  } finally {
    await harness.unmount();
  }
});

test('Phase 2C Test E: switching to demo mode invalidates pending live run so its response cannot alter demo state', async () => {
  const realSetTimeout = globalThis.setTimeout;
  globalThis.setTimeout = (fn, _ms, ...args) => realSetTimeout(fn, 0, ...args);

  let healthOk = true;
  let resolveOldRun;
  const oldRunPromise = new Promise((resolve) => {
    resolveOldRun = resolve;
  });

  const harness = await mountMonitor(async (url) => {
    const u = String(url);
    if (u.endsWith('/api/v1/health')) {
      if (healthOk) {
        return { ok: true, status: 200, json: async () => ({ status: 'ok' }) };
      }
      throw new TypeError('Backend offline');
    }
    if (u.includes('/api/v1/executions?limit=20')) {
      return { ok: true, status: 200, json: async () => [] };
    }
    if (u.endsWith('/api/v1/executions/run')) {
      return oldRunPromise;
    }
    return { ok: false, status: 404, json: async () => ({}) };
  });

  try {
    let liveRun;
    await React.act(async () => {
      liveRun = harness.latest.runAgentExecution();
      await Promise.resolve();
    });
    assert.equal(harness.latest.isExecuting, true);

    // Switch to demo mode while live run is pending
    healthOk = false;
    await React.act(async () => {
      await harness.latest.checkBackendHealth();
    });
    assert.equal(harness.latest.backendStatus, 'demo');
    assert.equal(harness.latest.isExecuting, false);

    // Run a demo execution cleanly
    await React.act(async () => {
      await harness.latest.runAgentExecution();
    });
    const demoExecId = harness.latest.currentExecution?.id;
    assert.ok(demoExecId && demoExecId.startsWith('exec-demo-'));
    assert.equal(harness.latest.isExecuting, false);

    // Now the stale live run resolves
    await React.act(async () => {
      resolveOldRun({
        ok: true,
        status: 200,
        json: async () => ({
          execution_id: 'exec-stale-live',
          status: 'failed',
          error: 'stale live error',
          node_logs: [],
        }),
      });
      await liveRun;
    });

    assert.equal(harness.latest.backendStatus, 'demo');
    assert.equal(harness.latest.currentExecution?.id, demoExecId);
    assert.equal(harness.latest.executionError, null);
    assert.equal(harness.latest.isExecuting, false);
  } finally {
    globalThis.setTimeout = realSetTimeout;
    await harness.unmount();
  }
});

test('delayed execution from A updates only A history after B loads with a shared node ID', async () => {
  let release;
  let submitted = false;
  const pending = new Promise(resolve => { release = resolve; });
  const harness = await mountMonitor(connectedEmptyFetch(async (url) => {
    if (url.endsWith('/executions/run')) {
      submitted = true;
      return pending;
    }
    throw new Error('Unexpected fixture request');
  }));
  try {
    const node = harness.latest.nodes[0];
    const other = { ...node, data: { ...node.data, label: 'Workflow B node', status: 'ready' } };
    const revisionA = { workflow_id: 'workflow-a', workflow_revision_id: 'revision-a' };
    const revisionB = { workflow_id: 'workflow-b', workflow_revision_id: 'revision-b' };
    await React.act(async () => harness.latest.loadAgent({ id: 'a', name: 'A', nodes: [node], edges: [] }, revisionA));
    let finishing;
    await React.act(async () => { finishing = harness.latest.runAgentExecution(); });
    assert.equal(submitted, true);
    await React.act(async () => harness.latest.loadAgent({ id: 'b', name: 'B', nodes: [other], edges: [] }, revisionB));
    release({ ok: true, json: async () => ({
      execution_id: 'run-a',
      ...revisionA,
      status: 'FAILED',
      node_logs: [{ node_id: node.id, node_type: 'Input', status: 'FAILED', output_summary: { value: 'A' } }],
    }) });
    await React.act(async () => await finishing);
    assert.equal(harness.latest.nodes[0].data.label, 'Workflow B node');
    assert.equal(harness.latest.nodes[0].data.status, 'ready');
    assert.equal(harness.latest.nodes[0].data.executionOutput, undefined);
    assert.equal(harness.latest.currentExecution, null);
    assert.equal(harness.latest.failedExecution, undefined);
    assert.equal(harness.latest.isExecuting, false);
    const history = harness.latest.executionHistory.find(item => item.id === 'run-a');
    assert.equal(history.agentId, 'workflow-a');
    assert.deepEqual(history.repairScope, { ...revisionA, execution_run_id: 'run-a' });
  } finally {
    await harness.unmount();
  }
});

test('mismatched receipt for the active workflow never selects a repair run or updates the canvas', async () => {
  const harness = await mountMonitor(connectedEmptyFetch(async (url) => {
    if (url.endsWith('/executions/run')) return {
      ok: true, json: async () => ({
        execution_id: 'unexpected-run', workflow_id: 'workflow-a', workflow_revision_id: 'different-revision',
        status: 'FAILED', node_logs: [{ node_id: 'node-1', node_type: 'Input', status: 'FAILED' }],
      }),
    };
    throw new Error('Unexpected fixture request');
  }));
  try {
    const nodes = harness.latest.nodes;
    const revision = { workflow_id: 'workflow-a', workflow_revision_id: 'expected-revision' };
    await React.act(async () => harness.latest.loadAgent({ id: 'a', name: 'A', nodes, edges: [] }, revision));
    await React.act(async () => await harness.latest.runAgentExecution());
    assert.deepEqual(harness.latest.nodes, nodes);
    assert.equal(harness.latest.currentExecution, null);
    assert.equal(harness.latest.failedExecution, undefined);
    assert.match(harness.latest.executionError, /does not match/);
    assert.equal(harness.latest.executionHistory[0].agentId, 'workflow-a');
  } finally {
    await harness.unmount();
  }
});
