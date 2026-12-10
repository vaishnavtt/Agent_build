import test from 'node:test';
import assert from 'node:assert/strict';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import React from 'react';
import { NodeChangeset } from '@xyflow/react';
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


let server;
let WorkflowProvider;
let useWorkflow;
let serializeWorkflowEdge;

test.before(async () => {
  installDomShims();
  server = await createServer({
    root: frontendRoot, server: { middlewareMode: true }, appType: 'custom',
    optimizeDeps: { noDiscovery: true },
  });
  ({ WorkflowProvider, useWorkflow } = await server.ssrLoadModule('/src/context/WorkflowContext.tsx'));
  ({ serializeWorkflowEdge } = await server.ssrLoadModule('/src/utils/workflowGeneration.ts'));
});
test.after(async () => server?.close());

const pair = { baseline_id: 'bl-0123456789abcdef', baseline_digest: 'a'.repeat(64) };
const graph = {
  name: 'Generated fixture', version: '1.2.3', description: null, tags: ['fixture'],
  configuration: { executionMode: 'dag', collectMetrics: false },
  requirements_baseline: pair,
  nodes: [
    { id: 'check', type: 'Condition', name: 'Check', config: { operator: 'equals' },
      position: { x: 0, y: 0 }, inputHandles: ['input'], outputHandles: ['true', 'false'] },
    { id: 'end', type: 'Output', name: 'End', config: { outputFormat: 'json' },
      position: { x: 300, y: 0 }, inputHandles: ['input'], outputHandles: [] },
  ],
  edges: ['true', 'false'].map((branch) => ({
    id: `edge-${branch}`, source: 'check', target: 'end', sourceHandle: branch,
    targetHandle: 'input', condition: branch,
  })),
};

const ok = (workflow = graph) => Response.json(workflow, { status: 201 });
const reply = (status, detail) => Response.json({ detail }, { status });

async function mount(t, respond) {
  const container = installDomShims();
  const originalFetch = globalThis.fetch;
  const requests = [];
  globalThis.fetch = async (url, options) => {
    const route = String(url);
    if (route.includes('/workflows/generate')) {
      requests.push(route);
      assert.equal(route, '/api/v1/workflows/generate');
      return respond(options);
    }
    return reply(503, 'Unavailable in this fixture');
  };
  let state;
  function Probe() { state = useWorkflow(); return null; }
  const root = createRoot(container);
  t.after(async () => {
    await React.act(async () => root.unmount());
    globalThis.fetch = originalFetch;
  });
  await React.act(async () => root.render(React.createElement(WorkflowProvider, null, React.createElement(Probe))));
  return { current: () => state, requests };
}

async function saved(harness) {
  await React.act(async () => harness.current().saveWorkflow());
  return JSON.parse(localStorage.getItem('agentforge_active_workflow'));
}

test('successful generation commits one history entry, parallel edges, metadata and edits', async (t) => {
  const harness = await mount(t, () => ok());
  const before = await saved(harness);
  await React.act(async () => harness.current().generateFromOfficialPlan({ ...pair, original_text: 'Generate' }));
  assert.equal(harness.requests.length, 1);
  assert.equal(harness.current().activeAgentName, graph.name);
  assert.deepEqual(harness.current().nodes.map((node) => node.id), ['check', 'end']);
  assert.deepEqual(harness.current().edges.map(serializeWorkflowEdge), graph.edges);
  assert.equal(harness.current().canUndo, true);
  const generated = await saved(harness);
  assert.deepEqual(generated.requirements_baseline, pair);
  assert.equal(generated.version, graph.version);
  assert.deepEqual(generated.configuration, graph.configuration);
  await React.act(async () => harness.current().undo());
  assert.equal(harness.current().canUndo, false);
  assert.deepEqual((await saved(harness)).nodes, before.nodes);
  await React.act(async () => harness.current().redo());
  await React.act(async () => {
    harness.current().updateNodeConfig('check', 'Edited', { operator: 'equals', rightOperand: 1 });
    harness.current().onNodesChange(new NodeChangeset([{ type: 'position', id: 'end', position: { x: 321, y: 9 } }]));
  });
  const edited = await saved(harness);
  assert.deepEqual(edited.requirements_baseline, pair);
  assert.equal(edited.nodes.find((node) => node.id === 'end').position.x, 321);
  await React.act(async () => harness.current().undo());
  assert.deepEqual((await saved(harness)).requirements_baseline, pair);
  await React.act(async () => harness.current().redo());
  assert.deepEqual((await saved(harness)).requirements_baseline, pair);
});

for (const [label, plan, message] of [
  ['HTTP 422', () => reply(422, { message: 'Clarification needed', clarification_count: 2 }), /Clarification needed.*2/],
  ['HTTP 503', () => reply(503, { code: 'BASELINE_VERIFICATION_UNAVAILABLE', message: 'Authoritative verification unavailable.' }), /verification unavailable/],
  ['network error', () => { throw new TypeError('Network disconnected'); }, /Network disconnected/],
  ['timeout', () => { throw new DOMException('Network timed out.', 'TimeoutError'); }, /timed out/],
  ['dangling edge', () => ok({ ...graph, edges: [{ ...graph.edges[0], target: 'absent' }] }), /dangling/],
  ['missing baseline', () => {
    const { requirements_baseline, ...withoutBaseline } = graph;
    return ok(withoutBaseline);
  }, /preserve.*baseline/],
  ['different baseline digest', () => ok({
    ...graph, requirements_baseline: { ...pair, baseline_digest: 'b'.repeat(64) },
  }), /preserve.*baseline/],
  ['partial baseline', () => ok({ ...graph, requirements_baseline: { baseline_id: pair.baseline_id } }), /baseline/],
  ['null baseline', () => ok({ ...graph, requirements_baseline: null }), /invalid workflow/],
]) {
  test(`${label} preserves the existing workflow, execution, selection and history`, async (t) => {
    let respond = () => ok();
    const harness = await mount(t, () => respond());
    await React.act(async () => harness.current().generateFromOfficialPlan({ ...pair, original_text: 'Initial' }));
    const before = await saved(harness);
    const execution = harness.current().currentExecution;
    const history = harness.current().executionHistory;
    const flags = [harness.current().canUndo, harness.current().canRedo];
    const selection = harness.current().selectedNode;
    respond = plan;
    await React.act(async () => harness.current().generateFromOfficialPlan({ ...pair, original_text: 'Denied' }));
    assert.equal(harness.current().isGenerating, false);
    assert.equal(harness.current().generationStep, 0);
    assert.equal(harness.current().selectedNode, selection);
    assert.equal(harness.current().currentExecution, execution);
    assert.equal(harness.current().executionHistory, history);
    assert.deepEqual([harness.current().canUndo, harness.current().canRedo], flags);
    assert.match(harness.current().toasts.at(-1).description, message);
    assert.deepEqual(await saved(harness), before);
    assert.equal(harness.requests.length, 2);
  });
}

function deferred() {
  let resolve, reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

test('stale failure cannot finish a newer request', async (t) => {
  const first = deferred();
  const second = deferred();
  const pending = [first, second];
  const harness = await mount(t, () => pending.shift().promise);
  let older, newer;
  await React.act(async () => { older = harness.current().generateFromOfficialPlan({ ...pair, original_text: 'Old' }); });
  await React.act(async () => { newer = harness.current().generateFromOfficialPlan({ ...pair, original_text: 'New' }); });
  await React.act(async () => { first.reject(new Error('Stale failure')); await older; });
  assert.equal(harness.current().isGenerating, true);
  assert.equal(harness.current().generationStep, 1);
  assert.ok(!harness.current().toasts.some((toast) => toast.description === 'Stale failure'));
  await React.act(async () => { second.resolve(ok({ ...graph, name: 'New' })); await newer; });
  assert.equal(harness.current().activeAgentName, 'New');
});

test('late successful response cannot overwrite a newer workflow or a selected template', async (t) => {
  const first = deferred();
  const third = deferred();
  const pending = [first.promise, Promise.resolve(ok({ ...graph, name: 'New' })), third.promise];
  const harness = await mount(t, () => pending.shift());
  const template = { name: 'Manual template', samplePrompt: 'Manual', nodes: harness.current().nodes, edges: harness.current().edges };
  let older, late;
  await React.act(async () => { older = harness.current().generateFromOfficialPlan({ ...pair, original_text: 'Old' }); });
  await React.act(async () => harness.current().generateFromOfficialPlan({ ...pair, original_text: 'New' }));
  await React.act(async () => { first.resolve(ok()); await older; });
  assert.equal(harness.current().activeAgentName, 'New');
  assert.deepEqual((await saved(harness)).requirements_baseline, pair);
  await React.act(async () => { late = harness.current().generateFromOfficialPlan({ ...pair, original_text: 'Late' }); });
  await React.act(async () => harness.current().loadTemplate(template));
  await React.act(async () => { third.resolve(ok()); await late; });
  assert.equal(harness.current().activeAgentName, 'Manual template');
  assert.equal((await saved(harness)).requirements_baseline, undefined);
  await React.act(async () => harness.current().undo());
  assert.deepEqual((await saved(harness)).requirements_baseline, pair);
});

test('official request forwards the complete plan unchanged and does not retry', async (t) => {
  const plan = { schema_version: '1.1.0', contract_version: '1.1.0', ...pair, connections: [] };
  const harness = await mount(t, (options) => {
    assert.deepEqual(JSON.parse(options.body), plan);
    return reply(503, { code: 'BASELINE_VERIFICATION_UNAVAILABLE' });
  });
  await React.act(async () => harness.current().generateFromOfficialPlan(plan));
  assert.equal(harness.requests.length, 1);
  assert.match(harness.current().toasts.at(-1).description, /baseline verification is unavailable/);
});
