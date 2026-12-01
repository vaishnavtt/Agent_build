/**
 * Member 2 -> Member 3 Handoff Client & Ready-Gate Utilities (BRIEF-2-04).
 *
 * Pure TypeScript utilities enforcing:
 * 1. Exact input + clarification answer fingerprinting & stale-input invalidation.
 * 2. Strict `ready && is_valid` gating before workflow generation.
 * 3. Direct unmodified ExecutionPlanResponse DTO transport to Member 3's
 *    `POST /api/v1/workflows/generate` endpoint (never `/api/v1/workflows/plan`).
 * 4. Explicit error preservation with zero silent template fallbacks.
 */

import type { ExecutionPlanResponse } from '../types';

export type FetchLike = (input: string, init?: RequestInit) => Promise<Response>;

export function computeAnalysisFingerprint(
  description: string,
  clarificationAnswers: Record<string, string> = {}
): string {
  const normalizedDesc = description.trim();
  const normalizedAnswers: Record<string, string> = {};
  Object.keys(clarificationAnswers)
    .sort()
    .forEach((k) => {
      const val = (clarificationAnswers[k] || '').trim();
      if (val) {
        normalizedAnswers[k.trim()] = val;
      }
    });
  return JSON.stringify({ description: normalizedDesc, clarification_answers: normalizedAnswers });
}

export function isPlanReadyForGeneration(
  plan: ExecutionPlanResponse | null | undefined,
  currentFingerprint?: string,
  cachedFingerprint?: string | null
): boolean {
  if (!plan) return false;
  if (plan.status !== 'ready') return false;
  if (plan.plan_state && plan.plan_state !== 'ready') return false;
  if (plan.is_valid === false) return false;
  if (!Array.isArray(plan.tasks) || plan.tasks.length === 0) return false;
  if (currentFingerprint !== undefined && cachedFingerprint !== undefined && currentFingerprint !== cachedFingerprint) {
    return false;
  }
  return true;
}

export interface CanvasWorkflowGraph {
  name: string;
  description: string;
  nodes: Array<{
    id: string;
    type: string;
    position: { x: number; y: number };
    data: {
      label: string;
      componentType: string;
      description: string;
      status: 'ready';
      config: Record<string, any>;
      inputHandles?: string[];
      outputHandles?: string[];
    };
  }>;
  edges: Array<{
    id: string;
    source: string;
    target: string;
    sourceHandle?: string | null;
    targetHandle?: string | null;
    condition?: string | null;
    animated: boolean;
  }>;
}

/**
 * Adapts Member 3's WorkflowCreate or React Flow response into React Flow Studio nodes & edges.
 */
export function adaptMember3WorkflowToReactFlow(workflow: any): CanvasWorkflowGraph {
  if (!workflow || !Array.isArray(workflow.nodes) || workflow.nodes.length === 0) {
    throw new Error('Member 3 generator returned an empty workflow with no nodes.');
  }

  const rfNodes = workflow.nodes.map((n: any, idx: number) => {
    // Handles both canonical M3 nodes ({ id, type: 'LLM', name, config })
    // and React Flow nodes ({ id, type: 'customWorkflow', data: { label, componentType, config } })
    const isReactFlow = Boolean(n.data && n.data.componentType);
    const componentType = isReactFlow ? n.data.componentType : n.type;
    const label = isReactFlow ? n.data.label : (n.name || n.id || `Step ${idx + 1}`);
    const description = isReactFlow
      ? (n.data.description || `${componentType} component`)
      : (n.description || `${componentType} step`);
    const config = isReactFlow ? (n.data.config || {}) : (n.config || {});

    return {
      id: n.id,
      type: 'customWorkflow',
      position: n.position || { x: 80 + idx * 260, y: 150 },
      data: {
        label,
        componentType,
        description,
        status: 'ready' as const,
        config,
        inputHandles: n.inputHandles || n.data?.inputHandles,
        outputHandles: n.outputHandles || n.data?.outputHandles,
      },
    };
  });

  const rfEdges = (workflow.edges || []).map((e: any, idx: number) => ({
    id: e.id || `edge-${idx + 1}-${e.source}-${e.target}`,
    source: e.source,
    target: e.target,
    sourceHandle: e.sourceHandle ?? null,
    targetHandle: e.targetHandle ?? null,
    condition: e.condition ?? null,
    animated: e.animated !== undefined ? Boolean(e.animated) : true,
  }));

  return {
    name: workflow.name || 'Generated Agent Workflow',
    description: workflow.description || '',
    nodes: rfNodes,
    edges: rfEdges,
  };
}

/**
 * Posts exact unmodified Member 2 ExecutionPlanResponse DTO to Member 3's
 * `/api/v1/workflows/generate` route. Never calls legacy `/api/v1/workflows/plan`.
 * Never falls back to templates if generation fails.
 */
export async function submitPlanToMember3Generator(
  plan: ExecutionPlanResponse,
  fetchFn: FetchLike = fetch,
  baseUrl: string = ''
): Promise<CanvasWorkflowGraph> {
  if (!isPlanReadyForGeneration(plan)) {
    throw new Error(
      `Cannot generate workflow: plan status is '${plan?.status ?? 'missing'}' (is_valid=${String(plan?.is_valid)}).`
    );
  }

  const endpoint = `${baseUrl}/api/v1/workflows/generate`;
  const response = await fetchFn(endpoint, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    // Transmit exact unmodified Member 2 DTO preserving baseline_id, plan_id, steps, tasks, connections
    body: JSON.stringify(plan),
  });

  if (!response.ok) {
    const errBody = await response.json().catch(() => ({}));
    const detail = errBody.detail || `Workflow generator rejected plan with HTTP ${response.status}.`;
    throw new Error(detail);
  }

  const generatedWorkflow = await response.json();
  return adaptMember3WorkflowToReactFlow(generatedWorkflow);
}
