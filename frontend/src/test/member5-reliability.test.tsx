// @ts-expect-error Node-only fixture helper is exercised by Vitest.
import { backendScenarioResponse } from '../../tests/backendScenarioFixture.mjs';
import { setApiSessionReader } from '../utils/apiSession';
import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { WorkflowProvider, useWorkflow } from '../context/WorkflowContext';
import { WorkflowValidationPage } from '../components/validation/WorkflowValidationPage';
import { EditorBottomPanel } from '../components/editor/EditorBottomPanel';

const scenarioResponse = {
  workflow_id: 'workflow-a',
  workflow_revision_id: 'revision-a',
  total_scenarios: 2,
  scenarios_by_category: {
    normal: [{ scenario_id: 'scenario-normal' }],
    robustness: [],
    edge: [{ scenario_id: 'scenario-edge' }],
  },
};

const completedReport = {
  workflow_id: 'workflow-a',
  workflow_snapshot_id: 'revision-a',
  total_scenarios: 2,
  executed_scenarios: 2,
  not_run_scenarios: 0,
  blocked_scenarios: 0,
  passed_scenarios: 2,
  failed_scenarios: 0,
  reliability_score: 92,
  score_withheld_reason: null,
  execution_mode: 'member4_engine',
  score_breakdown: { is_complete: true },
  scenario_results: [
    { scenario_id: 'scenario-normal', status: 'PASSED', passed: true, execution_id: 'receipt-normal', duration_ms: 1, typed_assertions: [{ assertion_type: 'exact_match' }], assertion_results: [{ assertion_type: 'exact_match', passed: true }] },
    { scenario_id: 'scenario-edge', status: 'PASSED', passed: true, execution_id: 'receipt-edge', duration_ms: 1, typed_assertions: [{ assertion_type: 'exact_match' }], assertion_results: [{ assertion_type: 'exact_match', passed: true }] },
  ],
  summary: 'Mocked UI-boundary response only.',
};

const incompleteReport = {
  workflow_id: 'workflow-a',
  workflow_snapshot_id: 'revision-a',
  total_scenarios: 2,
  executed_scenarios: 1,
  not_run_scenarios: 0,
  blocked_scenarios: 1,
  passed_scenarios: 0,
  failed_scenarios: 1,
  reliability_score: null,
  score_withheld_reason: 'Mocked incomplete evidence is withheld.',
  execution_mode: 'member4_engine',
  score_breakdown: { is_complete: false },
  scenario_results: [
    { scenario_id: 'scenario-normal', status: 'FAILED', passed: false, execution_id: 'receipt-normal', duration_ms: 1, typed_assertions: [{ assertion_type: 'exact_match' }], assertion_results: [{ assertion_type: 'exact_match', passed: false }] },
  ],
  summary: 'Mocked UI-boundary response only.',
};

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function Probe({ authorize = true }: { authorize?: boolean }) {
  const workflow = useWorkflow();
  const firstNode = workflow.nodes[0];
  React.useEffect(() => {
    if (!authorize) return;
    workflow.loadAgent({
      id: 'workflow-a',
      name: workflow.activeAgentName,
      description: 'Mocked test workflow scope.',
      lastUpdated: 'now',
      status: 'Ready',
      runsCount: 0,
      successRate: '0%',
      nodesCount: workflow.nodes.length,
      nodes: workflow.nodes,
      edges: workflow.edges,
    }, { workflow_id: 'workflow-a', workflow_revision_id: 'revision-a' });
    // Test harness scope setup only: it models an already authorized saved revision.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  return (
    <>
      <button onClick={() => void workflow.generateReliabilityScenarios()}>probe-generate</button>
      <button onClick={() => void workflow.runReliabilityLab()}>probe-run</button>
      <button onClick={() => void workflow.checkRegressionAvailability()}>probe-regression</button>
      <button onClick={() => workflow.updateNodeConfig(firstNode.id, 'Edited for snapshot B', { edited: true })}>probe-edit</button>
      <output data-testid="probe-state">
        {JSON.stringify({
          lifecycle: workflow.reliabilityLab?.lifecycle ?? null,
          score: workflow.reliabilityLab?.score ?? null,
          snapshotKey: workflow.reliabilityLab?.snapshotKey ?? null,
          blocked: workflow.reliabilityLab?.blockedScenarios ?? null,
          failed: workflow.reliabilityLab?.failedScenarios ?? null,
          passed: workflow.reliabilityLab?.passedScenarios ?? null,
          definitionIds: workflow.reliabilityLab?.generatedScenarioIds ?? [],
          isRunning: workflow.isReliabilityRunning,
          testStatuses: workflow.testCases.map((item) => item.status),
          regression: workflow.regressionState,
        })}
      </output>
    </>
  );
}

function renderHarness(withPage = false, authorize = true) {
  return render(
    <WorkflowProvider>
      <Probe authorize={authorize} />
      {withPage ? <WorkflowValidationPage /> : null}
    </WorkflowProvider>,
  );
}

function state() {
  return JSON.parse(screen.getByTestId('probe-state').textContent || '{}');
}

function installMember5Fetch({
  reliabilityRun,
  regression = jsonResponse({ detail: 'REGRESSION_EVIDENCE_UNAVAILABLE' }, 503),
}: {
  reliabilityRun?: Response | Promise<Response>;
  regression?: Response;
}) {
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, _init?: RequestInit) => {
    const path = String(input);
    if (path.includes('/health')) return Promise.resolve(jsonResponse({ status: 'ok' }));
    if (path.endsWith('/api/v1/workflows')) return Promise.resolve(jsonResponse({ id: 'workflow-a' }));
    if (path.includes('/reliability/scenarios')) return Promise.resolve(jsonResponse(scenarioResponse));
    if (path.includes('/reliability/run')) return reliabilityRun || Promise.resolve(jsonResponse(incompleteReport));
    if (path.includes('/regression/compare')) return Promise.resolve(regression);
    throw new Error(`Unexpected mocked frontend request: ${path}`);
  }));
}

beforeEach(() => {
  localStorage.clear();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('Member 5 frontend reliability safeguards', () => {
  it('requires an authorized immutable revision and does not silently create a workflow', async () => {
    installMember5Fetch({});
    renderHarness(true, false);

    fireEvent.click(screen.getByText('Generate Scenarios'));
    await waitFor(() => expect(state().lifecycle).toBe('UNAVAILABLE'));
    expect(vi.mocked(fetch).mock.calls.some(([url]) => String(url) === '/api/v1/workflows')).toBe(false);
    expect(screen.getByText('WITHHELD')).toBeInTheDocument();
  });

  it('separates structural readiness from execution-backed reliability', () => {
    installMember5Fetch({});
    renderHarness(true);

    expect(screen.getByText(/Structural checks are complete; execution evidence is required/)).toBeInTheDocument();
    expect(screen.getByText(/Structural: 100%/)).toBeInTheDocument();
    expect(screen.queryByText('Your assistant is verified and ready to run')).not.toBeInTheDocument();
  });

  it('marks established evidence stale and clears the previous score after an edit', async () => {
    installMember5Fetch({ reliabilityRun: Promise.resolve(jsonResponse(completedReport)) });
    renderHarness(true);

    fireEvent.click(screen.getByText('probe-generate'));
    await waitFor(() => expect(state().lifecycle).toBe('NOT_RUN'));
    fireEvent.click(screen.getByText('probe-run'));
    await waitFor(() => {
      expect(state().lifecycle).toBe('COMPLETE');
      expect(state().snapshotKey).toEqual(expect.any(String));
      expect(screen.getByText('Passed').parentElement).toHaveTextContent('2Passed');
      expect(screen.getByText('Functional reliability').parentElement).toHaveTextContent('92Functional reliability');
    });

    fireEvent.click(screen.getByText('probe-edit'));
    await waitFor(() => {
      expect(state().lifecycle).toBe('STALE');
      expect(state().score).toBeNull();
    });
  });

  it('does not let a late response for snapshot A overwrite stale snapshot B evidence', async () => {
    let resolveOldRun: ((value: Response) => void) | undefined;
    const oldRun = new Promise<Response>((resolve) => { resolveOldRun = resolve; });
    installMember5Fetch({ reliabilityRun: oldRun });
    renderHarness();

    fireEvent.click(screen.getByText('probe-generate'));
    await waitFor(() => expect(state().lifecycle).toBe('NOT_RUN'));
    fireEvent.click(screen.getByText('probe-run'));
    await waitFor(() => expect(state().lifecycle).toBe('RUNNING'));

    fireEvent.click(screen.getByText('probe-edit'));
    await waitFor(() => expect(state().lifecycle).toBe('STALE'));
    await act(async () => resolveOldRun?.(jsonResponse(completedReport)));

    await waitFor(() => {
      expect(state().lifecycle).toBe('STALE');
      expect(state().score).toBeNull();
    });
  });

  it('does not let a late failed request for snapshot A overwrite stale snapshot B evidence', async () => {
    let resolveOldRun: ((value: Response) => void) | undefined;
    const oldRun = new Promise<Response>((resolve) => { resolveOldRun = resolve; });
    installMember5Fetch({ reliabilityRun: oldRun });
    renderHarness();

    fireEvent.click(screen.getByText('probe-generate'));
    await waitFor(() => expect(state().lifecycle).toBe('NOT_RUN'));
    fireEvent.click(screen.getByText('probe-run'));
    await waitFor(() => expect(state().lifecycle).toBe('RUNNING'));
    fireEvent.click(screen.getByText('probe-edit'));
    await waitFor(() => expect(state().lifecycle).toBe('STALE'));
    await act(async () => resolveOldRun?.(jsonResponse({ detail: 'old request failed' }, 503)));

    await waitFor(() => {
      expect(state().lifecycle).toBe('STALE');
      expect(state().score).toBeNull();
    });
  });

  it('renders NOT_RUN definitions and WITHHELD incomplete evidence without turning unavailable into pass', async () => {
    installMember5Fetch({ reliabilityRun: Promise.resolve(jsonResponse(incompleteReport)) });
    renderHarness(true);

    fireEvent.click(screen.getByText('Reliability Lab'));
    fireEvent.click(screen.getByText('Generate Scenarios'));
    await waitFor(() => {
      expect(state().lifecycle).toBe('NOT_RUN');
      expect(screen.getByText('WITHHELD')).toBeInTheDocument();
    });

    fireEvent.click(screen.getByText('Run Generated Scenarios'));
    await waitFor(() => {
      expect(state().lifecycle).toBe('BLOCKED');
      expect(state().blocked).toBe(1);
      expect(state().failed).toBe(1);
      expect(state().score).toBeNull();
      expect(screen.getByText('Blocked / unavailable')).toBeInTheDocument();
      expect(screen.getByText('Failed')).toBeInTheDocument();
      expect(screen.getByText('WITHHELD')).toBeInTheDocument();
    });
  });

  it('keeps a completed failed assertion distinct from unavailable evidence', async () => {
    const failedAssertionReport = {
      ...completedReport,
      passed_scenarios: 1,
      failed_scenarios: 1,
      reliability_score: 50,
      scenario_results: [
        completedReport.scenario_results[0],
        { ...completedReport.scenario_results[1], status: 'FAILED', passed: false, assertion_results: [{ assertion_type: 'exact_match', passed: false }] },
      ],
    };
    installMember5Fetch({ reliabilityRun: Promise.resolve(jsonResponse(failedAssertionReport)) });
    renderHarness(true);

    fireEvent.click(screen.getByText('Generate Scenarios'));
    await waitFor(() => expect(state().lifecycle).toBe('NOT_RUN'));
    fireEvent.click(screen.getByText('Run Generated Scenarios'));
    await waitFor(() => {
      expect(state().lifecycle).toBe('COMPLETE');
      expect(state().failed).toBe(1);
      expect(state().score).toBe(50);
    });
  });

  it('shows the regression 503 safeguard as unavailable rather than verified success', async () => {
    installMember5Fetch({});
    renderHarness(true);

    fireEvent.click(screen.getByText('Check Regression Evidence'));
    await waitFor(() => {
      expect(state().regression.status).toBe('unavailable');
      expect(screen.getByText(/Regression unavailable:/)).toBeInTheDocument();
      expect(screen.getAllByText(/REGRESSION_EVIDENCE_UNAVAILABLE/).length).toBeGreaterThan(1);
      expect(screen.queryByText('Verified regression success')).not.toBeInTheDocument();
    });
  });

  it('withholds a fabricated numeric score with zero executions and blocked scenarios', async () => {
    const fabricatedReport = {
      ...completedReport,
      executed_scenarios: 0,
      blocked_scenarios: 2,
      passed_scenarios: 0,
      failed_scenarios: 0,
      reliability_score: 99,
      scenario_results: [],
    };
    installMember5Fetch({ reliabilityRun: Promise.resolve(jsonResponse(fabricatedReport)) });
    renderHarness(true);

    fireEvent.click(screen.getByText('Generate Scenarios'));
    await waitFor(() => expect(state().lifecycle).toBe('NOT_RUN'));
    fireEvent.click(screen.getByText('Run Generated Scenarios'));
    await waitFor(() => {
      expect(state().lifecycle).toBe('UNAVAILABLE');
      expect(state().score).toBeNull();
      expect(screen.getByText('WITHHELD')).toBeInTheDocument();
    });
  });

  it('rejects a report for a different immutable revision', async () => {
    installMember5Fetch({ reliabilityRun: Promise.resolve(jsonResponse({ ...completedReport, workflow_snapshot_id: 'revision-b' })) });
    renderHarness(true);

    fireEvent.click(screen.getByText('Generate Scenarios'));
    await waitFor(() => expect(state().lifecycle).toBe('NOT_RUN'));
    fireEvent.click(screen.getByText('Run Generated Scenarios'));
    await waitFor(() => {
      expect(state().lifecycle).toBe('UNAVAILABLE');
      expect(state().score).toBeNull();
    });
  });

  it('rejects missing assertion coverage even when a numeric score is present', async () => {
    const incompleteAssertions = {
      ...completedReport,
      scenario_results: completedReport.scenario_results.map((result) => ({ ...result, assertion_results: [] })),
    };
    installMember5Fetch({ reliabilityRun: Promise.resolve(jsonResponse(incompleteAssertions)) });
    renderHarness(true);

    fireEvent.click(screen.getByText('Generate Scenarios'));
    await waitFor(() => expect(state().lifecycle).toBe('NOT_RUN'));
    fireEvent.click(screen.getByText('Run Generated Scenarios'));
    await waitFor(() => {
      expect(state().lifecycle).toBe('UNAVAILABLE');
      expect(state().score).toBeNull();
    });
  });

  it('shows a 404 regression response as unavailable rather than verified success', async () => {
    installMember5Fetch({ regression: jsonResponse({ detail: 'not found' }, 404) });
    renderHarness(true);

    fireEvent.click(screen.getByText('Check Regression Evidence'));
    await waitFor(() => expect(state().regression.status).toBe('unavailable'));
    expect(screen.getByText(/Regression unavailable:.*not found/)).toBeInTheDocument();
    expect(screen.queryByText('Verified regression success')).not.toBeInTheDocument();
  });

  it('sends the server-issued immutable revision in generation, execution, and regression requests', async () => {
    installMember5Fetch({ reliabilityRun: Promise.resolve(jsonResponse(completedReport)) });
    renderHarness();

    fireEvent.click(screen.getByText('probe-generate'));
    await waitFor(() => expect(state().lifecycle).toBe('NOT_RUN'));
    fireEvent.click(screen.getByText('probe-run'));
    await waitFor(() => expect(state().lifecycle).toBe('COMPLETE'));
    fireEvent.click(screen.getByText('probe-regression'));
    await waitFor(() => expect(state().regression.status).toBe('unavailable'));

    const requestFor = (path: string) => vi.mocked(fetch).mock.calls.find(([url]) => String(url).includes(path));
    for (const path of ['/reliability/scenarios', '/reliability/run', '/regression/compare']) {
      const request = requestFor(path);
      expect(request).toBeDefined();
      expect(JSON.parse(String(request?.[1]?.body))).toEqual({ workflow_revision_id: 'revision-a' });
    }
  });

  it('uses the opted-in bearer transport for all three reliability requests', async () => {
    installMember5Fetch({ reliabilityRun: Promise.resolve(jsonResponse(completedReport)) });
    setApiSessionReader(async () => ({ accessToken: 'mock.local.session', expiresAt: Date.now() / 1000 + 60 }));
    try {
      renderHarness();
      fireEvent.click(screen.getByText('probe-generate'));
      await waitFor(() => expect(state().lifecycle).toBe('NOT_RUN'));
      fireEvent.click(screen.getByText('probe-run'));
      await waitFor(() => expect(state().lifecycle).toBe('COMPLETE'));
      fireEvent.click(screen.getByText('probe-regression'));
      await waitFor(() => expect(state().regression.status).toBe('unavailable'));
      for (const path of ['/reliability/scenarios', '/reliability/run', '/regression/compare']) {
        const matched = vi.mocked(fetch).mock.calls.find(([url]) => String(url).includes(path));
        expect(matched, path).toBeDefined();
        const [url, options] = matched!;
        expect(new Headers(options?.headers).get('Authorization'), path).toBe('Bearer mock.local.session');
        expect(options?.credentials).toBe('omit');
        expect(String(url)).not.toContain('mock.local.session');
        expect(String(options?.body)).not.toContain('mock.local.session');
      }
    } finally {
      setApiSessionReader(undefined);
    }
  });

  it('releases only the completed run loading state when regression overlaps a delayed run', async () => {
    let resolveRun: ((value: Response) => void) | undefined;
    installMember5Fetch({ reliabilityRun: new Promise<Response>((resolve) => { resolveRun = resolve; }) });
    renderHarness();

    fireEvent.click(screen.getByText('probe-generate'));
    await waitFor(() => expect(state().lifecycle).toBe('NOT_RUN'));
    fireEvent.click(screen.getByText('probe-run'));
    await waitFor(() => expect(state().isRunning).toBe(true));
    fireEvent.click(screen.getByText('probe-regression'));
    await waitFor(() => expect(state().regression.status).toBe('unavailable'));
    expect(state().isRunning).toBe(true);

    await act(async () => resolveRun?.(jsonResponse(completedReport)));
    await waitFor(() => {
      expect(state().lifecycle).toBe('COMPLETE');
      expect(state().isRunning).toBe(false);
    });
  });

  it('keeps a delayed failed run from leaving RUNNING stuck after an overlapping regression request', async () => {
    let resolveRun: ((value: Response) => void) | undefined;
    installMember5Fetch({ reliabilityRun: new Promise<Response>((resolve) => { resolveRun = resolve; }) });
    renderHarness();

    fireEvent.click(screen.getByText('probe-generate'));
    await waitFor(() => expect(state().lifecycle).toBe('NOT_RUN'));
    fireEvent.click(screen.getByText('probe-run'));
    await waitFor(() => expect(state().isRunning).toBe(true));
    fireEvent.click(screen.getByText('probe-regression'));
    await waitFor(() => expect(state().regression.status).toBe('unavailable'));
    await act(async () => resolveRun?.(jsonResponse({ detail: 'delayed execution failure' }, 503)));

    await waitFor(() => {
      expect(state().lifecycle).toBe('UNAVAILABLE');
      expect(state().isRunning).toBe(false);
    });
  });

  it('does not display a fabricated candidate score for a newly generated echo workflow', () => {
    installMember5Fetch({});
    render(<WorkflowProvider><EditorBottomPanel /></WorkflowProvider>);

    expect(screen.getByText('No verified candidate result')).toBeInTheDocument();
    expect(screen.queryByText(/8\.5\s*\/\s*10/)).not.toBeInTheDocument();
    expect(screen.queryByText('Sarah Jenkins')).not.toBeInTheDocument();
  });
});

describe('Member 5 reliability evidence acceptance', () => {
  it('withholds a contradictory aggregate even when the server supplies a numeric score', async () => {
    const results = completedReport.scenario_results.map(item => ({
      ...item, status: 'FAILED', passed: false,
      assertion_results: item.assertion_results.map(assertion => ({ ...assertion, passed: false })),
    }));
    installMember5Fetch({ reliabilityRun: Promise.resolve(jsonResponse({ ...completedReport, scenario_results: results })) });
    renderHarness();
    fireEvent.click(screen.getByText('probe-generate'));
    await waitFor(() => expect(state().lifecycle).toBe('NOT_RUN'));
    fireEvent.click(screen.getByText('probe-run'));
    await waitFor(() => {
      expect(state().lifecycle).toBe('UNAVAILABLE');
      expect(state().score).toBeNull();
      expect(state().failed).toBe(0);
    });
  });

  it.each([401, 403])('clears prior passed counts, score and definitions after HTTP %i', async (status) => {
    installMember5Fetch({ reliabilityRun: Promise.resolve(jsonResponse(completedReport)) });
    const acceptedFetch = globalThis.fetch;
    let revoke = false;
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) =>
      revoke && String(input).includes('/regression/compare')
        ? Promise.resolve(jsonResponse({}, status)) : acceptedFetch(input, init)));
    renderHarness(true);
    fireEvent.click(screen.getByText('probe-generate'));
    await waitFor(() => expect(state().lifecycle).toBe('NOT_RUN'));
    fireEvent.click(screen.getByText('probe-run'));
    await waitFor(() => expect(state().lifecycle).toBe('COMPLETE'));
    revoke = true;
    fireEvent.click(screen.getByText('probe-regression'));
    await waitFor(() => {
      expect(state().lifecycle).toBe('UNAVAILABLE');
      expect(state().score).toBeNull();
      expect(state().regression).toBeNull();
      expect(state().passed).toBe(0);
      expect(state().failed).toBe(0);
      expect(state().definitionIds).toEqual([]);
      expect(screen.getByText('Passed').querySelector('strong')).toHaveTextContent('0');
      expect(screen.getByText(status === 401 ? /Sign in is required/ : /Access to reliability evidence was denied/)).toBeInTheDocument();
    });
    const count = vi.mocked(fetch).mock.calls.filter(([url]) => String(url).includes('/reliability/run')).length;
    fireEvent.click(screen.getByText('probe-run'));
    expect(vi.mocked(fetch).mock.calls.filter(([url]) => String(url).includes('/reliability/run'))).toHaveLength(count);
  });

  it.each([undefined, 'different-revision'])('rejects scenario definitions with revision %s', async (workflow_revision_id) => {
    installMember5Fetch({});
    const acceptedFetch = globalThis.fetch;
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) =>
      String(input).includes('/reliability/scenarios')
        ? Promise.resolve(jsonResponse({ ...scenarioResponse, workflow_revision_id })) : acceptedFetch(input, init)));
    renderHarness(true);
    fireEvent.click(screen.getByText('probe-generate'));
    await waitFor(() => {
      expect(state().lifecycle).toBe('UNAVAILABLE');
      expect(state().score).toBeNull();
      expect(screen.getByText(/Scenario definitions do not match the active immutable workflow revision/)).toBeInTheDocument();
    });
  });
});


it('consumes the actual authorized backend route serialization without inventing execution evidence', async () => {
  const raw = backendScenarioResponse();
  const data = JSON.parse(raw);
  const ids = Object.values(data.scenarios_by_category).flat().map((item: any) => item.scenario_id);
  expect(data.total_scenarios).toBe(2);
  expect(ids).toEqual(['failed', 'regression']);
  expect((data.scenarios_by_category.normal as any[]).every(item => item.status === 'NOT_RUN')).toBe(true);
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
    const url = String(input);
    if (url.includes('/health')) return Promise.resolve(jsonResponse({ status: 'ok' }));
    if (url.includes('/reliability/scenarios')) return Promise.resolve(new Response(raw, {status: 200, headers: {'Content-Type': 'application/json'}}));
    if (url.includes('/reliability/run')) return Promise.resolve(jsonResponse({detail: 'RELIABILITY_EVIDENCE_UNAVAILABLE'}, 503));
    return Promise.resolve(jsonResponse({}, 404));
  }));
  function ActualScope() {
    const workflow = useWorkflow();
    React.useEffect(() => {
      workflow.loadAgent({id: data.workflow_id, name: 'Contract fixture', description: '',
        lastUpdated: 'now', status: 'Ready', runsCount: 0, successRate: '0%',
        nodesCount: workflow.nodes.length, nodes: workflow.nodes, edges: workflow.edges},
        {workflow_id: data.workflow_id, workflow_revision_id: data.workflow_revision_id});
    }, []);
    return <><button onClick={() => void workflow.generateReliabilityScenarios()}>actual-generate</button>
      <button onClick={() => void workflow.runReliabilityLab()}>actual-run</button>
      <output data-testid="actual-state">{JSON.stringify(workflow.reliabilityLab)}</output></>;
  }
  render(<WorkflowProvider><ActualScope /><WorkflowValidationPage /></WorkflowProvider>);
  fireEvent.click(screen.getByText('actual-generate'));
  await waitFor(() => expect(JSON.parse(screen.getByTestId('actual-state').textContent || '{}').lifecycle).toBe('NOT_RUN'));
  const result = JSON.parse(screen.getByTestId('actual-state').textContent || '{}');
  expect(result.generatedScenarioIds).toEqual(ids);
  expect(result.notRunScenarios).toBe(2);
  expect(result.score).toBeNull();
  expect(result.passedScenarios).toBe(0);
  expect(screen.getByText('NOT_RUN')).toBeInTheDocument();
  expect(screen.getByText('Scenario IDs: failed, regression')).toBeInTheDocument();
  expect(screen.getByText('Execution evidence unavailable')).toBeInTheDocument();
  expect(screen.queryByText(/Yes .* scenarios passed/)).not.toBeInTheDocument();
  fireEvent.click(screen.getByText('actual-run'));
  await waitFor(() => expect(JSON.parse(screen.getByTestId('actual-state').textContent || '{}').lifecycle).toBe('UNAVAILABLE'));
}, 60000);


it.each(['status', 'identity', 'validation', 'baseline', 'count', 'groups', 'definition_digest', 'input_digest', 'baseline_digest'])(
  'rejects malformed registered scenario response: %s', async (defect) => {
    const item = {scenario_id: 'case-a', case_id: 'case-a', definition_revision_id: 'def-a', definition_digest: 'a'.repeat(64), input_digest: 'b'.repeat(64), sample_input: {}, typed_assertions: [], status: 'NOT_RUN'};
    const data: any = {kind: 'registered_scenarios', workflow_id: 'workflow-a', workflow_revision_id: 'revision-a', baseline_id: 'baseline', baseline_digest: 'c'.repeat(64), validation_evidence: null, total_scenarios: 1, scenarios_by_category: {normal: [item], robustness: [], edge: []}};
    if (defect === 'status') item.status = 'PASSED';
    if (defect === 'identity') item.case_id = 'other';
    if (defect === 'validation') data.validation_evidence = {passed: true};
    if (defect === 'baseline') data.baseline_id = '';
    if (defect === 'count') data.total_scenarios = '1';
    if (defect === 'groups') delete data.scenarios_by_category.edge;
    if (defect === 'definition_digest') item.definition_digest = 'G'.repeat(64);
    if (defect === 'input_digest') item.input_digest = '0'.repeat(63);
    if (defect === 'baseline_digest') data.baseline_digest = '0'.repeat(64) + '\n';
    installMember5Fetch({});
    const fallback = globalThis.fetch;
    vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) =>
      String(input).includes('/reliability/scenarios') ? Promise.resolve(jsonResponse(data)) : fallback(input, init)));
    renderHarness();
    fireEvent.click(screen.getByText('probe-generate'));
    await waitFor(() => expect(state().lifecycle).toBe('UNAVAILABLE'));
    expect(state().score).toBeNull();
  },
);


it('keeps authoritative empty registered definitions unverified and does not run', async () => {
  installMember5Fetch({});
  const fallback = globalThis.fetch;
  const empty = {kind: 'registered_scenarios', workflow_id: 'workflow-a', workflow_revision_id: 'revision-a',
    baseline_id: 'baseline', baseline_digest: 'a'.repeat(64), validation_evidence: null, total_scenarios: 0,
    scenarios_by_category: {normal: [], robustness: [], edge: []}};
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) =>
    String(input).includes('/reliability/scenarios') ? Promise.resolve(jsonResponse(empty)) : fallback(input, init)));
  renderHarness(true);
  fireEvent.click(screen.getByText('probe-generate'));
  await waitFor(() => expect(state().lifecycle).toBe('NOT_RUN'));
  expect(state().score).toBeNull();
  expect(screen.getByRole('button', {name: 'Run Generated Scenarios'})).toBeDisabled();
  expect(screen.getByText(/No registered scenarios are available/)).toBeInTheDocument();
  fireEvent.click(screen.getByText('probe-run'));
  expect(vi.mocked(fetch).mock.calls.some(([url]) => String(url).includes('/reliability/run'))).toBe(false);
});
