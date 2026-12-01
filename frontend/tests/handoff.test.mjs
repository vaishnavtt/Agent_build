import test from 'node:test';
import assert from 'node:assert/strict';
import {
  computeAnalysisFingerprint,
  isPlanReadyForGeneration,
  adaptMember3WorkflowToReactFlow,
  submitPlanToMember3Generator,
} from '../src/services/handoff.ts';

function makeReadyPlan(overrides = {}) {
  return {
    schema_version: '1.1.0',
    contract_version: '1.1.0',
    plan_id: 'plan-abc123',
    baseline_id: 'bl-abc123',
    baseline_digest: 'digest-123',
    name: 'Summarize pasted text as JSON',
    project_objective: 'Summarize pasted text as JSON with title, summary and action_items.',
    status: 'ready',
    plan_state: 'ready',
    is_valid: true,
    requirements: { inputs: ['Pasted text'], processing: ['Summarize'], outputs: ['JSON'], tools: [], constraints: [] },
    tasks: [
      {
        task_id: 'T1',
        task_name: 'Ingest Pasted Text',
        description: 'Accept text',
        component: 'Input',
        component_type: 'Input',
        input: 'text',
        expected_output: 'raw text',
        dependencies: [],
        execution_order: 1,
        config: { inputType: 'text', required: true },
      },
      {
        task_id: 'T2',
        task_name: 'Summarize JSON',
        description: 'Summarize into title, summary, action_items',
        component: 'LLM',
        component_type: 'LLM',
        input: 'raw text',
        expected_output: 'json',
        dependencies: ['T1'],
        execution_order: 2,
        config: { responseFormat: 'json_object', requiredFields: ['title', 'summary', 'action_items'] },
      },
      {
        task_id: 'T3',
        task_name: 'Deliver JSON Output',
        description: 'Output JSON',
        component: 'Output',
        component_type: 'Output',
        input: 'json',
        expected_output: 'json',
        dependencies: ['T2'],
        execution_order: 3,
        config: { outputFormat: 'json', requiredFields: ['title', 'summary', 'action_items'] },
      },
    ],
    steps: [],
    required_components: ['Input', 'LLM', 'Output'],
    clarification_questions: [],
    confidence_score: 0.95,
    ai_provider: 'deterministic_engine',
    ...overrides,
  };
}

test('BRIEF-2-04: stale-input invalidation rejects generation when prompt or answers change', () => {
  const plan = makeReadyPlan();
  const fp1 = computeAnalysisFingerprint('Summarize pasted text as JSON', {});
  const fp2 = computeAnalysisFingerprint('Summarize pasted text as Markdown', {});
  const fp3 = computeAnalysisFingerprint('Summarize pasted text as JSON', { Q1: 'Plain text' });

  assert.equal(isPlanReadyForGeneration(plan, fp1, fp1), true);
  assert.equal(isPlanReadyForGeneration(plan, fp2, fp1), false);
  assert.equal(isPlanReadyForGeneration(plan, fp3, fp1), false);
});

test('BRIEF-2-04: ready gating blocks needs_clarification and invalid plans', () => {
  assert.equal(isPlanReadyForGeneration(makeReadyPlan({ status: 'needs_clarification', is_valid: false })), false);
  assert.equal(isPlanReadyForGeneration(makeReadyPlan({ status: 'invalid', is_valid: false })), false);
  assert.equal(isPlanReadyForGeneration(makeReadyPlan({ status: 'ready', is_valid: false })), false);
  assert.equal(isPlanReadyForGeneration(makeReadyPlan({ tasks: [] })), false);
});

test('BRIEF-2-04: posts exact unmodified Member 2 DTO to /api/v1/workflows/generate and never /workflows/plan', async () => {
  const readyPlan = makeReadyPlan();
  const requests = [];
  const mockFetch = async (url, init) => {
    requests.push({ url, init });
    return new Response(
      JSON.stringify({
        name: 'Summarize pasted text as JSON',
        description: 'Generated JSON summarizer',
        nodes: [
          { id: 'node_T1', type: 'Input', name: 'Ingest Pasted Text', position: { x: 80, y: 150 }, config: { inputType: 'text' } },
          { id: 'node_T2', type: 'LLM', name: 'Summarize JSON', position: { x: 340, y: 150 }, config: { responseFormat: 'json_object' } },
          { id: 'node_T3', type: 'Output', name: 'Deliver JSON Output', position: { x: 600, y: 150 }, config: { outputFormat: 'json' } },
        ],
        edges: [
          { id: 'edge_1', source: 'node_T1', target: 'node_T2' },
          { id: 'edge_2', source: 'node_T2', target: 'node_T3' },
        ],
      }),
      { status: 201, headers: { 'Content-Type': 'application/json' } }
    );
  };

  const graph = await submitPlanToMember3Generator(readyPlan, mockFetch);

  assert.equal(requests.length, 1);
  assert.equal(requests[0].url, '/api/v1/workflows/generate');
  assert.equal(requests[0].url.includes('/workflows/plan'), false);

  const sentBody = JSON.parse(requests[0].init.body);
  assert.equal(sentBody.baseline_id, readyPlan.baseline_id);
  assert.equal(sentBody.plan_id, readyPlan.plan_id);
  assert.equal(sentBody.tasks.length, 3);

  assert.equal(graph.nodes.length, 3);
  assert.equal(graph.edges.length, 2);
  assert.equal(graph.nodes[2].data.config.outputFormat, 'json');
});

test('BRIEF-2-04: generator HTTP 422 / unavailable rejects explicitly without template substitution', async () => {
  const readyPlan = makeReadyPlan();
  const mockFailFetch = async () =>
    new Response(JSON.stringify({ detail: 'Unprocessable plan envelope' }), {
      status: 422,
      headers: { 'Content-Type': 'application/json' },
    });

  await assert.rejects(
    () => submitPlanToMember3Generator(readyPlan, mockFailFetch),
    /Unprocessable plan envelope/
  );
});

test('adaptMember3WorkflowToReactFlow rejects empty workflow', () => {
  assert.throws(() => adaptMember3WorkflowToReactFlow({ nodes: [], edges: [] }), /empty workflow/i);
});
