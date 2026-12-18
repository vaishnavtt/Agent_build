import { fetchWithApiSession } from './apiSession';
import type { Edge, Node } from '@xyflow/react';
import type { ComponentType } from '../types';

export type RequirementsBaseline = Readonly<{ baseline_id: string; baseline_digest: string }>;

export interface WorkflowMetadata {
  id?: string;
  description?: string | null;
  version?: string;
  tags?: string[];
  configuration?: Record<string, unknown>;
  requirements_baseline?: RequirementsBaseline;
}

const componentTypes = new Set<ComponentType>([
  'Input', 'LLM', 'Document Reader', 'Tool', 'Condition', 'Human Approval', 'Output',
]);

function object(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw new Error('The server returned an invalid workflow.');
  }
  return value as Record<string, unknown>;
}

function id(value: unknown): string {
  if (typeof value !== 'string' || !value.trim()) throw new Error('Invalid workflow identifier.');
  return value;
}

function optionalString(value: unknown): string | null | undefined {
  if (value == null || typeof value === 'string') return value;
  throw new Error('Invalid workflow metadata or connection field.');
}

function strings(value: unknown): string[] {
  if (!Array.isArray(value) || !value.every((item) => typeof item === 'string')) {
    throw new Error('Invalid workflow list field.');
  }
  return value;
}

export function decodeRequirementsBaseline(value: unknown): RequirementsBaseline {
  const { baseline_id, baseline_digest, ...extra } = object(value);
  if (Object.keys(extra).length || typeof baseline_id !== 'string' ||
      !/^bl-[0-9a-f]{16}$/.test(baseline_id) || typeof baseline_digest !== 'string' ||
      !/^[0-9a-f]{64}$/.test(baseline_digest)) {
    throw new Error('The server returned an invalid requirements baseline.');
  }
  return { baseline_id, baseline_digest };
}

export function decodeGeneratedWorkflow(value: unknown) {
  const workflow = object(value);
  const name = id(workflow.name);
  const metadata: WorkflowMetadata = {};
  if ('id' in workflow) metadata.id = id(workflow.id);
  if ('description' in workflow) metadata.description = optionalString(workflow.description);
  if ('version' in workflow) metadata.version = id(workflow.version);
  if ('tags' in workflow) metadata.tags = strings(workflow.tags);
  if ('configuration' in workflow) metadata.configuration = object(workflow.configuration);
  if ('requirements_baseline' in workflow) metadata.requirements_baseline = decodeRequirementsBaseline(workflow.requirements_baseline);
  if (!Array.isArray(workflow.nodes) || !workflow.nodes.length || !Array.isArray(workflow.edges)) {
    throw new Error('The server returned an incomplete workflow graph.');
  }

  const nodeIds = new Set<string>();
  const nodes: Node[] = workflow.nodes.map((entry) => {
    const node = object(entry);
    const nodeId = id(node.id);
    const componentType = node.type as ComponentType;
    const { x, y } = object(node.position);
    if (nodeIds.has(nodeId) || !componentTypes.has(componentType) ||
        typeof x !== 'number' || !Number.isFinite(x) || typeof y !== 'number' || !Number.isFinite(y)) {
      throw new Error('The server returned an invalid or duplicate workflow node.');
    }
    nodeIds.add(nodeId);
    return {
      id: nodeId, type: 'customWorkflow', position: { x, y },
      data: {
        label: id(node.name), componentType, description: optionalString(node.description) ?? '',
        status: 'ready', config: object(node.config),
        inputHandles: strings(node.inputHandles ?? []), outputHandles: strings(node.outputHandles ?? []),
      },
    };
  });

  const edgeIds = new Set<string>();
  const edges: Edge[] = workflow.edges.map((entry) => {
    const edge = object(entry);
    const edgeId = id(edge.id);
    const source = id(edge.source);
    const target = id(edge.target);
    if (edgeIds.has(edgeId) || !nodeIds.has(source) || !nodeIds.has(target)) {
      throw new Error('The server returned a duplicate or dangling workflow edge.');
    }
    edgeIds.add(edgeId);
    return {
      id: edgeId, source, target, animated: true, style: { stroke: '#B15F2C', strokeWidth: 2 },
      sourceHandle: optionalString(edge.sourceHandle), targetHandle: optionalString(edge.targetHandle),
      data: { condition: optionalString(edge.condition) },
    };
  });
  return { name, metadata, nodes, edges };
}

// Local history stores canvas nodes. Normalize the saved shape before using
// the same validation as generated graphs, and never restore execution status.
export function decodeLocalWorkflow(value: unknown) {
  const saved = object(value);
  if (!Array.isArray(saved.nodes) || !Array.isArray(saved.edges)) {
    throw new Error('Invalid stored workflow graph.');
  }
  return decodeGeneratedWorkflow({
    ...saved,
    name: saved.activeAgentName,
    nodes: saved.nodes.map((entry) => {
      const node = object(entry);
      const data = object(node.data);
      return {
        id: node.id, type: data.componentType, name: data.label, position: node.position,
        description: data.description, config: data.config,
        inputHandles: data.inputHandles, outputHandles: data.outputHandles,
      };
    }),
    edges: saved.edges.map((entry) => {
      const edge = object(entry);
      const edgeData = edge.data === undefined ? {} : object(edge.data);
      if ('condition' in edge && 'condition' in edgeData && edge.condition !== edgeData.condition) {
        throw new Error('Conflicting stored edge conditions.');
      }
      return { ...edge, condition: 'condition' in edge ? edge.condition : edgeData.condition };
    }),
  });
}

export function serializeWorkflowEdge(edge: Edge) {
  return {
    id: edge.id,
    source: edge.source,
    target: edge.target,
    sourceHandle: edge.sourceHandle,
    targetHandle: edge.targetHandle,
    condition: optionalString(edge.data?.condition),
  };
}

function errorDetails(body: unknown): string {
  if (!body || typeof body !== 'object') return '';
  const detail = (body as { detail?: unknown }).detail;
  if (typeof detail === 'string') return detail;
  const summary = detail && typeof detail === 'object' && !Array.isArray(detail)
    ? detail as { message?: unknown; errors?: unknown; clarification_count?: unknown }
    : {};
  const issues = Array.isArray(detail) ? detail : Array.isArray(summary.errors) ? summary.errors : [];
  return [
    typeof summary.message === 'string' ? summary.message : '',
    ...issues.map((issue) => {
      const loc = Array.isArray(issue?.loc) ? issue.loc.join('.') : '';
      return [loc, typeof issue?.msg === 'string' ? issue.msg : issue?.type].filter(Boolean).join(': ');
    }),
    typeof summary.clarification_count === 'number' && summary.clarification_count > 0
      ? `${summary.clarification_count} clarification question(s).` : '',
  ].filter(Boolean).join(' ');
}

export async function requestGeneratedWorkflow(baseUrl: string, plan: unknown, signal: AbortSignal) {
  const response = await fetchWithApiSession(`${baseUrl}/workflows/generate`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(plan),
    signal,
  });
  if (!response.ok) {
    const detail = errorDetails(await response.json().catch(() => undefined));
    if (response.status === 503) {
      throw new Error(detail || 'Authoritative baseline verification is unavailable.');
    }
    throw new Error(detail || `Workflow generation failed (HTTP ${response.status}).`);
  }
  const generated = decodeGeneratedWorkflow(await response.json());
  const submitted = object(plan);
  const reference = generated.metadata.requirements_baseline;
  if (!reference || reference.baseline_id !== submitted.baseline_id ||
      reference.baseline_digest !== submitted.baseline_digest) {
    throw new Error('The generated workflow does not preserve the official plan baseline.');
  }
  return generated;
}
