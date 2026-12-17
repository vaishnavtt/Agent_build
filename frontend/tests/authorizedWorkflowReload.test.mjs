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
test.before(async () => {
  server = await createServer({
    server: { middlewareMode: true }, appType: 'custom', optimizeDeps: { noDiscovery: true },
  });
  ({ openSavedRevision } = await server.ssrLoadModule('/src/utils/authorizedExecution.ts'));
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
