import test from 'node:test';
import assert from 'node:assert/strict';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import React from 'react';
import { NodeChangeset, ReactFlow } from '@xyflow/react';
import { renderToStaticMarkup } from 'react-dom/server';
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
let CustomWorkflowNode;

test.before(async () => {
  installDomShims();
  server = await createServer({
    root: frontendRoot, server: { middlewareMode: true }, appType: 'custom',
    optimizeDeps: { noDiscovery: true },
  });
  ({ WorkflowProvider, useWorkflow } = await server.ssrLoadModule('/src/context/WorkflowContext.tsx'));
  ({ serializeWorkflowEdge } = await server.ssrLoadModule('/src/utils/workflowGeneration.ts'));
  ({ CustomWorkflowNode } = await server.ssrLoadModule('/src/components/editor/CustomWorkflowNode.tsx'));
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


test('custom nodes render the canonical handle IDs in registry order', () => {
  for (const [componentType, inputs, outputs] of [
    ['Input', [], ['output']],
    ['LLM', ['prompt', 'context'], ['response', 'tokens']],
    ['Document Reader', ['filePath'], ['content', 'metadata']],
    ['Tool', ['params'], ['result', 'error']],
    ['Condition', ['input'], ['true', 'false']],
    ['Human Approval', ['payload'], ['approved', 'rejected']],
    ['Output', ['input'], []],
  ]) {
    const node = { id: 'node', type: 'canonical', position: { x: 0, y: 0 }, width: 256, height: 140,
      data: { componentType, label: componentType, status: 'ready', config: {} } };
    const markup = renderToStaticMarkup(React.createElement(WorkflowProvider, null,
      React.createElement(ReactFlow, { nodes: [node], edges: [], nodeTypes: { canonical: CustomWorkflowNode },
        width: 600, height: 400 })));
    assert.deepEqual(Array.from(markup.matchAll(/data-handleid="([^"]+)"/g), (match) => match[1]), [...inputs, ...outputs]);
    for (const port of inputs) assert.ok(markup.includes('aria-label="Input: ' + port + '"'));
    for (const port of outputs) assert.ok(markup.includes('aria-label="Output: ' + port + '"'));
  }
});

test('local reload restores graph metadata and rejects a malformed saved graph without replacing the canvas', async (t) => {
  const harness = await mount(t, () => ok({ ...graph, id: 'existing-workflow-id' }));
  await React.act(async () => harness.current().generateFromOfficialPlan({ ...pair, original_text: 'Echo' }));
  const snapshot = await saved(harness);
  const previous = { name: 'Manual template', samplePrompt: '', nodes: harness.current().nodes, edges: harness.current().edges };
  await React.act(async () => harness.current().loadTemplate(previous));
  await React.act(async () => harness.current().reloadLocalWorkflow());
  const restored = await saved(harness);
  assert.deepEqual(restored, snapshot);
  localStorage.setItem('agentforge_active_workflow', JSON.stringify({
    ...snapshot, requirements_baseline: { baseline_id: pair.baseline_id },
  }));
  const nodes = harness.current().nodes;
  await React.act(async () => harness.current().reloadLocalWorkflow());
  assert.equal(harness.current().nodes, nodes);
  assert.deepEqual(await saved(harness), snapshot);
});

test('loadAgent restores selected metadata and legacy connections do not inherit a baseline', async (t) => {
  const harness = await mount(t, () => ok());
  await React.act(async () => harness.current().generateFromOfficialPlan({ ...pair, original_text: 'Echo' }));
  const { nodes, edges } = harness.current();
  const selected = { id: 'selected', name: 'Selected', description: 'Description', nodes, edges,
    metadata: { version: '2.1.0', requirements_baseline: pair, configuration: graph.configuration } };
  await React.act(async () => harness.current().loadAgent(selected));
  const snapshot = await saved(harness);
  assert.equal(snapshot.id, 'selected');
  assert.equal(snapshot.description, 'Description');
  assert.equal(snapshot.version, '2.1.0');
  assert.deepEqual(snapshot.requirements_baseline, pair);
  const legacy = edges.map(({ sourceHandle, targetHandle, ...edge }) => edge);
  await React.act(async () => harness.current().loadAgent({ id: 'legacy', name: 'Legacy', nodes, edges: legacy }));
  const historical = await saved(harness);
  assert.equal(historical.id, 'legacy');
  assert.equal(historical.requirements_baseline, undefined);
  assert.ok(historical.edges.every((edge) => edge.sourceHandle === undefined && edge.targetHandle === undefined));
  await React.act(async () => harness.current().undo());
  assert.deepEqual((await saved(harness)).requirements_baseline, pair);
});


test('new baseline-bound editor Save does not create an unbound workflow or fall back locally', async t => {
  const harness = await mount(t, () => ok());
  await React.act(() => harness.current().generateFromOfficialPlan({ ...pair, original_text: 'Generate' }));
  const previousFetch = globalThis.fetch;
  const calls = [];
  globalThis.fetch = (...args) => {
    calls.push(args[0]);
    if (args[0] === '/api/v1/workflows/capabilities/openapi.json') return Promise.resolve(Response.json({ paths: {} }));
    return previousFetch(...args);
  };
  await React.act(() => harness.current().saveEditorWorkflow());
  assert.deepEqual(calls, ['/api/v1/workflows/capabilities/openapi.json']);
  assert.equal(localStorage.getItem('agentforge_active_workflow'), null);
  assert.match(harness.current().toasts.at(-1).title, /Authoritative Save Unconfirmed/);
});

for (const action of ['edit', 'switch']) {
  test('in-flight bound Save preserves a newer editor ' + action, async t => {
    const harness = await mount(t, () => ok());
    const previousFetch = globalThis.fetch;
    const initial = id => {
      const { requirements_baseline, ...flat } = graph;
      return {
        ...flat, id, name: id, metadata: { id, requirements_baseline },
      };
    };
    const records = {
      'workflow-A': { revision: 'revision-A1', snapshot: initial('workflow-A') },
      'workflow-B': { revision: 'revision-B1', snapshot: initial('workflow-B') },
    };
    let release;
    const pending = new Promise(resolve => { release = resolve; });
    let started;
    const writing = new Promise(resolve => { started = resolve; });
    globalThis.fetch = async (url, init) => {
      const match = /^\/api\/v1\/workflows\/(workflow-[AB])(?:\/revisions\/([^/]+))?$/.exec(String(url));
      if (!match) return previousFetch(url, init);
      const [, id, revision] = match;
      const record = records[id];
      if (init.method === 'PUT') {
        assert.equal(id, 'workflow-A');
        const update = JSON.parse(init.body);
        started();
        await pending;
        record.revision = 'revision-A2';
        record.snapshot = { ...record.snapshot, name: update.name, nodes: update.nodes, edges: update.edges };
      }
      if (revision) {
        return Response.json({
          id: revision, workflow_id: id, graph_digest: (revision.endsWith('2') ? 'b' : 'a').repeat(64),
          is_active: revision === record.revision, is_candidate: false, requirements_baseline: pair,
          snapshot: record.snapshot,
        });
      }
      return Response.json({ id, active_revision_id: record.revision, requirements_baseline: pair });
    };
    await React.act(() => harness.current().openAuthorizedWorkflow('workflow-A'));
    await React.act(async () => harness.current().setActiveAgentName('First edit'));
    let save;
    try {
      await React.act(async () => {
        save = harness.current().saveEditorWorkflow();
        await writing;
      });
      if (action === 'edit') {
        await React.act(async () => harness.current().setActiveAgentName('Newer edit'));
      } else {
        await React.act(() => harness.current().openAuthorizedWorkflow('workflow-B'));
      }
    } finally {
      await React.act(async () => {
        release();
        await save;
      });
    }
    if (action === 'edit') {
      assert.equal(harness.current().activeAgentName, 'Newer edit');
      assert.equal(harness.current().canRunSavedRevision, false);
      assert.equal(harness.current().activeRevision.workflow_revision_id, 'revision-A2');
      assert.match(harness.current().toasts.at(-1).description, /newer edits are still unsaved/);
    } else {
      assert.equal(harness.current().activeAgentName, 'workflow-B');
      assert.equal(harness.current().activeRevision.workflow_revision_id, 'revision-B1');
      assert.equal(harness.current().canRunSavedRevision, true);
    }
    assert.equal(localStorage.getItem('agentforge_active_workflow'), null);
  });
}

for (const failure of ['readback', 'lost response', 'POST unavailable', 'validation', 'unauthorized', 'unsupported configuration', 'double click', 'workflow switch']) {
  test('uncertain Create reconciles safely after ' + failure, async t => {
    const harness = await mount(t, () => ok());
    const previousFetch = globalThis.fetch;
    await React.act(() => harness.current().generateFromOfficialPlan({ ...pair, original_text: 'Generate' }));
    let writes = 0;
    let readbacks = 0;
    let committed = 0;
    let submitted;
    let readFailure = ['readback', 'workflow switch'].includes(failure) ? 503 : failure === 'unauthorized' ? 403 : 0;
    let reportPost;
    let releasePost;
    const postStarted = new Promise(resolve => { reportPost = resolve; });
    const pendingPost = new Promise(resolve => { releasePost = resolve; });
    const workflow = { id: 'created', active_revision_id: 'revision-1', requirements_baseline: pair };
    const capability = {
      paths: { '/api/v1/workflows': { post: { requestBody: { content: {
        'application/json': { schema: { $ref: '#/components/schemas/WorkflowCreate' } },
      } } } } },
      components: { schemas: { WorkflowCreate: { properties: { requirements_baseline: {}, configuration: { properties: failure === 'unsupported configuration' ? { executionMode: {} } : { executionMode: {}, collectMetrics: {} } } } } } },
    };
    globalThis.fetch = async (url, init) => {
      if (url === '/openapi.json' || url === '/api/v1/workflows/capabilities/openapi.json') return Response.json(capability);
      if (url === '/api/v1/workflows' && init.method === 'POST') {
        writes++;
        if (failure === 'validation' && writes === 1) {
          return Response.json({ detail: [{ loc: ['body', 'name'], msg: 'invalid', type: 'value_error' }] }, { status: 422 });
        }
        committed++;
        submitted = JSON.parse(init.body);
        if (failure === 'lost response') throw new TypeError('The response was lost');
        if (failure === 'POST unavailable') return Response.json({}, { status: 503 });
        if (failure === 'double click') {
          reportPost();
          await pendingPost;
        }
        return Response.json(workflow, { status: 201 });
      }
      if (url === '/api/v1/workflows/created') {
        readbacks++;
        return readFailure ? Response.json({}, { status: readFailure }) : Response.json(workflow);
      }
      if (url === '/api/v1/workflows/created/revisions/revision-1') {
        const { requirements_baseline, ...flat } = submitted;
        return Response.json({
          id: 'revision-1', workflow_id: 'created', is_active: true, is_candidate: false,
          graph_digest: 'b'.repeat(64), requirements_baseline,
          snapshot: { ...flat, metadata: { id: 'created', requirements_baseline } },
        });
      }
      return previousFetch(url, init);
    };
    if (failure === 'double click') {
      let save;
      try {
        await React.act(async () => { save = harness.current().saveEditorWorkflow(); await postStarted; });
        await React.act(() => harness.current().saveEditorWorkflow());
        assert.equal(writes, 1);
        assert.equal(harness.current().activeRevision, null);
      } finally {
        await React.act(async () => { releasePost(); await save; });
      }
      assert.equal(writes, 1);
      assert.equal(harness.current().activeRevision.workflow_revision_id, 'revision-1');
      return;
    }
    await React.act(() => harness.current().saveEditorWorkflow());
    assert.equal(harness.current().activeRevision, null);
    if (failure === 'unsupported configuration') {
      assert.equal(writes, 0);
      assert.equal(committed, 0);
      assert.match(harness.current().toasts.at(-1).description, /collectMetrics/);
      return;
    }
    assert.equal(committed, failure === 'validation' ? 0 : 1);
    if (failure === 'workflow switch') {
      await React.act(() => harness.current().generateFromOfficialPlan({ ...pair, original_text: 'Other draft' }));
      await React.act(async () => harness.current().setActiveAgentName('Other unsaved canvas'));
      readFailure = 0;
      await React.act(() => harness.current().saveEditorWorkflow());
      assert.equal(writes, 1);
      assert.equal(harness.current().activeAgentName, 'Other unsaved canvas');
      assert.equal(harness.current().activeRevision, null);
      assert.match(harness.current().toasts.at(-1).description, /Open saved workflow created/);
      await React.act(() => harness.current().openAuthorizedWorkflow('created'));
      assert.equal(harness.current().activeRevision.workflow_revision_id, 'revision-1');
      assert.equal(writes, 1);
      return;
    }
    await React.act(async () => harness.current().setActiveAgentName('Newer unsaved edit'));
    if (failure === 'unauthorized') {
      await React.act(() => harness.current().saveEditorWorkflow());
      assert.equal(harness.current().activeRevision, null);
      assert.equal(writes, 1);
    }
    readFailure = 0;
    await React.act(() => harness.current().saveEditorWorkflow());
    assert.equal(committed, 1);
    assert.equal(writes, failure === 'validation' ? 2 : 1);
    assert.equal(harness.current().activeAgentName, 'Newer unsaved edit');
    if (failure === 'lost response' || failure === 'POST unavailable') {
      assert.equal(readbacks, 0);
      assert.equal(harness.current().activeRevision, null);
      assert.match(harness.current().toasts.at(-1).description, /another Create is blocked/);
    } else {
      assert.equal(harness.current().activeRevision.workflow_revision_id, 'revision-1');
      if (failure !== 'validation') assert.equal(harness.current().canRunSavedRevision, false);
    }
  });
}
