import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { DraftTests } from '../components/validation/DraftTests';

const mock = vi.hoisted(() => ({ fetch: vi.fn(), scope: { activeRevision: { workflow_id: 'w', workflow_revision_id: 'r' }, nodes: [], edges: [] } }));
vi.mock('../context/WorkflowContext', () => ({ useWorkflow: () => mock.scope }));
vi.mock('../utils/apiSession', () => ({ fetchWithApiSession: mock.fetch }));
afterEach(() => { cleanup(); mock.fetch.mockReset(); });

describe('draft generation', () => {
  it('requests the saved revision and displays only unregistered NOT_RUN drafts', async () => {
    mock.fetch.mockResolvedValue({ ok: true, json: async () => ({ kind: 'unregistered_drafts', workflow_id: 'w', workflow_revision_id: 'r', test_cases: [{ test_case_id: 'a', name: 'Normal draft', category: 'normal', status: 'NOT_RUN' }], scenarios_by_category: { normal: [{ scenario_id: 'n', name: 'Normal scenario', category: 'normal', status: 'NOT_RUN' }], robustness: [{ scenario_id: 'r', name: 'Robustness scenario', category: 'robustness', status: 'NOT_RUN' }], edge: [{ scenario_id: 'e', name: 'Edge scenario', category: 'edge', status: 'NOT_RUN' }] } }) });
    render(<DraftTests />);
    fireEvent.click(screen.getByRole('button', { name: 'Generate Tests' }));
    await screen.findByText(/Normal draft/);
    expect(screen.getByRole('region', { name: 'normal scenario drafts' })).toHaveTextContent('Normal scenario — NOT_RUN');
    expect(screen.getByRole('region', { name: 'robustness scenario drafts' })).toHaveTextContent('Robustness scenario — NOT_RUN');
    expect(screen.getByRole('region', { name: 'edge scenario drafts' })).toHaveTextContent('Edge scenario — NOT_RUN');
    expect(screen.getByRole('region', { name: 'Reliability scenario drafts' })).toHaveTextContent('Unregistered and unexecuted');
    expect(screen.getByRole('status')).toHaveTextContent('Unregistered drafts; not executed or verified.');
    expect(mock.fetch).toHaveBeenCalledWith('/api/v1/workflows/w/tests/generate', expect.objectContaining({ body: JSON.stringify({ workflow_revision_id: 'r' }) }));
  });
  it('rejects a response for another revision', async () => {
    mock.fetch.mockResolvedValue({ ok: true, json: async () => ({ kind: 'unregistered_drafts', workflow_id: 'w', workflow_revision_id: 'other', test_cases: [] }) });
    render(<DraftTests />);
    fireEvent.click(screen.getByRole('button', { name: 'Generate Tests' }));
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Invalid draft response.'));
  });
  it('rejects scenarios that claim an execution result', async () => {
    mock.fetch.mockResolvedValue({ ok: true, json: async () => ({ kind: 'unregistered_drafts', workflow_id: 'w', workflow_revision_id: 'r', test_cases: [], scenarios_by_category: { normal: [{ scenario_id: 'n', name: 'Bad', category: 'normal', status: 'PASSED' }], robustness: [], edge: [] } }) });
    render(<DraftTests />);
    fireEvent.click(screen.getByRole('button', { name: 'Generate Tests' }));
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('Invalid draft response.'));
    expect(screen.queryByRole('region', { name: 'Reliability scenario drafts' })).not.toBeInTheDocument();
  });
  it('disables duplicate submissions until a successful response finishes', async () => {
    let resolve!: (value: any) => void;
    mock.fetch.mockReturnValue(new Promise(value => { resolve = value; }));
    render(<DraftTests />);
    const button = screen.getByRole('button', { name: 'Generate Tests' });
    fireEvent.click(button);
    expect(button).toBeDisabled();
    expect(screen.getByRole('status')).toHaveTextContent('Generating drafts');
    fireEvent.click(button);
    expect(mock.fetch).toHaveBeenCalledTimes(1);
    await act(async () => resolve({ ok: true, json: async () => ({ kind: 'unregistered_drafts', workflow_id: 'w', workflow_revision_id: 'r', test_cases: [], scenarios_by_category: { normal: [], robustness: [], edge: [] } }) }));
    expect(button).toBeEnabled();
    expect(screen.getByRole('status')).toHaveTextContent('Unregistered drafts');
  });
  it('restores the button after a failed request', async () => {
    let resolve!: (value: any) => void;
    mock.fetch.mockReturnValue(new Promise(value => { resolve = value; }));
    render(<DraftTests />);
    const button = screen.getByRole('button', { name: 'Generate Tests' });
    fireEvent.click(button);
    expect(button).toBeDisabled();
    await act(async () => resolve({ ok: false, status: 503 }));
    expect(button).toBeEnabled();
    expect(screen.getByRole('status')).toHaveTextContent('Draft generation unavailable (503).');
  });
  it('does not let an older response enable a newer request after switching revisions', async () => {
    let resolveOld!: (value: any) => void;
    let resolveNew!: (value: any) => void;
    mock.fetch.mockReturnValueOnce(new Promise(value => { resolveOld = value; }))
      .mockReturnValueOnce(new Promise(value => { resolveNew = value; }));
    const view = render(<DraftTests />);
    const button = screen.getByRole('button', { name: 'Generate Tests' });
    fireEvent.click(button);
    expect(button).toBeDisabled();
    mock.scope.activeRevision = { workflow_id: 'w', workflow_revision_id: 'new' };
    view.rerender(<DraftTests />);
    expect(button).toBeEnabled();
    fireEvent.click(button);
    expect(button).toBeDisabled();
    await act(async () => resolveOld({ ok: false, status: 503 }));
    expect(button).toBeDisabled();
    expect(screen.getByRole('status')).toHaveTextContent('Generating drafts');
    await act(async () => resolveNew({ ok: true, json: async () => ({ kind: 'unregistered_drafts', workflow_id: 'w', workflow_revision_id: 'new', test_cases: [], scenarios_by_category: { normal: [], robustness: [], edge: [] } }) }));
    expect(button).toBeEnabled();
    expect(screen.getByRole('status')).toHaveTextContent('Unregistered drafts');
    mock.scope.activeRevision = { workflow_id: 'w', workflow_revision_id: 'r' };
  });
});
