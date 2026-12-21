import assert from 'node:assert/strict';
import test from 'node:test';
import { createServer } from 'vite';

const baseline = { baseline_id: 'bl-0123456789abcdef', baseline_digest: 'a'.repeat(64) };
const node = (id, type, inputHandles, outputHandles) => ({
  id, type, name: type, position: { x: 12, y: 34 }, config: { example: true },
  inputHandles, outputHandles,
});
const graph = {
  id: 'workflow-1', name: 'Echo', metadata: {
    id: 'workflow-1', name: 'Echo', description: '', version: '1.2.3',
    tags: ['echo'], requirements_baseline: baseline,
  },
  configuration: { executionMode: 'dag', collectMetrics: false },
  nodes: [node('in', 'Input', [], ['output']), node('out', 'Output', ['input'], [])],
  edges: [{ id: 'edge-1', source: 'in', target: 'out', sourceHandle: 'output', targetHandle: 'input', condition: 'example' }],
};

let server;
let openSavedRevision;
let saveBoundRevision;
let createBoundWorkflow;
test.before(async () => {
  server = await createServer({
    server: { middlewareMode: true }, appType: 'custom', optimizeDeps: { noDiscovery: true },
  });
  ({ openSavedRevision, saveBoundRevision, createBoundWorkflow } = await server.ssrLoadModule('/src/utils/authorizedExecution.ts'));
});
test.after(async () => server?.close());

async function openWith(t, context = {}) {
  const workflow = { id: 'workflow-1', active_revision_id: 'revision-1', ...context.workflow };
  const revision = {
    id: 'revision-1', workflow_id: 'workflow-1', is_active: true, is_candidate: false,
    graph_digest: 'b'.repeat(64), requirements_baseline: baseline, snapshot: graph,
    ...context.revision,
  };
  const controller = new AbortController();
  const calls = [];
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    calls.push(url);
    assert.equal(init.signal, controller.signal);
    return Response.json(url.endsWith('/revisions/revision-1') ? revision : workflow);
  });
  try {
    return await openSavedRevision('workflow-1', controller.signal);
  } finally {
    assert.deepEqual(calls, ['/api/v1/workflows/workflow-1', '/api/v1/workflows/workflow-1/revisions/revision-1']);
  }
}

test('authorized reload restores canonical metadata, baseline, identity and ports', async t => {
  const { snapshot, revision } = await openWith(t, { workflow: { requirements_baseline: baseline } });
  assert.deepEqual(snapshot.metadata, {
    id: 'workflow-1', description: '', version: '1.2.3', tags: ['echo'],
    configuration: graph.configuration, requirements_baseline: baseline,
  });
  assert.deepEqual(revision, {
    workflow_id: 'workflow-1', workflow_revision_id: 'revision-1', graph_digest: 'b'.repeat(64),
  });
  assert.deepEqual(snapshot.nodes.map(n => [n.id, n.data.componentType, n.position, n.data.config]), [
    ['in', 'Input', graph.nodes[0].position, graph.nodes[0].config],
    ['out', 'Output', graph.nodes[1].position, graph.nodes[1].config],
  ]);
  assert.deepEqual(snapshot.edges.map(e => [
    e.id, e.source, e.target, e.sourceHandle, e.targetHandle, e.data.condition,
  ]), [['edge-1', 'in', 'out', 'output', 'input', 'example']]);
});

test('authorized reload accepts historical snapshots without baseline metadata', async t => {
  const { metadata, ...legacy } = graph;
  const { snapshot } = await openWith(t, {
    workflow: { requirements_baseline: null },
    revision: { requirements_baseline: null, snapshot: { ...legacy, description: 'Legacy' } },
  });
  assert.equal(snapshot.metadata.description, 'Legacy');
  assert.equal(snapshot.metadata.requirements_baseline, undefined);
});

const other = { ...baseline, baseline_digest: 'c'.repeat(64) };
for (const [label, overrides] of [
  ['missing revision binding', { revision: { requirements_baseline: null } }],
  ['wrong revision binding', { revision: { requirements_baseline: other } }],
  ['malformed revision binding', { revision: { requirements_baseline: { baseline_id: baseline.baseline_id } } }],
  ['wrong workflow projection', { workflow: { requirements_baseline: other } }],
  ['misplaced top-level snapshot baseline', { revision: { snapshot: { ...graph, requirements_baseline: baseline } } }],
  ['contradictory nested workflow ID', { revision: { snapshot: { ...graph, metadata: { ...graph.metadata, id: 'other' } } } }],
  ['stale active revision', { revision: { is_active: false } }],
]) {
  test('authorized reload rejects ' + label, async t => {
    await assert.rejects(openWith(t, overrides), /baseline|saved graph|active ordinary revision/);
  });
}


const oldRevision = {
  workflow_id: 'workflow-1', workflow_revision_id: 'revision-1', graph_digest: 'b'.repeat(64),
};

function boundSaveHarness(t, options = {}) {
  const writes = [];
  let active = 'revision-1';
  let stored = graph;
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    if (init.method === 'PUT') {
      const payload = JSON.parse(init.body);
      writes.push(payload);
      if (options.failure) return Response.json({ detail: 'Denied' }, { status: options.failure });
      if (options.badWrite) return Response.json({ id: 'other', active_revision_id: 'revision-2' });
      active = 'revision-2';
      stored = {
        ...graph, ...payload, metadata: { ...graph.metadata, name: payload.name },
      };
      if (options.drift) stored.edges = [];
      return Response.json({ id: 'workflow-1', active_revision_id: active });
    }
    if (url.includes('/revisions/')) {
      return Response.json({
        id: active, workflow_id: 'workflow-1', is_active: true, is_candidate: false,
        graph_digest: active === 'revision-1' ? oldRevision.graph_digest : 'c'.repeat(64),
        requirements_baseline: baseline, snapshot: stored,
      });
    }
    return Response.json({
      id: 'workflow-1', active_revision_id: active,
      ...(!options.noProjection && { requirements_baseline: baseline }),
    });
  });
  const nodes = graph.nodes.map(n => ({
    id: n.id, position: n.position, data: { ...n, label: n.name, componentType: n.type },
  }));
  const edges = graph.edges.map(e => ({ ...e, data: { condition: e.condition } }));
  return {
    writes,
    save: () => saveBoundRevision(oldRevision, baseline, 'Edited', nodes, edges, new AbortController().signal),
  };
}

test('bound Save uses a guarded PUT and only returns a read-back revision', async t => {
  const harness = boundSaveHarness(t);
  assert.deepEqual(await harness.save(), {
    ...oldRevision, workflow_revision_id: 'revision-2', graph_digest: 'c'.repeat(64),
  });
  const [payload] = harness.writes;
  assert.equal(payload.expected_active_revision_id, 'revision-1');
  assert.equal(payload.name, 'Edited');
  assert.deepEqual(payload.edges, graph.edges);
  assert.equal('requirements_baseline' in payload, false);
  assert.equal('configuration' in payload, false);
});

for (const [label, options, message, writes] of [
  ['provider not mounted', { noProjection: true }, /unavailable/, 0],
  ['signed out', { failure: 401 }, /Sign in/, 1],
  ['cross-owner', { failure: 403 }, /denied/, 1],
  ['concurrent active revision change', { failure: 409 }, /Denied/, 1],
  ['service unavailable during update', { failure: 503 }, /unavailable/, 1],
  ['malformed write response', { badWrite: true }, /did not confirm/, 1],
  ['readback graph drift', { drift: true }, /could not be verified/, 1],
]) {
  test('bound Save does not confirm ' + label, async t => {
    const harness = boundSaveHarness(t, options);
    await assert.rejects(harness.save(), message);
    assert.equal(harness.writes.length, writes);
  });
}

for (const scenario of ['success', 'unsupported', 'denied', 'wrong baseline', 'wrong revision', 'graph drift']) {
  test('bound Create verifies authoritative readback: ' + scenario, async t => {
    const calls = [];
    const headers = { id: 'workflow-1', active_revision_id: 'revision-1', requirements_baseline: baseline };
    t.mock.method(globalThis, 'fetch', async (url, init) => {
      calls.push(url);
      if (url === '/api/v1/workflows/capabilities/openapi.json') {
        return Response.json({
          paths: { '/api/v1/workflows': { post: { requestBody: { content: {
            'application/json': { schema: { $ref: '#/components/schemas/WorkflowCreate' } },
          } } } } },
          components: { schemas: { WorkflowCreate: { properties: scenario === 'unsupported' ? {} : { requirements_baseline: {} } } } },
        });
      }
      if (init.method === 'POST') {
        const payload = JSON.parse(init.body);
        assert.deepEqual(payload.requirements_baseline, baseline);
        assert.equal('id' in payload, false);
        assert.deepEqual(payload.edges, graph.edges);
        if (scenario === 'denied') return Response.json({}, { status: 403 });
        return Response.json(scenario === 'wrong revision' ? { ...headers, active_revision_id: 'other' } : headers);
      }
      if (url.endsWith('/revisions/revision-1')) {
        return Response.json({
          id: 'revision-1', workflow_id: 'workflow-1', is_active: true, is_candidate: false,
          graph_digest: 'b'.repeat(64),
          requirements_baseline: scenario === 'wrong baseline' ? other : baseline,
          snapshot: scenario === 'graph drift' ? { ...graph, edges: [] } : graph,
        });
      }
      return Response.json(headers);
    });
    const nodes = graph.nodes.map(n => ({ id: n.id, position: n.position, data: { ...n, label: n.name, componentType: n.type } }));
    const edges = graph.edges.map(e => ({ ...e, data: { condition: e.condition } }));
    const run = createBoundWorkflow({ version: '1.2.3' }, baseline, 'Echo', nodes, edges, new AbortController().signal);
    if (scenario === 'success') {
      assert.equal((await run).workflow_revision_id, 'revision-1');
      assert.equal(calls.length, 4);
    } else {
      await assert.rejects(run, /unavailable|denied|baseline|verified/i);
      assert.equal(calls.length, scenario === 'unsupported' ? 1 : scenario === 'denied' ? 2 : 4);
    }
  });
}

for (const kind of ['html', 'missing', 'invalid', 'unavailable']) {
  test('capability failure prevents Create POST: ' + kind, async t => {
    const calls = [];
    t.mock.method(globalThis, 'fetch', async (url, init) => {
      calls.push([url, init.method]);
      if (kind === 'unavailable') return Response.json({}, { status: 503 });
      if (kind === 'html') return new Response('<!doctype html><html></html>', { headers: { 'Content-Type': 'text/html' } });
      return Response.json(kind === 'missing' ? {} : { paths: { '/api/v1/workflows': { post: true } } });
    });
    await assert.rejects(createBoundWorkflow({}, baseline, 'Echo', [], [], new AbortController().signal));
    assert.deepEqual(calls, [['/api/v1/workflows/capabilities/openapi.json', undefined]]);
  });
}
