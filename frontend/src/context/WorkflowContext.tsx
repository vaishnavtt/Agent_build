import { apiSessionCache, fetchWithApiSession, getApiSessionRevision, hasHostApiSession } from '../utils/apiSession';
import { canvasSignature, executeSavedRevision, openSavedRevision, createBoundWorkflow, reconcileBoundWorkflow, verifyPendingWorkflowCreate, type PendingWorkflowCreate, saveBoundRevision, parseExecutionInputs, stableJson, ProtectedWorkflowError, type RunIntent, type SavedRevision } from '../utils/authorizedExecution';
import React, { createContext, useContext, useState, useCallback, useEffect, useRef, useMemo } from 'react';
import {
  Node,
  Edge,
  useNodesState,
  useEdgesState,
  OnNodesChange,
  OnEdgesChange,
  OnConnect,
  addEdge,
  Connection,
} from '@xyflow/react';
import {
  PageView,
  ComponentType,
  TestCase,
  ValidationIssue,
  ExecutionRecord,
  ExecutionStep,
  AutoRepairState,
  RepairReport,
  AgentTemplate,
  AgentSummary,
  WorkflowNodeData,
  RequirementCoverageItem,
  ExecutionLogEntry,
} from '../types';
import {
  COMPONENT_DEFINITIONS,
  INITIAL_NODES,
  INITIAL_EDGES,
  INITIAL_REQUIREMENT_COVERAGE,
  SAMPLE_FAILURE_LOGS,
  SAMPLE_TEMPLATES,
  MOCK_TEST_CASES,
  MOCK_EXECUTION_HISTORY,
} from '../data/mockData';
import { isRepairScope, type RepairScope } from '../components/activity/repairApi';
import { classifyExecutionReadError, executionHistoryMessage, readExecutionHistory, type ExecutionHistoryStatus } from '../utils/executionHistoryApi';
import { isSimulatedRecord, resolveHistoryForLiveMode } from '../utils/executionHistoryMode';
import { decodeLocalWorkflow, requestGeneratedWorkflow, serializeWorkflowEdge, type WorkflowMetadata } from '../utils/workflowGeneration';

export interface ToastMessage {
  id: string;
  title: string;
  description: string;
  type: 'success' | 'error' | 'warning' | 'info';
}

interface ValidationMetrics {
  totalComponents: number;
  missingConfigsCount: number;
  invalidConnectionsCount: number;
  warningsCount: number;
  totalTests: number;
  passedTests: number;
  failedTests: number;
  structuralScore: number;
  configScore: number;
  connectionScore: number;
  coverageScore: number;
  overallReadiness: number;
}

interface ReliabilityLabState {
  totalScenarios: number;
  generatedScenarios: number;
  executedScenarios: number;
  blockedScenarios: number;
  notRunScenarios: number;
  passedScenarios: number;
  failedScenarios: number;
  score: number | null;
  scoreWithheldReason?: string | null;
  executionMode?: string;
  summary?: string;
  lifecycle: 'NOT_RUN' | 'RUNNING' | 'BLOCKED' | 'UNAVAILABLE' | 'COMPLETE' | 'STALE';
  snapshotKey: string;
  workflowId?: string;
  workflowRevisionId?: string;
  generatedScenarioIds?: string[];
}

interface RegressionState {
  status: 'unavailable' | 'ready';
  message: string;
}

type ActiveRevision = Pick<RepairScope, 'workflow_id' | 'workflow_revision_id'>;

interface ReliabilityScope {
  workflowId: string;
  workflowRevisionId: string;
  snapshotKey: string;
  view: number;
  operation: ReliabilityOperation;
  sequence: number;
}

type ReliabilityOperation = 'generation' | 'run' | 'regression';

type ReliabilityRequestSlot = {
  controller: AbortController | null;
  sequence: number;
};

interface WorkflowContextType {
  currentPage: PageView;
  setCurrentPage: (page: PageView) => void;
  activeAgentName: string;
  setActiveAgentName: (name: string) => void;
  activePrompt: string;
  setActivePrompt: (prompt: string) => void;
  backendStatus: 'connected' | 'demo' | 'checking';
  checkBackendHealth: () => Promise<void>;
  nodes: Node[];
  edges: Edge[];
  selectedNode: Node | null;
  setSelectedNode: (node: Node | null) => void;
  selectedEdge: Edge | null;
  setSelectedEdge: (edge: Edge | null) => void;
  onNodesChange: OnNodesChange;
  onEdgesChange: OnEdgesChange;
  onConnect: OnConnect;
  disconnectEdge: (edgeId: string) => void;
  addNode: (type: ComponentType, position?: { x: number; y: number }) => void;
  updateNodeConfig: (nodeId: string, label: string, config: Record<string, any>) => void;
  deleteNode: (nodeId: string) => void;
  duplicateNode: (nodeId: string) => void;
  canUndo: boolean;
  canRedo: boolean;
  undo: () => void;
  redo: () => void;
  resetWorkflow: () => void;
  saveWorkflow: () => void;
  saveEditorWorkflow: () => Promise<void>;
  reloadLocalWorkflow: () => void;
  loadTemplate: (template: AgentTemplate) => void;
  loadAgent: (agent: AgentSummary, revision?: ActiveRevision) => void;
  generateAgentFromPrompt: (prompt: string) => Promise<void>;
  generateFromOfficialPlan: (plan: unknown) => Promise<void>;
  isGenerating: boolean;
  generationStep: number;
  testCases: TestCase[];
  generateRequirementTests: () => void;
  runTestCases: () => Promise<void>;
  isTesting: boolean;
  reliabilityLab: ReliabilityLabState | null;
  isReliabilityGenerating: boolean;
  generateReliabilityScenarios: () => Promise<void>;
  isReliabilityRunning: boolean;
  runReliabilityLab: () => Promise<void>;
  regressionState: RegressionState | null;
  checkRegressionAvailability: () => Promise<void>;
  validationIssues: ValidationIssue[];
  requirementCoverage: RequirementCoverageItem[];
  validationMetrics: ValidationMetrics;
  runValidation: () => void;
  isValidating: boolean;
  executionHistory: ExecutionRecord[];
  currentExecution: ExecutionRecord | null;
  executionError: string | null;
  activeRevision: ActiveRevision | null;
  failedExecution?: RepairScope;
  refreshExecutionHistory: () => Promise<void>;
  executionHistoryStatus: ExecutionHistoryStatus;
  reloadCurrentExecution: () => Promise<void>;
  runAgentExecution: (demoOnly?: boolean) => Promise<void>;
  openAuthorizedWorkflow: (workflowId: string) => Promise<void>;
  runAuthorizedWorkflow: (input: string, retry?: boolean) => Promise<void>;
  canRunSavedRevision: boolean;
  authorizedInputs: string;
  setAuthorizedInputs: (value: string) => void;
  isExecuting: boolean;
  approveCurrentExecution?: (comment?: string) => Promise<void>;
  rejectCurrentExecution?: (comment?: string) => Promise<void>;
  repairState: AutoRepairState;
  repairReport: RepairReport | null;
  triggerFailureScenario: () => void;
  executeAutoRepair: () => Promise<void>;
  toasts: ToastMessage[];
  showToast: (title: string, description: string, type?: 'success' | 'error' | 'warning' | 'info') => void;
  dismissToast: (id: string) => void;
  sidebarOpen: boolean;
  setSidebarOpen: (open: boolean) => void;
  isHelpOpen: boolean;
  setIsHelpOpen: (open: boolean) => void;
}

const WorkflowContext = createContext<WorkflowContextType | undefined>(undefined);

const INITIAL_REPAIR_STATE: AutoRepairState = {
  isActive: false,
  attemptCount: 0,
  stage: 'idle',
  problemFound: '',
  whyItHappened: '',
  logEvidence: [],
  suggestedFix: '',
  appliedCorrections: [],
};

const isServerExecutionId = (id?: string | null): boolean =>
  Boolean(
    id &&
      !id.startsWith('exec-demo-') &&
      !id.startsWith('exec-err-') &&
      !isSimulatedRecord({ id, triggerType: '' })
  );

const mapNodeLogsToSteps = (logs: any[]): ExecutionStep[] =>
  (logs || []).map((log: any, idx: number) => ({
    id: `step-${log.node_id}`,
    stepNumber: idx + 1,
    componentName: log.node_name || log.node_id,
    componentType: (log.node_type || 'Unknown') as any,
    activity:
      log.status === 'SUCCESS'
        ? `Completed ${log.node_name} in ${log.duration_ms}ms`
        : log.status === 'WAITING_FOR_APPROVAL'
        ? `Paused: Sign-off required on ${log.node_name}`
        : log.status === 'SKIPPED'
        ? `Skipped branch step ${log.node_name}`
        : `Error: ${log.error_message || 'Step failed'}`,
    status:
      log.status === 'SUCCESS'
        ? 'completed'
        : log.status === 'WAITING_FOR_APPROVAL'
        ? 'waiting'
        : log.status === 'SKIPPED'
        ? 'skipped'
        : 'failed',
    timestamp: log.start_time ? new Date(log.start_time).toLocaleTimeString() : new Date().toLocaleTimeString(),
    duration: `${log.duration_ms || 0}ms`,
    details: log.output_summary ? JSON.stringify(log.output_summary) : undefined,
  }));

export const WorkflowProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [currentPage, setCurrentPage] = useState<PageView>('dashboard');
  const [activeAgentName, setActiveAgentName] = useState<string>('Resume Evaluation Agent');
  const [activePrompt, setActivePrompt] = useState<string>(
    'Create an AI agent that reads uploaded PDF resumes, extracts candidate skills, compares them with a job description, evaluates candidate suitability and generates a final evaluation report.'
  );

  // Backend Connection Mode
  const [backendStatus, setBackendStatus] = useState<'connected' | 'demo' | 'checking'>('demo');
  const backendStatusRef = useRef<'connected' | 'demo' | 'checking'>(backendStatus);
  backendStatusRef.current = backendStatus;

  // React Flow Nodes & Edges
  const [nodes, setNodes, onNodesChange] = useNodesState<Node>(INITIAL_NODES);
  const [edges, setEdges, onEdgesChange] = useEdgesState<Edge>(INITIAL_EDGES);
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>('node-3');
  const [selectedEdgeId, setSelectedEdgeId] = useState<string | null>(null);

  const [isGenerating, setIsGenerating] = useState(false);
  const [generationStep, setGenerationStep] = useState(0);
  const generationRequest = useRef<AbortController | null>(null);
  const workflowMetadata = useRef<WorkflowMetadata>({});
  const cancelGeneration = useCallback(() => {
    const request = generationRequest.current;
    generationRequest.current = null;
    request?.abort();
    setIsGenerating(false);
    setGenerationStep(0);
  }, []);

  useEffect(() => () => {
    const request = generationRequest.current;
    generationRequest.current = null;
    request?.abort();
  }, []);

  // Undo / Redo History Stack
  const historyRef = useRef<{ nodes: Node[]; edges: Edge[]; metadata: WorkflowMetadata; name: string; prompt: string }[]>([
    { nodes: INITIAL_NODES, edges: INITIAL_EDGES, metadata: {}, name: activeAgentName, prompt: activePrompt },
  ]);
  const historyIndexRef = useRef<number>(0);
  const [canUndo, setCanUndo] = useState<boolean>(false);
  const [canRedo, setCanRedo] = useState<boolean>(false);

  const pushHistory = useCallback((newNodes: Node[], newEdges: Edge[], name = activeAgentName, prompt = activePrompt) => {
    const nextHistory = historyRef.current.slice(0, historyIndexRef.current + 1);
    nextHistory.push({ nodes: newNodes, edges: newEdges, metadata: workflowMetadata.current, name, prompt });
    if (nextHistory.length > 30) {
      nextHistory.shift();
    }
    historyRef.current = nextHistory;
    historyIndexRef.current = nextHistory.length - 1;
    setCanUndo(historyIndexRef.current > 0);
    setCanRedo(false);
  }, [activeAgentName, activePrompt]);

  // Sidebar & Modal states
  const [sidebarOpen, setSidebarOpen] = useState<boolean>(false);
  const [isHelpOpen, setIsHelpOpen] = useState<boolean>(false);

  // AI Prompt Generation State


  // Validation, Requirement Coverage & Testing
  const [validationIssues, setValidationIssues] = useState<ValidationIssue[]>([]);
  const [requirementCoverage, setRequirementCoverage] = useState<RequirementCoverageItem[]>(INITIAL_REQUIREMENT_COVERAGE);
  const [isValidating, setIsValidating] = useState<boolean>(false);
  const [testCases, setTestCases] = useState<TestCase[]>(MOCK_TEST_CASES);
  const [isTesting, setIsTesting] = useState<boolean>(false);
  const [reliabilityLab, setReliabilityLab] = useState<ReliabilityLabState | null>(null);
  const [isReliabilityGenerating, setIsReliabilityGenerating] = useState(false);
  const [isReliabilityRunning, setIsReliabilityRunning] = useState(false);
  const [regressionState, setRegressionState] = useState<RegressionState | null>(null);

  // Execution & Self-Repair
  // M4-25: NO seeded mock history in live mode.  History starts empty;
  // mock history is injected ONLY when the backend is unreachable (demo
  // mode), and real history is fetched from the API when connected.
  const [executionHistory, setExecutionHistory] = useState<ExecutionRecord[]>([]);
  const [executionHistoryStatus, setExecutionHistoryStatus] = useState<ExecutionHistoryStatus>('loading');
  const historyRequest = useRef<AbortController | null>(null);
  const historyAccessEpoch = useRef(0);

  useEffect(() => () => historyRequest.current?.abort(), []);
  const [currentExecution, setCurrentExecution] = useState<ExecutionRecord | null>(null);
  const currentExecutionIdRef = useRef<string | null>(null);
  currentExecutionIdRef.current = currentExecution?.id ?? null;
  const runSeqRef = useRef<number>(0);
  const workflowView = useRef(0);
  const reliabilityRequestsRef = useRef<Record<ReliabilityOperation, ReliabilityRequestSlot>>({
    generation: { controller: null, sequence: 0 },
    run: { controller: null, sequence: 0 },
    regression: { controller: null, sequence: 0 },
  });
  const [activeRevision, setActiveRevision] = useState<ActiveRevision | null>(null);
  const [authorizedInputs, setAuthorizedInputs] = useState('{}');
  const savedGraph = useRef<{ revision: SavedRevision; signature: string } | null>(null);
  const savedOpen = useRef<AbortController | null>(null);
  const savedWrite = useRef<AbortController | null>(null);
  const pendingCreate = useRef<{ attempt: PendingWorkflowCreate; signature: string; view: number; session: number } | null>(null);
  const savedRun = useRef<AbortController | null>(null);
  const lastIntent = useRef<RunIntent | null>(null);
  const currentSignature = canvasSignature(activeAgentName, nodes, edges);
  const canvas = useRef(currentSignature);
  canvas.current = currentSignature;
  const canRunSavedRevision = savedGraph.current?.signature === currentSignature;
  useEffect(() => () => { savedOpen.current?.abort(); savedRun.current?.abort(); savedWrite.current?.abort(); }, []);

  const activeRunSeqRef = useRef<number | null>(null);
  const [executionError, setExecutionError] = useState<string | null>(null);
  const [isExecuting, setIsExecuting] = useState<boolean>(false);

  const [repairState, setRepairState] = useState<AutoRepairState>(INITIAL_REPAIR_STATE);

  const [repairReport, setRepairReport] = useState<RepairReport | null>(null);

  // Toasts
  const [toasts, setToasts] = useState<ToastMessage[]>([]);

  const showToast = useCallback((title: string, description: string, type: 'success' | 'error' | 'warning' | 'info' = 'info') => {
    const id = Math.random().toString(36).substring(2, 9);
    setToasts((prev) => [...prev, { id, title, description, type }]);
    setTimeout(() => {
      setToasts((prev) => prev.filter((t) => t.id !== id));
    }, 4500);
  }, []);

  const dismissToast = useCallback((id: string) => {
    setToasts((prev) => prev.filter((t) => t.id !== id));
  }, []);

  const unavailableReliability = useCallback((snapshotKey: string, reason: string): ReliabilityLabState => ({
    totalScenarios: 0,
    generatedScenarios: 0,
    executedScenarios: 0,
    blockedScenarios: 0,
    notRunScenarios: 0,
    passedScenarios: 0,
    failedScenarios: 0,
    score: null,
    scoreWithheldReason: reason,
    executionMode: 'unavailable',
    summary: 'No trusted execution evidence is available.',
    lifecycle: 'UNAVAILABLE',
    snapshotKey,
  }), []);

  const cancelReliabilityRequest = useCallback((operation: ReliabilityOperation) => {
    const slot = reliabilityRequestsRef.current[operation];
    slot.sequence += 1;
    slot.controller?.abort();
    slot.controller = null;
    if (operation === 'generation') setIsReliabilityGenerating(false);
    if (operation === 'run') setIsReliabilityRunning(false);
  }, []);

  const cancelAllReliabilityRequests = useCallback(() => {
    (Object.keys(reliabilityRequestsRef.current) as ReliabilityOperation[]).forEach(cancelReliabilityRequest);
  }, [cancelReliabilityRequest]);

  const clearProtectedReliability = useCallback((scope?: ReliabilityScope, status?: number) => {
    cancelAllReliabilityRequests();
    setReliabilityLab(scope ? unavailableReliability(
      scope.snapshotKey,
      status === 401 ? 'Sign in is required to verify reliability.' : 'Access to reliability evidence was denied.',
    ) : null);
    setRegressionState(null);
  }, [cancelAllReliabilityRequests, unavailableReliability]);

  const refreshExecutionHistory = useCallback(async () => {
    if (backendStatusRef.current !== 'connected') return;
    historyRequest.current?.abort();
    const request = new AbortController();
    historyRequest.current = request;
    const view = workflowView.current;
    setExecutionHistoryStatus('loading');

    const result = await readExecutionHistory(request.signal);
    if (request.signal.aborted || historyRequest.current !== request ||
        workflowView.current !== view || backendStatusRef.current !== 'connected') return;

    setExecutionHistoryStatus(result.status);
    if (result.status === 'ready') {
      setExecutionHistory(result.records);
    } else if (result.status === 'sign-in' || result.status === 'denied' || result.status === 'auth-unavailable') {
      historyAccessEpoch.current += 1;
      clearProtectedReliability();
      if (savedGraph.current) {
        savedGraph.current = null;
        lastIntent.current = null;
        savedRun.current?.abort();
        savedRun.current = null;
        setIsExecuting(false);
      }
      currentExecutionIdRef.current = null;
      apiSessionCache.removeItem('agentforge_last_exec');
      setExecutionHistory([]);
      setCurrentExecution(null);
    }
  }, [clearProtectedReliability]);

  // M4-26: reload the CURRENT execution by its exact server-issued run ID
  // after a page reload.  The last run ID is persisted in localStorage by the
  // live execution path; this re-fetches the authoritative status and node
  // logs so the monitor reflects server state, not stale browser state.
  const reloadCurrentExecution = useCallback(async () => {
    if (backendStatusRef.current !== 'connected') return;
    const execId = apiSessionCache.getItem('agentforge_last_exec');
    if (!execId || !isServerExecutionId(execId)) return;
    const startExecutionId = currentExecutionIdRef.current;
    const accessEpoch = historyAccessEpoch.current;
    const view = workflowView.current;
    try {
      let res: Response;
      try {
        res = await fetchWithApiSession(`/api/v1/executions/${execId}`);
      } catch (error) {
        if (hasHostApiSession() || (error instanceof Error && error.name === 'AbortError')) throw error;
        res = await fetch(`http://localhost:8000/api/v1/executions/${execId}`);
      }
      if (!res.ok) {
        const failure = await classifyExecutionReadError(res);
        if (workflowView.current !== view || accessEpoch !== historyAccessEpoch.current ||
            apiSessionCache.getItem('agentforge_last_exec') !== execId) return;
        if (failure === 'sign-in' || failure === 'denied' || failure === 'auth-unavailable') {
          apiSessionCache.removeItem('agentforge_last_exec');
          setCurrentExecution(current => current?.id === execId ? null : current);
          setExecutionError(executionHistoryMessage[failure].replace('execution history', 'this execution'));
        }
        return;
      }
      const item = await res.json();

      if (
        backendStatusRef.current !== 'connected' ||
        workflowView.current !== view || apiSessionCache.getItem('agentforge_last_exec') !== execId ||
        (currentExecutionIdRef.current !== null &&
          currentExecutionIdRef.current !== execId &&
          currentExecutionIdRef.current !== startExecutionId)
      ) {
        return;
      }

      let logs: any[] = Array.isArray(item.node_logs) ? item.node_logs : [];
      if (!Array.isArray(item.node_logs)) {
        try {
          let lres: Response;
          try {
            lres = await fetchWithApiSession(`/api/v1/executions/${execId}/logs`);
          } catch (error) {
            if (hasHostApiSession() || (error instanceof Error && error.name === 'AbortError')) throw error;
            lres = await fetch(`http://localhost:8000/api/v1/executions/${execId}/logs`);
          }
          if (lres.ok) logs = await lres.json();
        } catch {
          // Legacy responses might not have a separate logs endpoint.
        }
      }

      if (
        backendStatusRef.current !== 'connected' ||
        workflowView.current !== view || apiSessionCache.getItem('agentforge_last_exec') !== execId ||
        (currentExecutionIdRef.current !== null &&
          currentExecutionIdRef.current !== execId &&
          currentExecutionIdRef.current !== startExecutionId)
      ) {
        return;
      }

      const steps: ExecutionStep[] = mapNodeLogsToSteps(logs);

      const statusMap: Record<string, ExecutionRecord['status']> = {
        SUCCESS: 'completed',
        FAILED: 'failed',
        REJECTED: 'failed',
        CANCELLED: 'failed',
        PENDING: 'running',
        RUNNING: 'running',
        WAITING_FOR_APPROVAL: 'running',
      };
      const m = item.metrics || {};
      const nextExec: ExecutionRecord = {
        id: item.id ?? item.execution_id,
        revisionId: item.revision_id ?? item.workflow_revision_id,
        output: item.is_trusted === true ? item.output_result : undefined,
        metrics: item.is_trusted === true ? item.metrics : undefined,
        errorCode: item.is_trusted === true ? item.error_code : undefined,
        agentId: item.workflow_id,
        agentName: item.workflow_id,
        startedAt: item.started_at ? new Date(item.started_at).toLocaleString() : 'â€”',
        duration: `${((m.total_duration_ms || 0) / 1000).toFixed(2)}s`,
        status: statusMap[item.status] || 'running',
        triggerType: 'Live Backend Execution (FastAPI)',
        steps,
        errorSnippet: item.error_message || undefined,
      };
      setExecutionError(null);
      setCurrentExecution((prev) => {
        if (backendStatusRef.current !== 'connected' || accessEpoch !== historyAccessEpoch.current) return prev;
        if (prev && prev.id !== execId && prev.id !== startExecutionId) return prev;
        return nextExec;
      });
    } catch {
      // Network failure: keep current state; never substitute demo (M4-25).
    }
  }, []);

  // Backend Health Ping Check
  const checkBackendHealth = useCallback(async () => {
    const previousStatus = backendStatusRef.current;
    historyRequest.current?.abort();
    backendStatusRef.current = 'checking';
    setBackendStatus('checking');
    try {
      let res: Response;
      try {
        res = await fetch('/api/v1/health');
      } catch {
        res = await fetch('http://localhost:8000/api/v1/health');
      }
      if (res.ok) {
        const data = await res.json();
        if (data.status === 'ok') {
          if (previousStatus !== 'connected') {
            runSeqRef.current += 1;
            activeRunSeqRef.current = null;
            setIsExecuting(false);
          }
          backendStatusRef.current = 'connected';
          setBackendStatus('connected');
          // M4-25: Purge simulated demo records immediately on transition to connected
          // so no render frame can display demo history while live fetch is in flight.
          setExecutionHistory((h) => resolveHistoryForLiveMode(h, null));
          setCurrentExecution((c) => (c && isSimulatedRecord(c) ? null : c));
          setRepairState(INITIAL_REPAIR_STATE);
          setRepairReport(null);
          setExecutionError(null);
          showToast('Backend Connected', 'FastAPI backend and SQLite database online.', 'success');
          await refreshExecutionHistory(); // M4-26: real history on connect
          return;
        }
      }
      if (previousStatus !== 'demo') {
        runSeqRef.current += 1;
        activeRunSeqRef.current = null;
        setIsExecuting(false);
      }
      backendStatusRef.current = 'demo';
      setBackendStatus('demo');
      // M4-25: mock history ONLY in explicitly-labeled demo mode, and only
      // when no real records exist yet.
      setExecutionHistory((h) => (h.length === 0 ? MOCK_EXECUTION_HISTORY : h));
      setCurrentExecution((c) => c ?? MOCK_EXECUTION_HISTORY[0]);
    } catch {
      if (previousStatus !== 'demo') {
        runSeqRef.current += 1;
        activeRunSeqRef.current = null;
        setIsExecuting(false);
      }
      backendStatusRef.current = 'demo';
      setBackendStatus('demo');
      setExecutionHistory((h) => (h.length === 0 ? MOCK_EXECUTION_HISTORY : h));
      setCurrentExecution((c) => c ?? MOCK_EXECUTION_HISTORY[0]);
    }
  }, [showToast, refreshExecutionHistory]);

  useEffect(() => {
    if (backendStatus === 'connected') {
      setExecutionHistory((h) => {
        const liveOnly = resolveHistoryForLiveMode(h, null);
        return liveOnly.length === h.length ? h : liveOnly;
      });
      setCurrentExecution((c) => (c && isSimulatedRecord(c) ? null : c));
      setRepairState(INITIAL_REPAIR_STATE);
      setRepairReport(null);
    }
  }, [backendStatus]);

  useEffect(() => {
    checkBackendHealth();
  }, [checkBackendHealth]);

  // React Flow Handlers
  const onConnect: OnConnect = useCallback(
    (connection: Connection) => {
      setEdges((eds) => {
        const updated = addEdge({ ...connection, animated: true }, eds);
        pushHistory(nodes, updated);
        return updated;
      });
      showToast('Connection Created', 'Linked output handle to input handle.', 'info');
    },
    [nodes, setEdges, pushHistory, showToast]
  );

  const disconnectEdge = useCallback(
    (edgeId: string) => {
      setEdges((eds) => {
        const updated = eds.filter((e) => e.id !== edgeId);
        pushHistory(nodes, updated);
        return updated;
      });
      if (selectedEdgeId === edgeId) {
        setSelectedEdgeId(null);
      }
      showToast('Connection Removed', 'Workflow edge was disconnected.', 'info');
    },
    [nodes, selectedEdgeId, setEdges, pushHistory, showToast]
  );

  const selectedNode = nodes.find((n) => n.id === selectedNodeId) || null;
  const selectedEdge = edges.find((e) => e.id === selectedEdgeId) || null;

  const setSelectedNode = useCallback((node: Node | null) => {
    setSelectedNodeId(node ? node.id : null);
    if (node) setSelectedEdgeId(null);
  }, []);

  const setSelectedEdge = useCallback((edge: Edge | null) => {
    setSelectedEdgeId(edge ? edge.id : null);
    if (edge) setSelectedNodeId(null);
  }, []);

  const updateNodeConfig = useCallback((nodeId: string, label: string, config: Record<string, any>) => {
    setNodes((nds) => {
      const updated = nds.map((node) => {
        if (node.id === nodeId) {
          const oldData = node.data as unknown as WorkflowNodeData;
          return {
            ...node,
            data: {
              ...oldData,
              label,
              config: { ...(oldData.config || {}), ...config },
              status: 'ready' as const,
              errorMessage: undefined,
            },
          };
        }
        return node;
      });
      pushHistory(updated, edges);
      return updated;
    });
    showToast('Component Settings Saved', `Updated configuration for "${label}"`, 'success');
  }, [edges, setNodes, pushHistory, showToast]);

  const reliabilitySnapshotKey = useCallback(() => JSON.stringify({
    nodes: nodes.map((node) => ({ id: node.id, type: node.type, data: node.data })),
    edges: edges.map((edge) => ({ id: edge.id, source: edge.source, target: edge.target, sourceHandle: edge.sourceHandle, targetHandle: edge.targetHandle })),
  }), [nodes, edges]);

  const beginReliabilityRequest = useCallback((operation: ReliabilityOperation) => {
    const slot = reliabilityRequestsRef.current[operation];
    slot.controller?.abort();
    const controller = new AbortController();
    slot.controller = controller;
    return { controller, sequence: ++slot.sequence };
  }, []);

  const currentReliabilityScope = useCallback((operation: ReliabilityOperation, sequence: number): ReliabilityScope | null => {
    if (!activeRevision?.workflow_id || !activeRevision.workflow_revision_id) return null;
    return {
      workflowId: activeRevision.workflow_id,
      workflowRevisionId: activeRevision.workflow_revision_id,
      snapshotKey: reliabilitySnapshotKey(),
      view: workflowView.current,
      operation,
      sequence,
    };
  }, [activeRevision, reliabilitySnapshotKey]);

  const isCurrentReliabilityScope = useCallback((scope: ReliabilityScope) => (
    reliabilityRequestsRef.current[scope.operation].sequence === scope.sequence &&
    workflowView.current === scope.view &&
    reliabilitySnapshotKey() === scope.snapshotKey &&
    activeRevision?.workflow_id === scope.workflowId &&
    activeRevision?.workflow_revision_id === scope.workflowRevisionId
  ), [activeRevision, reliabilitySnapshotKey]);

  const reliabilityUnavailableReason = 'Save or open an authorized immutable workflow revision before requesting Reliability Lab evidence.';

  const numericCount = (value: unknown) => typeof value === 'number' && Number.isInteger(value) && value >= 0 ? value : null;

  const validateReliabilityReport = useCallback((report: any, scope: ReliabilityScope, generatedScenarioIds: string[]) => {
    if (!report || report.workflow_id !== scope.workflowId || report.workflow_snapshot_id !== scope.workflowRevisionId) {
      return 'The reliability report does not match the active immutable workflow revision.';
    }
    if (report.execution_mode !== 'member4_engine') {
      return 'The reliability report has no trusted Member 4 execution evidence.';
    }
    const total = numericCount(report.total_scenarios);
    const executed = numericCount(report.executed_scenarios);
    const notRun = numericCount(report.not_run_scenarios);
    const blocked = numericCount(report.blocked_scenarios);
    const passed = numericCount(report.passed_scenarios);
    const failed = numericCount(report.failed_scenarios);
    if ([total, executed, notRun, blocked, passed, failed].some((value) => value === null)) {
      return 'The reliability report has invalid scenario counts.';
    }
    const countedTotal = total as number;
    const countedExecuted = executed as number;
    const countedNotRun = notRun as number;
    const countedBlocked = blocked as number;
    const countedPassed = passed as number;
    const countedFailed = failed as number;
    if (countedTotal !== countedExecuted + countedNotRun + countedBlocked || countedExecuted !== countedPassed + countedFailed || countedExecuted === 0) {
      return 'The reliability report has incomplete or inconsistent execution coverage.';
    }
    if (!Array.isArray(report.scenario_results) || report.scenario_results.length !== executed) {
      return 'The reliability report does not include one terminal result for every executed scenario.';
    }
    const receivedIds = new Set<string>();
    let verifiedPasses = 0;
    for (const result of report.scenario_results) {
      if (!result || typeof result.scenario_id !== 'string' || receivedIds.has(result.scenario_id)) {
        return 'The reliability report contains missing or duplicate scenario identities.';
      }
      receivedIds.add(result.scenario_id);
      if (!generatedScenarioIds.includes(result.scenario_id)) {
        return 'The reliability report contains a scenario outside the generated definition set.';
      }
      const terminal = result.status === 'PASSED' || result.status === 'FAILED';
      if (!terminal || typeof result.passed !== 'boolean' || result.passed !== (result.status === 'PASSED')) {
        return 'The reliability report contains non-terminal or inconsistent assertion outcomes.';
      }
      if (typeof result.execution_id !== 'string' || !result.execution_id || typeof result.duration_ms !== 'number' || !Number.isFinite(result.duration_ms) || result.duration_ms < 0) {
        return 'The reliability report is missing trusted execution receipt evidence.';
      }
      if (!Array.isArray(result.typed_assertions) || !Array.isArray(result.assertion_results) ||
          result.typed_assertions.length === 0 || result.assertion_results.length !== result.typed_assertions.length) {
        return 'The reliability report has incomplete assertion coverage.';
      }
      if (result.assertion_results.some((assertion: any) => typeof assertion?.passed !== 'boolean')) {
        return 'The reliability report contains incomplete assertion outcomes.';
      }
      if (result.passed) verifiedPasses += 1;
      if (result.status === 'PASSED' && result.assertion_results.some((assertion: any) => assertion?.passed !== true)) {
        return 'A passed scenario contains a failed or missing assertion.';
      }
      if (result.status === 'FAILED' && !result.assertion_results.some((assertion: any) => assertion?.passed === false)) {
        return 'A failed scenario does not contain a failed assertion.';
      }
    }
    if (verifiedPasses !== countedPassed || receivedIds.size - verifiedPasses !== countedFailed) {
      return 'Invalid reliability evidence: scenario totals contradict the assertion outcomes.';
    }
    if (generatedScenarioIds.length !== total) {
      return 'The generated scenario definition set does not match the reported total.';
    }
    if (typeof report.reliability_score === 'number' && (
      !Number.isFinite(report.reliability_score) || report.reliability_score < 0 || report.reliability_score > 100 ||
      report.score_breakdown?.is_complete !== true || Boolean(report.score_withheld_reason) || blocked !== 0 || notRun !== 0
    )) {
      return 'The reliability score is invalid because execution evidence is incomplete.';
    }
    return null;
  }, []);

  useEffect(() => {
    const currentSnapshot = reliabilitySnapshotKey();
    if (reliabilityLab && reliabilityLab.snapshotKey !== currentSnapshot && reliabilityLab.lifecycle !== 'STALE') {
      cancelAllReliabilityRequests();
      setReliabilityLab((previous) => previous ? { ...previous, lifecycle: 'STALE', score: null, scoreWithheldReason: 'Workflow changed after this Reliability Lab request. Generate scenarios again before treating any result as current evidence.' } : previous);
    }
  }, [cancelAllReliabilityRequests, reliabilityLab, reliabilitySnapshotKey]);

  const generateReliabilityScenarios = useCallback(async () => {
    cancelReliabilityRequest('run');
    const { controller, sequence } = beginReliabilityRequest('generation');
    const scope = currentReliabilityScope('generation', sequence);
    if (!scope) {
      setReliabilityLab(unavailableReliability(reliabilitySnapshotKey(), reliabilityUnavailableReason));
      return;
    }
    setIsReliabilityGenerating(true);
    try {
      const response = await fetchWithApiSession(`/api/v1/workflows/${scope.workflowId}/reliability/scenarios`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ workflow_revision_id: scope.workflowRevisionId }),
        signal: controller.signal,
      });
      if (!isCurrentReliabilityScope(scope)) return;
      if (response.status === 401 || response.status === 403) {
        clearProtectedReliability(scope, response.status);
        return;
      }
      if (!response.ok) throw new Error(`Reliability scenario generation is unavailable (${response.status}).`);
      const scenarios = await response.json();
      if (!isCurrentReliabilityScope(scope)) return;
      if (scenarios?.workflow_id !== scope.workflowId || scenarios.workflow_revision_id !== scope.workflowRevisionId) {
        throw new Error('Scenario definitions do not match the active immutable workflow revision.');
      }
      if (scenarios.kind === 'registered_scenarios') {
        const groups = scenarios.scenarios_by_category;
        const validText = (v: unknown) => typeof v === 'string' && v.trim().length > 0 && v === v.trim();
        const validDigest = (v: unknown) => typeof v === 'string' && v.length === 64 && /^[0-9a-f]{64}$/.test(v);
        if (!Number.isInteger(scenarios.total_scenarios) || !validText(scenarios.baseline_id) || !validDigest(scenarios.baseline_digest) ||
            scenarios.validation_evidence !== null || !groups || typeof groups !== 'object' ||
            Object.keys(groups).sort().join(',') !== 'edge,normal,robustness' ||
            !Object.values(groups).every((group: any) => Array.isArray(group) && group.every((item: any) =>
              item && validText(item.scenario_id) && item.case_id === item.scenario_id && validText(item.definition_revision_id) &&
              validDigest(item.definition_digest) && validDigest(item.input_digest) &&
              item.status === 'NOT_RUN' && item.sample_input && typeof item.sample_input === 'object' &&
              !Array.isArray(item.sample_input) && Array.isArray(item.typed_assertions)))) {
          throw new Error('Registered scenario evidence is malformed or unavailable.');
        }
      } else if (scenarios.kind !== undefined) {
        throw new Error('Unknown scenario response contract.');
      }
      const total = Number(scenarios.total_scenarios || 0);
      const generatedScenarioIds = Object.values(scenarios.scenarios_by_category || {}).flat().map((scenario: any) => scenario?.scenario_id).filter((id: unknown): id is string => typeof id === 'string');
      if (!Number.isInteger(total) || total < 0 || (total === 0 && scenarios.kind !== 'registered_scenarios') || generatedScenarioIds.length !== total || new Set(generatedScenarioIds).size !== total) {
        throw new Error('Scenario generation did not return a complete, uniquely identified definition set.');
      }
      setReliabilityLab({ totalScenarios: total, generatedScenarios: total, executedScenarios: 0, blockedScenarios: 0, notRunScenarios: total, passedScenarios: 0, failedScenarios: 0, score: null, scoreWithheldReason: total === 0 ? 'No registered scenarios are available; verification is withheld.' : 'Scenarios are generated with NOT_RUN status. Execution requires a separate explicit request.', executionMode: 'unavailable', summary: 'Definitions generated; no execution observations are available.', lifecycle: 'NOT_RUN', snapshotKey: scope.snapshotKey, workflowId: scope.workflowId, workflowRevisionId: scope.workflowRevisionId, generatedScenarioIds });
    } catch (error) {
      const message = error instanceof Error ? error.message : 'Reliability scenario generation is unavailable.';
      if (isCurrentReliabilityScope(scope) && error instanceof Error && error.name !== 'AbortError') setReliabilityLab(unavailableReliability(scope.snapshotKey, message));
    } finally { if (isCurrentReliabilityScope(scope)) setIsReliabilityGenerating(false); }
  }, [beginReliabilityRequest, cancelReliabilityRequest, clearProtectedReliability, currentReliabilityScope, isCurrentReliabilityScope, reliabilitySnapshotKey, unavailableReliability]);

  const runReliabilityLab = useCallback(async () => {
    cancelReliabilityRequest('generation');
    const { controller, sequence } = beginReliabilityRequest('run');
    const scope = currentReliabilityScope('run', sequence);
    if (!scope) {
      setReliabilityLab(unavailableReliability(reliabilitySnapshotKey(), reliabilityUnavailableReason));
      return;
    }
    if (!reliabilityLab || reliabilityLab.totalScenarios === 0 || reliabilityLab.snapshotKey !== scope.snapshotKey ||
        reliabilityLab.workflowId !== scope.workflowId || reliabilityLab.workflowRevisionId !== scope.workflowRevisionId) return;
    setIsReliabilityRunning(true);
    setReliabilityLab((previous) => previous ? { ...previous, lifecycle: 'RUNNING', score: null, scoreWithheldReason: 'RUNNING — awaiting controlled server-side execution evidence.' } : previous);
    try {
      const response = await fetchWithApiSession(`/api/v1/workflows/${scope.workflowId}/reliability/run`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ workflow_revision_id: scope.workflowRevisionId }),
        signal: controller.signal,
      });
      if (!isCurrentReliabilityScope(scope)) return;
      if (response.status === 401 || response.status === 403) {
        clearProtectedReliability(scope, response.status);
        return;
      }
      if (!response.ok) throw new Error(`Reliability execution is unavailable (${response.status}).`);
      const report = await response.json();
      if (!isCurrentReliabilityScope(scope)) return;
      const evidenceProblem = validateReliabilityReport(report, scope, reliabilityLab.generatedScenarioIds || []);
      if (evidenceProblem) throw new Error(evidenceProblem);
      const blocked = Number(report.blocked_scenarios);
      const notRun = Number(report.not_run_scenarios);
      setReliabilityLab({ totalScenarios: Number(report.total_scenarios), generatedScenarios: reliabilityLab.generatedScenarios, executedScenarios: Number(report.executed_scenarios), blockedScenarios: blocked, notRunScenarios: notRun, passedScenarios: Number(report.passed_scenarios), failedScenarios: Number(report.failed_scenarios), score: typeof report.reliability_score === 'number' && blocked === 0 && notRun === 0 ? report.reliability_score : null, scoreWithheldReason: report.score_withheld_reason || (typeof report.reliability_score === 'number' ? null : 'The server withheld the reliability score.'), executionMode: report.execution_mode, summary: report.summary, lifecycle: blocked > 0 ? 'BLOCKED' : notRun > 0 ? 'UNAVAILABLE' : 'COMPLETE', snapshotKey: scope.snapshotKey, workflowId: scope.workflowId, workflowRevisionId: scope.workflowRevisionId, generatedScenarioIds: reliabilityLab.generatedScenarioIds });
    } catch (error) {
      const message = error instanceof Error ? error.message : 'Reliability execution is unavailable.';
      if (isCurrentReliabilityScope(scope) && error instanceof Error && error.name !== 'AbortError') setReliabilityLab(unavailableReliability(scope.snapshotKey, message));
    } finally { if (isCurrentReliabilityScope(scope)) setIsReliabilityRunning(false); }
  }, [beginReliabilityRequest, cancelReliabilityRequest, clearProtectedReliability, currentReliabilityScope, isCurrentReliabilityScope, reliabilityLab, reliabilitySnapshotKey, unavailableReliability, validateReliabilityReport]);

  const checkRegressionAvailability = useCallback(async () => {
    const { controller, sequence } = beginReliabilityRequest('regression');
    const scope = currentReliabilityScope('regression', sequence);
    if (!scope) {
      setRegressionState({ status: 'unavailable', message: reliabilityUnavailableReason });
      return;
    }
    try {
      const response = await fetchWithApiSession(`/api/v1/workflows/${scope.workflowId}/regression/compare`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ workflow_revision_id: scope.workflowRevisionId }),
        signal: controller.signal,
      });
      const body = await response.json().catch(() => ({}));
      if (response.status === 401 || response.status === 403) {
        clearProtectedReliability(scope, response.status);
        return;
      }
      const message = String(body.detail || body.message || `HTTP ${response.status}`);
      if (!isCurrentReliabilityScope(scope)) return;
      if (!response.ok) {
        setRegressionState({ status: 'unavailable', message: `${response.status === 503 ? 'REGRESSION_EVIDENCE_UNAVAILABLE — ' : ''}${message}` });
        return;
      }
      if (body?.workflow_id !== scope.workflowId || body.workflow_snapshot_id !== scope.workflowRevisionId) {
        setRegressionState({ status: 'unavailable', message: 'Regression evidence does not match the active immutable workflow revision.' });
        return;
      }
      setRegressionState({ status: 'unavailable', message: 'Regression response was not accepted: no approved scope-bound regression evidence contract is available.' });
    } catch (error) {
      if (isCurrentReliabilityScope(scope) && !(error instanceof Error && error.name === 'AbortError')) setRegressionState({ status: 'unavailable', message: error instanceof Error ? error.message : 'Regression verification is unavailable.' });
    }
  }, [beginReliabilityRequest, clearProtectedReliability, currentReliabilityScope, isCurrentReliabilityScope]);

  const addNode = useCallback((type: ComponentType, customPos?: { x: number; y: number }) => {
    const def = COMPONENT_DEFINITIONS.find((d) => d.type === type);
    const newId = `node-${Date.now().toString().slice(-4)}`;
    const position = customPos || {
      x: 180 + (nodes.length % 5) * 60,
      y: 120 + (nodes.length % 4) * 80,
    };

    const newNode: Node = {
      id: newId,
      type: 'customWorkflow',
      position,
      data: {
        label: def ? def.displayName : type,
        componentType: type,
        description: def ? def.description : 'Workflow component',
        status: 'ready',
        config: def ? { ...def.defaultConfig } : {},
      },
    };

    setNodes((nds) => {
      const updated = [...nds, newNode];
      pushHistory(updated, edges);
      return updated;
    });
    setSelectedNodeId(newId);
    showToast('Component Added', `Added ${type} to the workflow canvas`, 'info');
  }, [nodes, edges, setNodes, pushHistory, showToast]);

  const deleteNode = useCallback((nodeId: string) => {
    const updatedNodes = nodes.filter((n) => n.id !== nodeId);
    const updatedEdges = edges.filter((e) => e.source !== nodeId && e.target !== nodeId);
    setNodes(updatedNodes);
    setEdges(updatedEdges);
    pushHistory(updatedNodes, updatedEdges);
    if (selectedNodeId === nodeId) {
      setSelectedNodeId(null);
    }
    showToast('Component Removed', 'Component and its connections were removed', 'info');
  }, [nodes, edges, selectedNodeId, setNodes, setEdges, pushHistory, showToast]);

  const duplicateNode = useCallback((nodeId: string) => {
    const target = nodes.find((n) => n.id === nodeId);
    if (!target) return;
    const oldData = target.data as unknown as WorkflowNodeData;
    const newId = `node-${Date.now().toString().slice(-4)}`;
    const newNode: Node = {
      ...target,
      id: newId,
      position: { x: target.position.x + 40, y: target.position.y + 40 },
      data: {
        ...oldData,
        label: `${oldData.label} (Copy)`,
      },
    };
    setNodes((nds) => {
      const updated = [...nds, newNode];
      pushHistory(updated, edges);
      return updated;
    });
    setSelectedNodeId(newId);
    showToast('Component Duplicated', `Created copy of ${oldData.label}`, 'info');
  }, [nodes, edges, setNodes, pushHistory, showToast]);

  const changeExecutionView = useCallback((revision: ActiveRevision | null = null) => {
    workflowView.current += 1;
    savedOpen.current?.abort();
    savedWrite.current?.abort();
    savedWrite.current = null;
    savedRun.current?.abort();
    savedRun.current = null;
    savedGraph.current = null;
    lastIntent.current = null;
    cancelAllReliabilityRequests();
    currentExecutionIdRef.current = null;
    setCurrentExecution(null);
    setExecutionError(null);
    setIsExecuting(false);
    setRepairState(INITIAL_REPAIR_STATE);
    setRepairReport(null);
    setReliabilityLab(null);
    setRegressionState(null);
    setIsReliabilityGenerating(false);
    setIsReliabilityRunning(false);
    setActiveRevision(revision);
    apiSessionCache.removeItem('agentforge_last_exec');
    void refreshExecutionHistory();
  }, [cancelAllReliabilityRequests, refreshExecutionHistory]);

  const undo = useCallback(() => {
    if (historyIndexRef.current > 0) {
      historyIndexRef.current -= 1;
      const targetState = historyRef.current[historyIndexRef.current];
      cancelGeneration();
      changeExecutionView();
      workflowMetadata.current = targetState.metadata;
      setActiveAgentName(targetState.name);
      setActivePrompt(targetState.prompt);
      setSelectedNodeId(null);
      setSelectedEdgeId(null);
      setNodes(targetState.nodes);
      setEdges(targetState.edges);
      setCanUndo(historyIndexRef.current > 0);
      setCanRedo(historyIndexRef.current < historyRef.current.length - 1);
    }
  }, [cancelGeneration, changeExecutionView, setNodes, setEdges]);

  const redo = useCallback(() => {
    if (historyIndexRef.current < historyRef.current.length - 1) {
      historyIndexRef.current += 1;
      const targetState = historyRef.current[historyIndexRef.current];
      cancelGeneration();
      changeExecutionView();
      workflowMetadata.current = targetState.metadata;
      setActiveAgentName(targetState.name);
      setActivePrompt(targetState.prompt);
      setSelectedNodeId(null);
      setSelectedEdgeId(null);
      setNodes(targetState.nodes);
      setEdges(targetState.edges);
      setCanUndo(true);
      setCanRedo(historyIndexRef.current < historyRef.current.length - 1);
    }
  }, [cancelGeneration, changeExecutionView, setNodes, setEdges]);

  const resetWorkflow = useCallback(() => {
    cancelGeneration();
    workflowMetadata.current = {};
    setSelectedEdgeId(null);
    changeExecutionView();
    setNodes(INITIAL_NODES);
    setEdges(INITIAL_EDGES);
    setActiveAgentName('Resume Evaluation Agent');
    setSelectedNodeId('node-3');
    pushHistory(INITIAL_NODES, INITIAL_EDGES, 'Resume Evaluation Agent');
    showToast('Workflow Reset', 'Restored initial candidate evaluation workflow', 'info');
  }, [cancelGeneration, setNodes, setEdges, pushHistory, showToast, changeExecutionView]);

  const saveWorkflow = useCallback(() => {
    try {
      apiSessionCache.setItem('agentforge_active_workflow', JSON.stringify({
        nodes, edges: edges.map((edge) => ({ ...edge, ...serializeWorkflowEdge(edge) })),
        activeAgentName, activePrompt, ...workflowMetadata.current,
      }));
      showToast('Workflow Saved', `"${activeAgentName}" was saved locally`, 'success');
    } catch {
      showToast('Save Failed', 'The browser could not save this workflow locally.', 'warning');
    }
  }, [nodes, edges, activeAgentName, activePrompt, showToast]);

  const saveEditorWorkflow = useCallback(async () => {
    const baseline = workflowMetadata.current.requirements_baseline;
    if (!baseline) {
      saveWorkflow();
      return;
    }
    if (savedWrite.current) return;
    const saved = savedGraph.current;
    const request = new AbortController();
    savedWrite.current = request;
    const signature = canvas.current;
    const view = workflowView.current;
    const session = getApiSessionRevision();
    if (pendingCreate.current?.session !== session) pendingCreate.current = null;
    const pending = pendingCreate.current;
    const isCurrent = () => savedWrite.current === request && !request.signal.aborted &&
      workflowView.current === view && savedGraph.current === saved && getApiSessionRevision() === session;
    try {
      const revision = saved
        ? await saveBoundRevision(saved.revision, baseline, activeAgentName, nodes, edges, request.signal)
        : pending
          ? await reconcileBoundWorkflow(pending.attempt, request.signal)
          : await createBoundWorkflow(workflowMetadata.current, baseline, activeAgentName, nodes, edges, request.signal,
            attempt => {
              if (getApiSessionRevision() === session) {
                pendingCreate.current = attempt ? { attempt, signature, view, session } : null;
              }
            });
      if (!isCurrent()) return;
      if (!saved && pending && pending.view !== view) {
        showToast('Earlier Workflow Found', `Open saved workflow ${revision.workflow_id} to continue. This canvas is still unsaved.`, 'info');
        return;
      }
      if (!saved) pendingCreate.current = null;
      const persistedSignature = !saved && pending ? pending.signature : signature;
      const editedDuringSave = canvas.current !== persistedSignature;
      changeExecutionView(revision);
      savedGraph.current = { revision, signature: persistedSignature };
      if (editedDuringSave) {
        showToast('Earlier Revision Saved', 'Your newer edits are still unsaved.', 'info');
      } else {
        showToast('Workflow Saved', 'The authoritative revision was saved and verified.', 'success');
      }
    } catch (error) {
      if (isCurrent()) {
        showToast('Authoritative Save Unconfirmed', error instanceof Error ? error.message : 'Your edits are still in the editor.', 'warning');
      }
    } finally {
      if (savedWrite.current === request) savedWrite.current = null;
    }
  }, [activeAgentName, nodes, edges, saveWorkflow, showToast, changeExecutionView]);

  const reloadLocalWorkflow = useCallback(() => {
    try {
      const raw = apiSessionCache.getItem('agentforge_active_workflow');
      if (raw === null) throw new Error('There is no saved local workflow.');
      const saved = JSON.parse(raw);
      const workflow = decodeLocalWorkflow(saved);
      const prompt = saved.activePrompt ?? '';
      if (typeof prompt !== 'string') throw new Error('The saved prompt is invalid.');

      cancelGeneration();
      changeExecutionView();
      workflowMetadata.current = workflow.metadata;
      setActiveAgentName(workflow.name);
      setActivePrompt(prompt);
      setNodes(workflow.nodes);
      setEdges(workflow.edges);
      setSelectedNodeId(workflow.nodes[0]?.id ?? null);
      setSelectedEdgeId(null);
      pushHistory(workflow.nodes, workflow.edges, workflow.name, prompt);
      showToast('Local Workflow Loaded', workflow.name, 'success');
    } catch (error) {
      showToast('Local Reload Failed', error instanceof Error ? error.message : 'The saved workflow is invalid.', 'warning');
    }
  }, [cancelGeneration, changeExecutionView, pushHistory, setNodes, setEdges, showToast]);

  const loadTemplate = useCallback((template: AgentTemplate) => {
    cancelGeneration();
    workflowMetadata.current = {};
    setSelectedEdgeId(null);
    changeExecutionView();
    setActiveAgentName(template.name);
    setActivePrompt(template.samplePrompt);
    setNodes(template.nodes);
    setEdges(template.edges);
    setSelectedNodeId(template.nodes[0]?.id || null);
    pushHistory(template.nodes, template.edges, template.name, template.samplePrompt);
    setCurrentPage('editor');
    showToast('Template Loaded', `Loaded "${template.name}" into Studio`, 'success');
  }, [cancelGeneration, setNodes, setEdges, pushHistory, showToast, changeExecutionView]);

  const loadAgent = useCallback((agent: AgentSummary, revision?: ActiveRevision) => {
    let workflow: ReturnType<typeof decodeLocalWorkflow>;
    try {
      workflow = decodeLocalWorkflow({
        description: agent.description, ...agent.metadata, id: revision?.workflow_id ?? agent.metadata?.id ?? agent.id,
        activeAgentName: agent.name, nodes: agent.nodes, edges: agent.edges,
      });
    } catch {
      showToast('Agent Load Failed', 'The selected workflow or its metadata is invalid.', 'warning');
      return;
    }
    cancelGeneration();
    workflowMetadata.current = workflow.metadata;
    const selectedEdges = workflow.edges.map((edge, index) => ({
      ...agent.edges[index],
      data: { ...agent.edges[index].data, ...edge.data },
    }));
    setSelectedEdgeId(null);
    changeExecutionView(revision);
    setActiveAgentName(agent.name);
    setNodes(agent.nodes);
    setEdges(selectedEdges);
    setSelectedNodeId(agent.nodes[0]?.id || null);
    pushHistory(agent.nodes, selectedEdges, agent.name);
    setCurrentPage('editor');
    showToast('Agent Loaded', `Opened "${agent.name}" in Studio`, 'success');
  }, [cancelGeneration, setNodes, setEdges, pushHistory, showToast, changeExecutionView]);

  const openAuthorizedWorkflow = useCallback(async (workflowId: string) => {
    if (!workflowId.trim()) {
      showToast('Open Saved Workflow', 'Enter a saved workflow ID.', 'warning');
      return;
    }
    const view = workflowView.current;
    const signature = canvas.current;
    const session = getApiSessionRevision();
    if (savedGraph.current && savedGraph.current.signature !== signature &&
        !window.confirm('Open the saved workflow and discard your unsaved edits?')) return;

    savedOpen.current?.abort();
    savedWrite.current?.abort();
    savedWrite.current = null;
    const request = new AbortController();
    savedOpen.current = request;
    try {
      const opened = await openSavedRevision(workflowId.trim(), request.signal);
      if (savedOpen.current !== request || request.signal.aborted ||
          workflowView.current !== view || canvas.current !== signature ||
          getApiSessionRevision() !== session) return;
      const { snapshot, revision } = opened;
      const pending = pendingCreate.current;
      if (pending?.session === getApiSessionRevision() && pending.attempt.identity?.workflowId === revision.workflow_id) {
        verifyPendingWorkflowCreate(pending.attempt, opened);
        pendingCreate.current = null;
      }
      loadAgent({
        id: revision.workflow_id, name: snapshot.name, description: snapshot.metadata.description ?? '',
        nodes: snapshot.nodes, edges: snapshot.edges, metadata: snapshot.metadata,
      } as AgentSummary, revision);
      savedGraph.current = { revision, signature: canvasSignature(snapshot.name, snapshot.nodes, snapshot.edges) };
    } catch (error) {
      if (!request.signal.aborted) showToast('Open Saved Workflow', error instanceof Error ? error.message : 'Workflow could not be opened.', 'warning');
    } finally {
      if (savedOpen.current === request) savedOpen.current = null;
    }
  }, [loadAgent, showToast]);

  const runAuthorizedWorkflow = useCallback(async (input: string, retry = false) => {
    if (savedRun.current) return;
    const saved = savedGraph.current;
    if (!saved || saved.signature !== canvas.current) {
      showToast('Saved Revision Required', 'Open the exact saved revision. Unsaved editor changes cannot be run.', 'warning');
      return;
    }
    let inputs: Record<string, unknown>;
    try { inputs = parseExecutionInputs(input); }
    catch { showToast('Invalid Execution Inputs', 'Enter a valid JSON object.', 'warning'); return; }
    const previous = lastIntent.current;
    if (retry && (!previous || previous.revision !== saved.revision || stableJson(previous.inputs) !== stableJson(inputs))) {
      showToast('Retry Unavailable', 'Use the original saved revision and inputs, or start a new run.', 'warning');
      return;
    }
    const intent = retry && previous ? previous : { revision: saved.revision, inputs, key: crypto.randomUUID() };
    lastIntent.current = intent;
    const request = new AbortController();
    savedRun.current = request;
    const epoch = historyAccessEpoch.current;
    const isCurrent = () => savedRun.current === request && !request.signal.aborted &&
      savedGraph.current === saved && canvas.current === saved.signature && historyAccessEpoch.current === epoch;
    setIsExecuting(true);
    setExecutionError(null);
    setCurrentExecution(null);
    apiSessionCache.removeItem('agentforge_last_exec');
    setCurrentPage('activity');
    try {
      const receipt = await executeSavedRevision(intent, request.signal);
      if (!isCurrent()) return;
      if (!receipt) {
        setExecutionError('This request is still in progress. Retry with the same inputs to read its result.');
        return;
      }
      const metrics = receipt.metrics;
      const ms = metrics.total_duration_ms;
      const record: ExecutionRecord = {
        id: receipt.execution_id, agentId: receipt.workflow_id, agentName: activeAgentName,
        revisionId: receipt.workflow_revision_id, startedAt: 'Just now',
        duration: typeof ms === 'number' && Number.isFinite(ms) ? `${(ms / 1000).toFixed(2)}s` : '—',
        status: receipt.status === 'SUCCESS' ? 'completed' : 'failed',
        triggerType: 'Authorized Backend Execution',
        steps: mapNodeLogsToSteps(receipt.node_logs),
        output: receipt.output_result, metrics,
        errorSnippet: receipt.error_message, errorCode: receipt.error_code,
        repairScope: receipt.status === 'FAILED' ? {
          workflow_id: receipt.workflow_id, workflow_revision_id: receipt.workflow_revision_id, execution_run_id: receipt.execution_id,
        } : undefined,
      };
      setExecutionHistory(history => [record, ...history.filter(item => item.id !== record.id)]);
      setCurrentExecution(record);
      apiSessionCache.setItem('agentforge_last_exec', record.id);
    } catch (error) {
      if (!isCurrent()) return;
      if (error instanceof ProtectedWorkflowError && [401, 403, 503].includes(error.status)) {
        if (error.status !== 503 || error.message === 'Authentication is unavailable.') {
          historyAccessEpoch.current += 1;
          setExecutionHistory([]);
          apiSessionCache.removeItem('agentforge_last_exec');
          savedGraph.current = null;
          lastIntent.current = null;
        }
      }
      setExecutionError(error instanceof Error ? error.message : 'The request failed. Retry with the same inputs.');
    } finally {
      if (savedRun.current === request) {
        savedRun.current = null;
        setIsExecuting(false);
      }
    }
  }, [activeAgentName, showToast]);

  const generateAgentFromPrompt = useCallback(async (_prompt: string) => {
    showToast('Prompt Planning Unavailable', 'This deployment does not expose a prompt planner. Submit an official Member 2 plan instead.', 'warning');
  }, [showToast]);

  const generateFromOfficialPlan = useCallback(async (plan: unknown) => {
    generationRequest.current?.abort();
    const request = new AbortController();
    generationRequest.current = request;
    setIsGenerating(true);
    setGenerationStep(1);
    const timeout = setTimeout(() => request.abort(new DOMException('Generation timed out.', 'TimeoutError')), 15000);
    try {
      const generated = await requestGeneratedWorkflow('/api/v1', plan, request.signal);
      if (generationRequest.current !== request || request.signal.aborted) return;

      changeExecutionView();
      workflowMetadata.current = generated.metadata;
      const prompt = plan && typeof plan === 'object' && 'original_text' in plan && typeof plan.original_text === 'string'
        ? plan.original_text : '';
      setActiveAgentName(generated.name);
      setActivePrompt(prompt);
      setNodes(generated.nodes);
      setEdges(generated.edges);
      setSelectedNodeId(generated.nodes[1]?.id ?? generated.nodes[0].id);
      setSelectedEdgeId(null);
      pushHistory(generated.nodes, generated.edges, generated.name, prompt);
      setGenerationStep(4);
      showToast('Agent Generated', generated.name, 'success');
    } catch (error) {
      if (generationRequest.current !== request) return;
      setGenerationStep(0);
      const message = request.signal.reason?.name === 'TimeoutError'
        ? 'Generation timed out.'
        : error instanceof Error ? error.message : 'Workflow generation failed.';
      showToast('Generation Unavailable', message, 'warning');
    } finally {
      clearTimeout(timeout);
      if (generationRequest.current === request) {
        generationRequest.current = null;
        setIsGenerating(false);
      }
    }
  }, [changeExecutionView, setNodes, setEdges, pushHistory, showToast]);

  // Calculate Real Dynamic Validation Metrics
  const calculateValidation = useCallback(() => {
    const issues: ValidationIssue[] = [];
    const connectedNodeIds = new Set<string>();
    edges.forEach((e) => {
      connectedNodeIds.add(e.source);
      connectedNodeIds.add(e.target);
    });

    // 1. Structural Checks
    const hasInputNode = nodes.some((n) => (n.data as unknown as WorkflowNodeData).componentType === 'Input');
    const hasOutputNode = nodes.some((n) => (n.data as unknown as WorkflowNodeData).componentType === 'Output');

    if (!hasInputNode) {
      issues.push({
        id: 'val-struct-no-input',
        componentName: 'Workflow Entry',
        category: 'structural',
        severity: 'error',
        title: 'Missing Input Component',
        description: 'The workflow has no entry point to accept user prompts or documents.',
        suggestedFix: 'Add an Input component to the canvas.',
        canAutoFix: true,
      });
    }

    if (!hasOutputNode) {
      issues.push({
        id: 'val-struct-no-output',
        componentName: 'Workflow Terminal',
        category: 'structural',
        severity: 'error',
        title: 'Missing Output Component',
        description: 'The workflow has no terminal component to format and present the final result.',
        suggestedFix: 'Add an Output component to the canvas.',
        canAutoFix: true,
      });
    }

    // Isolated component check
    nodes.forEach((n) => {
      const data = n.data as unknown as WorkflowNodeData;
      if (!connectedNodeIds.has(n.id) && nodes.length > 1) {
        issues.push({
          id: `val-unconnected-${n.id}`,
          nodeId: n.id,
          componentName: data.label,
          category: 'connection',
          severity: 'warning',
          title: 'Unconnected Component',
          description: `Component "${data.label}" is isolated and not connected to any other node.`,
          suggestedFix: 'Connect its input or output port to the workflow pipeline.',
          canAutoFix: true,
        });
      }

      // Configuration Checks
      if (data.componentType === 'LLM' && (!data.config?.instructions || data.config.instructions.trim().length === 0)) {
        issues.push({
          id: `val-llm-inst-${n.id}`,
          nodeId: n.id,
          componentName: data.label,
          category: 'configuration',
          severity: 'error',
          title: 'Missing AI Instructions',
          description: 'The AI Assistant component needs instructions before it can process information.',
          suggestedFix: 'Provide clear guidance in the Component Settings panel.',
          canAutoFix: true,
        });
      }

      if (data.componentType === 'Condition' && !data.config?.targetValue) {
        issues.push({
          id: `val-cond-${n.id}`,
          nodeId: n.id,
          componentName: data.label,
          category: 'configuration',
          severity: 'warning',
          title: 'Condition Target Missing',
          description: 'Condition threshold target value is not specified.',
          suggestedFix: 'Set expected value in Component Settings.',
          canAutoFix: true,
        });
      }
    });

    const errorCount = issues.filter((i) => i.severity === 'error').length;
    const warningCount = issues.filter((i) => i.severity === 'warning').length;

    // True mathematical readiness score:
    // Structural score (0-30), Config score (0-40), Connection score (0-30)
    let structScore = 30;
    if (!hasInputNode) structScore -= 15;
    if (!hasOutputNode) structScore -= 15;

    let confScore = 40;
    confScore -= Math.min(errorCount * 20, 40);

    let connScore = 30;
    const isolatedCount = nodes.filter((n) => !connectedNodeIds.has(n.id) && nodes.length > 1).length;
    connScore -= Math.min(isolatedCount * 15, 30);

    const overall = Math.max(10, Math.min(100, structScore + confScore + connScore));

    const metrics: ValidationMetrics = {
      totalComponents: nodes.length,
      missingConfigsCount: errorCount,
      invalidConnectionsCount: isolatedCount,
      warningsCount: warningCount,
      totalTests: testCases.length,
      passedTests: testCases.filter((tc) => tc.status === 'passed').length,
      failedTests: testCases.filter((tc) => tc.status === 'failed').length,
      structuralScore: structScore,
      configScore: confScore,
      connectionScore: connScore,
      coverageScore: 100,
      overallReadiness: overall,
    };

    return { issues, metrics };
  }, [nodes, edges, testCases]);

  const { issues: computedIssues, metrics: validationMetrics } = calculateValidation();

  // Run Validation Simulation
  const runValidation = useCallback(() => {
    if (backendStatusRef.current !== 'demo') {
      setCurrentPage('validation');
      return;
    }
    setIsValidating(true);
    setTimeout(() => {
      setValidationIssues(computedIssues);
      setIsValidating(false);
      showToast('Validation Complete', `Calculated readiness: ${validationMetrics.overallReadiness}%. ${validationMetrics.missingConfigsCount} errors, ${validationMetrics.warningsCount} warnings.`, 'info');
    }, 450);
  }, [computedIssues, validationMetrics, showToast]);

  // Generate Requirement-Based Test Cases (Step 9)
  const generateRequirementTests = useCallback(() => {
    if (backendStatusRef.current !== 'demo') return;
    const generated: TestCase[] = [
      {
        id: `tc-gen-1`,
        name: 'Requirement 1: PDF Resume Ingestion & Parsing',
        targetComponent: 'Read Resume PDF',
        inputSample: 'candidate_resume.pdf with technical skills section',
        expectedOutput: 'Extracted structured text, skills list, and work experience',
        actualOutput: 'Extracted 1,420 words and 24 skills verified',
        status: 'passed',
        duration: '0.4s',
      },
      {
        id: `tc-gen-2`,
        name: 'Requirement 2: Gemini Skill Benchmarking & Score',
        targetComponent: 'Evaluate Fit (Gemini)',
        inputSample: 'Skills: React, TypeScript, Python against Senior Fullstack job description',
        expectedOutput: 'Objective suitability score between 1-10 with detailed pros/cons',
        actualOutput: 'Fit Score: 8.5/10 — Full engineering alignment',
        status: 'passed',
        duration: '1.1s',
      },
      {
        id: `tc-gen-3`,
        name: 'Requirement 3: Threshold Evaluation (Score >= 7)',
        targetComponent: 'Check Score Threshold',
        inputSample: 'Score = 8.5',
        expectedOutput: 'Route to interview approval gate',
        actualOutput: 'Branch to True: Interview Approval dispatched',
        status: 'passed',
        duration: '0.1s',
      },
      {
        id: `tc-gen-4`,
        name: 'Requirement 4: Evaluation Report Synthesis & Delivery',
        targetComponent: 'Evaluation Report',
        inputSample: 'Candidate scorecard and decision status',
        expectedOutput: 'Complete evaluation brief delivered to hiring dashboard',
        actualOutput: 'Evaluation summary scorecard published successfully',
        status: 'passed',
        duration: '0.3s',
      },
    ];

    setTestCases(generated);
    showToast('Demo Test Cases', 'Loaded sample scenarios for demonstration.', 'info');
  }, [showToast]);

  // Run Test Cases Simulation (Step 10)
  const runTestCases = useCallback(async () => {
    if (backendStatusRef.current !== 'demo') return;
    setIsTesting(true);
    setTestCases((prev) => prev.map((tc) => ({ ...tc, status: 'running' })));

    for (let i = 0; i < testCases.length; i++) {
      await new Promise((r) => setTimeout(r, 450));
      if (backendStatusRef.current !== 'demo') {
        setIsTesting(false);
        return;
      }
      setTestCases((prev) =>
        prev.map((tc, idx) => (idx === i ? { ...tc, status: 'passed' } : tc))
      );
    }

    setIsTesting(false);
    showToast('Demo Tests Completed', 'These sample outcomes are simulated.', 'info');
  }, [testCases.length, showToast]);

  // Live Agent Execution with real FastAPI backend & labeled Demo Mode fallback
  const runAgentExecution = useCallback(async (demoOnly = false) => {
    if (demoOnly && backendStatusRef.current !== 'demo') return;
    // Synchronous in-flight guard: prevents rapid double-clicks or programmatic
    // concurrent calls before React commits isExecuting === true.
    if (activeRunSeqRef.current !== null) {
      return;
    }
    const mySeq = ++runSeqRef.current;
    const view = workflowView.current;
    const isCurrentView = () => workflowView.current === view;
    activeRunSeqRef.current = mySeq;

    const releaseLockIfOwner = () => {
      if (activeRunSeqRef.current === mySeq) {
        activeRunSeqRef.current = null;
      }
    };
    const isLiveRunCurrent = () =>
      runSeqRef.current === mySeq && backendStatusRef.current === 'connected';
    const isDemoRunCurrent = () =>
      isCurrentView() && runSeqRef.current === mySeq && backendStatusRef.current !== 'connected';

    setIsExecuting(true);
    setExecutionError(null);
    setCurrentPage('activity');

    try {
      // 1. Live FastAPI Backend Execution when connected
      if (backendStatusRef.current === 'connected') {
        try {
          const payload = {
            workflow: {
              id: workflowMetadata.current.id ?? activeAgentName.toLowerCase().replace(/[^a-z0-9_-]/g, '-'),
              name: activeAgentName,
              version: workflowMetadata.current.version ?? '1.0.0',
              nodes: nodes.map((node) => {
                const d = (node.data || {}) as any;
                return {
                  id: node.id,
                  type: d.componentType || node.type || 'Unknown',
                  name: d.label || node.id,
                  config: d.config || {},
                  position: node.position,
                };
              }),
              edges: edges.map(serializeWorkflowEdge),
              description: workflowMetadata.current.description,
              tags: workflowMetadata.current.tags,
              requirements_baseline: workflowMetadata.current.requirements_baseline,
              configuration: {
                timeoutSeconds: 300,
                collectMetrics: true,
                ...workflowMetadata.current.configuration,
              },
            },
            inputs: {},
          };

          let res: Response | null = null;
          try {
            res = await fetchWithApiSession('/api/v1/executions/run', {
              method: 'POST',
              headers: {
                'Content-Type': 'application/json',
                // M4-01: Include the principal header so the backend can authenticate
                // the request. In a production SSO integration this would be a Bearer token.
              },
              body: JSON.stringify(payload),
            });
          } catch (error) {
            if (!isLiveRunCurrent() || !isCurrentView()) return;
            if (hasHostApiSession() || (error instanceof Error && error.name === 'AbortError')) throw error;
            res = await fetch('http://localhost:8000/api/v1/executions/run', {
              method: 'POST',
              headers: {
                'Content-Type': 'application/json',
              },
              body: JSON.stringify(payload),
            });
          }

          if (!isLiveRunCurrent()) return;

          if (res && res.ok) {
            const report = await res.json();
            if (!isLiveRunCurrent()) return;

            const isAwaitingApproval = report.status === 'WAITING_FOR_APPROVAL';
            const isSuccess = report.status === 'SUCCESS';

            const realSteps: ExecutionStep[] = mapNodeLogsToSteps(report.node_logs || []);

            const record: ExecutionRecord = {
              id: report.execution_id,
              agentId: typeof report.workflow_id === 'string' ? report.workflow_id : '',
              agentName: activeAgentName,
              startedAt: 'Just now',
              duration: `${((report.total_duration_ms || 0) / 1000).toFixed(2)}s`,
              status: isSuccess ? 'completed' : isAwaitingApproval ? 'running' : 'failed',
              triggerType: 'Live Backend Execution (FastAPI)',
              steps: realSteps,
              errorSnippet: report.error_message || undefined,
              repairScope: report.status === 'FAILED' && isRepairScope({
                workflow_id: report.workflow_id, workflow_revision_id: report.workflow_revision_id,
                execution_run_id: report.execution_id,
              }) ? {
                workflow_id: report.workflow_id, workflow_revision_id: report.workflow_revision_id,
                execution_run_id: report.execution_id,
              } : undefined,
            };

            setExecutionHistory((hist) => [record, ...hist.filter(item => item.id !== record.id)]);
            if (!isCurrentView()) return;
            if (activeRevision && (
              report.workflow_id !== activeRevision.workflow_id ||
              report.workflow_revision_id !== activeRevision.workflow_revision_id
            )) {
              setIsExecuting(false);
              setExecutionError('The execution receipt does not match the active workflow revision.');
              return;
            }

            setNodes((nds) =>
              isCurrentView() ? nds.map((n) => {
                const matchedLog = (report.node_logs || []).find((l: any) => l.node_id === n.id);
                if (!matchedLog) return n;
                const oldData = n.data as unknown as WorkflowNodeData;
                return {
                  ...n,
                  data: {
                    ...oldData,
                    status:
                      matchedLog.status === 'SUCCESS'
                        ? 'success'
                        : matchedLog.status === 'WAITING_FOR_APPROVAL'
                        ? 'needs-setup'
                        : matchedLog.status === 'SKIPPED'
                        ? 'ready'
                        : 'failed',
                    errorMessage: matchedLog.error_message || undefined,
                    executionOutput: matchedLog.output_summary
                      ? JSON.stringify(matchedLog.output_summary)
                      : undefined,
                  },
                };
              }) : nds
            );

            setCurrentExecution(record);
            // M4-26: persist the server-issued run ID so a page reload can
            // re-fetch the exact execution by ID.
            apiSessionCache.setItem('agentforge_last_exec', report.execution_id);

            setIsExecuting(false);

            if (isAwaitingApproval) {
              showToast('Sign-off Required', `Workflow paused at step "${report.waiting_node_id}". Approval required.`, 'warning');
            } else if (isSuccess) {
              showToast('Execution Completed', `Real execution completed successfully in ${((report.total_duration_ms || 0) / 1000).toFixed(2)}s.`, 'success');
            } else {
              showToast('Execution Failed', report.error_message || 'Workflow step failed.', 'error');
            }
            return;
          }

          // M4-25: Non-OK HTTP response in live mode MUST NOT silently fall back to simulated demo
          // or fabricate a synthetic execution ID.
          let errorDetail = 'Execution request failed.';
          try {
            if (res) {
              const errJson = await res.json();
              if (!isLiveRunCurrent()) return;
              errorDetail = errJson.detail || errJson.message || `HTTP ${res.status}: ${res.statusText}`;
            }
          } catch {
            if (!isLiveRunCurrent()) return;
            if (res) errorDetail = `HTTP ${res.status}: ${res.statusText}`;
          }
          if (!isLiveRunCurrent() || !isCurrentView()) return;
          setIsExecuting(false);
          setExecutionError(errorDetail);
          setCurrentExecution(null);
          showToast('Execution Unavailable', errorDetail, 'error');
          return;
        } catch (backendErr) {
          // M4-25: Live network error MUST NOT silently fall back to simulated demo
          // or fabricate a synthetic execution ID.
          if (!isLiveRunCurrent() || !isCurrentView()) return;
          setIsExecuting(false);
          const errMsg = String(backendErr || 'Network error connecting to execution backend');
          setExecutionError(errMsg);
          setCurrentExecution(null);
          showToast('Connection Failed', errMsg, 'error');
          return;
        }
      }

      // 2. Simulated Demo Mode (explicitly labeled as simulated)
      const execId = `exec-demo-${Math.floor(1000 + Math.random() * 9000)}`;
      const steps: ExecutionStep[] = nodes.map((node, i) => {
        const data = node.data as unknown as WorkflowNodeData;
        return {
          id: `step-${node.id}`,
          stepNumber: i + 1,
          componentName: data.label,
          componentType: data.componentType,
          activity: `[Simulated Demo] Running ${data.label}...`,
          status: 'waiting' as const,
          timestamp: new Date().toLocaleTimeString(),
        };
      });

      const newExec: ExecutionRecord = {
        id: execId,
        agentId: 'agent-active',
        agentName: activeAgentName,
        startedAt: 'Just now',
        duration: '0s',
        status: 'running',
        triggerType: 'Simulated In-Browser Demo (Backend Offline)',
        steps,
      };

      setCurrentExecution(newExec);
      showToast('Demo Mode', 'Running in simulated in-browser demo mode.', 'info');

      for (let i = 0; i < steps.length; i++) {
        if (!isDemoRunCurrent()) {
          if (runSeqRef.current === mySeq) setIsExecuting(false);
          return;
        }
        setNodes((nds) =>
          nds.map((n, idx) => {
            const oldData = n.data as unknown as WorkflowNodeData;
            return {
              ...n,
              data: {
                ...oldData,
                status: idx === i ? 'executing' : idx < i ? 'success' : 'ready',
              },
            };
          })
        );

        setCurrentExecution((prev) => {
          if (!prev) return null;
          return {
            ...prev,
            steps: prev.steps.map((st, idx) =>
              idx === i ? { ...st, status: 'processing', activity: `[Demo] Processing ${st.componentName}...` } : st
            ),
          };
        });

        await new Promise((r) => setTimeout(r, 500));
        if (!isDemoRunCurrent()) {
          if (runSeqRef.current === mySeq) setIsExecuting(false);
          return;
        }

        setCurrentExecution((prev) => {
          if (!prev) return null;
          return {
            ...prev,
            steps: prev.steps.map((st, idx) =>
              idx === i ? { ...st, status: 'completed', activity: `[Demo] Completed ${st.componentName}.` } : st
            ),
          };
        });
      }

      if (!isDemoRunCurrent()) {
        if (runSeqRef.current === mySeq) setIsExecuting(false);
        return;
      }

      setNodes((nds) =>
        nds.map((n) => {
          const oldData = n.data as unknown as WorkflowNodeData;
          return {
            ...n,
            data: { ...oldData, status: 'success' },
          };
        })
      );

      setCurrentExecution((prev) => {
        if (!prev || !isDemoRunCurrent()) return prev;
        const completed: ExecutionRecord = {
          ...prev,
          status: 'completed',
          duration: '2.5s (Simulated)',
        };
        setExecutionHistory((hist) => [completed, ...hist]);
        return completed;
      });

      setIsExecuting(false);
      showToast('Demo Run Complete', 'Simulated execution completed.', 'success');
    } finally {
      releaseLockIfOwner();
    }
  }, [nodes, edges, activeAgentName, activeRevision, setNodes, showToast]);

  const approveCurrentExecution = useCallback(async (comment?: string) => {
    if (backendStatusRef.current !== 'connected') {
      showToast('Approval Unavailable', 'Approval actions require a connected live backend.', 'error');
      return;
    }
    if (!currentExecution || !isServerExecutionId(currentExecution.id)) {
      showToast('Approval Unavailable', 'No server-issued execution run is active.', 'error');
      return;
    }
    const targetExecutionId = currentExecution.id;
    const isStillTarget = () =>
      backendStatusRef.current === 'connected' &&
      currentExecutionIdRef.current === targetExecutionId;
    try {
      const url = `/api/v1/executions/${targetExecutionId}/approve`;
      const authHeaders: Record<string, string> = {
        'Content-Type': 'application/json',
      };
      let res: Response | null = null;
      try {
        res = await fetchWithApiSession(url, {
          method: 'POST',
          headers: authHeaders,
          body: JSON.stringify({ comment: comment || 'Approved by user via UI' }),
        });
      } catch (error) {
        if (hasHostApiSession() || (error instanceof Error && error.name === 'AbortError')) throw error;
        res = await fetch(`http://localhost:8000${url}`, {
          method: 'POST',
          headers: authHeaders,
          body: JSON.stringify({ comment: comment || 'Approved by user via UI' }),
        });
      }
      if (!isStillTarget()) return;
      if (res && res.ok) {
        const report = await res.json();
        if (!isStillTarget()) return;
        const isSuccess = report.status === 'SUCCESS';
        const isWaiting = report.status === 'WAITING_FOR_APPROVAL';
        const nextStatus: ExecutionRecord['status'] = isSuccess ? 'completed' : isWaiting ? 'running' : 'failed';
        const updatedSteps = Array.isArray(report.node_logs)
          ? mapNodeLogsToSteps(report.node_logs)
          : undefined;
        showToast('Approval Processed', `Execution resumed: ${report.status}`, isSuccess ? 'success' : isWaiting ? 'warning' : 'info');
        setCurrentExecution((prev) => {
          if (!prev || prev.id !== targetExecutionId || backendStatusRef.current !== 'connected') {
            return prev;
          }
          return {
            ...prev,
            id: report.execution_id || prev.id,
            status: nextStatus,
            duration: `${((report.total_duration_ms || 0) / 1000).toFixed(2)}s`,
            steps: updatedSteps ?? prev.steps,
            errorSnippet: report.error_message || undefined,
          };
        });
      } else {
        let errDetail = 'Approval request failed.';
        try {
          if (res) {
            const errJson = await res.json();
            errDetail = errJson.detail || errJson.message || `HTTP ${res.status}`;
          }
        } catch {}
        if (isStillTarget()) {
          showToast('Approval Failed', errDetail, 'error');
        }
      }
    } catch (e) {
      if (isStillTarget()) {
        showToast('Approval Failed', String(e), 'error');
      }
    }
  }, [currentExecution, showToast]);

  const rejectCurrentExecution = useCallback(async (comment?: string) => {
    if (backendStatusRef.current !== 'connected') {
      showToast('Rejection Unavailable', 'Rejection actions require a connected live backend.', 'error');
      return;
    }
    if (!currentExecution || !isServerExecutionId(currentExecution.id)) {
      showToast('Rejection Unavailable', 'No server-issued execution run is active.', 'error');
      return;
    }
    const targetExecutionId = currentExecution.id;
    const isStillTarget = () =>
      backendStatusRef.current === 'connected' &&
      currentExecutionIdRef.current === targetExecutionId;
    try {
      const url = `/api/v1/executions/${targetExecutionId}/reject`;
      const authHeaders: Record<string, string> = {
        'Content-Type': 'application/json',
      };
      let res: Response | null = null;
      try {
        res = await fetchWithApiSession(url, {
          method: 'POST',
          headers: authHeaders,
          body: JSON.stringify({ comment: comment || 'Rejected by user via UI' }),
        });
      } catch (error) {
        if (hasHostApiSession() || (error instanceof Error && error.name === 'AbortError')) throw error;
        res = await fetch(`http://localhost:8000${url}`, {
          method: 'POST',
          headers: authHeaders,
          body: JSON.stringify({ comment: comment || 'Rejected by user via UI' }),
        });
      }
      if (!isStillTarget()) return;
      if (res && res.ok) {
        const report = await res.json();
        if (!isStillTarget()) return;
        const updatedSteps = Array.isArray(report.node_logs)
          ? mapNodeLogsToSteps(report.node_logs)
          : undefined;
        showToast('Rejected', 'Workflow execution rejected.', 'info');
        setCurrentExecution((prev) => {
          if (!prev || prev.id !== targetExecutionId || backendStatusRef.current !== 'connected') {
            return prev;
          }
          return {
            ...prev,
            id: report.execution_id || prev.id,
            status: 'failed',
            duration: `${((report.total_duration_ms || 0) / 1000).toFixed(2)}s`,
            steps: updatedSteps ?? prev.steps,
            errorSnippet: report.error_message || 'Human approval was rejected.',
          };
        });
      } else {
        let errDetail = 'Rejection request failed.';
        try {
          if (res) {
            const errJson = await res.json();
            errDetail = errJson.detail || errJson.message || `HTTP ${res.status}`;
          }
        } catch {}
        if (isStillTarget()) {
          showToast('Rejection Failed', errDetail, 'error');
        }
      }
    } catch (e) {
      if (isStillTarget()) {
        showToast('Rejection Failed', String(e), 'error');
      }
    }
  }, [currentExecution, showToast]);

  // Trigger Failure Scenario (explicitly restricted to demo mode)
  const triggerFailureScenario = useCallback(() => {
    if (backendStatusRef.current === 'connected') {
      showToast('Demo Simulation Disabled', 'Simulated failure scenarios are only available in explicit demo mode.', 'warning');
      return;
    }
    setNodes((nds) =>
      nds.map((n) => {
        const oldData = n.data as unknown as WorkflowNodeData;
        if (oldData.componentType === 'LLM') {
          return {
            ...n,
            data: {
              ...oldData,
              status: 'failed',
              errorMessage: 'The AI Assistant component is missing its instructions.',
              config: {
                ...(oldData.config || {}),
                instructions: '',
              },
            },
          };
        }
        return n;
      })
    );

    const execId = `exec-demo-err-${Math.floor(1000 + Math.random() * 9000)}`;
    const failedExec: ExecutionRecord = {
      id: execId,
      agentId: 'agent-active',
      agentName: activeAgentName,
      startedAt: 'Just now',
      duration: '1.2s',
      status: 'failed',
      triggerType: 'Simulated In-Browser Failure Demo',
      errorSnippet: 'ValidationError: Field "instructions" is empty. AI Assistant component cannot formulate prompt without system instructions.',
      logEvidence: SAMPLE_FAILURE_LOGS,
      steps: [
        { id: 's1', stepNumber: 1, componentName: 'Upload Resume', componentType: 'Input', activity: 'Received candidate CV', status: 'completed', timestamp: '15:10:01' },
        { id: 's2', stepNumber: 2, componentName: 'Read Resume PDF', componentType: 'Document Reader', activity: 'Extracted text & skills', status: 'completed', timestamp: '15:10:01' },
        { id: 's3', stepNumber: 3, componentName: 'Evaluate Fit (Gemini)', componentType: 'LLM', activity: 'ERROR: instructions field is empty. Failed prompt synthesis.', status: 'failed', timestamp: '15:10:02' },
        { id: 's4', stepNumber: 4, componentName: 'Check Score Threshold', componentType: 'Condition', activity: 'Waiting on upstream AI node', status: 'waiting', timestamp: '15:10:02' },
        { id: 's5', stepNumber: 5, componentName: 'Evaluation Report', componentType: 'Output', activity: 'Waiting on evaluation result', status: 'waiting', timestamp: '15:10:02' },
      ],
    };

    setCurrentExecution(failedExec);

    setRepairState({
      isActive: true,
      attemptCount: 0,
      stage: 'idle',
      problemFound: 'The AI Assistant component is missing its instructions.',
      whyItHappened: 'The component needs instructions before it can process candidate skills and score alignment against the job description.',
      logEvidence: SAMPLE_FAILURE_LOGS,
      suggestedFix: 'Inject verified prompt instructions: "Analyze candidate skills in React, TypeScript, Python and score alignment from 1 to 10."',
      appliedCorrections: [],
    });

    setRepairReport(null);
    setCurrentPage('activity');
    showToast('Execution Fault Detected', 'Execution halted at AI Assistant: Missing instructions.', 'error');
  }, [activeAgentName, setNodes, showToast]);

  // Execute Automatic Repair (explicitly restricted to demo mode)
  const executeAutoRepair = useCallback(async () => {
    const isLiveMode = () => backendStatusRef.current === 'connected';
    if (isLiveMode()) {
      showToast('Demo Simulation Disabled', 'Simulated auto-repair is only available in explicit demo mode.', 'warning');
      return;
    }
    if (repairState.attemptCount >= 2) {
      showToast('Maximum Repair Attempts Reached', 'AgentForge AI limits automatic repairs to 2 attempts.', 'warning');
      return;
    }

    const nextAttempt = repairState.attemptCount + 1;

    // Stage 1: Identifying
    setRepairState((prev) => ({
      ...prev,
      attemptCount: nextAttempt,
      stage: 'identifying',
    }));
    await new Promise((r) => setTimeout(r, 650));
    if (isLiveMode()) return;

    // Stage 2: Preparing correction recipe
    setRepairState((prev) => ({
      ...prev,
      stage: 'preparing',
    }));
    await new Promise((r) => setTimeout(r, 700));
    if (isLiveMode()) return;

    // Stage 3: Applying correction directly to node config
    const appliedInstruction = 'You are an expert HR recruitment specialist. Analyze the extracted resume text against required engineering skills (React, TypeScript, Python). Grade candidate fit from 1 to 10 and list pros & cons.';

    setNodes((nds) =>
      nds.map((n) => {
        const oldData = n.data as unknown as WorkflowNodeData;
        if (oldData.componentType === 'LLM') {
          return {
            ...n,
            data: {
              ...oldData,
              status: 'ready' as const,
              errorMessage: undefined,
              config: {
                ...(oldData.config || {}),
                instructions: appliedInstruction,
              },
            },
          };
        }
        return n;
      })
    );

    setRepairState((prev) => ({
      ...prev,
      stage: 'applying',
      appliedCorrections: [
        ...prev.appliedCorrections,
        `Applied targeted prompt instructions to component "Evaluate Fit (Gemini)": "${appliedInstruction.slice(0, 75)}..."`,
      ],
    }));
    await new Promise((r) => setTimeout(r, 700));
    if (isLiveMode()) return;

    // Stage 4: Re-checking workflow validation
    setRepairState((prev) => ({
      ...prev,
      stage: 'checking',
      revalidationStatus: 'passed',
    }));
    await new Promise((r) => setTimeout(r, 650));
    if (isLiveMode()) return;

    // Stage 5: Re-running all tests
    setRepairState((prev) => ({
      ...prev,
      stage: 'retesting',
      retestStatus: 'passed',
    }));
    setTestCases((prev) => prev.map((tc) => ({ ...tc, status: 'passed' })));
    await new Promise((r) => setTimeout(r, 750));
    if (isLiveMode()) return;

    // Final Completion
    setRepairState((prev) => ({
      ...prev,
      stage: 'completed',
      finalStatus: 'success',
    }));

    // Update execution status
    setCurrentExecution((prev) => {
      if (!prev || isLiveMode()) return prev;
      return {
        ...prev,
        status: 'repaired',
        repaired: true,
        repairAttempts: nextAttempt,
        steps: prev.steps.map((st) =>
          st.componentType === 'LLM'
            ? { ...st, status: 'completed', activity: 'Repaired by AgentForge AI and verified successfully.' }
            : { ...st, status: 'completed' }
        ),
      };
    });

    // Generate Final Repair Report (Step 16)
    const report: RepairReport = {
      executionId: currentExecution?.id || 'exec-repaired',
      agentName: activeAgentName,
      attemptNumber: nextAttempt,
      maxAttempts: 2,
      originalError: 'ValidationError: Field "instructions" is empty in component Evaluate Fit (Gemini).',
      logEvidence: '[15:10:02.105] [Evaluate Fit (Gemini)] ERROR: ValidationError: Field "instructions" is empty.',
      diagnosedReason: 'Model invoked without prompt instructions or evaluation criteria.',
      proposedCorrection: 'Inject recruitment evaluation scoring instructions into AI Assistant.',
      appliedCorrection: 'Updated component configuration field "instructions" with standard HR rubric.',
      revalidationResult: 'PASSED (Readiness: 100%, 0 errors, 0 warnings)',
      retestResult: 'PASSED (4 of 4 test scenarios successful)',
      finalStatus: 'VERIFIED_SUCCESS',
      timestamp: new Date().toLocaleTimeString(),
    };

    setRepairReport(report);
    showToast('Workflow Repaired & Verified', 'Applied prompt instructions. Workflow passed validation and all test cases.', 'success');
  }, [repairState.attemptCount, currentExecution, activeAgentName, setNodes, showToast]);

  const exposedExecutionHistory = useMemo(
    () =>
      backendStatus === 'connected'
        ? resolveHistoryForLiveMode(executionHistory, null)
        : executionHistory,
    [backendStatus, executionHistory]
  );

  const exposedCurrentExecution = useMemo(
    () =>
      backendStatus === 'connected' && isSimulatedRecord(currentExecution)
        ? null
        : currentExecution,
    [backendStatus, currentExecution]
  );

  const exposedRepairState = useMemo(
    () => (backendStatus === 'connected' ? INITIAL_REPAIR_STATE : repairState),
    [backendStatus, repairState]
  );

  const exposedRepairReport = useMemo(
    () => (backendStatus === 'connected' ? null : repairReport),
    [backendStatus, repairReport]
  );

  return (
    <WorkflowContext.Provider
      value={{
        currentPage,
        setCurrentPage,
        activeAgentName,
        setActiveAgentName,
        activePrompt,
        setActivePrompt,
        backendStatus,
        checkBackendHealth,
        nodes,
        edges,
        selectedNode,
        setSelectedNode,
        selectedEdge,
        setSelectedEdge,
        onNodesChange,
        onEdgesChange,
        onConnect,
        disconnectEdge,
        addNode,
        updateNodeConfig,
        deleteNode,
        duplicateNode,
        canUndo,
        canRedo,
        undo,
        redo,
        resetWorkflow,
        saveWorkflow,
        saveEditorWorkflow,
        reloadLocalWorkflow,
        loadTemplate,
        loadAgent,
        generateAgentFromPrompt,
        generateFromOfficialPlan,
        isGenerating,
        generationStep,
        testCases: backendStatus === 'demo' ? testCases : [],
        generateRequirementTests,
        runTestCases,
        isTesting,
        reliabilityLab,
        isReliabilityGenerating,
        generateReliabilityScenarios,
        isReliabilityRunning,
        runReliabilityLab,
        regressionState,
        checkRegressionAvailability,
        validationIssues,
        requirementCoverage,
        validationMetrics,
        runValidation,
        isValidating,
        executionHistory: exposedExecutionHistory,
        currentExecution: exposedCurrentExecution,
        activeRevision,
        failedExecution: activeRevision ? exposedCurrentExecution?.repairScope : undefined,
        executionError,
        refreshExecutionHistory,
        executionHistoryStatus,
        reloadCurrentExecution,
        runAgentExecution,
        runAuthorizedWorkflow,
        openAuthorizedWorkflow,
        canRunSavedRevision,
        authorizedInputs,
        setAuthorizedInputs,
        approveCurrentExecution,
        rejectCurrentExecution,
        isExecuting,
        repairState: exposedRepairState,
        repairReport: exposedRepairReport,
        triggerFailureScenario,
        executeAutoRepair,
        toasts,
        showToast,
        dismissToast,
        sidebarOpen,
        setSidebarOpen,
        isHelpOpen,
        setIsHelpOpen,
      }}
    >
      {children}
    </WorkflowContext.Provider>
  );
};

export const useWorkflow = () => {
  const context = useContext(WorkflowContext);
  if (!context) {
    throw new Error('useWorkflow must be used within a WorkflowProvider');
  }
  return context;
};
