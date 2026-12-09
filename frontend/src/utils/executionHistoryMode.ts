/**
 * M4-25 — demo/live history isolation (pure logic, no React).
 *
 * Invariants:
 *  1. Simulated records are NEVER visible while the backend is connected.
 *  2. A failed live history request must leave an honest (possibly empty)
 *     history — never the demo records left over from demo mode.
 *  3. Genuine server-fetched records are always preserved.
 */
import { ExecutionRecord } from '../types';
import { MOCK_EXECUTION_HISTORY } from '../data/mockData';

/** Ids of the seeded demo history entries. */
const MOCK_HISTORY_IDS = new Set(MOCK_EXECUTION_HISTORY.map((r) => r.id));

/**
 * A record is simulated when it was created by the in-browser demo runner
 * (`exec-demo-*`), carries a 'Simulated' trigger label, or is one of the
 * seeded mock-history entries.
 */
export const isSimulatedRecord = (
  r?: Pick<ExecutionRecord, 'id' | 'triggerType'> | null,
): boolean =>
  Boolean(
    r &&
      ((r.id || '').startsWith('exec-demo-') ||
        (r.triggerType || '').toLowerCase().includes('simulated') ||
        MOCK_HISTORY_IDS.has(r.id)),
  );

/**
 * Resolve the visible history for LIVE mode.
 *
 * @param current  the history currently in state (may contain demo leftovers)
 * @param fetched  server-fetched records, or `null` when the live history
 *                 request failed (HTTP error or network error)
 * @returns the history to display while connected: the fetched records when
 *          available, otherwise the genuine (non-simulated) subset of the
 *          current history — never simulated records.
 */
export const resolveHistoryForLiveMode = (
  current: ExecutionRecord[],
  fetched: ExecutionRecord[] | null,
): ExecutionRecord[] => {
  if (fetched !== null) {
    return fetched.filter((r) => !isSimulatedRecord(r));
  }
  return current.filter((r) => !isSimulatedRecord(r));
};
