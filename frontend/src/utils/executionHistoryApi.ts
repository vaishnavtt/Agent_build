import { fetchWithApiSession } from './apiSession.ts';
import type { ExecutionRecord } from '../types';

type HistoryFailure = 'sign-in' | 'denied' | 'auth-unavailable' | 'unavailable' | 'unreachable' | 'failed';

export type ExecutionHistoryStatus = 'loading' | 'ready' | HistoryFailure;

type HistoryResult = { status: 'ready'; records: ExecutionRecord[] } | { status: HistoryFailure };

export const executionHistoryMessage: Record<ExecutionHistoryStatus, string> = {
  loading: 'Loading execution history…',
  ready: '',
  'sign-in': 'Sign in is required to view execution history.',
  denied: 'Access to execution history was denied.',
  'auth-unavailable': 'Authentication is unavailable. Execution history cannot be loaded.',
  unavailable: 'The protected execution history service is unavailable.',
  unreachable: 'The execution history service could not be reached.',
  failed: 'Execution history could not be loaded.',
};

const statusMap: Record<string, ExecutionRecord['status']> = {
  SUCCESS: 'completed',
  SUCCEEDED: 'completed',
  COMPLETED: 'completed',
  FAILED: 'failed',
  ERROR: 'failed',
  REJECTED: 'failed',
  CANCELLED: 'failed',
  CANCELED: 'failed',
  REPAIRED: 'repaired',
  PENDING: 'running',
  RUNNING: 'running',
  WAITING_FOR_APPROVAL: 'running',
};

export async function classifyExecutionReadError(response: Response): Promise<HistoryFailure> {
  if (response.status === 401) return 'sign-in';
  if (response.status === 403) return 'denied';
  if (response.status === 503) {
    const body = await response.json().catch(() => null);
    // Match the exact existing FastAPI auth response. Other 503s are generic.
    return body?.detail === 'Authentication service is not configured.' ? 'auth-unavailable' : 'unavailable';
  }
  return 'failed';

}

export async function readExecutionHistory(signal: AbortSignal): Promise<HistoryResult> {
  let response: Response;
  try {
    response = await fetchWithApiSession('/api/v1/executions?limit=20', { signal });
  } catch {
    return { status: 'unreachable' };
  }

  if (!response.ok) return { status: await classifyExecutionReadError(response) };

  try {
    const body: unknown = await response.json();
    if (!Array.isArray(body)) return { status: 'failed' };
    const records: ExecutionRecord[] = [];
    for (const item of body) {
      const id = item?.id ?? item?.execution_id;
      const status = typeof item?.status === 'string' ? statusMap[item.status.toUpperCase()] : undefined;
      if (typeof id !== 'string' || !id || typeof item.workflow_id !== 'string' || !status) {
        return { status: 'failed' };
      }
      const milliseconds = item.metrics?.total_duration_ms;
      records.push({
        id,
        agentId: item.workflow_id,
        revisionId: item.revision_id ?? item.workflow_revision_id,
        agentName: item.workflow_id,
        startedAt: typeof item.started_at === 'string' ? new Date(item.started_at).toLocaleString() : '—',
        duration: typeof milliseconds === 'number' ? `${(milliseconds / 1000).toFixed(2)}s` : '—',
        status,
        triggerType: 'Live Backend Execution (FastAPI)',
        steps: [],
        errorSnippet: item.error_message || undefined,
      });
    }
    return { status: 'ready', records };
  } catch {
    return { status: 'failed' };
  }
}
