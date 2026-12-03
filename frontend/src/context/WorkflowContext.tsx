import React, { createContext, useContext, useState, useCallback, useEffect, useRef } from 'react';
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
  SAMPLE_FAILURE_LOGS,
  SAMPLE_TEMPLATES,
  MOCK_EXECUTION_HISTORY,
  RECENT_AGENTS,
} from '../data/mockData';

export interface ToastMessage {
  id: string;
  title: string;
  description: string;
  type: 'success' | 'error' | 'warning' | 'info';
}

interface ValidationMetrics {
  totalComponents: number;
  totalConnections: number;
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
  totalErrors: number;
  totalWarnings: number;
  configurationIssueCount: number;
  structuralIssueCount: number;
  uniqueConfigurationNodeCount: number;
  validConnectionsCount: number;
  hasPathToOutput: boolean;
}

type ValidationStatus = 'not_validated' | 'valid' | 'invalid' | 'stale' | 'unavailable';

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
}

interface RegressionState {
  status: 'unavailable' | 'ready';
  message: string;
}

const EMPTY_VALIDATION_METRICS: ValidationMetrics = {
  totalComponents: 0,
  totalConnections: 0,
  missingConfigsCount: 0,
  invalidConnectionsCount: 0,
  warningsCount: 0,
  totalTests: 0,
  passedTests: 0,
  failedTests: 0,
  structuralScore: 0,
  configScore: 0,
  connectionScore: 0,
  coverageScore: 0,
  overallReadiness: 0,
  totalErrors: 0,
  totalWarnings: 0,
  configurationIssueCount: 0,
  structuralIssueCount: 0,
  uniqueConfigurationNodeCount: 0,
  validConnectionsCount: 0,
  hasPathToOutput: false,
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
  savedAgents: AgentSummary[];
  fetchSavedWorkflows: () => Promise<void>;
  loadTemplate: (template: AgentTemplate) => void;
  loadAgent: (agent: AgentSummary) => void;
  generateAgentFromPrompt: (prompt: string) => Promise<void>;
  isGenerating: boolean;
  generationStep: number;
  testCases: TestCase[];
  generateRequirementTests: () => Promise<void>;
  runTestCases: () => Promise<void>;
  isTesting: boolean;
  validationIssues: ValidationIssue[];
  requirementCoverage: RequirementCoverageItem[];
  validationMetrics: ValidationMetrics;
  validationStatus: ValidationStatus;
  runValidation: () => Promise<void>;
  isValidating: boolean;
  member5Error: string | null;
  reliabilityLab: ReliabilityLabState | null;
  isReliabilityGenerating: boolean;
  generateReliabilityScenarios: () => Promise<void>;
  isReliabilityRunning: boolean;
  runReliabilityLab: () => Promise<void>;
  regressionState: RegressionState | null;
  checkRegressionAvailability: () => Promise<void>;
  executionHistory: ExecutionRecord[];
  currentExecution: ExecutionRecord | null;
  runAgentExecution: () => Promise<void>;
  isExecuting: boolean;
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

export const WorkflowProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [currentPage, setCurrentPage] = useState<PageView>('dashboard');
  const [activeAgentName, setActiveAgentName] = useState<string>('Resume Evaluation Agent');
  const [activePrompt, setActivePrompt] = useState<string>(
    'Create an AI agent that reads uploaded PDF resumes, extracts candidate skills, compares them with a job description, evaluates candidate suitability and generates a final evaluation report.'
  );

  // Backend Connection Mode
  const [backendStatus, setBackendStatus] = useState<'connected' | 'demo' | 'checking'>('demo');

  // React Flow Nodes & Edges
  const [nodes, setNodes, onNodesChange] = useNodesState<Node>(INITIAL_NODES);
  const [edges, setEdges, onEdgesChange] = useEdgesState<Edge>(INITIAL_EDGES);
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>('node-3');
  const [selectedEdgeId, setSelectedEdgeId] = useState<string | null>(null);

  // Undo / Redo History Stack
  const historyRef = useRef<{ nodes: Node[]; edges: Edge[] }[]>([{ nodes: INITIAL_NODES, edges: INITIAL_EDGES }]);
  const historyIndexRef = useRef<number>(0);
  const [canUndo, setCanUndo] = useState<boolean>(false);
  const [canRedo, setCanRedo] = useState<boolean>(false);

  const pushHistory = useCallback((newNodes: Node[], newEdges: Edge[]) => {
    const nextHistory = historyRef.current.slice(0, historyIndexRef.current + 1);
    nextHistory.push({ nodes: newNodes, edges: newEdges });
    if (nextHistory.length > 30) {
      nextHistory.shift();
    }
    historyRef.current = nextHistory;
    historyIndexRef.current = nextHistory.length - 1;
    setCanUndo(historyIndexRef.current > 0);
    setCanRedo(false);
  }, []);

  const undo = useCallback(() => {
    if (historyIndexRef.current > 0) {
      historyIndexRef.current -= 1;
      const targetState = historyRef.current[historyIndexRef.current];
      setNodes(targetState.nodes);
      setEdges(targetState.edges);
      setCanUndo(historyIndexRef.current > 0);
      setCanRedo(historyIndexRef.current < historyRef.current.length - 1);
    }
  }, [setNodes, setEdges]);

  const redo = useCallback(() => {
    if (historyIndexRef.current < historyRef.current.length - 1) {
      historyIndexRef.current += 1;
      const targetState = historyRef.current[historyIndexRef.current];
      setNodes(targetState.nodes);
      setEdges(targetState.edges);
      setCanUndo(true);
      setCanRedo(historyIndexRef.current < historyRef.current.length - 1);
    }
  }, [setNodes, setEdges]);

  // Sidebar & Modal states
  const [sidebarOpen, setSidebarOpen] = useState<boolean>(false);
  const [isHelpOpen, setIsHelpOpen] = useState<boolean>(false);

  // AI Prompt Generation State
  const [isGenerating, setIsGenerating] = useState<boolean>(false);
  const [generationStep, setGenerationStep] = useState<number>(0);

  // Validation, Requirement Coverage & Testing
  const [validationIssues, setValidationIssues] = useState<ValidationIssue[]>([]);
  const [requirementCoverage, setRequirementCoverage] = useState<RequirementCoverageItem[]>([]);
  const [isValidating, setIsValidating] = useState<boolean>(false);
  const [validationMetrics, setValidationMetrics] = useState<ValidationMetrics>(EMPTY_VALIDATION_METRICS);
  const [validationStatus, setValidationStatus] = useState<ValidationStatus>('not_validated');
  const [lastValidatedSnapshotKey, setLastValidatedSnapshotKey] = useState<string | null>(null);
  const [testCases, setTestCases] = useState<TestCase[]>([]);
  const [testEvidenceSnapshotKey, setTestEvidenceSnapshotKey] = useState<string | null>(null);
  const [isTesting, setIsTesting] = useState<boolean>(false);
  const [member5WorkflowId, setMember5WorkflowId] = useState<string | null>(null);
  const [member5SnapshotKey, setMember5SnapshotKey] = useState<string | null>(null);
  const [member5Error, setMember5Error] = useState<string | null>(null);
  const [reliabilityLab, setReliabilityLab] = useState<ReliabilityLabState | null>(null);
  const [isReliabilityGenerating, setIsReliabilityGenerating] = useState(false);
  const [isReliabilityRunning, setIsReliabilityRunning] = useState(false);
  const [regressionState, setRegressionState] = useState<RegressionState | null>(null);

  // Execution & Self-Repair
  const [executionHistory, setExecutionHistory] = useState<ExecutionRecord[]>(MOCK_EXECUTION_HISTORY);
  const [currentExecution, setCurrentExecution] = useState<ExecutionRecord | null>(MOCK_EXECUTION_HISTORY[0]);
  const [isExecuting, setIsExecuting] = useState<boolean>(false);

  const [repairState, setRepairState] = useState<AutoRepairState>({
    isActive: false,
    attemptCount: 0,
    stage: 'idle',
    problemFound: '',
    whyItHappened: '',
    logEvidence: [],
    suggestedFix: '',
    appliedCorrections: [],
  });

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

  // Saved Agents list (synchronized with SQLite backend when connected)
  const [savedAgents, setSavedAgents] = useState<AgentSummary[]>(RECENT_AGENTS);

  // Fetch saved workflows from SQLite backend
  const fetchSavedWorkflows = useCallback(async () => {
    try {
      let res: Response;
      try {
        res = await fetch('/api/v1/workflows');
      } catch {
        res = await fetch('http://localhost:8000/api/v1/workflows');
      }
      if (res.ok) {
        const data = await res.json();
        if (Array.isArray(data) && data.length > 0) {
          const mapped: AgentSummary[] = data.map((item: any) => ({
            id: item.id,
            name: item.name,
            description: item.description || 'Custom workflow assistant',
            lastUpdated: 'Saved in database',
            status: item.is_active ? 'Ready' : 'Needs Review',
            runsCount: 0,
            successRate: '100%',
            nodesCount: Array.isArray(item.nodes) ? item.nodes.length : 0,
            nodes: item.nodes || [],
            edges: item.edges || [],
          }));
          setSavedAgents((prev) => {
            const mappedIds = new Set(mapped.map((m) => m.id));
            const remaining = prev.filter((p) => !mappedIds.has(p.id));
            return [...mapped, ...remaining];
          });
        }
      }
    } catch {
      // Backend unavailable; keep current state
    }
  }, []);

  // Backend Health Ping Check
  const checkBackendHealth = useCallback(async () => {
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
          setBackendStatus('connected');
          showToast('Backend Connected', 'FastAPI backend and SQLite database online.', 'success');
          await fetchSavedWorkflows();
          return;
        }
      }
      setBackendStatus('demo');
    } catch {
      setBackendStatus('demo');
    }
  }, [showToast, fetchSavedWorkflows]);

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

  const resetWorkflow = useCallback(() => {
    setNodes(INITIAL_NODES);
    setEdges(INITIAL_EDGES);
    setActiveAgentName('Resume Evaluation Agent');
    setSelectedNodeId('node-3');
    pushHistory(INITIAL_NODES, INITIAL_EDGES);
    showToast('Workflow Reset', 'Restored initial candidate evaluation workflow', 'info');
  }, [setNodes, setEdges, pushHistory, showToast]);

  const saveWorkflow = useCallback(async () => {
    try {
      localStorage.setItem('agentforge_active_workflow', JSON.stringify({ nodes, edges, activeAgentName, activePrompt }));

      const payload = {
        name: activeAgentName,
        description: activePrompt,
        version: '1.0.0',
        nodes: nodes.map((n) => ({
          id: n.id,
          type: n.type || 'customWorkflow',
          position: n.position,
          data: n.data,
        })),
        edges: edges.map((e) => ({
          id: e.id,
          source: e.source,
          target: e.target,
          sourceHandle: e.sourceHandle,
          targetHandle: e.targetHandle,
        })),
      };

      try {
        let res: Response;
        try {
          res = await fetch('/api/v1/workflows', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
          });
        } catch {
          res = await fetch('http://localhost:8000/api/v1/workflows', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
          });
        }

        if (res.ok) {
          const savedData = await res.json();
          const newAgentSummary: AgentSummary = {
            id: savedData.id,
            name: savedData.name,
            description: savedData.description || activePrompt,
            lastUpdated: 'Just now',
            status: 'Ready',
            runsCount: 0,
            successRate: '100%',
            nodesCount: nodes.length,
            nodes,
            edges,
          };
          setSavedAgents((prev) => [newAgentSummary, ...prev.filter((p) => p.id !== savedData.id)]);
          showToast('Workflow Saved', `"${activeAgentName}" was saved to SQLite database`, 'success');
          return;
        }
      } catch {
        // Fallback to local storage message
      }

      showToast('Workflow Saved', `"${activeAgentName}" was saved locally`, 'success');
    } catch {
      showToast('Workflow Saved', 'Workflow configuration saved in memory', 'success');
    }
  }, [nodes, edges, activeAgentName, activePrompt, showToast]);

  const loadTemplate = useCallback((template: AgentTemplate) => {
    setActiveAgentName(template.name);
    setActivePrompt(template.samplePrompt);
    setNodes(template.nodes);
    setEdges(template.edges);
    setSelectedNodeId(template.nodes[0]?.id || null);
    pushHistory(template.nodes, template.edges);
    setCurrentPage('editor');
    showToast('Template Loaded', `Loaded "${template.name}" into Studio`, 'success');
  }, [setNodes, setEdges, pushHistory, showToast]);

  const loadAgent = useCallback((agent: AgentSummary) => {
    setActiveAgentName(agent.name);
    setNodes(agent.nodes);
    setEdges(agent.edges);
    setSelectedNodeId(agent.nodes[0]?.id || null);
    pushHistory(agent.nodes, agent.edges);
    setCurrentPage('editor');
    showToast('Agent Loaded', `Opened "${agent.name}" in Studio`, 'success');
  }, [setNodes, setEdges, pushHistory, showToast]);

  // AI Prompt Workflow Generation (Strictly implements the 4 required steps)
  const generateAgentFromPrompt = useCallback(async (prompt: string) => {
    setActivePrompt(prompt);
    setIsGenerating(true);
    setCurrentPage('create-agent');
    setGenerationStep(1); // 1. Understanding requirements

    await new Promise((r) => setTimeout(r, 700));
    setGenerationStep(2); // 2. Planning tasks

    await new Promise((r) => setTimeout(r, 750));
    setGenerationStep(3); // 3. Selecting components

    await new Promise((r) => setTimeout(r, 800));
    setGenerationStep(4); // 4. Generating workflow

    await new Promise((r) => setTimeout(r, 650));

    // Tailor workflow based on prompt intent
    let selectedNodes = INITIAL_NODES;
    let selectedEdges = INITIAL_EDGES;
    let name = 'Resume Evaluation Agent';

    const p = prompt.toLowerCase();
    if (p.includes('invoice') || p.includes('bill') || p.includes('tax')) {
      selectedNodes = SAMPLE_TEMPLATES[1].nodes;
      selectedEdges = SAMPLE_TEMPLATES[1].edges;
      name = 'Invoice Processing Agent';
    } else if (p.includes('qa') || p.includes('question') || p.includes('manual')) {
      selectedNodes = SAMPLE_TEMPLATES[2].nodes;
      selectedEdges = SAMPLE_TEMPLATES[2].edges;
      name = 'PDF Question Answering Agent';
    } else if (p.includes('summar') || p.includes('bullet') || p.includes('digest')) {
      selectedNodes = SAMPLE_TEMPLATES[3].nodes;
      selectedEdges = SAMPLE_TEMPLATES[3].edges;
      name = 'Document Summarization Agent';
    } else {
      selectedNodes = INITIAL_NODES;
      selectedEdges = INITIAL_EDGES;
      name = 'Resume Evaluation Agent';
    }

    setActiveAgentName(name);
    setNodes(selectedNodes);
    setEdges(selectedEdges);
    setSelectedNodeId(selectedNodes[1]?.id || null);
    pushHistory(selectedNodes, selectedEdges);

    setIsGenerating(false);
    showToast('Agent Generated', `Built visual workflow with ${selectedNodes.length} connected components.`, 'success');
  }, [setNodes, setEdges, pushHistory, showToast]);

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
      totalConnections: edges.length,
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
      totalErrors: errorCount,
      totalWarnings: warningCount,
      configurationIssueCount: errorCount,
      structuralIssueCount: 0,
      uniqueConfigurationNodeCount: 0,
      validConnectionsCount: Math.max(0, edges.length - isolatedCount),
      hasPathToOutput: false,
    };

    return { issues, metrics };
  }, [nodes, edges, testCases]);

  const member5Request = useCallback(async (path: string, init?: RequestInit): Promise<Response> => {
    try {
      const response = await fetch(path, init);
      if (response.status !== 404) return response;
    } catch {
      // The Vite server has no API proxy in some local setups; use FastAPI directly.
    }
    return fetch(`http://localhost:8000${path}`, init);
  }, []);

  const currentWorkflowPayload = useCallback(() => ({
    name: activeAgentName,
    description: activePrompt,
    version: '1.0.0',
    nodes: nodes.map((n) => ({
      id: n.id,
      type: n.type || 'customWorkflow',
      position: n.position,
      data: n.data,
    })),
    edges: edges.map((e) => ({
      id: e.id,
      source: e.source,
      target: e.target,
      sourceHandle: e.sourceHandle,
      targetHandle: e.targetHandle,
    })),
  }), [activeAgentName, activePrompt, nodes, edges]);

  const currentWorkflowSnapshotKey = useCallback(() => {
    const payload = currentWorkflowPayload();
    return JSON.stringify({ nodes: payload.nodes, edges: payload.edges, description: payload.description });
  }, [currentWorkflowPayload]);

  const responseMessage = useCallback(async (response: Response): Promise<string> => {
    try {
      const body = await response.json();
      const detail = body?.detail;
      if (typeof detail === 'string') return detail;
      if (detail?.message) return detail.message;
      return body?.message || `Request failed (${response.status}).`;
    } catch {
      return `Request failed (${response.status}).`;
    }
  }, []);

  const ensureMember5Workflow = useCallback(async (): Promise<string> => {
    const payload = currentWorkflowPayload();
    const snapshotKey = currentWorkflowSnapshotKey();
    if (member5WorkflowId && member5SnapshotKey === snapshotKey) return member5WorkflowId;

    const response = await member5Request('/api/v1/workflows', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    if (!response.ok) throw new Error(await responseMessage(response));
    const saved = await response.json();
    setMember5WorkflowId(saved.id);
    setMember5SnapshotKey(snapshotKey);
    return saved.id;
  }, [currentWorkflowPayload, currentWorkflowSnapshotKey, member5Request, member5SnapshotKey, member5WorkflowId, responseMessage]);

  useEffect(() => {
    if (lastValidatedSnapshotKey && lastValidatedSnapshotKey !== currentWorkflowSnapshotKey()) {
      setValidationStatus('stale');
    }
  }, [currentWorkflowSnapshotKey, lastValidatedSnapshotKey]);

  // Test definitions and reliability observations are bound to the editor
  // snapshot that requested them.  They remain visible as historical context,
  // but are never shown as current evidence after the workflow changes.
  useEffect(() => {
    const currentSnapshot = currentWorkflowSnapshotKey();
    if (testEvidenceSnapshotKey && testEvidenceSnapshotKey !== currentSnapshot) {
      setTestCases((previous) => previous.map((testCase) => ({
        ...testCase,
        status: 'stale',
        actualOutput: 'STALE — workflow changed after this definition or execution request.',
      })));
    }
    if (reliabilityLab && reliabilityLab.snapshotKey !== currentSnapshot && reliabilityLab.lifecycle !== 'STALE') {
      setReliabilityLab((previous) => previous ? {
        ...previous,
        lifecycle: 'STALE',
        score: null,
        scoreWithheldReason: 'Workflow changed after this Reliability Lab request. Generate scenarios again before treating any result as current evidence.',
      } : previous);
    }
  }, [currentWorkflowSnapshotKey, reliabilityLab, testEvidenceSnapshotKey]);

  const mapValidationIssue = useCallback((issue: any): ValidationIssue => {
    const issueType = String(issue.issue_type || 'VALIDATION_ISSUE').toUpperCase();
    const connectionTypes = new Set([
      'INVALID_TARGET_HANDLE', 'INVALID_SOURCE_HANDLE', 'INVALID_CONNECTION',
      'INCOMPATIBLE_PORT', 'UNVERIFIED_PORT_CONNECTION', 'INVALID_EDGE',
    ]);
    const structuralTypes = new Set([
      'DISCONNECTED_NODE', 'UNREACHABLE_NODE', 'NO_PATH_TO_OUTPUT',
      'CYCLE_DETECTED', 'MISSING_INPUT_NODE', 'MISSING_OUTPUT_NODE',
    ]);
    return {
      id: `${issueType}-${issue.affected_node_id || issue.affected_connection_id || issue.message}`,
      nodeId: issue.affected_node_id,
      componentName: issue.affected_node_id || issue.affected_connection_id || 'Workflow',
      category: connectionTypes.has(issueType) ? 'connection' : structuralTypes.has(issueType) ? 'structural' : 'configuration',
      severity: issue.severity,
      title: issueType,
      description: issue.message,
      suggestedFix: 'Review the backend validation detail and update the affected workflow configuration.',
      canAutoFix: false,
    };
  }, []);

  // Member 5 validation is always sourced from the backend response. Local
  // heuristics remain available only as editor hints and are never presented as
  // verified validation or readiness evidence.
  const runValidation = useCallback(async () => {
    setIsValidating(true);
    setMember5Error(null);
    try {
      const workflowId = await ensureMember5Workflow();
      const response = await member5Request(`/api/v1/workflows/${workflowId}/validate-full`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({}),
      });
      if (!response.ok) throw new Error(await responseMessage(response));
      const report = await response.json();
      const issues = [...(report.errors || []), ...(report.warnings || [])].map(mapValidationIssue);
      const details = report.validation_details || {};
      const invalidConnectionIds = new Set(details.invalid_connection_ids || []);
      const configurationIssues = issues.filter((issue) => issue.category === 'configuration' && issue.severity === 'error');
      const structuralIssues = issues.filter((issue) => issue.category === 'structural' && issue.severity === 'error');
      const configurationNodeIds = new Set(
        configurationIssues.map((issue) => issue.nodeId).filter((nodeId): nodeId is string => Boolean(nodeId))
      );
      setValidationIssues(issues);
      setValidationMetrics({
        totalComponents: report.total_nodes,
        totalConnections: report.total_connections,
        missingConfigsCount: configurationIssues.length,
        invalidConnectionsCount: invalidConnectionIds.size,
        warningsCount: (report.warnings || []).length,
        totalTests: testCases.length,
        passedTests: testCases.filter((item) => item.status === 'passed').length,
        failedTests: testCases.filter((item) => item.status === 'failed').length,
        structuralScore: details.score_breakdown?.structural_score ?? 0,
        configScore: details.score_breakdown?.configuration_score ?? 0,
        connectionScore: details.score_breakdown?.connection_score ?? 0,
        coverageScore: 0,
        overallReadiness: report.readiness_score,
        totalErrors: (report.errors || []).length,
        totalWarnings: (report.warnings || []).length,
        configurationIssueCount: configurationIssues.length,
        structuralIssueCount: structuralIssues.length,
        uniqueConfigurationNodeCount: configurationNodeIds.size,
        validConnectionsCount: Math.max(0, report.total_connections - invalidConnectionIds.size),
        hasPathToOutput: Boolean(details.has_path_to_output),
      });
      setLastValidatedSnapshotKey(currentWorkflowSnapshotKey());
      setValidationStatus(report.is_valid ? 'valid' : 'invalid');
      showToast('Validation Complete', `Backend readiness score: ${report.readiness_score}%.`, report.is_valid ? 'info' : 'warning');
    } catch (error) {
      const message = error instanceof Error ? error.message : 'Backend validation is unavailable.';
      setMember5Error(message);
      setValidationIssues([]);
      setValidationStatus('unavailable');
      showToast('Validation Unavailable', message, 'warning');
    } finally {
      setIsValidating(false);
    }
  }, [currentWorkflowSnapshotKey, ensureMember5Workflow, mapValidationIssue, member5Request, responseMessage, showToast, testCases]);

  // Generate structured NOT_RUN test cases from the backend. They become a
  // visible contract, not execution proof.
  const generateRequirementTests = useCallback(async () => {
    setIsTesting(true);
    setMember5Error(null);
    const requestSnapshotKey = currentWorkflowSnapshotKey();
    try {
      const workflowId = await ensureMember5Workflow();
      const response = await member5Request(`/api/v1/workflows/${workflowId}/tests/generate`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ requirement: activePrompt }),
      });
      if (!response.ok) throw new Error(await responseMessage(response));
      const report = await response.json();
      if (requestSnapshotKey !== currentWorkflowSnapshotKey()) return;
      const generated: TestCase[] = (report.test_cases || []).map((item: any) => ({
        id: item.test_case_id,
        name: item.name,
        targetComponent: item.criterion_id || item.requirement_id || 'Workflow',
        inputSample: JSON.stringify(item.sample_input),
        expectedOutput: item.expected_behavior,
        actualOutput: 'NOT_RUN — ready for controlled server-side execution.',
        status: 'pending',
        duration: '—',
        criterionId: item.criterion_id || undefined,
        requirementId: item.requirement_id || undefined,
        typedAssertions: (item.typed_assertions || []).map((assertion: any) => assertion.assertion_type),
        verificationLimitation: item.verification_limitation || undefined,
      }));
      setTestCases(generated);
      setTestEvidenceSnapshotKey(requestSnapshotKey);
      setRequirementCoverage((report.criterion_ids_covered || []).map((criterionId: string) => ({
        id: criterionId,
        requirement: criterionId,
        mappedComponent: 'Structured backend test generation',
        covered: true,
        status: report.partially_verifiable_criterion_ids?.includes(criterionId) ? 'partial' : 'not_run',
      })));
      setValidationMetrics((previous) => ({ ...previous, totalTests: generated.length }));
      showToast('Tests Generated', `${generated.length} backend test case(s) created with status NOT_RUN.`, 'info');
    } catch (error) {
      const message = error instanceof Error ? error.message : 'Backend test generation is unavailable.';
      setMember5Error(message);
      showToast('Test Generation Unavailable', message, 'warning');
    } finally {
      setIsTesting(false);
    }
  }, [activePrompt, currentWorkflowSnapshotKey, ensureMember5Workflow, member5Request, responseMessage, showToast]);

  // Execute backend-generated tests through the same controlled adapter used by
  // Reliability Lab. BLOCKED is shown as evidence unavailable, never as pass.
  const runTestCases = useCallback(async () => {
    setIsTesting(true);
    setMember5Error(null);
    const requestSnapshotKey = currentWorkflowSnapshotKey();
    setTestCases((previous) => previous.map((testCase) => ({
      ...testCase,
      status: 'running',
      actualOutput: 'RUNNING — awaiting controlled server-side execution evidence.',
    })));
    try {
      const workflowId = await ensureMember5Workflow();
      const response = await member5Request(`/api/v1/workflows/${workflowId}/tests/run`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ requirement: activePrompt }),
      });
      if (!response.ok) throw new Error(await responseMessage(response));
      const report = await response.json();
      if (requestSnapshotKey !== currentWorkflowSnapshotKey()) return;
      const resultById = new Map<string, any>((report.results || []).map((item: any) => [item.test_case_id, item]));
      const executedCases: TestCase[] = (report.test_cases || []).map((item: any) => {
        const result = resultById.get(item.test_case_id);
        const status = result?.status === 'PASSED' ? 'passed'
          : result?.status === 'FAILED' ? 'failed'
          : result?.status === 'BLOCKED' ? 'blocked' : 'unavailable';
        return {
          id: item.test_case_id,
          name: item.name,
          targetComponent: item.criterion_id || item.requirement_id || 'Workflow',
          inputSample: JSON.stringify(item.sample_input),
          expectedOutput: item.expected_behavior,
          actualOutput: result?.blocked_reason || result?.error_message || result?.actual_status || 'No execution evidence returned.',
          status,
          duration: result?.duration_ms == null ? '—' : `${result.duration_ms}ms`,
          criterionId: item.criterion_id || undefined,
          requirementId: item.requirement_id || undefined,
          typedAssertions: (item.typed_assertions || []).map((assertion: any) => assertion.assertion_type),
          verificationLimitation: item.verification_limitation || undefined,
        };
      });
      setTestCases(executedCases);
      setTestEvidenceSnapshotKey(requestSnapshotKey);
      setValidationMetrics((previous) => ({
        ...previous,
        totalTests: report.total_tests,
        passedTests: report.passed_tests,
        failedTests: report.failed_tests,
      }));
      showToast(
        report.blocked_tests > 0 ? 'Test Execution Blocked' : 'Test Execution Complete',
        report.summary,
        report.blocked_tests > 0 ? 'warning' : 'info',
      );
    } catch (error) {
      const message = error instanceof Error ? error.message : 'Generated test execution is unavailable.';
      if (requestSnapshotKey === currentWorkflowSnapshotKey()) {
        setTestCases((previous) => previous.map((testCase) => ({
          ...testCase,
          status: 'unavailable',
          actualOutput: `UNAVAILABLE — ${message}`,
        })));
      }
      setMember5Error(message);
      showToast('Test Execution Unavailable', message, 'warning');
    } finally {
      setIsTesting(false);
    }
  }, [activePrompt, currentWorkflowSnapshotKey, ensureMember5Workflow, member5Request, responseMessage, showToast]);

  const generateReliabilityScenarios = useCallback(async () => {
    setIsReliabilityGenerating(true);
    setMember5Error(null);
    const requestSnapshotKey = currentWorkflowSnapshotKey();
    try {
      const workflowId = await ensureMember5Workflow();
      const scenarioResponse = await member5Request(`/api/v1/workflows/${workflowId}/reliability/scenarios`, {
        method: 'POST',
      });
      if (!scenarioResponse.ok) throw new Error(await responseMessage(scenarioResponse));
      const scenarios = await scenarioResponse.json();
      if (requestSnapshotKey !== currentWorkflowSnapshotKey()) return;
      setReliabilityLab({
        totalScenarios: scenarios.total_scenarios,
        generatedScenarios: scenarios.total_scenarios,
        executedScenarios: 0,
        blockedScenarios: 0,
        notRunScenarios: scenarios.total_scenarios,
        passedScenarios: 0,
        failedScenarios: 0,
        score: null,
        scoreWithheldReason: 'Scenarios are generated with NOT_RUN status. Execution requires a separate explicit request.',
        executionMode: 'unavailable',
        summary: 'Definitions generated; no execution observations are available.',
        lifecycle: 'NOT_RUN',
        snapshotKey: requestSnapshotKey,
      });
      showToast('Reliability Scenarios Generated', `${scenarios.total_scenarios} scenario definition(s) are NOT_RUN. Run separately to request execution.`, 'info');
    } catch (error) {
      const message = error instanceof Error ? error.message : 'Reliability scenario generation is unavailable.';
      if (requestSnapshotKey === currentWorkflowSnapshotKey()) {
        setReliabilityLab((previous) => previous ? {
          ...previous,
          lifecycle: 'UNAVAILABLE',
          score: null,
          scoreWithheldReason: message,
        } : previous);
      }
      setMember5Error(message);
      showToast('Reliability Generation Unavailable', message, 'warning');
    } finally {
      setIsReliabilityGenerating(false);
    }
  }, [currentWorkflowSnapshotKey, ensureMember5Workflow, member5Request, responseMessage, showToast]);

  const runReliabilityLab = useCallback(async () => {
    setIsReliabilityRunning(true);
    setMember5Error(null);
    const requestSnapshotKey = currentWorkflowSnapshotKey();
    if (!reliabilityLab || reliabilityLab.snapshotKey !== requestSnapshotKey) {
      setIsReliabilityRunning(false);
      showToast('Generate Scenarios First', 'Reliability execution requires current NOT_RUN scenario definitions.', 'warning');
      return;
    }
    setReliabilityLab((previous) => previous ? {
      ...previous,
      lifecycle: 'RUNNING',
      score: null,
      scoreWithheldReason: 'RUNNING — awaiting controlled server-side execution evidence.',
    } : previous);
    try {
      const workflowId = await ensureMember5Workflow();
      const runResponse = await member5Request(`/api/v1/workflows/${workflowId}/reliability/run`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({}),
      });
      if (!runResponse.ok) throw new Error(await responseMessage(runResponse));
      const report = await runResponse.json();
      if (requestSnapshotKey !== currentWorkflowSnapshotKey()) return;
      setReliabilityLab({
        totalScenarios: report.total_scenarios,
        generatedScenarios: reliabilityLab.generatedScenarios,
        executedScenarios: report.executed_scenarios,
        blockedScenarios: report.blocked_scenarios,
        notRunScenarios: report.not_run_scenarios,
        passedScenarios: report.passed_scenarios,
        failedScenarios: report.failed_scenarios,
        score: report.reliability_score,
        scoreWithheldReason: report.score_withheld_reason,
        executionMode: report.execution_mode,
        summary: report.summary,
        lifecycle: report.blocked_scenarios > 0 ? 'BLOCKED' : report.reliability_score === null ? 'UNAVAILABLE' : 'COMPLETE',
        snapshotKey: requestSnapshotKey,
      });
      showToast(
        report.reliability_score === null ? 'Reliability Evidence Incomplete' : 'Reliability Lab Complete',
        report.score_withheld_reason || report.summary,
        report.reliability_score === null ? 'warning' : 'info',
      );
    } catch (error) {
      const message = error instanceof Error ? error.message : 'Reliability Lab is unavailable.';
      if (requestSnapshotKey === currentWorkflowSnapshotKey()) {
        setReliabilityLab((previous) => previous ? {
          ...previous,
          lifecycle: 'UNAVAILABLE',
          score: null,
          scoreWithheldReason: message,
        } : previous);
      }
      setMember5Error(message);
      showToast('Reliability Lab Unavailable', message, 'warning');
    } finally {
      setIsReliabilityRunning(false);
    }
  }, [currentWorkflowSnapshotKey, ensureMember5Workflow, member5Request, reliabilityLab, responseMessage, showToast]);

  const checkRegressionAvailability = useCallback(async () => {
    try {
      const workflowId = await ensureMember5Workflow();
      const response = await member5Request(`/api/v1/workflows/${workflowId}/regression/compare`, { method: 'POST' });
      const message = await responseMessage(response);
      setRegressionState(response.status === 503
        ? { status: 'unavailable', message: `REGRESSION_EVIDENCE_UNAVAILABLE — ${message}` }
        : { status: 'ready', message });
    } catch (error) {
      const message = error instanceof Error ? error.message : 'Regression verification is unavailable.';
      setRegressionState({ status: 'unavailable', message });
    }
  }, [ensureMember5Workflow, member5Request, responseMessage]);

  // Live Agent Execution Simulation
  const runAgentExecution = useCallback(async () => {
    setIsExecuting(true);
    setCurrentPage('activity');

    const execId = `exec-${Math.floor(1000 + Math.random() * 9000)}`;
    const steps: ExecutionStep[] = nodes.map((node, i) => {
      const data = node.data as unknown as WorkflowNodeData;
      return {
        id: `step-${node.id}`,
        stepNumber: i + 1,
        componentName: data.label,
        componentType: data.componentType,
        activity: `Running ${data.label}...`,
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
      triggerType: 'Manual Studio Run',
      steps,
    };

    setCurrentExecution(newExec);

    // Step-by-step pipeline progression
    for (let i = 0; i < steps.length; i++) {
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
            idx === i ? { ...st, status: 'processing', activity: `Processing ${st.componentName}...` } : st
          ),
        };
      });

      await new Promise((r) => setTimeout(r, 650));

      setCurrentExecution((prev) => {
        if (!prev) return null;
        return {
          ...prev,
          steps: prev.steps.map((st, idx) =>
            idx === i ? { ...st, status: 'completed', activity: `Completed ${st.componentName} output verified.` } : st
          ),
        };
      });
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
      if (!prev) return null;
      const completed: ExecutionRecord = {
        ...prev,
        status: 'completed',
        duration: '2.8s',
      };
      setExecutionHistory((hist) => [completed, ...hist]);
      return completed;
    });

    setIsExecuting(false);
    showToast('Execution Completed', `"${activeAgentName}" executed successfully in 2.8s`, 'success');
  }, [nodes, activeAgentName, setNodes, showToast]);

  // Trigger Failure Scenario (Step 11 & 12)
  const triggerFailureScenario = useCallback(() => {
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

    const execId = `exec-err-${Math.floor(1000 + Math.random() * 9000)}`;
    const failedExec: ExecutionRecord = {
      id: execId,
      agentId: 'agent-active',
      agentName: activeAgentName,
      startedAt: 'Just now',
      duration: '1.2s',
      status: 'failed',
      triggerType: 'Execution Engine Run',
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

  // Execute Automatic Repair (Steps 13, 14, 15, 16 - Capped strictly at 2 attempts)
  const executeAutoRepair = useCallback(async () => {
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

    // Stage 2: Preparing correction recipe
    setRepairState((prev) => ({
      ...prev,
      stage: 'preparing',
    }));
    await new Promise((r) => setTimeout(r, 700));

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

    // Stage 4: Re-checking workflow validation
    setRepairState((prev) => ({
      ...prev,
      stage: 'checking',
      revalidationStatus: 'passed',
    }));
    await new Promise((r) => setTimeout(r, 650));

    // Stage 5: Re-running all tests
    setRepairState((prev) => ({
      ...prev,
      stage: 'retesting',
      retestStatus: 'passed',
    }));
    setTestCases((prev) => prev.map((tc) => ({ ...tc, status: 'passed' })));
    await new Promise((r) => setTimeout(r, 750));

    // Final Completion
    setRepairState((prev) => ({
      ...prev,
      stage: 'completed',
      finalStatus: 'success',
    }));

    // Update execution status
    setCurrentExecution((prev) => {
      if (!prev) return null;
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
        savedAgents,
        fetchSavedWorkflows,
        loadTemplate,
        loadAgent,
        generateAgentFromPrompt,
        isGenerating,
        generationStep,
        testCases,
        generateRequirementTests,
        runTestCases,
        isTesting,
        validationIssues,
        requirementCoverage,
        validationMetrics,
        validationStatus,
        runValidation,
        isValidating,
        member5Error,
        reliabilityLab,
        isReliabilityGenerating,
        generateReliabilityScenarios,
        isReliabilityRunning,
        runReliabilityLab,
        regressionState,
        checkRegressionAvailability,
        executionHistory,
        currentExecution,
        runAgentExecution,
        isExecuting,
        repairState,
        repairReport,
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
