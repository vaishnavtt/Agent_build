import React, { useEffect, useRef, useState } from 'react';
import { useWorkflow } from '../../context/WorkflowContext';
import { fetchWithApiSession } from '../../utils/apiSession';

type Draft = { test_case_id: string; name: string; category: string; status: string };
type Scenario = { scenario_id: string; name: string; category: string; status: string };
type Category = 'normal' | 'robustness' | 'edge';
const categories: Category[] = ['normal', 'robustness', 'edge'];
type Groups = Record<Category, Scenario[]>;

export function DraftTests() {
  const { activeRevision, nodes, edges } = useWorkflow();
  const [drafts, setDrafts] = useState<Draft[]>([]);
  const [scenarios, setScenarios] = useState<Groups | null>(null);
  const [message, setMessage] = useState('');
  const [isGenerating, setIsGenerating] = useState(false);
  const generation = useRef(0);
  const pending = useRef(false);
  useEffect(() => { generation.current++; pending.current = false; setIsGenerating(false); setDrafts([]); setScenarios(null); setMessage(''); }, [activeRevision, nodes, edges]);
  async function generate() {
    if (!activeRevision) { setMessage('Open an authorized saved revision first.'); return; }
    if (pending.current) return;
    const sequence = ++generation.current;
    pending.current = true; setIsGenerating(true);
    setDrafts([]); setScenarios(null); setMessage('Generating drafts…');
    try {
      const response = await fetchWithApiSession(`/api/v1/workflows/${activeRevision.workflow_id}/tests/generate`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ workflow_revision_id: activeRevision.workflow_revision_id }),
      });
      if (!response.ok) throw new Error(`Draft generation unavailable (${response.status}).`);
      const data = await response.json();
      if (generation.current !== sequence) return;
      const groups = data.scenarios_by_category;
      const validGroups = groups && typeof groups === 'object' && !Array.isArray(groups) &&
        Object.keys(groups).sort().join(',') === 'edge,normal,robustness' &&
        categories.every(category => Array.isArray(groups[category]) && groups[category].every((item: Scenario) =>
          item && typeof item.scenario_id === 'string' && item.scenario_id.trim() !== '' &&
          typeof item.name === 'string' && item.category === category && item.status === 'NOT_RUN'));
      const ids = validGroups ? categories.flatMap(category => groups[category].map((item: Scenario) => item.scenario_id)) : [];
      if (data.kind !== 'unregistered_drafts' || data.workflow_id !== activeRevision.workflow_id ||
          data.workflow_revision_id !== activeRevision.workflow_revision_id || !Array.isArray(data.test_cases) ||
          !data.test_cases.every((d: Draft) => d.status === 'NOT_RUN' && typeof d.test_case_id === 'string') ||
          !validGroups || new Set(ids).size !== ids.length) throw new Error('Invalid draft response.');
      setDrafts(data.test_cases); setScenarios(groups); setMessage('Unregistered drafts; not executed or verified.');
    } catch (error) { if (generation.current === sequence) setMessage(error instanceof Error ? error.message : 'Draft generation unavailable.'); }
    finally { if (generation.current === sequence) { pending.current = false; setIsGenerating(false); } }
  }
  return <section aria-label="Draft tests"><h3>Draft tests</h3>
    <p>Drafts are unregistered, not executed, and not verified. The saved workflow is checked structurally; saved acceptance criteria are not loaded for this draft.</p><button type="button" onClick={generate} disabled={isGenerating}>Generate Tests</button>
    <p role="status">{message}</p><ul>{drafts.map(d => <li key={d.test_case_id}>{d.name} — {d.category} — {d.status}</li>)}</ul>
    {scenarios && <section aria-label="Reliability scenario drafts"><h3>Reliability scenario drafts</h3>
      <p>Unregistered and unexecuted; every scenario is NOT_RUN.</p>
      {categories.map(category => <section key={category} aria-label={`${category} scenario drafts`}><h4>{category}</h4>
        <ul>{scenarios[category].map(item => <li key={item.scenario_id}>{item.name} — NOT_RUN</li>)}</ul>
      </section>)}
    </section>}
  </section>;
}
