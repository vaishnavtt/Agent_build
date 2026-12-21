import { fetchWithApiSession } from './apiSession';
import type { Edge, Node } from '@xyflow/react';
import { decodeGeneratedWorkflow, decodeRequirementsBaseline, serializeWorkflowEdge, type RequirementsBaseline, type WorkflowMetadata } from './workflowGeneration';

export type SavedRevision = { workflow_id: string; workflow_revision_id: string; graph_digest: string };
export type RunIntent = { revision: SavedRevision; inputs: Record<string, unknown>; key: string };

export type TerminalReceipt = {
  workflow_id: string;
  workflow_revision_id: string;
  execution_id: string;
  idempotency_key: string;
  status: 'SUCCESS' | 'FAILED' | 'REJECTED' | 'CANCELLED';
  output_result: unknown;
  node_logs: Record<string, unknown>[];
  metrics: Record<string, unknown>;
  error_message?: string;
  error_code?: string;
};

export class ProtectedWorkflowError extends Error {
  constructor(public readonly status: number, message: string) { super(message); }
}

async function request(path: string, init: RequestInit) {
  const response = await fetchWithApiSession('/api/v1' + path, { ...init, credentials: 'same-origin' });
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    const status = response.status;
    const message = status === 401 ? 'Sign in is required.' :
      status === 403 ? 'Access to this workflow or execution was denied.' :
      status === 503 ? (body?.detail === 'Authentication service is not configured.'
        ? 'Authentication is unavailable.' : 'The protected workflow service is unavailable.') :
      typeof body?.detail === 'string' ? body.detail : 'The workflow request failed.';
    throw new ProtectedWorkflowError(status, message);
  }
  return body;
}

export async function openSavedRevision(workflowId: string, signal: AbortSignal) {
  const path = '/workflows/' + encodeURIComponent(workflowId);
  const workflow = await request(path, { signal });
  if (workflow?.id !== workflowId || typeof workflow.active_revision_id !== 'string' || !workflow.active_revision_id) {
    throw new Error('The server did not return an active saved revision.');
  }
  const revision = await request(path + '/revisions/' + encodeURIComponent(workflow.active_revision_id), { signal });
  if (revision?.id !== workflow.active_revision_id || revision.workflow_id !== workflowId ||
      revision.is_candidate !== false || revision.is_active !== true ||
      typeof revision.graph_digest !== 'string' || !/^[a-f0-9]{64}$/.test(revision.graph_digest)) {
    throw new Error('An active ordinary revision with a registered graph digest is required.');
  }
  const raw = revision.snapshot;
  if (!raw || typeof raw !== 'object' || Array.isArray(raw) ||
      'requirements_baseline' in raw ||
      ('metadata' in raw && (!raw.metadata || typeof raw.metadata !== 'object' || Array.isArray(raw.metadata)))) {
    throw new Error('The server returned an invalid saved graph.');
  }
  const metadata = raw.metadata ?? {};
  if ((raw.id !== undefined && raw.id !== workflowId) ||
      (metadata.id !== undefined && metadata.id !== workflowId)) {
    throw new Error('The saved graph belongs to a different workflow.');
  }

  const bound = revision.requirements_baseline == null
    ? undefined
    : decodeRequirementsBaseline(revision.requirements_baseline);
  const canonical = 'requirements_baseline' in metadata
    ? decodeRequirementsBaseline(metadata.requirements_baseline)
    : undefined;
  const projected = workflow.requirements_baseline == null
    ? undefined
    : decodeRequirementsBaseline(workflow.requirements_baseline);
  const agreesWithBinding = (reference: typeof bound) =>
    reference?.baseline_id === bound?.baseline_id &&
    reference?.baseline_digest === bound?.baseline_digest;
  if (!agreesWithBinding(canonical) || (projected && !agreesWithBinding(projected))) {
    throw new Error('The saved requirements baseline does not match the revision binding.');
  }

  const snapshot = decodeGeneratedWorkflow({
    ...raw,
    ...Object.fromEntries(
      ['id', 'name', 'description', 'version', 'tags'].filter(key => key in metadata)
        .map(key => [key, metadata[key]]),
    ),
    ...(bound && { requirements_baseline: bound }),
  });
  if (snapshot.metadata.id !== workflowId) throw new Error('The saved graph belongs to a different workflow.');
  return {
    snapshot,
    revision: { workflow_id: workflowId, workflow_revision_id: revision.id, graph_digest: revision.graph_digest },
    projectedBaseline: projected,
  };
}

export function parseExecutionInputs(raw: string): Record<string, unknown> {
  const inputs = JSON.parse(raw);
  if (!inputs || typeof inputs !== 'object' || Array.isArray(inputs)) throw new Error('Execution inputs must be a JSON object.');
  return inputs;
}

export function stableJson(value: unknown): string {
  return JSON.stringify(value, (_key, entry) => {
    if (!entry || typeof entry !== 'object' || Array.isArray(entry)) return entry;
    return Object.fromEntries(Object.keys(entry).sort().map(key => [key, entry[key]]));
  });
}

export function canvasSignature(name: string, nodes: Node[], edges: Edge[]) {
  return stableJson({
    name,
    nodes: nodes.map(({ id, position, data }) => ({
      id, position, label: data.label, type: data.componentType, config: data.config,
      inputHandles: data.inputHandles, outputHandles: data.outputHandles,
    })),
    edges: edges.map(serializeWorkflowEdge),
  });
}

function editorGraph(name: string, nodes: Node[], edges: Edge[]) {
  return {
    name,
    nodes: nodes.map(({ id, position, data }) => ({
      id, position, type: data.componentType, name: data.label, description: data.description ?? '',
      config: data.config, inputHandles: data.inputHandles ?? [], outputHandles: data.outputHandles ?? [],
    })),
    edges: edges.map(edge => {
      const { sourceHandle, targetHandle, condition, ...connection } = serializeWorkflowEdge(edge);
      return { ...connection, sourceHandle: sourceHandle ?? null, targetHandle: targetHandle ?? null, condition: condition ?? null };
    }),
  };
}

export async function createBoundWorkflow(
  metadata: WorkflowMetadata,
  baseline: RequirementsBaseline,
  name: string,
  nodes: Node[],
  edges: Edge[],
  signal: AbortSignal,
) {
  const expected = decodeRequirementsBaseline(baseline);
  // Older deployments ignore an unknown baseline field on POST. Check the
  // served create DTO before sending any request that could write a workflow.
  const specResponse = await fetch('/openapi.json', { signal, credentials: 'same-origin', cache: 'no-store' });
  const spec = specResponse.ok ? await specResponse.json() : undefined;
  const create = spec?.paths?.['/api/v1/workflows']?.post;
  const ref = create?.requestBody?.content?.['application/json']?.schema?.$ref;
  const schemaName = typeof ref === 'string' && /^#\/components\/schemas\/[^/]+$/.test(ref) ? ref.split('/').at(-1) : undefined;
  if (!schemaName || !Object.hasOwn(spec?.components?.schemas?.[schemaName]?.properties ?? {}, 'requirements_baseline')) {
    throw new Error('Authoritative baseline creation is unavailable on this server.');
  }
  const graph = editorGraph(name, nodes, edges);
  const { description, version, tags, configuration } = metadata;
  const fields = { description, version, tags, configuration };
  const matchesBaseline = (value: RequirementsBaseline | undefined) =>
    value?.baseline_id === expected.baseline_id && value?.baseline_digest === expected.baseline_digest;
  signal.throwIfAborted();
  const created = await request('/workflows', {
    method: 'POST', signal, headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ...graph, ...fields, requirements_baseline: expected }),
  });
  if (typeof created?.id !== 'string' || !created.id.trim() ||
      typeof created.active_revision_id !== 'string' || !created.active_revision_id.trim() || !matchesBaseline(created.requirements_baseline == null ? undefined : decodeRequirementsBaseline(created.requirements_baseline))) {
    throw new Error('The server did not confirm a new workflow. Check saved workflows before retrying.');
  }
  signal.throwIfAborted();
  const stored = await openSavedRevision(created.id, signal);
  const snapshot = stored.snapshot;
  if (stored.revision.workflow_revision_id !== created.active_revision_id ||
      !matchesBaseline(stored.projectedBaseline) ||
      stableJson(editorGraph(snapshot.name, snapshot.nodes, snapshot.edges)) !== stableJson(graph) ||
      Object.entries(fields).some(([key, value]) => value !== undefined &&
        stableJson(snapshot.metadata[key as keyof WorkflowMetadata]) !== stableJson(value))) {
    throw new Error('The created revision could not be verified. Check saved workflows before retrying.');
  }
  signal.throwIfAborted();
  return stored.revision;
}
export async function saveBoundRevision(
  revision: SavedRevision,
  baseline: RequirementsBaseline,
  name: string,
  nodes: Node[],
  edges: Edge[],
  signal: AbortSignal,
) {
  const expectedBaseline = decodeRequirementsBaseline(baseline);
  const graph = editorGraph(name, nodes, edges);
  const matchesBaseline = (value: RequirementsBaseline | undefined) =>
    value?.baseline_id === expectedBaseline.baseline_id && value?.baseline_digest === expectedBaseline.baseline_digest;
  const current = await openSavedRevision(revision.workflow_id, signal);
  if (!matchesBaseline(current.projectedBaseline)) {
    throw new Error('Authoritative baseline persistence is unavailable for this workflow.');
  }
  if (current.revision.workflow_revision_id !== revision.workflow_revision_id ||
      current.revision.graph_digest !== revision.graph_digest) {
    throw new Error('The saved revision changed. Reopen it before saving.');
  }
  signal.throwIfAborted();
  const updated = await request('/workflows/' + encodeURIComponent(revision.workflow_id), {
    method: 'PUT',
    signal,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ...graph, expected_active_revision_id: revision.workflow_revision_id }),
  });
  if (updated?.id !== revision.workflow_id || typeof updated.active_revision_id !== 'string' ||
      !updated.active_revision_id.trim() || updated.active_revision_id === revision.workflow_revision_id) {
    throw new Error('The server did not confirm a new saved revision. Reopen the workflow to check its state.');
  }
  signal.throwIfAborted();
  const stored = await openSavedRevision(revision.workflow_id, signal);
  const snapshot = stored.snapshot;
  if (stored.revision.workflow_revision_id !== updated.active_revision_id ||
      !matchesBaseline(stored.projectedBaseline) ||
      stableJson(snapshot.metadata) !== stableJson(current.snapshot.metadata) ||
      stableJson(editorGraph(snapshot.name, snapshot.nodes, snapshot.edges)) !== stableJson(graph)) {
    throw new Error('The saved revision could not be verified. Reopen the workflow to check its state.');
  }
  signal.throwIfAborted();
  return stored.revision;
}

export async function executeSavedRevision(intent: RunIntent, signal: AbortSignal) {
  const { revision, key, inputs } = intent;
  const workflowPath = '/workflows/' + encodeURIComponent(revision.workflow_id);
  const current = await request(workflowPath, { signal });
  if (current?.id !== revision.workflow_id || current.active_revision_id !== revision.workflow_revision_id) {
    throw new Error('The active saved revision changed. Reopen the workflow before running.');
  }
  if (signal.aborted) throw signal.reason;
  const response = await request(workflowPath + '/executions', {
    method: 'POST', signal,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ workflow_revision_id: revision.workflow_revision_id, idempotency_key: key, inputs }),
  });
  if (typeof response?.execution_id !== 'string' || !response.execution_id) throw new Error('The server did not return an execution identity.');
  if (response.receipt == null && response.status === 'RUNNING') return null;
  const receipt = response.receipt as TerminalReceipt;
  if (!receipt || receipt.execution_id !== response.execution_id ||
      receipt.workflow_id !== revision.workflow_id || receipt.workflow_revision_id !== revision.workflow_revision_id ||
      receipt.idempotency_key !== key || receipt.status !== response.status ||
      !['SUCCESS', 'FAILED', 'REJECTED', 'CANCELLED'].includes(receipt.status) ||
      !Array.isArray(receipt.node_logs) || !receipt.metrics || typeof receipt.metrics !== 'object') {
    throw new Error('The execution receipt does not match the requested workflow revision and run.');
  }
  return receipt;
}
