import { act, cleanup, renderHook } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { WorkflowProvider, useWorkflow } from '../context/WorkflowContext';
import { openSavedRevision, ProtectedWorkflowError, saveBoundRevision } from '../utils/authorizedExecution';

import { setApiSessionReader } from '../utils/apiSession';

vi.mock('../utils/authorizedExecution', async (importOriginal) => ({
  ...await importOriginal<typeof import('../utils/authorizedExecution')>(),
  openSavedRevision: vi.fn(),
  saveBoundRevision: vi.fn(),
}));

const open = vi.mocked(openSavedRevision);
const saved = (name: string): Awaited<ReturnType<typeof openSavedRevision>> => ({
  revision: { workflow_id: 'workflow', workflow_revision_id: name, graph_digest: 'a'.repeat(64) },
  snapshot: {
    name,
    nodes: [{ id: 'input', position: { x: 0, y: 0 }, data: { componentType: 'Input', label: 'Input', config: {} } }],
    edges: [],
    metadata: {},
  },
  projectedBaseline: undefined,
});

afterEach(() => {
  cleanup();
  open.mockReset();
  vi.mocked(saveBoundRevision).mockReset();
  setApiSessionReader(undefined);
  vi.restoreAllMocks();
});

it('preserves unsaved changes when the user cancels authorized reload', async () => {
  open.mockResolvedValueOnce(saved('Original'));
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
  const { result } = renderHook(useWorkflow, { wrapper: WorkflowProvider });
  await act(() => result.current.openAuthorizedWorkflow('workflow'));
  act(() => result.current.setActiveAgentName('Local edit'));

  await act(() => result.current.openAuthorizedWorkflow('workflow'));

  expect(confirm).toHaveBeenCalledOnce();
  expect(open).toHaveBeenCalledOnce();
  expect(result.current.activeAgentName).toBe('Local edit');
});

it('ignores a verified reload that finishes after a newer local edit', async () => {
  open.mockResolvedValueOnce(saved('Original'));
  vi.spyOn(window, 'confirm').mockReturnValue(true);
  const { result } = renderHook(useWorkflow, { wrapper: WorkflowProvider });
  await act(() => result.current.openAuthorizedWorkflow('workflow'));
  let resolve!: (value: ReturnType<typeof saved>) => void;
  open.mockReturnValueOnce(new Promise(done => { resolve = done; }));

  let reload!: Promise<void>;
  act(() => { reload = result.current.openAuthorizedWorkflow('workflow'); });
  act(() => result.current.setActiveAgentName('Newer edit'));
  await act(async () => {
    resolve(saved('Server revision'));
    await reload;
  });

  expect(result.current.activeAgentName).toBe('Newer edit');
});

it('loads the authorized committed revision after confirmation', async () => {
  const committed = saved('Committed');
  open.mockResolvedValueOnce(saved('Original')).mockResolvedValueOnce(committed);
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
  const { result } = renderHook(useWorkflow, { wrapper: WorkflowProvider });
  await act(() => result.current.openAuthorizedWorkflow('workflow'));
  act(() => result.current.setActiveAgentName('Local edit'));

  await act(() => result.current.openAuthorizedWorkflow('workflow'));

  expect(confirm).toHaveBeenCalledOnce();
  expect(result.current.activeAgentName).toBe('Committed');
  expect(result.current.activeRevision).toMatchObject(committed.revision);
});

function pendingReload() {
  let resolve!: (value: ReturnType<typeof saved>) => void;
  open.mockReturnValueOnce(new Promise(done => { resolve = done; }));
  return resolve;
}

it('ignores an earlier response after opening a different workflow', async () => {
  const resolve = pendingReload();
  const other = saved('Second workflow');
  other.revision.workflow_id = 'second';
  open.mockResolvedValueOnce(other);
  const { result } = renderHook(useWorkflow, { wrapper: WorkflowProvider });
  let reload!: Promise<void>;
  act(() => { reload = result.current.openAuthorizedWorkflow('workflow'); });
  await act(() => result.current.openAuthorizedWorkflow('second'));
  await act(async () => {
    resolve(saved('Earlier response'));
    await reload;
  });

  expect(result.current.activeAgentName).toBe('Second workflow');
  expect(result.current.activeRevision).toMatchObject(other.revision);
});

it.each([
  ['sign-out', null],
  ['account switch', async () => null],
] as const)('ignores pending reload after %s', async (_label, nextSession) => {
  const resolve = pendingReload();
  const { result } = renderHook(useWorkflow, { wrapper: WorkflowProvider });
  const previousName = result.current.activeAgentName;
  let reload!: Promise<void>;
  act(() => { reload = result.current.openAuthorizedWorkflow('workflow'); });
  act(() => setApiSessionReader(nextSession));
  await act(async () => {
    resolve(saved('Previous session'));
    await reload;
  });

  expect(result.current.activeAgentName).toBe(previousName);
  expect(result.current.activeRevision).toBeNull();
});

it('preserves unsaved edits and revision identity when authorized readback fails', async () => {
  const original = saved('Original');
  open.mockResolvedValueOnce(original).mockRejectedValueOnce(new ProtectedWorkflowError(403, 'Denied'));
  vi.spyOn(window, 'confirm').mockReturnValue(true);
  const { result } = renderHook(useWorkflow, { wrapper: WorkflowProvider });
  await act(() => result.current.openAuthorizedWorkflow('workflow'));
  act(() => result.current.setActiveAgentName('Local edit'));

  await act(() => result.current.openAuthorizedWorkflow('workflow'));

  expect(result.current.activeAgentName).toBe('Local edit');
  expect(result.current.activeRevision).toMatchObject(original.revision);
  expect(result.current.toasts).toContainEqual(expect.objectContaining({ description: 'Denied', type: 'warning' }));
});

it('keeps the original revision and unsaved edits after a stale Save rejection', async () => {
  const original = saved('Original');
  original.snapshot.metadata.requirements_baseline = {
    baseline_id: 'bl-0123456789abcdef',
    baseline_digest: 'b'.repeat(64),
  };
  open.mockResolvedValueOnce(original);
  const save = vi.mocked(saveBoundRevision);
  save.mockRejectedValueOnce(new ProtectedWorkflowError(409, 'Revision changed'));
  const { result } = renderHook(useWorkflow, { wrapper: WorkflowProvider });
  await act(() => result.current.openAuthorizedWorkflow('workflow'));
  act(() => result.current.setActiveAgentName('Local edit'));
  const previousToasts = result.current.toasts.length;

  await act(() => result.current.saveEditorWorkflow());

  expect(save).toHaveBeenCalledOnce();
  expect(save.mock.calls[0][0]).toEqual(original.revision);
  expect(open).toHaveBeenCalledOnce();
  expect(result.current.activeAgentName).toBe('Local edit');
  expect(result.current.activeRevision).toMatchObject(original.revision);
  expect(result.current.toasts.slice(previousToasts)).toEqual([
    expect.objectContaining({ description: 'Revision changed', type: 'warning' }),
  ]);
});
