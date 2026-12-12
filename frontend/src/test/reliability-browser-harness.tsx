// Test-only browser harness. It mounts the production WorkflowProvider and
// WorkflowValidationPage while replacing only the HTTP boundary with labelled
// in-memory responses. It never represents these fixtures as live execution.
import React, { useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { WorkflowProvider, useWorkflow } from '../context/WorkflowContext';
import { WorkflowValidationPage } from '../components/validation/WorkflowValidationPage';

type Mode = 'not-run' | 'valid' | 'fabricated' | 'delay-success' | 'delay-failure' | 'regression-404' | 'regression-503' | 'regression-invalid';
const workflowId = 'browser-workflow-a';
const revisionA = 'browser-revision-a';
const revisionB = 'browser-revision-b';
const scenarioIds = ['browser-normal', 'browser-edge'];
const scenarios = { workflow_id: workflowId, workflow_revision_id: revisionA, total_scenarios: 2, scenarios_by_category: { normal: [{ scenario_id: scenarioIds[0] }], robustness: [], edge: [{ scenario_id: scenarioIds[1] }] } };
const result = (scenario_id: string, passed = true) => ({ scenario_id, status: passed ? 'PASSED' : 'FAILED', passed, execution_id: `receipt-${scenario_id}`, duration_ms: 1, typed_assertions: [{ assertion_type: 'exact_match' }], assertion_results: [{ assertion_type: 'exact_match', passed }] });
const valid = () => ({ workflow_id: workflowId, workflow_snapshot_id: revisionA, total_scenarios: 2, executed_scenarios: 2, not_run_scenarios: 0, blocked_scenarios: 0, passed_scenarios: 2, failed_scenarios: 0, reliability_score: 92, execution_mode: 'member4_engine', score_breakdown: { is_complete: true }, scenario_results: scenarioIds.map((id) => result(id)), summary: 'Controlled browser fixture only; not authoritative execution.' });
const response = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

function Harness() {
  const workflow = useWorkflow();
  const [mode, setMode] = useState<Mode>('not-run');
  const [requests, setRequests] = useState<string[]>([]);
  const modeRef = useRef(mode);
  const pendingRun = useRef<((value: Response) => void) | null>(null);
  const originalFetch = useRef(window.fetch.bind(window));
  modeRef.current = mode;

  const scope = (revision: string) => workflow.loadAgent({ id: workflowId, name: workflow.activeAgentName, description: 'Browser harness fixture.', lastUpdated: 'now', status: 'Ready', runsCount: 0, successRate: '0%', nodesCount: workflow.nodes.length, nodes: workflow.nodes, edges: workflow.edges }, { workflow_id: workflowId, workflow_revision_id: revision });

  useEffect(() => { scope(revisionA); /* initial authorised saved revision */ }, []); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    window.fetch = ((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const body = typeof init?.body === 'string' ? ` ${init.body}` : '';
      setRequests((previous) => [...previous, `${init?.method || 'GET'} ${url}${body}`]);
      if (url.includes('/health')) return Promise.resolve(response({ status: 'ok' }));
      if (url.includes('/reliability/scenarios')) return Promise.resolve(response(scenarios));
      if (url.includes('/reliability/run')) {
        if (modeRef.current === 'fabricated') return Promise.resolve(response({ ...valid(), executed_scenarios: 0, blocked_scenarios: 2, passed_scenarios: 0, scenario_results: [], reliability_score: 99 }));
        if (modeRef.current === 'delay-success' || modeRef.current === 'delay-failure') return new Promise<Response>((resolve) => { pendingRun.current = resolve; });
        return Promise.resolve(response(valid()));
      }
      if (url.includes('/regression/compare')) {
        if (modeRef.current === 'regression-404') return Promise.resolve(response({ detail: 'not found' }, 404));
        if (modeRef.current === 'regression-503') return Promise.resolve(response({ detail: 'REGRESSION_EVIDENCE_UNAVAILABLE' }, 503));
        return Promise.resolve(response({ workflow_id: workflowId, workflow_snapshot_id: revisionA, status: 'unverified' }));
      }
      return Promise.resolve(response({ detail: 'unexpected fixture request' }, 404));
    }) as typeof window.fetch;
    return () => { window.fetch = originalFetch.current; };
  }, []);

  return <div className="p-3">
    <div className="mb-3 flex flex-wrap gap-2 text-xs">
      <strong>TEST-ONLY CONTROLLED HTTP HARNESS — no authoritative execution evidence</strong>
      <button onClick={() => setMode('not-run')}>Mode NOT_RUN</button><button onClick={() => setMode('valid')}>Mode valid</button><button onClick={() => setMode('fabricated')}>Mode fabricated 99</button>
      <button onClick={() => setMode('delay-success')}>Mode delayed success</button><button onClick={() => setMode('delay-failure')}>Mode delayed failure</button>
      <button onClick={() => setMode('regression-404')}>Regression 404</button><button onClick={() => setMode('regression-503')}>Regression 503</button><button onClick={() => setMode('regression-invalid')}>Regression invalid</button>
      <button onClick={() => void workflow.generateReliabilityScenarios()}>Generate</button><button onClick={() => void workflow.runReliabilityLab()}>Run</button><button onClick={() => void workflow.checkRegressionAvailability()}>Regression</button>
      <button onClick={() => scope(revisionB)}>Switch B</button><button onClick={() => pendingRun.current?.(modeRef.current === 'delay-failure' ? response({ detail: 'old failure' }, 503) : response(valid()))}>Resolve delayed A</button>
    </div>
    <output data-testid="harness-state">{JSON.stringify({ mode, activeRevision: workflow.activeRevision, lifecycle: workflow.reliabilityLab?.lifecycle, score: workflow.reliabilityLab?.score, regression: workflow.regressionState, requests })}</output>
    <WorkflowValidationPage />
  </div>;
}

createRoot(document.getElementById('root')!).render(<WorkflowProvider><Harness /></WorkflowProvider>);
