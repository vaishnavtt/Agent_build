import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { WorkflowProvider, useWorkflow } from '../context/WorkflowContext';
import { WorkflowValidationPage } from '../components/validation/WorkflowValidationPage';

const scenarioResponse = {
  total_scenarios: 2,
  scenarios_by_category: { normal: [], robustness: [], edge: [] },
};

const completedReport = {
  total_scenarios: 2,
  executed_scenarios: 2,
  not_run_scenarios: 0,
  blocked_scenarios: 0,
  passed_scenarios: 2,
  failed_scenarios: 0,
  reliability_score: 92,
  score_withheld_reason: null,
  execution_mode: 'mocked_frontend_boundary',
  summary: 'Mocked UI-boundary response only.',
};

const incompleteReport = {
  total_scenarios: 2,
  executed_scenarios: 2,
  not_run_scenarios: 0,
  blocked_scenarios: 1,
  passed_scenarios: 0,
  failed_scenarios: 1,
  reliability_score: null,
  score_withheld_reason: 'Mocked incomplete evidence is withheld.',
  execution_mode: 'mocked_frontend_boundary',
  summary: 'Mocked UI-boundary response only.',
};

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function Probe() {
  const workflow = useWorkflow();
  const firstNode = workflow.nodes[0];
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
          testStatuses: workflow.testCases.map((item) => item.status),
          regression: workflow.regressionState,
        })}
      </output>
    </>
  );
}

function renderHarness(withPage = false) {
  return render(
    <WorkflowProvider>
      <Probe />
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
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL) => {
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
  it('marks established evidence stale and clears the previous score after an edit', async () => {
    installMember5Fetch({ reliabilityRun: Promise.resolve(jsonResponse(completedReport)) });
    renderHarness(true);

    fireEvent.click(screen.getByRole('button', { name: 'Reliability Lab' }));
    fireEvent.click(screen.getByText('probe-generate'));
    await waitFor(() => expect(state().lifecycle).toBe('NOT_RUN'));
    fireEvent.click(screen.getByText('probe-run'));
    await waitFor(() => {
      // The successful response is applied to the unchanged snapshot before
      // the edit: the actual Reliability Lab shows both passes and its score.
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

  it('shows the regression 503 safeguard as unavailable rather than verified success', async () => {
    installMember5Fetch({});
    renderHarness(true);

    fireEvent.click(screen.getByRole('button', { name: 'Reliability Lab' }));
    fireEvent.click(screen.getByText('Check Regression Evidence'));
    await waitFor(() => {
      expect(state().regression.status).toBe('unavailable');
      expect(screen.getByText('Regression unavailable:')).toBeInTheDocument();
      expect(screen.getAllByText(/REGRESSION_EVIDENCE_UNAVAILABLE/).length).toBeGreaterThan(1);
      expect(screen.queryByText('Verified regression success')).not.toBeInTheDocument();
    });
  });
});
