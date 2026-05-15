import React, { useState, useEffect, useRef, useMemo, useCallback } from 'react';
import { motion, AnimatePresence, useSpring, useTransform, Reorder } from 'framer-motion';
import { 
  Play, Pause, Square, Settings, Activity, 
  Terminal, LayoutDashboard, FileText, Gamepad2, 
  Plus, Trash2, Save, Upload, MoveVertical, Clock, 
  Zap, 
  Wifi, WifiOff, RefreshCw, Edit2, Lock, FileType
} from 'lucide-react';

// --- é…ç½®ä¸Žå¸¸é‡ ---
const COLORS = {
  bg: '#09090b', 
  panelBg: 'rgba(24, 24, 27, 0.4)',
  primary: '#3b82f6', // Blue (A)
  secondary: '#22c55e', // Green (B)
  accent: '#f97316', 
  danger: '#ef4444', 
  text: '#FFFFFF',
  border: 'rgba(255, 255, 255, 0.08)'
};

const INITIAL_SEQUENCE = [
  { id: '1', type: "MOVE_A", pos: 30.0, speed: 50.0, force: 100.0 },
  { id: '2', type: "DELAY", time: 1.0 },
  { id: '3', type: "MOVE_A", pos: 0.0, speed: 50.0, force: 100.0 },
  { id: '4', type: "MOVE_B", pos: 30.0, speed: 50.0, force: 100.0 },
  { id: '5', type: "DELAY", time: 1.0 },
  { id: '6', type: "MOVE_B", pos: 0.0, speed: 50.0, force: 100.0 },
];

const SIMULATION_TICK_MS = 50;
const MAX_LOGS = 120;
const LOCKED_STATES = new Set(['RUNNING', 'PAUSED', 'HOMING']);
const STARTABLE_STATES = new Set(['IDLE', 'STOPPED', 'FINISHED', 'ERROR']);
const AXIS_KEYS = ['A', 'B', 'C', 'D'];
const DEFAULT_CYCLE_TOTAL = 200;
const MAX_SAFETY_LIMIT_MA = 200000;
const FLOW_AUTOSAVE_KEY_PREFIX = 'tube_flow:autosave:v3';
const APP_TITLE = 'mEES Tubing Lifetime Test Tool rev1.0';

const buildSequenceStorageKey = (name, group = 'g1') => {
  const normalized = String(name || 'sequence_01').trim() || 'sequence_01';
  const normalizedGroup = String(group || 'g1').toLowerCase() === 'g2' ? 'g2' : 'g1';
  return `tube_sequence:${normalizedGroup}:${normalized}`;
};
const buildLastSequenceStorageKey = (group = 'g1') => {
  const normalizedGroup = String(group || 'g1').toLowerCase() === 'g2' ? 'g2' : 'g1';
  return `tube_sequence:last_name:${normalizedGroup}`;
};
const buildFlowAutosaveKey = (group = 'g1') => {
  const normalizedGroup = String(group || 'g1').toLowerCase() === 'g2' ? 'g2' : 'g1';
  return `${FLOW_AUTOSAVE_KEY_PREFIX}:${normalizedGroup}`;
};
const DEFAULT_ENGINE_CONFIG = {
  simulation_mode: true,
  axisA: { port: 'COM3', slave_id: 1, home_direction: 0, home_timeout_s: 20, stroke_max_mm: 30, housing_max_mm: 30, max_speed_mm_s: 300, accel_pct: 50, axis_mode: 'auto' },
  axisB: { port: 'COM4', slave_id: 2, home_direction: 0, home_timeout_s: 20, stroke_max_mm: 30, housing_max_mm: 30, max_speed_mm_s: 300, accel_pct: 50, axis_mode: 'auto' },
  axisC: { port: 'COM5', slave_id: 3, home_direction: 0, home_timeout_s: 20, stroke_max_mm: 30, housing_max_mm: 30, max_speed_mm_s: 300, accel_pct: 50, axis_mode: 'auto' },
  axisD: { port: 'COM6', slave_id: 4, home_direction: 0, home_timeout_s: 20, stroke_max_mm: 30, housing_max_mm: 30, max_speed_mm_s: 300, accel_pct: 50, axis_mode: 'auto' },
};

const DEFAULT_SAFETY_LIMITS = {
  axisA: 20000,
  axisB: 20000,
  axisC: 20000,
  axisD: 20000,
};

const buildConnectFormFromConfig = (config = DEFAULT_ENGINE_CONFIG) => ({
  A: { port: config?.axisA?.port || 'COM3', slave_id: safeNumber(config?.axisA?.slave_id, 1) },
  B: { port: config?.axisB?.port || 'COM4', slave_id: safeNumber(config?.axisB?.slave_id, 2) },
  C: { port: config?.axisC?.port || 'COM5', slave_id: safeNumber(config?.axisC?.slave_id, 3) },
  D: { port: config?.axisD?.port || 'COM6', slave_id: safeNumber(config?.axisD?.slave_id, 4) },
});

const isMoveStep = (stepType) => stepType === 'MOVE_A' || stepType === 'MOVE_B' || stepType === 'MOVE_C' || stepType === 'MOVE_D';
const GROUP_AXIS_TYPES = {
  g1: ['MOVE_A', 'MOVE_B'],
  g2: ['MOVE_C', 'MOVE_D'],
};
const GROUP_TO_AXES = {
  g1: ['A', 'B'],
  g2: ['C', 'D'],
};

const normalizeStepTypeForGroup = (stepType, group) => {
  const type = String(stepType || '').toUpperCase();
  if (group === 'g2') {
    if (type === 'MOVE_A') return 'MOVE_C';
    if (type === 'MOVE_B') return 'MOVE_D';
  } else {
    if (type === 'MOVE_C') return 'MOVE_A';
    if (type === 'MOVE_D') return 'MOVE_B';
  }
  return type;
};

const cloneSequenceForGroup = (sequence, group) => (
  Array.isArray(sequence)
    ? sequence.map((step, index) => ({
      ...step,
      id: step?.id ?? `${group}-${index}-${Date.now()}`,
      type: normalizeStepTypeForGroup(step?.type, group),
    }))
    : []
);

const defaultSequenceForGroup = (group) => cloneSequenceForGroup(INITIAL_SEQUENCE, group);

const safeNumber = (value, fallback = 0) => {
  const n = Number(value);
  return Number.isFinite(n) ? n : fallback;
};

const getAxisStrokeLimit = (config, axisLabel) => {
  const axisKey = `axis${String(axisLabel || '').toUpperCase()}`;
  const housing = safeNumber(config?.[axisKey]?.housing_max_mm, NaN);
  const legacy = safeNumber(config?.[axisKey]?.stroke_max_mm, 30);
  const maxMm = Number.isFinite(housing) ? housing : legacy;
  return Math.max(1, maxMm);
};

const sanitizeFileName = (name, fallback = 'run_result') => {
  const trimmed = String(name || '').trim();
  const cleaned = trimmed.replace(/[\\/:*?"<>|]+/g, '_');
  return cleaned || fallback;
};

const getBackendBaseUrl = () => {
  if (typeof window === 'undefined') return '';
  const stored = String(window.localStorage?.getItem('tube_backend_base_url') || '').trim();
  if (stored) return stored.replace(/\/+$/, '');
  if (window.location.protocol === 'file:') return 'http://localhost:8000';
  return `${window.location.protocol}//${window.location.host}`;
};

const apiUrl = (path) => {
  const p = String(path || '');
  if (/^https?:\/\//i.test(p)) return p;
  const base = getBackendBaseUrl();
  if (!base) return p;
  return `${base}${p.startsWith('/') ? '' : '/'}${p}`;
};

const wsUrl = (path = '/ws') => {
  const base = getBackendBaseUrl();
  if (!base) return path;
  return base.replace(/^http/i, 'ws') + (path.startsWith('/') ? path : `/${path}`);
};

const apiFetch = (path, init) => fetch(apiUrl(path), init);

const buildManualMoveByAxis = (config = DEFAULT_ENGINE_CONFIG) => ({
  A: {
    pos: 10,
    speed: 50,
    accel: Math.max(0, Math.min(100, safeNumber(config?.axisA?.accel_pct, 50))),
    push_stroke: 0,
    force: 50,
  },
  B: {
    pos: 10,
    speed: 50,
    accel: Math.max(0, Math.min(100, safeNumber(config?.axisB?.accel_pct, 50))),
    push_stroke: 0,
    force: 50,
  },
});

const normalizeAxisTelemetry = (axis = {}) => ({
  pos: safeNumber(axis.pos_mm, 0),
  target: safeNumber(axis.target_mm, 0),
  force: safeNumber(axis.current_ma, 0) / 30,
  force_out: safeNumber(axis.force_pct_out, 0),
});

const normalizeRunState = (state) => {
  const text = String(state || 'IDLE').trim().toUpperCase();
  return text || 'IDLE';
};

const validateSequence = (sequence, totalCycles, runtimeConfig) => {
  const errors = [];
  const cycles = safeNumber(totalCycles, 0);
  if (!Number.isInteger(cycles) || cycles < 1 || cycles > 100000) {
    errors.push('Cycles must be an integer in [1, 100000].');
  }

  sequence.forEach((step, idx) => {
    const stepNo = idx + 1;
    if (isMoveStep(step.type)) {
      const pos = safeNumber(step.pos, NaN);
      const speed = safeNumber(step.speed, NaN);
      const force = safeNumber(step.force, NaN);
      const axisLabel = String(step.type || '').split('_')[1] || 'A';
      const axisLimit = getAxisStrokeLimit(runtimeConfig, axisLabel);
      if (!Number.isFinite(pos) || pos < 0 || pos > axisLimit) {
        errors.push(`Step ${stepNo}: position must be in [0, ${axisLimit}] mm for axis ${axisLabel}.`);
      }
      if (!Number.isFinite(speed) || speed < 0 || speed > 100) {
        errors.push(`Step ${stepNo}: speed must be in [0, 100]%.`);
      }
      if (!Number.isFinite(force) || force < 0 || force > 100) {
        errors.push(`Step ${stepNo}: force must be in [0, 100]%.`);
      }
    } else if (step.type === 'DELAY') {
      const delay = safeNumber(step.time, NaN);
      if (!Number.isFinite(delay) || delay < 0 || delay > 600) {
        errors.push(`Step ${stepNo}: delay must be in [0, 600] s.`);
      }
    } else {
      errors.push(`Step ${stepNo}: unsupported type "${step.type}".`);
    }
  });

  return {
    valid: errors.length === 0,
    errors,
  };
};

async function postJson(path, payload = {}) {
  const response = await apiFetch(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });

  if (!response.ok) {
    const formatDetail = (detail) => {
      if (Array.isArray(detail)) {
        const text = detail
          .map((item) => formatDetail(item))
          .filter(Boolean)
          .join('; ');
        return text || '';
      }
      if (detail && typeof detail === 'object') {
        const known = detail.msg || detail.message || detail.detail;
        if (known) return formatDetail(known);
        if (Array.isArray(detail.loc) && detail.loc.length) {
          const loc = detail.loc.join('.');
          const msg = String(detail.type || 'validation_error');
          return `${loc}: ${msg}`;
        }
        try {
          return JSON.stringify(detail);
        } catch {
          return String(detail);
        }
      }
      if (detail == null) return '';
      return String(detail);
    };

    let detail = `HTTP ${response.status}`;
    try {
      const body = await response.json();
      detail = formatDetail(body.detail || body.msg || body.error || detail) || detail;
    } catch {
      // Keep default detail.
    }
    throw new Error(detail);
  }

  try {
    return await response.json();
  } catch {
    return { status: 'ok' };
  }
}

export default function App() {
  const [activeTab, setActiveTab] = useState('monitor'); 
  
  const [runState, setRunState] = useState('IDLE'); 
  
  const [simulateMode, setSimulateMode] = useState(true);
  const [backendConnected, setBackendConnected] = useState(false);
  const [deviceConnected, setDeviceConnected] = useState(false);
  const [backendSimulation, setBackendSimulation] = useState(null);
  const [currentStepIdx, setCurrentStepIdx] = useState(-1);
  const [cycleCount, setCycleCount] = useState({ current: 0, total: DEFAULT_CYCLE_TOTAL });
  const [selectedGroup, setSelectedGroup] = useState('g1');
  const [groupsStatus, setGroupsStatus] = useState({});
  const [axisBinding, setAxisBinding] = useState({});
  const [overcurrentLimits, setOvercurrentLimits] = useState(DEFAULT_SAFETY_LIMITS);
  const [isEditingCycles, setIsEditingCycles] = useState(false); 
  const [editTotalInput, setEditTotalInput] = useState(DEFAULT_CYCLE_TOTAL);

  const [fileName, setFileName] = useState('sequence_g1');

  const [cylA, setCylA] = useState({ pos: 0, target: 0, force: 0, force_out: 0 });
  const [cylB, setCylB] = useState({ pos: 0, target: 0, force: 0, force_out: 0 });
  const [sequence, setSequence] = useState(INITIAL_SEQUENCE);
  const [logs, setLogs] = useState(["System initialized.", "Ready."]);
  const [alarmHistory, setAlarmHistory] = useState([]);

  const [historyA, setHistoryA] = useState(new Array(60).fill(0));
  const [historyB, setHistoryB] = useState(new Array(60).fill(0));
  const [observedStrokeMaxMm, setObservedStrokeMaxMm] = useState({ A: 30, B: 30, C: 30, D: 30 });
  const [resultSaveTargetLabel, setResultSaveTargetLabel] = useState('Browser download');

  const wsRef = useRef(null);
  const reconnectTimerRef = useRef(null);
  const sequenceRef = useRef(sequence);
  const runStateRef = useRef(runState);
  const cylARef = useRef(cylA);
  const cylBRef = useRef(cylB);
  const deviceConnectedRef = useRef(deviceConnected);
  const backendSimulationRef = useRef(backendSimulation);
  const selectedGroupRef = useRef(selectedGroup);
  const previousGroupRef = useRef(selectedGroup);
  const flowDraftsRef = useRef({
    g1: {
      name: 'sequence_g1',
      cycles: DEFAULT_CYCLE_TOTAL,
      data: defaultSequenceForGroup('g1'),
    },
    g2: {
      name: 'sequence_g2',
      cycles: DEFAULT_CYCLE_TOTAL,
      data: defaultSequenceForGroup('g2'),
    },
  });
  const [showSettings, setShowSettings] = useState(false);
  const [panelAxis, setPanelAxis] = useState('A');
  const [resetAxis, setResetAxis] = useState('ALL');
  const [panelBusy, setPanelBusy] = useState(false);
  const [diagnostics, setDiagnostics] = useState(null);
  const [manualMoveByAxis, setManualMoveByAxis] = useState(buildManualMoveByAxis(DEFAULT_ENGINE_CONFIG));
  const [panelMove, setPanelMove] = useState(buildManualMoveByAxis(DEFAULT_ENGINE_CONFIG).A);
  const [availablePorts, setAvailablePorts] = useState([]);
  const [runtimeConfig, setRuntimeConfig] = useState(DEFAULT_ENGINE_CONFIG);
  const [connectForm, setConnectForm] = useState(buildConnectFormFromConfig(DEFAULT_ENGINE_CONFIG));
  const [connectBusy, setConnectBusy] = useState(false);
  const autoConnectTsRef = useRef(0);
  const autoConnectInFlightRef = useRef(null);
  const resultDirectoryHandleRef = useRef(null);

  useEffect(() => {
    document.title = APP_TITLE;
  }, []);

  const currentGroupSnapshot = groupsStatus?.[selectedGroup] || null;
  const normalizedRunState = normalizeRunState(currentGroupSnapshot?.state ?? 'IDLE');
  const displayAxes = GROUP_TO_AXES[selectedGroup] || ['A', 'B'];
  const displayMoveTypeLeft = `MOVE_${displayAxes[0]}`;
  const displayMoveTypeRight = `MOVE_${displayAxes[1]}`;
  const isLocked = LOCKED_STATES.has(normalizedRunState);
  const isStartableState = STARTABLE_STATES.has(normalizedRunState);
  const onlineHardwareReady = backendConnected && deviceConnected && backendSimulation === false;
  const isConnected = simulateMode || onlineHardwareReady;
  const validation = useMemo(
    () => validateSequence(sequence, cycleCount.total, runtimeConfig),
    [sequence, cycleCount.total, runtimeConfig],
  );

  const getAxisRuntimeMode = useCallback((axis) => {
    const key = `axis${String(axis || '').toUpperCase()}`;
    const mode = String(runtimeConfig?.[key]?.axis_mode || 'auto').toLowerCase();
    return mode;
  }, [runtimeConfig]);

  const getAxisConnectState = useCallback((axis) => {
    if (simulateMode) {
      return { label: 'SIM', isSimulatedAxis: true, isOnlineAxis: false, isOfflineAxis: false };
    }
    const key = `axis${String(axis || '').toUpperCase()}`;
    const runtimeMode = getAxisRuntimeMode(axis);
    const axisConnected = Boolean(diagnostics?.[key]?.connected);
    if (runtimeMode === 'simulation') {
      return { label: 'SIM', isSimulatedAxis: true, isOnlineAxis: false, isOfflineAxis: false };
    }
    if (!axisConnected) {
      return { label: 'OFFLINE', isSimulatedAxis: false, isOnlineAxis: false, isOfflineAxis: true };
    }
    return { label: 'ONLINE', isSimulatedAxis: false, isOnlineAxis: true, isOfflineAxis: false };
  }, [simulateMode, diagnostics, getAxisRuntimeMode]);

  const addLog = useCallback((message) => {
    setLogs((prev) => [message, ...prev].slice(0, MAX_LOGS));
  }, []);

  const updateObservedStrokeMax = useCallback((axis, value) => {
    const axisKey = String(axis || '').toUpperCase();
    if (!AXIS_KEYS.includes(axisKey)) return;
    const nextValue = safeNumber(value, NaN);
    if (!Number.isFinite(nextValue)) return;
    const normalized = Math.max(1, Math.min(1000, nextValue));
    setObservedStrokeMaxMm((prev) => {
      const prevValue = safeNumber(prev?.[axisKey], 1);
      if (normalized <= prevValue) return prev;
      return { ...prev, [axisKey]: normalized };
    });
  }, []);

  const applyRuntimeConfig = useCallback((config) => {
    if (!config) return;
    setRuntimeConfig(config);
    setConnectForm(buildConnectFormFromConfig(config));
    setObservedStrokeMaxMm((prev) => {
      const next = { ...prev };
      for (const axis of AXIS_KEYS) {
        const configured = getAxisStrokeLimit(config, axis);
        next[axis] = Math.max(safeNumber(prev?.[axis], 1), configured);
      }
      return next;
    });
    setManualMoveByAxis((prev) => {
      const next = { ...prev };
      for (const axis of ['A', 'B']) {
        const axisKey = `axis${axis}`;
        const strokeMax = getAxisStrokeLimit(config, axis);
        const prevRow = prev?.[axis] || {};
        next[axis] = {
          pos: Math.max(0, Math.min(strokeMax, safeNumber(prevRow.pos, 10))),
          speed: Math.max(0, Math.min(100, safeNumber(prevRow.speed, 50))),
          accel: Math.max(0, Math.min(100, safeNumber(config?.[axisKey]?.accel_pct, safeNumber(prevRow.accel, 50)))),
          push_stroke: Math.max(0, Math.min(strokeMax, safeNumber(prevRow.push_stroke, 0))),
          force: Math.max(0, Math.min(100, safeNumber(prevRow.force, 50))),
        };
      }
      return next;
    });
  }, []);

  useEffect(() => {
    sequenceRef.current = sequence;
  }, [sequence]);

  useEffect(() => {
    runStateRef.current = runState;
  }, [runState]);

  useEffect(() => {
    cylARef.current = cylA;
    cylBRef.current = cylB;
  }, [cylA, cylB]);

  useEffect(() => {
    deviceConnectedRef.current = deviceConnected;
  }, [deviceConnected]);

  useEffect(() => {
    backendSimulationRef.current = backendSimulation;
  }, [backendSimulation]);

  useEffect(() => {
    selectedGroupRef.current = selectedGroup;
  }, [selectedGroup]);

  useEffect(() => {
    const normalizedGroup = String(selectedGroup || 'g1').toLowerCase() === 'g2' ? 'g2' : 'g1';
    flowDraftsRef.current[normalizedGroup] = {
      name: String(fileName || `sequence_${normalizedGroup}`).trim() || `sequence_${normalizedGroup}`,
      cycles: Math.max(1, Math.min(100000, Math.trunc(safeNumber(cycleCount.total, DEFAULT_CYCLE_TOTAL)))),
      data: cloneSequenceForGroup(sequence, normalizedGroup),
    };
  }, [selectedGroup, fileName, cycleCount.total, sequence]);

  useEffect(() => {
    const normalized = String(selectedGroup || 'g1').toLowerCase() === 'g2' ? 'g2' : 'g1';
    const previous = previousGroupRef.current;
    if (previous === normalized) return;

    const nextFlow = flowDraftsRef.current[normalized];
    if (nextFlow) {
      setFileName(String(nextFlow.name || `sequence_${normalized}`));
      const cycles = Math.max(1, Math.min(100000, Math.trunc(safeNumber(nextFlow.cycles, DEFAULT_CYCLE_TOTAL))));
      setCycleCount((prev) => ({ ...prev, total: cycles }));
      setEditTotalInput(cycles);
      if (Array.isArray(nextFlow.data) && nextFlow.data.length > 0) {
        setSequence(cloneSequenceForGroup(nextFlow.data, normalized));
      }
    }

    previousGroupRef.current = normalized;
  }, [selectedGroup]);

  useEffect(() => {
    const snapshot = groupsStatus?.[selectedGroup];
    if (!snapshot) return;
    if (snapshot.state) setRunState(normalizeRunState(snapshot.state));
    if (snapshot.progress) {
      setCycleCount((prev) => ({
        ...prev,
        current: safeNumber(snapshot.progress.current, prev.current),
        total: safeNumber(snapshot.progress.total, prev.total),
      }));
    }
    if (typeof snapshot.step_idx === 'number') {
      setCurrentStepIdx(snapshot.step_idx);
    }
  }, [groupsStatus, selectedGroup]);

  const applyDiagnostics = useCallback((diag, binding = null) => {
    const next = diag || null;
    setDiagnostics(next);
    if (binding && typeof binding === 'object') {
      setAxisBinding(binding);
    }
    const anyConnected = AXIS_KEYS.some((axis) => Boolean(next?.[`axis${axis}`]?.connected));
    setDeviceConnected(anyConnected);
    setBackendSimulation(Boolean(next?.simulation_mode));
    for (const axis of AXIS_KEYS) {
      updateObservedStrokeMax(axis, next?.[`axis${axis}`]?.status?.pos_mm);
      updateObservedStrokeMax(axis, next?.[`axis${axis}`]?.status?.target_mm);
    }

    if (!anyConnected) {
      setCylA((p) => ({ ...p, pos: 0, target: 0, force: 0, force_out: 0 }));
      setCylB((p) => ({ ...p, pos: 0, target: 0, force: 0, force_out: 0 }));
      setHistoryA(new Array(60).fill(0));
      setHistoryB(new Array(60).fill(0));
    }
  }, [updateObservedStrokeMax]);

  const loadConnectContext = useCallback(async (silent = false) => {
    if (simulateMode) return false;
    try {
      const [cfgResp, portResp] = await Promise.all([apiFetch('/api/config'), apiFetch('/api/ports')]);
      if (cfgResp.ok) {
        const cfgBody = await cfgResp.json();
        applyRuntimeConfig(cfgBody.config || DEFAULT_ENGINE_CONFIG);
      }
      if (portResp.ok) {
        const portBody = await portResp.json();
        setAvailablePorts(portBody.ports || []);
      }
      return true;
    } catch (err) {
      if (!silent) addLog(`[CONNECT] Context load failed: ${err.message}`);
      return false;
    }
  }, [simulateMode, addLog, applyRuntimeConfig]);

  const runAutoConnect = useCallback(async (reason = 'operator request', force = false) => {
    if (simulateMode) return false;
    if (autoConnectInFlightRef.current) {
      return autoConnectInFlightRef.current;
    }
    const now = Date.now();
    if (!force && now - autoConnectTsRef.current < 5000) return false;
    autoConnectTsRef.current = now;
    const task = (async () => {
      setConnectBusy(true);
      try {
        addLog(`[CONNECT] Auto-connect start (${reason}).`);
        const result = await postJson('/api/connect', { mode: 'auto' });
        (result?.logs || []).forEach((line) => addLog(`[CONNECT] ${line}`));
        if (result?.axis_binding) setAxisBinding(result.axis_binding);

        if (result?.connected) {
          applyRuntimeConfig(result.config || DEFAULT_ENGINE_CONFIG);
          const mode = String(result?.mode || '');
          if (mode === 'single_axis') {
            addLog(`[CONNECT] Auto-connect succeeded (single-axis: ${result?.single_axis || '-'}).`);
          } else if (mode === 'ab_only') {
            addLog('[CONNECT] Auto-connect succeeded (AB-only mode).');
          } else {
            addLog('[CONNECT] Auto-connect succeeded.');
          }
        } else {
          addLog('[CONNECT] Auto-connect failed. Please check COM/ID and use manual connect.');
        }

        try {
          const diagResp = await apiFetch('/api/diagnostics');
          if (diagResp.ok) {
            const body = await diagResp.json();
            applyDiagnostics(body.diagnostics || null, body.axis_binding || null);
          }
        } catch {
          // Diagnostics refresh is best effort.
        }

        return Boolean(result?.connected);
      } catch (err) {
        addLog(`[CONNECT] Auto-connect failed: ${err.message}`);
        return false;
      } finally {
        setConnectBusy(false);
      }
    })();

    autoConnectInFlightRef.current = task;
    try {
      return await task;
    } finally {
      autoConnectInFlightRef.current = null;
    }
  }, [simulateMode, addLog, applyRuntimeConfig, applyDiagnostics]);

  const handleConnectAxisChange = useCallback((axis, field, value) => {
    setConnectForm((prev) => ({
      ...prev,
      [axis]: {
        ...prev[axis],
        [field]: field === 'slave_id' ? safeNumber(value, prev[axis]?.slave_id ?? 1) : value,
      },
    }));
  }, []);

  const runManualConnect = useCallback(async () => {
    if (simulateMode) {
      addLog('[CONNECT] Manual connect is only available in backend mode.');
      return false;
    }
    if (!backendConnected) {
      addLog('[CONNECT] Backend offline. Manual connect blocked.');
      return false;
    }

    const buildAxis = (axisLabel, axisKey) => {
      const currentCfg = runtimeConfig?.[axisKey] || DEFAULT_ENGINE_CONFIG[axisKey];
      const formRow = connectForm?.[axisLabel] || buildConnectFormFromConfig(DEFAULT_ENGINE_CONFIG)[axisLabel];
      const housingMax = Math.max(1, getAxisStrokeLimit(runtimeConfig, axisLabel));
      return {
        home_direction: safeNumber(currentCfg.home_direction, 0),
        home_timeout_s: safeNumber(currentCfg.home_timeout_s, 20),
        stroke_max_mm: housingMax,
        housing_max_mm: housingMax,
        max_speed_mm_s: safeNumber(currentCfg.max_speed_mm_s, 300),
        accel_pct: safeNumber(currentCfg.accel_pct, 50),
        axis_mode: 'hardware',
        port: String(formRow.port || currentCfg.port || ''),
        slave_id: Math.max(1, Math.min(247, Math.trunc(safeNumber(formRow.slave_id, currentCfg.slave_id || 1)))),
      };
    };

    const seen = new Map();
    for (const axis of AXIS_KEYS) {
      const port = String(connectForm?.[axis]?.port || '').trim().toUpperCase();
      const sid = Math.max(1, Math.min(247, Math.trunc(safeNumber(connectForm?.[axis]?.slave_id, 0))));
      const key = `${port}#${sid}`;
      if (port && seen.has(key)) {
        addLog(`[CONNECT] Conflict: Axis ${axis} duplicates Axis ${seen.get(key)} on ${port}/ID${sid}.`);
        return false;
      }
      seen.set(key, axis);
    }

    const payload = {
      mode: 'manual',
      axisA: buildAxis('A', 'axisA'),
      axisB: buildAxis('B', 'axisB'),
      axisC: buildAxis('C', 'axisC'),
      axisD: buildAxis('D', 'axisD'),
    };

    setConnectBusy(true);
    try {
      const result = await postJson('/api/connect', payload);
      applyRuntimeConfig(result?.config || DEFAULT_ENGINE_CONFIG);
      if (result?.axis_binding) setAxisBinding(result.axis_binding);
      addLog('[CONNECT] Manual connect succeeded.');
      try {
        const diagResp = await apiFetch('/api/diagnostics');
        if (diagResp.ok) {
          const body = await diagResp.json();
          applyDiagnostics(body.diagnostics || null, body.axis_binding || null);
        }
      } catch {
        // Diagnostics refresh is best effort.
      }
      return true;
    } catch (err) {
      addLog(`[CONNECT] Manual connect failed: ${err.message}`);
      return false;
    } finally {
      setConnectBusy(false);
    }
  }, [simulateMode, backendConnected, addLog, runtimeConfig, connectForm, applyRuntimeConfig, applyDiagnostics]);

  useEffect(() => {
    if (simulateMode) {
      if (wsRef.current) {
        wsRef.current.close();
        wsRef.current = null;
      }
      setBackendConnected(false);
      setDeviceConnected(false);
      setBackendSimulation(null);
      return;
    }

    let disposed = false;
    let heartbeatTimer = null;
    let reconnectAttempts = 0;

    const getReconnectDelay = () => {
      const base = 1000;
      const maxDelay = 30000;
      const delay = Math.min(base * Math.pow(1.5, reconnectAttempts), maxDelay);
      return delay + Math.random() * 500;
    };

    const connectWs = () => {
      if (disposed) return;

      const socket = new WebSocket(wsUrl('/ws'));
      wsRef.current = socket;

      socket.onopen = () => {
        reconnectAttempts = 0;
        setBackendConnected(true);
        addLog('[NET] Backend WebSocket connected.');
        heartbeatTimer = setInterval(() => {
          if (socket.readyState === WebSocket.OPEN) {
            socket.send('ping');
          }
        }, 5000);
        (async () => {
          try {
            const diagResp = await apiFetch('/api/diagnostics');
            if (!diagResp.ok) throw new Error(`HTTP ${diagResp.status}`);
            const body = await diagResp.json();
            const diag = body.diagnostics || null;
            applyDiagnostics(diag, body.axis_binding || null);
            await loadConnectContext(true);
            if (diag?.simulation_mode || !AXIS_KEYS.some((axis) => Boolean(diag?.[`axis${axis}`]?.connected))) {
              await runAutoConnect('backend online bootstrap', true);
            }
          } catch {
            setDeviceConnected(false);
            setBackendSimulation(null);
          }
        })();
      };

      socket.onmessage = (evt) => {
        let packet = null;
        try {
          packet = JSON.parse(evt.data);
        } catch {
          return;
        }

        const { type, payload } = packet;

        if (type === 'groups_status' && payload) {
          setGroupsStatus(payload);
          const selected = payload?.[selectedGroupRef.current];
          if (selected) {
            if (selected.state) setRunState(normalizeRunState(selected.state));
            if (selected.progress) {
              setCycleCount((prev) => ({
                ...prev,
                current: safeNumber(selected.progress.current, prev.current),
                total: safeNumber(selected.progress.total, prev.total),
              }));
            }
            if (typeof selected.step_idx === 'number') setCurrentStepIdx(selected.step_idx);
          }
          return;
        }

        if (type === 'group_event' && payload) {
          const group = String(payload.group || '').toLowerCase();
          const selectedGroup = selectedGroupRef.current;
          if (group === selectedGroup) {
            if (payload.type === 'status' && payload.payload) {
              const statusPayload = payload.payload;
              if (statusPayload.state) setRunState(normalizeRunState(statusPayload.state));
              if (statusPayload.progress) {
                setCycleCount((prev) => ({
                  ...prev,
                  current: safeNumber(statusPayload.progress.current, prev.current),
                  total: safeNumber(statusPayload.progress.total, prev.total),
                }));
              }
              if (typeof statusPayload.step_idx === 'number') setCurrentStepIdx(statusPayload.step_idx);
            } else if (payload.type === 'progress' && payload.payload) {
              setCycleCount((prev) => ({
                ...prev,
                current: safeNumber(payload.payload.current, prev.current),
                total: safeNumber(payload.payload.total, prev.total),
              }));
            } else if (payload.type === 'step_update' && typeof payload?.payload?.step_idx === 'number') {
              setCurrentStepIdx(payload.payload.step_idx);
            }
          }
          return;
        }

        if (type === 'status' && payload) {
          if (selectedGroupRef.current !== 'g1') return;
          if (payload.state) setRunState(normalizeRunState(payload.state));
          if (payload.progress) {
            setCycleCount((prev) => ({
              ...prev,
              current: safeNumber(payload.progress.current, prev.current),
              total: safeNumber(payload.progress.total, prev.total),
            }));
          }
          if (typeof payload.step_idx === 'number') setCurrentStepIdx(payload.step_idx);
          return;
        }

        if (type === 'progress' && payload) {
          if (selectedGroupRef.current !== 'g1') return;
          setCycleCount((prev) => ({
            ...prev,
            current: safeNumber(payload.current, prev.current),
            total: safeNumber(payload.total, prev.total),
          }));
          return;
        }

        if (type === 'step_update' && payload && typeof payload.step_idx === 'number') {
          if (selectedGroupRef.current !== 'g1') return;
          setCurrentStepIdx(payload.step_idx);
          return;
        }

        if (type === 'telemetry_all' && payload) {
          updateObservedStrokeMax('A', payload?.g1?.cylA?.pos_mm);
          updateObservedStrokeMax('A', payload?.g1?.cylA?.target_mm);
          updateObservedStrokeMax('B', payload?.g1?.cylB?.pos_mm);
          updateObservedStrokeMax('B', payload?.g1?.cylB?.target_mm);
          updateObservedStrokeMax('C', payload?.g2?.cylC?.pos_mm);
          updateObservedStrokeMax('C', payload?.g2?.cylC?.target_mm);
          updateObservedStrokeMax('D', payload?.g2?.cylD?.pos_mm);
          updateObservedStrokeMax('D', payload?.g2?.cylD?.target_mm);
          if (!deviceConnectedRef.current || backendSimulationRef.current) {
            return;
          }
          const selectedGroup = selectedGroupRef.current;
          if (selectedGroup === 'g2') {
            const nextA = normalizeAxisTelemetry(payload?.g2?.cylC || {});
            const nextB = normalizeAxisTelemetry(payload?.g2?.cylD || {});
            setCylA(nextA);
            setCylB(nextB);
            setHistoryA((prev) => [...prev.slice(1), nextA.force_out]);
            setHistoryB((prev) => [...prev.slice(1), nextB.force_out]);
          } else {
            const nextA = normalizeAxisTelemetry(payload?.g1?.cylA || {});
            const nextB = normalizeAxisTelemetry(payload?.g1?.cylB || {});
            setCylA(nextA);
            setCylB(nextB);
            setHistoryA((prev) => [...prev.slice(1), nextA.force_out]);
            setHistoryB((prev) => [...prev.slice(1), nextB.force_out]);
          }
          return;
        }

        if (type === 'telemetry' && payload) {
          updateObservedStrokeMax('A', payload?.cylA?.pos_mm);
          updateObservedStrokeMax('A', payload?.cylA?.target_mm);
          updateObservedStrokeMax('B', payload?.cylB?.pos_mm);
          updateObservedStrokeMax('B', payload?.cylB?.target_mm);
          if (selectedGroupRef.current !== 'g1') return;
          if (!deviceConnectedRef.current || backendSimulationRef.current) {
            return;
          }
          const nextA = normalizeAxisTelemetry(payload.cylA);
          const nextB = normalizeAxisTelemetry(payload.cylB);
          setCylA(nextA);
          setCylB(nextB);
          setHistoryA((prev) => [...prev.slice(1), nextA.force_out]);
          setHistoryB((prev) => [...prev.slice(1), nextB.force_out]);
          return;
        }

        if (type === 'alarm' && payload) {
          const codeHex = `0x${safeNumber(payload.code, 0).toString(16).toUpperCase().padStart(2, '0')}`;
          addLog(`[ALARM] ${payload.axis || '-'} ${codeHex} ${payload.message || ''}`.trim());
          setAlarmHistory(prev => [{
            timestamp: new Date().toISOString(),
            axis: payload.axis || '-',
            code: codeHex,
            severity: payload.severity || 'unknown',
            message: payload.message || '',
            description: payload.description || '',
            group: payload.group || '',
          }, ...prev].slice(0, 200));
          return;
        }

        if (type === 'log' && payload) {
          addLog(String(payload));
        }
      };

      socket.onerror = () => {
        if (!disposed) {
          addLog('[NET] WebSocket error.');
        }
      };

      socket.onclose = () => {
        setBackendConnected(false);
        setDeviceConnected(false);
        setBackendSimulation(null);
        if (heartbeatTimer) {
          clearInterval(heartbeatTimer);
          heartbeatTimer = null;
        }
        if (!disposed) {
          reconnectAttempts++;
          const delay = getReconnectDelay();
          addLog(`[NET] WebSocket closed. Reconnecting in ${(delay / 1000).toFixed(1)}s...`);
          reconnectTimerRef.current = setTimeout(connectWs, delay);
        }
      };
    };

    connectWs();

    return () => {
      disposed = true;
      if (heartbeatTimer) clearInterval(heartbeatTimer);
      if (reconnectTimerRef.current) clearTimeout(reconnectTimerRef.current);
      if (wsRef.current) {
        wsRef.current.close();
        wsRef.current = null;
      }
    };
  }, [simulateMode, addLog, applyDiagnostics, loadConnectContext, runAutoConnect, updateObservedStrokeMax]);

  useEffect(() => {
    if (simulateMode) return undefined;
    let disposed = false;
    const pingBackend = async () => {
      try {
        const resp = await apiFetch('/api/config');
        if (!disposed && resp.ok) {
          setBackendConnected(true);
          return;
        }
      } catch {
        // Ignore in heartbeat.
      }
      if (!disposed) {
        setBackendConnected(false);
      }
    };
    pingBackend();
    const timer = setInterval(pingBackend, 3000);
    return () => {
      disposed = true;
      clearInterval(timer);
    };
  }, [simulateMode]);

  useEffect(() => {
    if (!simulateMode || runState !== 'RUNNING') return undefined;

    const interval = setInterval(() => {
      let nextA = null;
      let nextB = null;

      const updateCyl = (prev) => {
        const target = prev.target !== undefined ? prev.target : 0;
        const diff = target - prev.pos;
        const step = diff * 0.15;
        const newPos = Math.abs(diff) < 0.1 ? target : prev.pos + step;
        const baseNoise = Math.random() * 1.5;
        let newForce = 0;
        if (Math.abs(diff) > 5) {
          newForce = 45 + Math.random() * 10;
        } else if (Math.abs(diff) > 0.1) {
          newForce = 20 + Math.random() * 5;
        } else {
          newForce = baseNoise;
        }
        const newForceOut = Math.abs(diff) > 0.5 ? (80 + Math.random() * 10) : 0;
        return {
          ...prev,
          pos: newPos,
          force: newForce,
          force_out: newForceOut,
        };
      };

      setCylA((prev) => {
        nextA = updateCyl(prev);
        return nextA;
      });
      setCylB((prev) => {
        nextB = updateCyl(prev);
        return nextB;
      });

      if (nextA) setHistoryA((prev) => [...prev.slice(1), nextA.force]);
      if (nextB) setHistoryB((prev) => [...prev.slice(1), nextB.force]);

      if (Math.random() > 0.95 && sequenceRef.current.length > 0) {
        setCurrentStepIdx((prev) => {
          const next = (prev + 1) % sequenceRef.current.length;
          const step = sequenceRef.current[next];
          setLogs((l) => {
            const msg = `[STEP ${next + 1}] ${step.type} Executing...`;
            if (l[0] === msg) return l;
            return [msg, ...l].slice(0, MAX_LOGS);
          });
          return next;
        });
      }
    }, SIMULATION_TICK_MS);

    return () => clearInterval(interval);
  }, [simulateMode, runState]);

  useEffect(() => {
    if (currentStepIdx >= 0 && currentStepIdx < sequence.length) {
      const step = sequence[currentStepIdx];
      if (step.type === displayMoveTypeLeft) setCylA((p) => ({ ...p, target: step.pos }));
      if (step.type === displayMoveTypeRight) setCylB((p) => ({ ...p, target: step.pos }));
      if (simulateMode && currentStepIdx === 0) {
        setCycleCount((c) => ({ ...c, current: c.current + 1 }));
      }
    }
  }, [currentStepIdx, sequence, simulateMode, displayMoveTypeLeft, displayMoveTypeRight]);

  const handleToggleConnection = () => {
    if (simulateMode) {
      autoConnectTsRef.current = 0;
      setSimulateMode(false);
      setDeviceConnected(false);
      setBackendSimulation(null);
      setCylA((p) => ({ ...p, pos: 0, target: 0, force: 0, force_out: 0 }));
      setCylB((p) => ({ ...p, pos: 0, target: 0, force: 0, force_out: 0 }));
      setHistoryA(new Array(60).fill(0));
      setHistoryB(new Array(60).fill(0));
      addLog('[MODE] Switch to backend mode.');
    } else {
      autoConnectTsRef.current = 0;
      setSimulateMode(true);
      setBackendConnected(false);
      setDeviceConnected(false);
      setBackendSimulation(null);
      setRunState('IDLE');
      setCycleCount((prev) => ({ ...prev, current: 0 }));
      setCurrentStepIdx(-1);
      addLog('[MODE] Switch to simulation mode.');
    }
  };

  const applySequencePayload = useCallback((payload, sourceLabel = 'local storage', options = {}) => {
    const applyGroup = Boolean(options?.applyGroup);
    let changed = false;
    if (Array.isArray(payload?.data) && payload.data.length > 0) {
      const targetGroup = applyGroup
        ? String(payload?.selected_group || selectedGroupRef.current || 'g1').toLowerCase()
        : selectedGroupRef.current;
      const normalizedGroup = targetGroup === 'g2' ? 'g2' : 'g1';
      setSequence(cloneSequenceForGroup(payload.data, normalizedGroup));
      changed = true;
    }
    const cyclesValue = Number(payload?.cycles);
    if (Number.isFinite(cyclesValue)) {
      const normalizedCycles = Math.max(1, Math.min(100000, Math.trunc(cyclesValue)));
      setCycleCount((prev) => ({ ...prev, total: normalizedCycles }));
      setEditTotalInput(normalizedCycles);
      changed = true;
    }
    if (typeof payload?.name === 'string' && payload.name.trim()) {
      setFileName(payload.name.trim());
      changed = true;
    }
    const selectedGroupValue = String(payload?.selected_group || '').toLowerCase();
    if (applyGroup && (selectedGroupValue === 'g1' || selectedGroupValue === 'g2')) {
      setSelectedGroup(selectedGroupValue);
      changed = true;
    }
    if (payload?.overcurrent_limits && typeof payload.overcurrent_limits === 'object') {
      setOvercurrentLimits((prev) => ({
        axisA: Math.max(0, Math.min(MAX_SAFETY_LIMIT_MA, safeNumber(payload.overcurrent_limits.axisA, prev.axisA))),
        axisB: Math.max(0, Math.min(MAX_SAFETY_LIMIT_MA, safeNumber(payload.overcurrent_limits.axisB, prev.axisB))),
        axisC: Math.max(0, Math.min(MAX_SAFETY_LIMIT_MA, safeNumber(payload.overcurrent_limits.axisC, prev.axisC))),
        axisD: Math.max(0, Math.min(MAX_SAFETY_LIMIT_MA, safeNumber(payload.overcurrent_limits.axisD, prev.axisD))),
      }));
      changed = true;
    }
    if (changed) {
      addLog(`Sequence loaded from ${sourceLabel}.`);
    } else {
      addLog(`Load ignored: ${sourceLabel} has no valid sequence content.`);
    }
    return changed;
  }, [addLog]);

  const handleSave = () => {
    const normalizedGroup = String(selectedGroup || 'g1').toLowerCase() === 'g2' ? 'g2' : 'g1';
    const normalizedName = String(fileName || `sequence_${normalizedGroup}`).trim() || `sequence_${normalizedGroup}`;
    const payload = {
      name: normalizedName,
      cycles: cycleCount.total,
      data: cloneSequenceForGroup(sequence, normalizedGroup),
      selected_group: normalizedGroup,
      overcurrent_limits: overcurrentLimits,
      saved_at: new Date().toISOString(),
    };
    const json = JSON.stringify(payload);

    if (window.pywebview?.api?.save_sequence) {
      window.pywebview.api.save_sequence(json);
    }

    try {
      localStorage.setItem(buildSequenceStorageKey(normalizedName, normalizedGroup), json);
      localStorage.setItem(buildLastSequenceStorageKey(normalizedGroup), normalizedName);
      addLog(`Saved "${normalizedName}" (${normalizedGroup.toUpperCase()}, ${sequence.length} steps).`);
    } catch (err) {
      addLog(`[SAVE] Failed: ${err.message || 'local storage unavailable'}`);
    }
  };

  const handleLoad = () => {
    if (isLocked) return;
    if (window.pywebview?.api?.load_sequence) {
      window.pywebview.api.load_sequence();
      addLog('Load requested via pywebview.');
      return;
    }
    try {
      const normalizedGroup = String(selectedGroup || 'g1').toLowerCase() === 'g2' ? 'g2' : 'g1';
      const normalizedName = String(fileName || '').trim();
      const activeName = normalizedName || localStorage.getItem(buildLastSequenceStorageKey(normalizedGroup)) || '';
      if (!activeName) {
        addLog('[LOAD] No saved sequence found.');
        return;
      }
      const raw = localStorage.getItem(buildSequenceStorageKey(activeName, normalizedGroup));
      if (!raw) {
        addLog(`[LOAD] Sequence "${activeName}" not found in local storage (${normalizedGroup.toUpperCase()}).`);
        return;
      }
      const payload = JSON.parse(raw);
      applySequencePayload(payload, `local storage "${activeName}" (${normalizedGroup.toUpperCase()})`, { applyGroup: false });
    } catch (err) {
      addLog(`[LOAD] Failed: ${err.message || 'invalid saved sequence'}`);
    }
  };

  const triggerBrowserDownload = useCallback((filename, content, contentType = 'text/plain;charset=utf-8') => {
    const blob = content instanceof Blob ? content : new Blob([content], { type: contentType });
    const link = document.createElement('a');
    link.href = URL.createObjectURL(blob);
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(link.href);
  }, []);

  const writeResultFile = useCallback(async (filename, content, contentType = 'text/plain;charset=utf-8') => {
    const cleanName = sanitizeFileName(filename);
    const dirHandle = resultDirectoryHandleRef.current;
    if (!dirHandle) {
      triggerBrowserDownload(cleanName, content, contentType);
      return 'download';
    }
    const fileHandle = await dirHandle.getFileHandle(cleanName, { create: true });
    const writable = await fileHandle.createWritable();
    await writable.write(content instanceof Blob ? content : new Blob([content], { type: contentType }));
    await writable.close();
    return 'directory';
  }, [triggerBrowserDownload]);

  const handleChooseResultSaveLocation = useCallback(async () => {
    if (typeof window.showDirectoryPicker !== 'function') {
      resultDirectoryHandleRef.current = null;
      setResultSaveTargetLabel('Browser download');
      addLog('[RESULT] Directory picker is unavailable in this browser. Fallback to browser download.');
      return;
    }
    try {
      const dirHandle = await window.showDirectoryPicker({ mode: 'readwrite' });
      resultDirectoryHandleRef.current = dirHandle;
      setResultSaveTargetLabel(dirHandle?.name || 'Selected folder');
      addLog(`[RESULT] Save location set: ${dirHandle?.name || 'selected folder'}.`);
    } catch (err) {
      addLog(`[RESULT] Save location selection cancelled: ${err.message || 'cancelled'}`);
    }
  }, [addLog]);

  const handleExportLatestRun = useCallback(async () => {
    if (simulateMode) {
      addLog('[RESULT] Export is only available in backend mode.');
      return;
    }
    if (!backendConnected) {
      addLog('[RESULT] Backend is offline.');
      return;
    }
    try {
      const listResp = await apiFetch('/api/runs?limit=1');
      if (!listResp.ok) throw new Error(`Runs list HTTP ${listResp.status}`);
      const listBody = await listResp.json();
      const latest = Array.isArray(listBody?.runs) ? listBody.runs[0] : null;
      if (!latest?.run_id) {
        addLog('[RESULT] No run record found.');
        return;
      }
      const runId = String(latest.run_id);
      const runResp = await apiFetch(`/api/runs/${encodeURIComponent(runId)}`);
      if (!runResp.ok) throw new Error(`Run detail HTTP ${runResp.status}`);
      const runBody = await runResp.json();
      const summaryText = JSON.stringify(runBody?.summary || {}, null, 2);
      const summaryMode = await writeResultFile(`${runId}_summary.json`, summaryText, 'application/json;charset=utf-8');

      let stepsMode = summaryMode;
      const stepsResp = await apiFetch(`/api/runs/${encodeURIComponent(runId)}/steps.csv`);
      if (stepsResp.ok) {
        const stepsText = await stepsResp.text();
        stepsMode = await writeResultFile(`${runId}_steps.csv`, stepsText, 'text/csv;charset=utf-8');
      } else {
        addLog(`[RESULT] Run ${runId} has no steps.csv (${stepsResp.status}).`);
      }
      const targetText = summaryMode === 'directory' || stepsMode === 'directory' ? resultSaveTargetLabel : 'browser download';
      addLog(`[RESULT] Run ${runId} exported to ${targetText}.`);
    } catch (err) {
      addLog(`[RESULT] Export failed: ${err.message}`);
    }
  }, [simulateMode, backendConnected, addLog, writeResultFile, resultSaveTargetLabel]);

  useEffect(() => {
    if (window.pywebview?.api?.load_sequence) return;
    try {
      const normalizedGroup = String(selectedGroupRef.current || 'g1').toLowerCase() === 'g2' ? 'g2' : 'g1';
      const lastName = localStorage.getItem(buildLastSequenceStorageKey(normalizedGroup));
      if (!lastName) return;
      const raw = localStorage.getItem(buildSequenceStorageKey(lastName, normalizedGroup));
      if (!raw) return;
      const payload = JSON.parse(raw);
      applySequencePayload(payload, `local storage "${lastName}" (${normalizedGroup.toUpperCase()}, startup)`, { applyGroup: false });
    } catch {
      // Startup restore is best effort.
    }
  }, [applySequencePayload]);

  useEffect(() => {
    try {
      const normalizedGroup = String(selectedGroupRef.current || 'g1').toLowerCase() === 'g2' ? 'g2' : 'g1';
      const raw = localStorage.getItem(buildFlowAutosaveKey(normalizedGroup));
      if (!raw) return;
      const payload = JSON.parse(raw);
      applySequencePayload(payload, `flow autosave (${normalizedGroup.toUpperCase()})`, { applyGroup: false });
      const limits = payload?.overcurrent_limits || {};
      setOvercurrentLimits((prev) => ({
        axisA: Math.max(0, Math.min(MAX_SAFETY_LIMIT_MA, safeNumber(limits.axisA, prev.axisA))),
        axisB: Math.max(0, Math.min(MAX_SAFETY_LIMIT_MA, safeNumber(limits.axisB, prev.axisB))),
        axisC: Math.max(0, Math.min(MAX_SAFETY_LIMIT_MA, safeNumber(limits.axisC, prev.axisC))),
        axisD: Math.max(0, Math.min(MAX_SAFETY_LIMIT_MA, safeNumber(limits.axisD, prev.axisD))),
      }));
    } catch {
      // Autosave restore is best effort.
    }
  }, [applySequencePayload]);

  useEffect(() => {
    const timer = setTimeout(() => {
      const normalizedGroup = String(selectedGroup || 'g1').toLowerCase() === 'g2' ? 'g2' : 'g1';
      const payload = {
        name: String(fileName || `sequence_${normalizedGroup}`).trim() || `sequence_${normalizedGroup}`,
        cycles: cycleCount.total,
        data: cloneSequenceForGroup(sequence, normalizedGroup),
        selected_group: normalizedGroup,
        overcurrent_limits: overcurrentLimits,
        saved_at: new Date().toISOString(),
      };
      try {
        localStorage.setItem(buildFlowAutosaveKey(normalizedGroup), JSON.stringify(payload));
      } catch {
        // Ignore autosave failures.
      }
    }, 250);
    return () => clearTimeout(timer);
  }, [fileName, cycleCount.total, sequence, selectedGroup, overcurrentLimits]);

  const handleCycleSubmit = () => {
    const parsed = Number.parseInt(String(editTotalInput), 10);
    const fallback = Math.max(1, Math.min(100000, Math.trunc(safeNumber(cycleCount.total, DEFAULT_CYCLE_TOTAL))));
    const total = Number.isFinite(parsed) ? Math.max(1, Math.min(100000, parsed)) : fallback;
    setCycleCount((prev) => ({ ...prev, total }));
    setEditTotalInput(total);
    setIsEditingCycles(false);
  };

  const ensureStrokeLimitForStart = useCallback(async () => {
    const normalizedGroup = String(selectedGroup || 'g1').toLowerCase() === 'g2' ? 'g2' : 'g1';
    const requiredByAxis = {};

    for (const step of sequence) {
      if (!isMoveStep(step?.type)) continue;
      const normalizedType = normalizeStepTypeForGroup(step.type, normalizedGroup);
      const axisLabel = String(normalizedType || '').split('_')[1] || '';
      if (!AXIS_KEYS.includes(axisLabel)) continue;
      const pos = Math.max(0, safeNumber(step.pos, 0));
      requiredByAxis[axisLabel] = Math.max(safeNumber(requiredByAxis[axisLabel], 0), pos);
    }

    const nextConfig = JSON.parse(JSON.stringify(runtimeConfig || DEFAULT_ENGINE_CONFIG));
    let changed = false;
    for (const axis of AXIS_KEYS) {
      const needed = safeNumber(requiredByAxis[axis], NaN);
      if (!Number.isFinite(needed)) continue;
      const currentLimit = getAxisStrokeLimit(nextConfig, axis);
      if (needed > currentLimit + 1e-6) {
        const axisKey = `axis${axis}`;
        const nextLimit = Number((Math.min(1000, needed + 0.05)).toFixed(2));
        nextConfig[axisKey] = {
          ...(nextConfig[axisKey] || {}),
          housing_max_mm: nextLimit,
          stroke_max_mm: nextLimit,
        };
        changed = true;
      }
    }

    if (!changed) return true;
    try {
      await postJson('/api/config', nextConfig);
      applyRuntimeConfig(nextConfig);
      addLog('[API] Stroke limits auto-updated from flow positions.');
      return true;
    } catch (err) {
      addLog(`[API] Stroke limit sync failed: ${err.message}`);
      return false;
    }
  }, [selectedGroup, sequence, runtimeConfig, applyRuntimeConfig, addLog]);

  const handleStart = async () => {
    if (!validation.valid) {
      addLog(`[VALIDATION] ${validation.errors[0] || 'Sequence is invalid.'}`);
      return;
    }

    if (simulateMode) {
      setRunState('RUNNING');
      addLog('[SIM] Test started.');
      return;
    }

    if (!backendConnected) {
      addLog('[NET] Backend is offline.');
      return;
    }
    if (!(await ensureOnlineHardwareReady())) {
      return;
    }
    if (!(await ensureStrokeLimitForStart())) {
      return;
    }

    try {
      const endpoint = selectedGroup === 'g1' ? '/api/start' : `/api/groups/${selectedGroup}/start`;
      const payload = {
        cycles: Math.max(1, Math.min(100000, Math.trunc(safeNumber(cycleCount.total, DEFAULT_CYCLE_TOTAL)))),
        sequence: sequence.map((step) => (
          isMoveStep(step.type)
            ? {
                id: step.id,
                type: normalizeStepTypeForGroup(step.type, selectedGroup),
                pos: safeNumber(step.pos, 0),
                speed: safeNumber(step.speed, 0),
                force: safeNumber(step.force, 0),
              }
            : {
                id: step.id,
                type: 'DELAY',
                time: safeNumber(step.time, 0),
              }
        )),
        safety_limits: {
          axisA: Math.max(0, Math.min(MAX_SAFETY_LIMIT_MA, safeNumber(overcurrentLimits.axisA, 0))),
          axisB: Math.max(0, Math.min(MAX_SAFETY_LIMIT_MA, safeNumber(overcurrentLimits.axisB, 0))),
          axisC: Math.max(0, Math.min(MAX_SAFETY_LIMIT_MA, safeNumber(overcurrentLimits.axisC, 0))),
          axisD: Math.max(0, Math.min(MAX_SAFETY_LIMIT_MA, safeNumber(overcurrentLimits.axisD, 0))),
        },
        run_snapshot: {
          selected_group: selectedGroup,
          housing_max_mm: {
            axisA: getAxisStrokeLimit(runtimeConfig, 'A'),
            axisB: getAxisStrokeLimit(runtimeConfig, 'B'),
            axisC: getAxisStrokeLimit(runtimeConfig, 'C'),
            axisD: getAxisStrokeLimit(runtimeConfig, 'D'),
          },
        },
      };
      await postJson(endpoint, payload);
      addLog(`[API] Start command sent (${selectedGroup.toUpperCase()}).`);
    } catch (err) {
      addLog(`[API] Start failed: ${err.message}`);
    }
  };

  const handlePause = async () => {
    if (simulateMode) {
      setRunState('PAUSED');
      addLog('System paused.');
      return;
    }
    try {
      const endpoint = selectedGroup === 'g1' ? '/api/pause' : `/api/groups/${selectedGroup}/pause`;
      await postJson(endpoint);
      addLog(`[API] Pause command sent (${selectedGroup.toUpperCase()}).`);
    } catch (err) {
      addLog(`[API] Pause failed: ${err.message}`);
    }
  };

  const handleResume = async () => {
    if (simulateMode) {
      setRunState('RUNNING');
      addLog('System resumed.');
      return;
    }
    try {
      const endpoint = selectedGroup === 'g1' ? '/api/resume' : `/api/groups/${selectedGroup}/resume`;
      await postJson(endpoint);
      addLog(`[API] Resume command sent (${selectedGroup.toUpperCase()}).`);
    } catch (err) {
      addLog(`[API] Resume failed: ${err.message}`);
    }
  };

  const handleStop = async () => {
    if (simulateMode) {
      setRunState('IDLE');
      setCurrentStepIdx(-1);
      addLog('System stopped.');
      return;
    }
    try {
      const endpoint = selectedGroup === 'g1' ? '/api/stop' : `/api/groups/${selectedGroup}/stop`;
      await postJson(endpoint);
      addLog(`[API] Stop command sent (${selectedGroup.toUpperCase()}).`);
    } catch (err) {
      if (String(err.message || '').toUpperCase().includes('ALREADY STOPPED')) {
        addLog('[API] Stop ignored: engine already stopped.');
        return;
      }
      addLog(`[API] Stop failed: ${err.message}`);
    }
  };

  const handleReset = () => {
    setRunState('IDLE');
    setCurrentStepIdx(-1);
    setCylA((p) => ({ ...p, pos: 0, target: 0, force: 0, force_out: 0 }));
    setCylB((p) => ({ ...p, pos: 0, target: 0, force: 0, force_out: 0 }));
    setCycleCount((c) => ({ ...c, current: 0 }));
    setHistoryA(new Array(60).fill(0));
    setHistoryB(new Array(60).fill(0));
    addLog('System reset complete.');
  };

  const refreshDiagnostics = useCallback(async (silent = false) => {
    if (simulateMode) {
      const simA = cylARef.current;
      const simB = cylBRef.current;
      applyDiagnostics({
        simulation_mode: true,
        state: runStateRef.current,
        axisA: {
          connected: false,
          status: {
            pos_mm: simA.pos,
            target_mm: simA.target,
            force_pct_out: simA.force_out,
            homed: false,
            alarm_code: 0,
          },
        },
        axisB: {
          connected: false,
          status: {
            pos_mm: simB.pos,
            target_mm: simB.target,
            force_pct_out: simB.force_out,
            homed: false,
            alarm_code: 0,
          },
        },
      });
      if (!silent) addLog('[SIM] Diagnostics refreshed.');
      return;
    }

    if (!backendConnected) {
      if (!silent) addLog('[NET] Backend is offline.');
      return;
    }

    try {
      const resp = await apiFetch('/api/diagnostics');
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const body = await resp.json();
      applyDiagnostics(body.diagnostics || null, body.axis_binding || null);
      if (!silent) addLog('[API] Diagnostics refreshed.');
    } catch (err) {
      if (!silent) addLog(`[API] Diagnostics failed: ${err.message}`);
    }
  }, [simulateMode, backendConnected, addLog, applyDiagnostics]);

  useEffect(() => {
    if (simulateMode || !backendConnected) return undefined;
    const timer = setInterval(() => {
      refreshDiagnostics(true);
    }, 3000);
    return () => clearInterval(timer);
  }, [simulateMode, backendConnected, refreshDiagnostics]);

  const ensureOnlineHardwareReady = useCallback(async (axis = null) => {
    if (simulateMode) return true;
    if (!backendConnected) {
      addLog('[SAFE] Backend offline, command blocked.');
      return false;
    }
    try {
      const resp = await apiFetch('/api/diagnostics');
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const body = await resp.json();
      let diag = body.diagnostics || null;
      applyDiagnostics(diag, body.axis_binding || null);

      if (diag?.simulation_mode) {
        addLog('[SAFE] Backend is in simulation mode. Trying auto-connect...');
        await runAutoConnect('safety precheck', true);
        const retryResp = await apiFetch('/api/diagnostics');
        if (retryResp.ok) {
          const retryBody = await retryResp.json();
          diag = retryBody.diagnostics || null;
          applyDiagnostics(diag, retryBody.axis_binding || null);
        }
        if (diag?.simulation_mode) {
          addLog('[SAFE] Backend is still in simulation mode. Please check COM/ID and connect manually.');
          return false;
        }
      }

      if (axis) {
        const axisKey = `axis${axis}`;
        if (!diag?.[axisKey]?.connected) {
          addLog(`[SAFE] Axis ${axis} is not connected.`);
          return false;
        }
        return true;
      }

      const anyConnected = AXIS_KEYS.some((item) => Boolean(diag?.[`axis${item}`]?.connected));
      if (!anyConnected) {
        addLog('[SAFE] No cylinder connected. Trying auto-connect...');
        await runAutoConnect('no-device precheck', true);
        const retryResp = await apiFetch('/api/diagnostics');
        if (retryResp.ok) {
          const retryBody = await retryResp.json();
          diag = retryBody.diagnostics || null;
          applyDiagnostics(diag, retryBody.axis_binding || null);
        }
        const anyConnectedRetry = AXIS_KEYS.some((item) => Boolean(diag?.[`axis${item}`]?.connected));
        if (!anyConnectedRetry) {
          addLog('[SAFE] No cylinder connected, command blocked.');
          return false;
        }
      }
      return true;
    } catch (err) {
      addLog(`[SAFE] Hardware check failed: ${err.message}`);
      return false;
    }
  }, [simulateMode, backendConnected, addLog, applyDiagnostics, runAutoConnect]);

  const ensureAxisInitialized = useCallback(async (axis) => {
    if (simulateMode) return true;
    if (!axis) return true;

    try {
      const resp = await apiFetch('/api/diagnostics');
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const body = await resp.json();
      const diag = body.diagnostics || null;
      applyDiagnostics(diag, body.axis_binding || null);
      const status = diag?.[`axis${axis}`]?.status || {};
      if (status?.homed === false) {
        addLog(`[SAFE] Axis ${axis} is not initialized. Please run "Init Stroke" or "Home" first.`);
        return false;
      }
      if (status?.homed !== true) {
        addLog(`[SAFE] Axis ${axis} homing state unavailable, backend will re-check on command.`);
      }
      return true;
    } catch (err) {
      addLog(`[SAFE] Homing-state check failed: ${err.message}`);
      return false;
    }
  }, [simulateMode, addLog, applyDiagnostics]);

  const handlePanelMoveChange = (key, value) => {
    const axis = panelAxis === 'B' ? 'B' : 'A';
    const strokeMax = getAxisStrokeLimit(runtimeConfig, axis);
    const nextValue = safeNumber(value, panelMove[key]);
    let normalized = nextValue;
    if (key === 'pos' || key === 'push_stroke') {
      normalized = Math.max(0, Math.min(strokeMax, nextValue));
    } else if (key === 'speed' || key === 'accel' || key === 'force') {
      normalized = Math.max(0, Math.min(100, nextValue));
    }

    setPanelMove((prev) => ({ ...prev, [key]: normalized }));
    setManualMoveByAxis((prev) => ({
      ...prev,
      [axis]: {
        ...(prev?.[axis] || {}),
        [key]: normalized,
      },
    }));
  };

  const handleManualSpeedChange = (axis, value) => {
    const clamped = Math.max(0, Math.min(100, safeNumber(value, 50)));
    setManualMoveByAxis((prev) => ({
      ...prev,
      [axis]: {
        ...(prev?.[axis] || {}),
        speed: clamped,
      },
    }));
    if (panelAxis === axis) {
      setPanelMove((prev) => ({ ...prev, speed: clamped }));
    }
  };

  useEffect(() => {
    const axis = panelAxis === 'B' ? 'B' : 'A';
    const axisState = manualMoveByAxis?.[axis] || {};
    const strokeMax = getAxisStrokeLimit(runtimeConfig, axis);
    setPanelMove({
      pos: Math.max(0, Math.min(strokeMax, safeNumber(axisState.pos, 10))),
      speed: Math.max(0, Math.min(100, safeNumber(axisState.speed, 50))),
      accel: Math.max(0, Math.min(100, safeNumber(axisState.accel, safeNumber(runtimeConfig?.[`axis${axis}`]?.accel_pct, 50)))),
      push_stroke: Math.max(0, Math.min(strokeMax, safeNumber(axisState.push_stroke, 0))),
      force: Math.max(0, Math.min(100, safeNumber(axisState.force, 50))),
    });
  }, [panelAxis, manualMoveByAxis, runtimeConfig]);

  const handleAxisPanelMoveChange = (axis, key, value) => {
    const strokeMax = getAxisStrokeLimit(runtimeConfig, axis);
    const fallbackRow = manualMoveByAxis?.[axis] || {};
    const nextValue = safeNumber(value, fallbackRow[key]);

    let normalized = nextValue;
    if (key === 'pos' || key === 'push_stroke') {
      normalized = Math.max(0, Math.min(strokeMax, nextValue));
    } else if (key === 'speed' || key === 'accel' || key === 'force') {
      normalized = Math.max(0, Math.min(100, nextValue));
    }

    setManualMoveByAxis((prev) => ({
      ...prev,
      [axis]: {
        ...(prev?.[axis] || {}),
        [key]: normalized,
      },
    }));

    if (panelAxis === axis) {
      setPanelMove((prev) => ({ ...prev, [key]: normalized }));
    }
  };

  const executeManualMove = async (payload) => {
    const normalizedPayload = {
      axis: String(payload?.axis || panelAxis),
      pos: safeNumber(payload?.pos, 0),
      speed: safeNumber(payload?.speed, 0),
      accel_pct: safeNumber(payload?.accel_pct, 50),
      push_stroke_mm: safeNumber(payload?.push_stroke_mm, 0),
      force: safeNumber(payload?.force, 0),
    };

    if (simulateMode) {
      const updater = (prev) => ({
        ...prev,
        target: normalizedPayload.pos,
        pos: normalizedPayload.pos,
        force_out: normalizedPayload.force,
        force: normalizedPayload.force * 0.6,
      });
      if (normalizedPayload.axis === 'A') setCylA(updater);
      if (normalizedPayload.axis === 'B') setCylB(updater);
      addLog(`[SIM] Manual move axis ${normalizedPayload.axis} -> ${normalizedPayload.pos}mm.`);
      return;
    }
    if (!(await ensureOnlineHardwareReady(normalizedPayload.axis))) {
      return;
    }
    if (!(await ensureAxisInitialized(normalizedPayload.axis))) {
      return;
    }

    try {
      setPanelBusy(true);
      await postJson('/api/manual/move', normalizedPayload);
      addLog(`[API] Manual move axis ${normalizedPayload.axis} sent.`);
      await refreshDiagnostics();
    } catch (err) {
      addLog(`[API] Manual move failed: ${err.message}`);
    } finally {
      setPanelBusy(false);
    }
  };

  const runManualMove = async (axisOrEvent = null, moveOverride = null) => {
    const axis = typeof axisOrEvent === 'string' ? axisOrEvent : panelAxis;
    const strokeMax = getAxisStrokeLimit(runtimeConfig, axis);
    const source = moveOverride || panelMove;
    const payload = {
      axis,
      pos: Math.max(0, Math.min(strokeMax, safeNumber(source.pos, 0))),
      speed: Math.max(0, Math.min(100, safeNumber(source.speed, 50))),
      accel_pct: Math.max(0, Math.min(100, safeNumber(source.accel, 50))),
      push_stroke_mm: Math.max(0, Math.min(strokeMax, safeNumber(source.push_stroke, 0))),
      force: Math.max(0, Math.min(100, safeNumber(source.force, 50))),
    };
    await executeManualMove(payload);
  };

  const runManualHome = async (asInitOrEvent = false, axisOverride = null) => {
    const asInit = typeof asInitOrEvent === 'boolean' ? asInitOrEvent : false;
    const axis = axisOverride || panelAxis;
    if (simulateMode) {
      const updater = (prev) => ({ ...prev, target: 0, pos: 0, force_out: 0, force: 0 });
      if (axis === 'A') setCylA(updater);
      if (axis === 'B') setCylB(updater);
      addLog(`[SIM] ${asInit ? 'Initialization' : 'Manual home'} axis ${axis}.`);
      return;
    }
    if (!(await ensureOnlineHardwareReady(axis))) {
      return;
    }

    try {
      setPanelBusy(true);
      if (asInit) {
        addLog(`[API] Initialization axis ${axis} start: Max -> Home -> Return Zero.`);
      }
      await postJson(asInit ? '/api/manual/init' : '/api/manual/home', { axis });
      addLog(`[API] ${asInit ? 'Initialization' : 'Manual home'} axis ${axis} sent.`);
      await refreshDiagnostics();
    } catch (err) {
      addLog(`[API] ${asInit ? 'Initialization' : 'Manual home'} failed: ${err.message}`);
    } finally {
      setPanelBusy(false);
    }
  };

  const runManualInit = async (axisOverride = null) => runManualHome(true, axisOverride);

  const runManualDisable = async (axisOverride = null) => {
    const axis = axisOverride || panelAxis;
    if (simulateMode) {
      addLog(`[SIM] Disable axis ${axis}.`);
      return;
    }
    if (!(await ensureOnlineHardwareReady(axis))) {
      return;
    }

    try {
      setPanelBusy(true);
      await postJson('/api/manual/disable', { axis });
      addLog(`[API] Disable axis ${axis} sent.`);
      await refreshDiagnostics();
    } catch (err) {
      addLog(`[API] Disable failed: ${err.message}`);
    } finally {
      setPanelBusy(false);
    }
  };

  const runManualStop = async (axisOverride = null) => {
    const axis = axisOverride || panelAxis;
    if (simulateMode) {
      addLog(`[SIM] Stop axis ${axis}.`);
      return;
    }
    if (!(await ensureOnlineHardwareReady(axis))) {
      return;
    }

    try {
      setPanelBusy(true);
      await postJson('/api/manual/stop', { axis });
      addLog(`[API] Stop axis ${axis} sent.`);
      await refreshDiagnostics();
    } catch (err) {
      addLog(`[API] Stop failed: ${err.message}`);
    } finally {
      setPanelBusy(false);
    }
  };

  const runAlarmReset = async () => {
    if (simulateMode) {
      addLog(`[SIM] Alarm reset: ${resetAxis}.`);
      return;
    }

    try {
      setPanelBusy(true);
      await postJson('/api/alarm/reset', { axis: resetAxis });
      addLog(`[API] Alarm reset ${resetAxis} sent.`);
      await refreshDiagnostics();
    } catch (err) {
      addLog(`[API] Alarm reset failed: ${err.message}`);
    } finally {
      setPanelBusy(false);
    }
  };

  useEffect(() => {
    if (!showSettings) return;
    refreshDiagnostics();
    if (!simulateMode && backendConnected) {
      loadConnectContext(true);
    }
  }, [showSettings, refreshDiagnostics, loadConnectContext, simulateMode, backendConnected]);

  return (
    <div className="w-full h-screen bg-neutral-950 text-white font-sans flex overflow-hidden selection:bg-blue-500/30">
      <style>{`
        .custom-scrollbar::-webkit-scrollbar { width: 4px; }
        .custom-scrollbar::-webkit-scrollbar-track { background: transparent; }
        .custom-scrollbar::-webkit-scrollbar-thumb { background: rgba(255, 255, 255, 0.1); border-radius: 4px; }
        .no-scrollbar::-webkit-scrollbar { display: none; }
      `}</style>
      {/* å·¦ä¾§å¯¼èˆª */}
      <nav className="w-16 lg:w-20 border-r border-white/5 bg-neutral-900/50 flex flex-col items-center py-4 lg:py-6 z-20 backdrop-blur-md relative shrink-0">
        <div className="mb-6 lg:mb-8 relative group">
          <div className="relative w-8 h-8 lg:w-10 lg:h-10 bg-blue-600 rounded-xl flex items-center justify-center shadow-lg shadow-blue-500/20">
            <Activity className="text-white" size={20} />
          </div>
        </div>
        
        <div className="flex-1 flex flex-col gap-4 lg:gap-6 w-full px-2">
          <NavButton active={activeTab === 'monitor'} onClick={() => setActiveTab('monitor')} icon={<LayoutDashboard size={20} />} label="Monitor" />
          <NavButton active={activeTab === 'editor'} onClick={() => setActiveTab('editor')} icon={<FileText size={20} />} label="Flow" />
          <NavButton active={activeTab === 'manual'} onClick={() => setActiveTab('manual')} icon={<Gamepad2 size={20} />} label="Manual" />
          <NavButton active={activeTab === 'alarms'} onClick={() => setActiveTab('alarms')} icon={<Zap size={20} />} label="Alarms" />
        </div>

        <button onClick={() => setShowSettings((v) => !v)} className={`mt-auto p-3 transition-colors ${showSettings ? 'text-white' : 'text-white/40 hover:text-white'}`}>
           <Settings size={20} />
        </button>
      </nav>

      {/* ä¸»å†…å®¹ */}
      <main className="flex-1 flex flex-col relative bg-gradient-to-br from-neutral-950 to-black overflow-hidden">
        {/* èƒŒæ™¯æ°›å›´ */}
        <div className="absolute top-[-10%] left-[20%] w-[40%] h-[40%] bg-blue-900/10 rounded-full blur-[120px] pointer-events-none mix-blend-screen" />
        <div className="absolute bottom-[-10%] right-[20%] w-[40%] h-[40%] bg-green-900/10 rounded-full blur-[120px] pointer-events-none mix-blend-screen" />

        {/* é¡¶éƒ¨æ  */}
        <header className="h-14 lg:h-16 border-b border-white/5 flex items-center justify-between px-4 lg:px-6 bg-neutral-900/20 backdrop-blur-sm z-10 shrink-0">
          <div className="flex items-center gap-4">
             <h1 className="text-base lg:text-lg font-bold tracking-wide">{APP_TITLE}</h1>
             <div className="h-4 w-[1px] bg-white/10" />
             <div className="flex items-center gap-1 rounded-full border border-white/10 bg-black/20 p-1 relative">
               {['g1', 'g2'].map((group) => {
                 const gAxes = GROUP_TO_AXES[group] || [];
                 const gConnected = gAxes.every(ax => {
                   if (simulateMode) return true;
                   const key = `axis${ax}`;
                   return Boolean(diagnostics?.[key]?.connected);
                 });
                 const gState = groupsStatus?.[group]?.state || 'IDLE';
                 const isActive = LOCKED_STATES.has(gState);
                 return (
                   <button
                     key={`group-${group}`}
                     onClick={() => setSelectedGroup(group)}
                     className={`relative px-3 py-1 rounded-full text-[10px] font-bold transition-all duration-300 ${
                       selectedGroup === group 
                         ? 'bg-sky-500/20 text-sky-300 shadow-[0_0_12px_rgba(56,189,248,0.3)]' 
                         : 'text-white/50 hover:text-white hover:bg-white/5'
                     }`}
                   >
                     {selectedGroup === group && (
                       <motion.div
                         layoutId="group-indicator"
                         className="absolute inset-0 rounded-full bg-sky-500/15 border border-sky-400/30"
                         transition={{ type: 'spring', stiffness: 400, damping: 30 }}
                       />
                     )}
                     <span className="relative z-10 flex items-center gap-1.5">
                       <span className={`w-1.5 h-1.5 rounded-full ${
                         !gConnected ? 'bg-red-400' : isActive ? 'bg-green-400 animate-pulse' : 'bg-emerald-400'
                       }`} />
                       {group.toUpperCase()}
                       {isActive && <span className="text-[8px] text-green-300 ml-0.5">{gState}</span>}
                     </span>
                   </button>
                 );
               })}
             </div>
             
             {/* è¿žæŽ¥çŠ¶æ€æŒ‰é’® */}
             <button 
                onClick={handleToggleConnection}
                className={`flex items-center gap-2 px-3 py-1.5 rounded-full text-[10px] lg:text-xs font-mono transition-all border ${
                 simulateMode
                   ? 'bg-orange-500/10 text-orange-300 border-orange-500/30 hover:bg-orange-500/20'
                   : onlineHardwareReady
                     ? 'bg-green-500/10 text-green-400 border-green-500/20 hover:bg-green-500/20'
                     : backendConnected
                       ? 'bg-yellow-500/10 text-yellow-300 border-yellow-500/30 hover:bg-yellow-500/20'
                     : 'bg-red-500/10 text-red-400 border-red-500/20 hover:bg-red-500/20'
               }`}
               title={simulateMode ? 'Click to switch to backend mode' : 'Click to switch to simulation mode'}
             >
               {simulateMode ? <RefreshCw size={12} /> : onlineHardwareReady ? <Wifi size={12} /> : <WifiOff size={12} />}
               {simulateMode ? 'SIM MODE' : onlineHardwareReady ? 'ONLINE' : backendConnected ? 'NO DEVICE' : 'OFFLINE'}
             </button>

             {LOCKED_STATES.has(normalizedRunState) && (
               <div className="flex items-center gap-2 text-xs font-mono text-white/50 ml-2">
                 <span className="flex h-2 w-2 relative">
                    <span className={`absolute inline-flex h-full w-full rounded-full opacity-75 ${normalizedRunState === 'RUNNING' ? 'animate-ping bg-green-400' : 'bg-yellow-400'}`}></span>
                    <span className={`relative inline-flex rounded-full h-2 w-2 ${normalizedRunState === 'RUNNING' ? 'bg-green-500' : 'bg-yellow-500'}`}></span>
                 </span>
                 {normalizedRunState}
               </div>
             )}
          </div>
 
          <div className="flex items-center gap-4 lg:gap-6">
             <div className="text-right flex flex-col items-end">
                <div className="text-[10px] text-white/40 font-bold tracking-wider mb-0.5">CYCLES</div>
                <div className="font-mono text-base lg:text-lg leading-none flex items-center gap-1">
                  <span className="text-white">{cycleCount.current}</span>
                  <span className="text-white/30 text-base"> / </span>
                  {/* å¯ç¼–è¾‘çš„å¾ªçŽ¯æ¬¡æ•° */}
                  {isEditingCycles ? (
                    <input 
                      autoFocus
                      type="number"
                      className="bg-neutral-800 text-white w-20 px-1 rounded border border-blue-500 outline-none text-base font-mono"
                      value={editTotalInput}
                      onChange={(e) => setEditTotalInput(e.target.value)}
                      onBlur={handleCycleSubmit}
                      onKeyDown={(e) => e.key === 'Enter' && handleCycleSubmit()}
                    />
                  ) : (
                    <span 
                      className="text-white/30 hover:text-white hover:underline cursor-pointer transition-colors flex items-center gap-1 group"
                      onClick={() => {
                         if(!isLocked) { // è¿è¡Œæ—¶ä¸å¯ç¼–è¾‘
                             setEditTotalInput(cycleCount.total);
                             setIsEditingCycles(true);
                         }
                      }}
                      title="Click to edit total cycles"
                    >
                      {cycleCount.total}
                      {!isLocked && <Edit2 size={12} className="opacity-0 group-hover:opacity-50" />}
                    </span>
                  )}
                </div>
                <div className="text-[10px] text-white/35 mt-1">GROUP {selectedGroup.toUpperCase()}</div>
             </div>
             <div className="w-24 lg:w-32 h-1.5 bg-white/10 rounded-full overflow-hidden">
                <motion.div 
                  className="h-full bg-blue-500" 
                  initial={{ width: 0 }}
                  animate={{ width: `${Math.min((cycleCount.current / cycleCount.total) * 100, 100)}%` }}
                />
             </div>
          </div>
        </header>

        {/* å†…å®¹åˆ‡æ¢åŒº */}
        <div className="flex-1 p-4 lg:p-6 overflow-hidden relative flex flex-col">
          <AnimatePresence mode="wait">
            
            {/* --- PAGE 1: MONITOR --- */}
            {activeTab === 'monitor' && (
              <motion.div 
                key="monitor"
                initial={{ opacity: 0, scale: 0.98 }}
                animate={{ opacity: 1, scale: 1 }}
                exit={{ opacity: 0, scale: 0.98 }}
                transition={{ duration: 0.3 }}
                className="grid grid-cols-12 gap-3 lg:gap-4 h-full min-h-0"
              >
                {/* å·¦ä¾§ï¼š3D å¯è§†åŒ– (2/12) */}
                <div className="col-span-2 flex flex-col gap-3 h-full min-h-0">
                   <motion.div
                      key={`cyl3d-${selectedGroup}`}
                      initial={{ opacity: 0, x: -20, scale: 0.95 }}
                      animate={{ opacity: 1, x: 0, scale: 1 }}
                      transition={{ type: 'spring', stiffness: 300, damping: 25 }}
                      className="flex-1 bg-neutral-900/40 border border-white/5 rounded-3xl relative overflow-hidden flex flex-col items-center justify-center gap-8 lg:gap-12 shadow-2xl backdrop-blur-sm min-h-0"
                   >
                      <Cylinder3D label={`CYL-${displayAxes[0]}`} color={COLORS.primary} pos={cylA.pos} active={sequence[currentStepIdx]?.type === displayMoveTypeLeft} compact />
                      <Cylinder3D label={`CYL-${displayAxes[1]}`} color={COLORS.secondary} pos={cylB.pos} active={sequence[currentStepIdx]?.type === displayMoveTypeRight} compact />
                      <div className="absolute top-3 left-3 px-2 py-0.5 rounded-full bg-sky-500/10 border border-sky-500/20 text-[9px] font-bold text-sky-300">
                        {selectedGroup.toUpperCase()}
                      </div>
                   </motion.div>
                </div>

                {/* ä¸­é—´ï¼šå›¾è¡¨ (7/12) */}
                <div className="col-span-7 flex flex-col h-full min-h-0">
                   <div className="flex-1 bg-neutral-900/40 border border-white/5 rounded-3xl p-4 lg:p-5 flex flex-col backdrop-blur-sm shadow-xl relative overflow-hidden min-h-0">
                      <div className="flex items-center justify-between mb-2 lg:mb-4 z-10 shrink-0">
                         <div className="flex items-center gap-2 text-xs lg:text-sm font-bold text-white/70 uppercase tracking-widest">
                           <Activity size={16} className="text-blue-500"/> Real-time Force
                         </div>
                         <div className="flex gap-2 lg:gap-4 text-[9px] lg:text-[10px] font-bold bg-black/20 px-2 lg:px-3 py-1 rounded-full border border-white/5">
                            <span className="flex items-center gap-1.5"><span className="w-1.5 h-1.5 lg:w-2 lg:h-2 rounded-full bg-blue-500"></span> CH-A</span>
                            <span className="flex items-center gap-1.5"><span className="w-1.5 h-1.5 lg:w-2 lg:h-2 rounded-full bg-green-500"></span> CH-B</span>
                         </div>
                      </div>
                      <div className="flex-1 relative w-full overflow-hidden min-h-0">
                         <RealTimeLineChart dataA={historyA} dataB={historyB} colorA={COLORS.primary} colorB={COLORS.secondary} />
                      </div>
                   </div>
                </div>

                {/* å³ä¾§ï¼šæ•°æ®ä¸Žæ—¥å¿— (3/12) */}
                <div className="col-span-3 flex flex-col gap-3 h-full min-h-0">
                  {/* Dual-Group Overview */}
                  <div className="bg-neutral-900/40 border border-white/5 rounded-2xl p-3 backdrop-blur-sm shrink-0">
                    <div className="flex items-center gap-2 mb-2">
                      <Zap size={12} className="text-sky-400" />
                      <span className="text-[10px] font-bold text-white/50 uppercase tracking-wider">Groups Overview</span>
                    </div>
                    <div className="grid grid-cols-2 gap-2">
                      {['g1', 'g2'].map((gk) => {
                        const gAxes = GROUP_TO_AXES[gk] || [];
                        const gState = groupsStatus?.[gk]?.state || 'IDLE';
                        const gProgress = groupsStatus?.[gk]?.progress || { current: 0, total: 0 };
                        const isActiveG = LOCKED_STATES.has(gState);
                        const gConnected = gAxes.every(ax => {
                          if (simulateMode) return true;
                          const key = `axis${ax}`;
                          return Boolean(diagnostics?.[key]?.connected);
                        });
                        const isSelected = selectedGroup === gk;
                        return (
                          <motion.button
                            key={gk}
                            onClick={() => setSelectedGroup(gk)}
                            whileHover={{ scale: 1.02 }}
                            whileTap={{ scale: 0.98 }}
                            className={`relative p-2 rounded-xl text-left transition-all duration-200 border ${
                              isSelected
                                ? 'border-sky-500/40 bg-sky-500/10 shadow-[0_0_8px_rgba(56,189,248,0.15)]'
                                : 'border-white/5 bg-black/20 hover:border-white/10'
                            }`}
                          >
                            <div className="flex items-center justify-between mb-1">
                              <span className="text-[10px] font-bold text-white/80">{gk.toUpperCase()}</span>
                              <span className={`w-2 h-2 rounded-full ${
                                !gConnected ? 'bg-red-400' : isActiveG ? 'bg-green-400 animate-pulse' : 'bg-emerald-400/60'
                              }`} />
                            </div>
                            <div className={`text-[9px] font-mono ${
                              isActiveG ? 'text-green-300' : gState === 'ERROR' ? 'text-red-400' : 'text-white/40'
                            }`}>
                              {gState}
                            </div>
                            {isActiveG && gProgress.total > 0 && (
                              <div className="mt-1">
                                <div className="h-1 rounded-full bg-white/10 overflow-hidden">
                                  <motion.div
                                    className="h-full bg-sky-400/60 rounded-full"
                                    initial={{ width: 0 }}
                                    animate={{ width: `${Math.min(100, (gProgress.current / gProgress.total) * 100)}%` }}
                                    transition={{ duration: 0.5 }}
                                  />
                                </div>
                                <div className="text-[8px] text-white/30 mt-0.5">{gProgress.current}/{gProgress.total}</div>
                              </div>
                            )}
                            <div className="text-[8px] text-white/30 mt-1">
                              {gAxes.join('/')} {gConnected ? '' : '(disconnected)'}
                            </div>
                          </motion.button>
                        );
                      })}
                    </div>
                  </div>

                  <CompactStatusCard label={`Cylinder ${displayAxes[0]}`} pos={cylA.pos} force={cylA.force_out} color={COLORS.primary} />
                  <CompactStatusCard label={`Cylinder ${displayAxes[1]}`} pos={cylB.pos} force={cylB.force_out} color={COLORS.secondary} />

                   <div className="flex-1 bg-neutral-900/40 border border-white/5 rounded-3xl p-3 lg:p-4 flex flex-col overflow-hidden backdrop-blur-sm min-h-0">
                      <div className="flex items-center justify-between mb-2 shrink-0">
                        <div className="flex items-center gap-2 text-xs font-bold text-white/40 uppercase"><Terminal size={14} /> Log</div>
                        <button onClick={() => setLogs([])} className="text-[10px] text-white/20 hover:text-white transition"><Trash2 size={12}/></button>
                      </div>
                      <div className="flex-1 overflow-y-auto space-y-1.5 custom-scrollbar pr-1 font-mono text-[9px] lg:text-[10px]">
                         {logs.map((log, i) => (
                           <div key={i} className="flex items-start gap-2 opacity-80 border-l-2 border-transparent hover:border-white/10 pl-1 transition-colors">
                             <span className="text-white/30 shrink-0">{new Date().toLocaleTimeString().split(' ')[0]}</span>
                             <span
                               className={`flex-1 whitespace-pre-wrap break-all select-text ${log.includes('STEP') ? 'text-blue-400' : log.includes('Error') ? 'text-red-400' : 'text-white/70'}`}
                               title={String(log)}
                             >
                               {log}
                             </span>
                           </div>
                         ))}
                      </div>
                   </div>
                </div>
              </motion.div>
            )}

            {/* --- PAGE 2: EDITOR (æµç¨‹ç¼–è¾‘) --- */}
            {activeTab === 'editor' && (
              <motion.div 
                key="editor"
                initial={{ opacity: 0, x: 20 }}
                animate={{ opacity: 1, x: 0 }}
                exit={{ opacity: 0, x: -20 }}
                transition={{ duration: 0.3 }}
                className="grid grid-cols-12 gap-4 lg:gap-6 h-full min-h-0"
              >
                {/* æµç¨‹åˆ—è¡¨ (8åˆ—) */}
                <div className="col-span-8 flex flex-col gap-4 h-full min-h-0">
                   {/* æ”¹è¿› 2: æ–‡ä»¶åè¾“å…¥åŒºåŸŸ */}
                   <div className="flex justify-between items-center px-2 shrink-0">
                      <div className="flex items-center gap-4">
                          <h2 className="text-lg lg:text-xl font-bold flex items-center gap-2"><FileText size={20} className="text-blue-500"/> Sequence Editor</h2>
                          <div className="h-6 w-[1px] bg-white/10" />
                          <div className={`flex items-center gap-2 bg-neutral-900/50 border border-white/5 px-3 py-1.5 rounded-lg transition-colors ${isLocked ? 'opacity-50' : 'focus-within:border-blue-500/50'}`}>
                             <FileType size={14} className="text-white/40"/>
                             <input 
                                disabled={isLocked}
                                type="text" 
                                value={fileName}
                                onChange={(e) => setFileName(e.target.value)}
                                className="bg-transparent border-none outline-none text-xs font-mono w-32 text-white placeholder-white/20"
                                placeholder="Sequence Name"
                             />
                             <span className="text-[10px] text-white/20">local</span>
                          </div>
                      </div>
                      
                      {/* æ”¹è¿› 3: ç¼–è¾‘é”çŠ¶æ€ä¸‹ç¦ç”¨æŒ‰é’® */}
                      <div className="flex items-center gap-2">
                         <span className="text-[10px] text-white/35">Result: {resultSaveTargetLabel}</span>
                         <EditorToolButton disabled={false} icon={<Settings size={16}/>} label="Result Dir" onClick={handleChooseResultSaveLocation} />
                         <EditorToolButton disabled={false} icon={<Save size={16}/>} label="Export Run" onClick={handleExportLatestRun} />
                         <EditorToolButton disabled={isLocked} icon={<Save size={16}/>} label="Save" onClick={handleSave} />
                         <EditorToolButton disabled={isLocked} icon={<Upload size={16}/>} label="Load" onClick={handleLoad} />
                      </div>
                   </div>
                   
                   <div className="flex-1 bg-neutral-900/40 border border-white/5 rounded-3xl p-1 overflow-hidden backdrop-blur-sm min-h-0 relative">
                      {/* æ”¹è¿› 3: é”å±é®ç½© */}
                      {isLocked && (
                          <div className="absolute inset-0 z-10 bg-black/50 backdrop-blur-[1px] flex flex-col items-center justify-center text-white/30 gap-2 select-none">
                              <Lock size={32} />
                              <span className="text-xs font-bold uppercase tracking-widest">Locked while running</span>
                          </div>
                      )}
                      <div className="h-full overflow-y-auto custom-scrollbar p-3 lg:p-4">
                         <Reorder.Group axis="y" values={sequence} onReorder={isLocked ? () => {} : setSequence} className="space-y-2 lg:space-y-3">
                            {sequence.map((step) => (
                               <Reorder.Item key={step.id} value={step} dragListener={!isLocked}>
                                  <FlowStepCard 
                                    step={step} 
                                    disabled={isLocked}
                                    runtimeConfig={runtimeConfig}
                                    observedStrokeMaxMm={observedStrokeMaxMm}
                                    onDelete={() => setSequence(sequence.filter(s => s.id !== step.id))}
                                    onChange={(newVal) => setSequence(sequence.map(s => s.id === step.id ? {...s, ...newVal} : s))}
                                  />
                               </Reorder.Item>
                            ))}
                         </Reorder.Group>
                         {sequence.length === 0 && <div className="text-center text-white/20 py-10">No steps defined. Add one from the right.</div>}
                      </div>
                   </div>
                </div>

                {/* å·¥å…·ç®± (4åˆ—) */}
                <div className={`col-span-4 flex flex-col gap-4 lg:gap-6 h-full min-h-0 transition-opacity duration-300 ${isLocked ? 'opacity-40 pointer-events-none' : ''}`}>
                   <div className="bg-neutral-900/40 border border-white/5 rounded-3xl p-4 lg:p-6 backdrop-blur-sm shrink-0">
                      <div className="text-xs font-bold text-white/40 uppercase mb-3 lg:mb-4">Add Step</div>
                      <div className="mb-3">
                        <label className="text-[10px] text-white/50 uppercase font-bold">Group Context</label>
                        <select
                          value={selectedGroup}
                          onChange={(e) => setSelectedGroup(e.target.value)}
                          className="mt-1 w-full rounded-lg bg-black/30 border border-white/10 px-2 py-1.5 text-xs text-white"
                        >
                          <option value="g1">Group g1 (A/B)</option>
                          <option value="g2">Group g2 (C/D)</option>
                        </select>
                      </div>
                      <div className="grid grid-cols-1 gap-2 lg:gap-3">
                         <AddStepButton
                           label={`Move Cylinder ${GROUP_TO_AXES[selectedGroup][0]}`}
                           color="blue"
                           onClick={() => setSequence((prev) => [...prev, { id: Date.now().toString(), type: `MOVE_${GROUP_TO_AXES[selectedGroup][0]}`, pos: 0, speed: 50, force: 100 }])}
                         />
                         <AddStepButton
                           label={`Move Cylinder ${GROUP_TO_AXES[selectedGroup][1]}`}
                           color="green"
                           onClick={() => setSequence((prev) => [...prev, { id: Date.now().toString(), type: `MOVE_${GROUP_TO_AXES[selectedGroup][1]}`, pos: 0, speed: 50, force: 100 }])}
                         />
                         <AddStepButton 
                           label="System Delay" color="orange" 
                           onClick={() => setSequence((prev) => [...prev, { id: Date.now().toString(), type: 'DELAY', time: 1 }])} 
                         />
                      </div>
                   </div>

                   <div className="bg-neutral-900/40 border border-white/5 rounded-3xl p-4 lg:p-6 backdrop-blur-sm shrink-0">
                      <div className="text-xs font-bold text-white/40 uppercase mb-3 lg:mb-4">Overcurrent (mA)</div>
                      <div className="grid grid-cols-2 gap-2">
                        {AXIS_KEYS.map((axis) => {
                          const key = `axis${axis}`;
                          return (
                            <label key={`safety-${axis}`} className="text-[11px] text-white/60">
                              {axis}
                              <input
                                type="number"
                                min={0}
                                max={MAX_SAFETY_LIMIT_MA}
                                value={safeNumber(overcurrentLimits?.[key], 0)}
                                onChange={(e) => setOvercurrentLimits((prev) => ({ ...prev, [key]: Math.max(0, Math.min(MAX_SAFETY_LIMIT_MA, safeNumber(e.target.value, prev[key]))) }))}
                                className="mt-1 w-full rounded-lg bg-black/30 border border-white/10 px-2 py-1.5 text-white text-xs"
                              />
                            </label>
                          );
                        })}
                      </div>
                   </div>

                   <div className="bg-neutral-900/40 border border-white/5 rounded-3xl p-4 lg:p-6 backdrop-blur-sm flex-1 flex flex-col min-h-0">
                      <div className="text-xs font-bold text-white/40 uppercase mb-3 lg:mb-4">Validation</div>
                      <div className="flex-1 overflow-auto">
                        <div className={`rounded-xl border px-3 py-3 text-center ${
                          validation.valid
                            ? 'border-green-500/30 bg-green-500/10 text-green-300'
                            : 'border-red-500/30 bg-red-500/10 text-red-300'
                        }`}>
                          <div className="w-10 h-10 lg:w-12 lg:h-12 rounded-full mx-auto mb-2 flex items-center justify-center bg-black/20">
                            <Zap size={20} className="lg:w-6 lg:h-6" />
                          </div>
                          <div className="text-xs lg:text-sm font-bold">
                            {validation.valid ? 'Valid Sequence' : `Found ${validation.errors.length} Issue(s)`}
                          </div>
                          <div className="text-[10px] lg:text-xs opacity-80 mt-1">
                            {validation.valid ? 'Ready to run' : 'Please fix before start'}
                          </div>
                        </div>
                        {!validation.valid && (
                          <div className="mt-3 space-y-1 text-[10px] lg:text-xs text-red-200 max-h-28 overflow-auto custom-scrollbar pr-1">
                            {validation.errors.slice(0, 6).map((err) => (
                              <div key={err} className="leading-snug">- {err}</div>
                            ))}
                          </div>
                        )}
                      </div>
                   </div>
                </div>
              </motion.div>
            )}

            {/* --- PAGE 3: MANUAL (æ‰‹åŠ¨æ¨¡å¼) --- */}
            {activeTab === 'manual' && (
              <motion.div 
                key="manual"
                initial={{ opacity: 0, scale: 0.95 }}
                animate={{ opacity: 1, scale: 1 }}
                exit={{ opacity: 0, scale: 0.95 }}
                transition={{ duration: 0.3 }}
                className="grid grid-cols-1 lg:grid-cols-2 gap-4 lg:gap-6 h-full min-h-0 overflow-auto"
              >
                 <AxisControlPanel
                   axis="A"
                   color={COLORS.primary}
                   pos={cylA.pos}
                   config={manualMoveByAxis?.A}
                   runtimeConfig={runtimeConfig}
                    busy={panelBusy}
                    axisState={getAxisConnectState('A')}
                    onChange={(key, value) => handleAxisPanelMoveChange('A', key, value)}
                    onDisable={() => runManualDisable('A')}
                    onHome={() => runManualHome(false, 'A')}
                    onInit={() => runManualInit('A')}
                    onStop={() => runManualStop('A')}
                   onMove={() => runManualMove('A', manualMoveByAxis?.A)}
                 />
                 <AxisControlPanel
                   axis="B"
                   color={COLORS.secondary}
                   pos={cylB.pos}
                   config={manualMoveByAxis?.B}
                   runtimeConfig={runtimeConfig}
                    busy={panelBusy}
                    axisState={getAxisConnectState('B')}
                    onChange={(key, value) => handleAxisPanelMoveChange('B', key, value)}
                    onDisable={() => runManualDisable('B')}
                    onHome={() => runManualHome(false, 'B')}
                    onInit={() => runManualInit('B')}
                    onStop={() => runManualStop('B')}
                   onMove={() => runManualMove('B', manualMoveByAxis?.B)}
                 />
              </motion.div>
            )}

            {activeTab === 'alarms' && (
              <motion.div 
                key="alarms"
                initial={{ opacity: 0, scale: 0.95 }}
                animate={{ opacity: 1, scale: 1 }}
                exit={{ opacity: 0, scale: 0.95 }}
                transition={{ duration: 0.3 }}
                className="flex flex-col gap-4 h-full min-h-0 overflow-auto"
              >
                <div className="flex items-center justify-between">
                  <h2 className="text-lg font-semibold text-white">Alarm History</h2>
                  <button
                    onClick={() => setAlarmHistory([])}
                    className="px-3 py-1 text-xs rounded bg-red-600/20 text-red-400 hover:bg-red-600/40 transition-colors"
                  >
                    Clear
                  </button>
                </div>
                {alarmHistory.length === 0 ? (
                  <div className="text-white/40 text-sm text-center py-8">No alarms recorded.</div>
                ) : (
                  <div className="space-y-2 overflow-auto max-h-[calc(100vh-200px)]">
                    {alarmHistory.map((alarm, idx) => (
                      <div key={idx} className={`p-3 rounded-lg border ${
                        alarm.severity === 'hard' ? 'border-red-500/40 bg-red-500/10' : 'border-yellow-500/40 bg-yellow-500/10'
                      }`}>
                        <div className="flex items-center justify-between text-xs">
                          <span className={`font-mono ${alarm.severity === 'hard' ? 'text-red-400' : 'text-yellow-400'}`}>
                            {alarm.code} | Axis {alarm.axis} {alarm.group ? `(${alarm.group})` : ''}
                          </span>
                          <span className="text-white/40">{new Date(alarm.timestamp).toLocaleTimeString()}</span>
                        </div>
                        <div className="text-sm text-white/80 mt-1">{alarm.message}</div>
                        {alarm.description && (
                          <div className="text-xs text-white/50 mt-1">{alarm.description}</div>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </motion.div>
            )}

          </AnimatePresence>
        </div>

        {/* æ”¹è¿› 1: åº•éƒ¨æ‚¬æµ®æŽ§åˆ¶æ  (åŒºåˆ† Pause, Stop, Reset) */}
        {activeTab === 'monitor' && (
           <div className="absolute bottom-6 lg:bottom-8 left-1/2 -translate-x-1/2 flex gap-4 z-50">
            {isStartableState ? (
                // çŠ¶æ€: IDLE - æ˜¾ç¤º Start å’Œ Reset
                <div className="flex gap-4 items-center">
                    {/* RESET æŒ‰é’® (ä»…åœ¨ IDLE æ—¶å¯è§ï¼Œæˆ–æŒ‰éœ€æ˜¾ç¤º) */}
                    <motion.button 
                        whileHover={{ scale: 1.05 }} whileTap={{ scale: 0.95 }}
                        onClick={handleReset}
                        className="h-10 px-4 bg-neutral-800 text-white/50 hover:text-white rounded-full font-bold text-xs flex items-center gap-2 border border-white/10"
                    >
                        <RefreshCw size={14} /> RESET
                    </motion.button>

                    <motion.button 
                        layoutId="fab"
                        whileHover={{ scale: 1.05 }} whileTap={{ scale: 0.95 }}
                        onClick={handleStart}
                        disabled={!isConnected || !validation.valid}
                        className="h-12 lg:h-14 px-6 lg:px-8 bg-white text-black rounded-full font-bold text-base lg:text-lg flex items-center gap-2 shadow-[0_0_30px_-5px_rgba(255,255,255,0.4)] disabled:opacity-40 disabled:cursor-not-allowed"
                    >
                        <Play fill="black" size={18} className="lg:w-5 lg:h-5" /> START TEST
                    </motion.button>
                </div>
            ) : (
              // çŠ¶æ€: RUNNING æˆ– PAUSED
              <motion.div layoutId="fab" className="flex gap-2 p-1.5 bg-neutral-900/90 backdrop-blur-md border border-white/10 rounded-full shadow-2xl">
                 {/* æš‚åœ/ç»§ç»­ æŒ‰é’® */}
                 {normalizedRunState === 'RUNNING' ? (
                    <button onClick={handlePause} className="h-10 w-16 lg:h-12 lg:w-20 bg-yellow-600/20 text-yellow-500 border border-yellow-500/30 rounded-full flex items-center justify-center gap-1 hover:bg-yellow-600/30 transition">
                        <Pause fill="currentColor" size={16} className="lg:w-4 lg:h-4"/> 
                    </button>
                 ) : normalizedRunState === 'PAUSED' ? (
                    <button onClick={handleResume} className="h-10 w-16 lg:h-12 lg:w-20 bg-green-600/20 text-green-500 border border-green-500/30 rounded-full flex items-center justify-center gap-1 hover:bg-green-600/30 transition">
                        <Play fill="currentColor" size={16} className="lg:w-4 lg:h-4"/> 
                    </button>
                 ) : (
                    <button disabled className="h-10 px-3 lg:h-12 bg-white/5 text-white/60 border border-white/10 rounded-full flex items-center justify-center gap-1 cursor-not-allowed">
                        <RefreshCw size={14} className="animate-spin"/> {normalizedRunState}
                    </button>
                 )}
                 
                 {/* åœæ­¢ æŒ‰é’® */}
                 <button onClick={handleStop} className="h-10 w-20 lg:h-12 lg:w-24 bg-red-500 rounded-full flex items-center justify-center gap-2 font-bold hover:bg-red-600 transition">
                    <Square fill="white" size={14} className="lg:w-4 lg:h-4"/> STOP
                 </button>
              </motion.div>
            )}
           </div>
        )}

        <AnimatePresence>
          {showSettings && (
            <motion.aside
              initial={{ x: 30, opacity: 0 }}
              animate={{ x: 0, opacity: 1 }}
              exit={{ x: 30, opacity: 0 }}
              transition={{ duration: 0.22 }}
              className="absolute right-4 top-4 bottom-4 z-[70] w-[330px] lg:w-[360px] rounded-2xl border border-white/10 bg-neutral-900/95 backdrop-blur-md shadow-2xl p-4 flex flex-col overflow-y-auto"
            >
              <div className="flex items-center justify-between mb-3">
                <h3 className="text-sm font-bold tracking-wide">Verification Panel</h3>
                <button onClick={() => setShowSettings(false)} className="text-xs text-white/60 hover:text-white">Close</button>
              </div>

              <div className="text-[11px] text-white/50 mb-3">
                Mode: <span className="text-white/80 font-mono">{simulateMode ? 'SIMULATION' : (onlineHardwareReady ? 'BACKEND ONLINE' : (backendConnected ? 'NO DEVICE' : 'BACKEND OFFLINE'))}</span>
              </div>

              <div className="grid grid-cols-1 gap-2 mb-4">
                <button onClick={refreshDiagnostics} disabled={panelBusy || connectBusy} className="rounded-lg border border-white/15 bg-white/5 px-3 py-2 text-xs font-bold hover:bg-white/10 disabled:opacity-40">
                  Refresh Diagnostics
                </button>
                <div className="rounded-lg border border-white/10 bg-black/20 p-2 text-[11px]">
                  <div className="font-bold text-white/80 mb-1">Axis A</div>
                  <div className="text-white/60">Connected: {diagnostics?.axisA?.connected ? 'YES' : 'NO'}</div>
                  <div className="text-white/60">Pos: {safeNumber(diagnostics?.axisA?.status?.pos_mm, 0).toFixed(2)} mm</div>
                  <div className="text-white/60">Alarm: 0x{safeNumber(diagnostics?.axisA?.status?.alarm_code, 0).toString(16).toUpperCase().padStart(2, '0')}</div>
                </div>
                <div className="rounded-lg border border-white/10 bg-black/20 p-2 text-[11px]">
                  <div className="font-bold text-white/80 mb-1">Axis B</div>
                  <div className="text-white/60">Connected: {diagnostics?.axisB?.connected ? 'YES' : 'NO'}</div>
                  <div className="text-white/60">Pos: {safeNumber(diagnostics?.axisB?.status?.pos_mm, 0).toFixed(2)} mm</div>
                  <div className="text-white/60">Alarm: 0x{safeNumber(diagnostics?.axisB?.status?.alarm_code, 0).toString(16).toUpperCase().padStart(2, '0')}</div>
                </div>
                <div className="rounded-lg border border-white/10 bg-black/20 p-2 text-[11px]">
                  <div className="font-bold text-white/80 mb-1">Axis C</div>
                  <div className="text-white/60">Connected: {diagnostics?.axisC?.connected ? 'YES' : 'NO'}</div>
                  <div className="text-white/60">Pos: {safeNumber(diagnostics?.axisC?.status?.pos_mm, 0).toFixed(2)} mm</div>
                  <div className="text-white/60">Alarm: 0x{safeNumber(diagnostics?.axisC?.status?.alarm_code, 0).toString(16).toUpperCase().padStart(2, '0')}</div>
                </div>
                <div className="rounded-lg border border-white/10 bg-black/20 p-2 text-[11px]">
                  <div className="font-bold text-white/80 mb-1">Axis D</div>
                  <div className="text-white/60">Connected: {diagnostics?.axisD?.connected ? 'YES' : 'NO'}</div>
                  <div className="text-white/60">Pos: {safeNumber(diagnostics?.axisD?.status?.pos_mm, 0).toFixed(2)} mm</div>
                  <div className="text-white/60">Alarm: 0x{safeNumber(diagnostics?.axisD?.status?.alarm_code, 0).toString(16).toUpperCase().padStart(2, '0')}</div>
                </div>
              </div>

              <div className="rounded-xl border border-white/10 bg-black/20 p-3 mb-3">
                <div className="text-xs font-bold text-white/70 mb-2">RS485 Connection</div>
                <div className="mb-2 rounded border border-white/10 bg-black/25 px-2 py-2 text-[11px] text-white/70 space-y-1">
                  <div>{axisBinding?.A?.identity_hint || `Axis A -> ID${safeNumber(runtimeConfig?.axisA?.slave_id, 1)}`}</div>
                  <div>{axisBinding?.B?.identity_hint || `Axis B -> ID${safeNumber(runtimeConfig?.axisB?.slave_id, 2)}`}</div>
                  <div>{axisBinding?.C?.identity_hint || `Axis C -> ID${safeNumber(runtimeConfig?.axisC?.slave_id, 3)}`}</div>
                  <div>{axisBinding?.D?.identity_hint || `Axis D -> ID${safeNumber(runtimeConfig?.axisD?.slave_id, 4)}`}</div>
                </div>
                <div className="grid grid-cols-2 gap-2 mb-2">
                  <button onClick={() => runAutoConnect('panel action', true)} disabled={connectBusy || panelBusy || simulateMode || !backendConnected} className="rounded bg-sky-600 px-2 py-2 text-xs font-bold hover:bg-sky-500 disabled:opacity-40">
                    Auto Connect
                  </button>
                  <button onClick={() => loadConnectContext()} disabled={connectBusy || panelBusy || simulateMode || !backendConnected} className="rounded bg-neutral-700 px-2 py-2 text-xs font-bold hover:bg-neutral-600 disabled:opacity-40">
                    Refresh Ports
                  </button>
                </div>
                <div className="space-y-2 mb-2">
                  {AXIS_KEYS.map((axis) => (
                    <div key={`connect-${axis}`} className="grid grid-cols-12 gap-2 items-end">
                      <div className="col-span-2 text-[11px] text-white/70 font-bold">Axis {axis}</div>
                      <label className="col-span-6 text-[11px] text-white/60">
                        Port
                        <select value={connectForm?.[axis]?.port || ''} onChange={(e) => handleConnectAxisChange(axis, 'port', e.target.value)} className="mt-1 w-full rounded bg-neutral-800 border border-white/15 px-2 py-1 text-white">
                          <option value="">Select</option>
                          {availablePorts.map((row) => (
                            <option key={`${axis}-${row.port}`} value={row.port}>{row.port}</option>
                          ))}
                        </select>
                      </label>
                      <label className="col-span-4 text-[11px] text-white/60">
                        ID
                        <input type="number" min={1} max={247} value={connectForm?.[axis]?.slave_id ?? ''} onChange={(e) => handleConnectAxisChange(axis, 'slave_id', e.target.value)} className="mt-1 w-full rounded bg-neutral-800 border border-white/15 px-2 py-1 text-white" />
                      </label>
                    </div>
                  ))}
                </div>
                <button onClick={runManualConnect} disabled={connectBusy || panelBusy || simulateMode || !backendConnected} className="w-full rounded bg-indigo-600 px-2 py-2 text-xs font-bold hover:bg-indigo-500 disabled:opacity-40">
                  Manual Connect A/B/C/D
                </button>
              </div>

              <div className="rounded-xl border border-white/10 bg-black/20 p-3 mb-3">
                <div className="text-xs font-bold text-white/70 mb-1">Manual Controls Moved</div>
                <div className="text-[11px] text-white/55 leading-5">
                  Motion controls (Move/Home/Init/Disable/Stop with speed/accel/push/force) are available in the
                  `Manual` page to avoid duplicate operations.
                </div>
              </div>

              <div className="rounded-xl border border-white/10 bg-black/20 p-3">
                <div className="text-xs font-bold text-white/70 mb-2">Alarm Reset</div>
                <div className="grid grid-cols-2 gap-2 mb-2">
                  <label className="text-[11px] text-white/60 col-span-2">
                    Scope
                    <select value={resetAxis} onChange={(e) => setResetAxis(e.target.value)} className="mt-1 w-full rounded bg-neutral-800 border border-white/15 px-2 py-1 text-white">
                      <option value="ALL">ALL</option>
                      <option value="A">A</option>
                      <option value="B">B</option>
                      <option value="C">C</option>
                      <option value="D">D</option>
                    </select>
                  </label>
                </div>
                <button onClick={runAlarmReset} disabled={panelBusy} className="w-full rounded bg-orange-600 px-2 py-2 text-xs font-bold hover:bg-orange-500 disabled:opacity-40">Reset Alarm</button>
              </div>
            </motion.aside>
          )}
        </AnimatePresence>
      </main>
    </div>
  );
}

// --- ç»„ä»¶å®šä¹‰ ---

function NavButton({ active, onClick, icon, label }) {
  return (
    <button onClick={onClick} className="w-full aspect-square rounded-2xl flex flex-col items-center justify-center gap-1 relative z-10 group">
      {active && <motion.div layoutId="nav-bg" className="absolute inset-0 bg-white rounded-2xl shadow-lg shadow-white/10" transition={{ type: "spring", bounce: 0.2, duration: 0.6 }} />}
      <span className={`relative z-10 transition-colors ${active ? 'text-black' : 'text-white/40 group-hover:text-white/80'}`}>{icon}</span>
      <span className={`relative z-10 text-[9px] lg:text-[10px] font-bold transition-colors ${active ? 'text-black/70' : 'text-white/40 group-hover:text-white/80'}`}>{label}</span>
    </button>
  )
}

function FlowStepCard({ step, onDelete, onChange, disabled, runtimeConfig, observedStrokeMaxMm }) {
  const isDelay = step.type === 'DELAY';
  const color = isDelay ? COLORS.accent : (step.type.includes('A') ? COLORS.primary : COLORS.secondary);
  const axisLabel = String(step.type || '').split('_')[1] || 'A';
  const configuredMax = getAxisStrokeLimit(runtimeConfig || DEFAULT_ENGINE_CONFIG, axisLabel);
  const observedMax = safeNumber(observedStrokeMaxMm?.[axisLabel], NaN);
  const maxPos = Math.max(
    1,
    configuredMax,
    Number.isFinite(observedMax) ? observedMax : configuredMax,
  );
  
  return (
    <motion.div 
      layout
      className={`bg-neutral-800/50 border border-white/5 rounded-xl p-2.5 lg:p-3 flex items-center gap-3 lg:gap-4 group transition-colors ${disabled ? 'opacity-80' : 'hover:border-white/10 cursor-grab active:cursor-grabbing'}`}
    >
      <div className="text-white/20"><MoveVertical size={16}/></div>
      <div className="w-7 h-7 lg:w-8 lg:h-8 rounded-lg flex items-center justify-center font-bold text-xs shadow-inner" 
           style={{ backgroundColor: `${color}20`, color: color }}>
        {isDelay ? <Clock size={14} className="lg:w-4 lg:h-4"/> : axisLabel}
      </div>
      <div className="flex-1 grid grid-cols-4 gap-2 lg:gap-4">
         <div className="flex flex-col justify-center">
            <span className="text-[9px] lg:text-[10px] font-bold text-white/30 uppercase">{step.type}</span>
         </div>
         {isDelay ? (
           <EditInput disabled={disabled} label="Time (s)" value={step.time} onChange={v => onChange({ time: safeNumber(v, step.time ?? 0) })} />
         ) : (
           <>
             <div className="flex flex-col gap-0.5 lg:gap-1">
               <label className="text-[8px] lg:text-[9px] text-white/30 font-bold uppercase">Pos (mm)</label>
               <div className="flex gap-1">
                 <input
                   disabled={disabled}
                   type="number"
                   value={step.pos}
                   onChange={(e) => onChange({ pos: safeNumber(e.target.value, step.pos ?? 0) })}
                   className={`flex-1 bg-black/20 border border-white/10 rounded px-1.5 py-0.5 lg:px-2 lg:py-1 text-[10px] lg:text-xs font-mono text-white focus:outline-none transition-colors ${disabled ? 'text-white/50' : 'focus:border-blue-500'}`}
                 />
                 <button
                   disabled={disabled}
                   onClick={() => onChange({ pos: maxPos })}
                   className={`px-1.5 lg:px-2 rounded text-[10px] font-bold border ${disabled ? 'opacity-50 cursor-not-allowed border-white/10 text-white/30' : 'border-sky-500/40 text-sky-300 hover:bg-sky-500/15'}`}
                   title={`Fill housing max ${maxPos.toFixed(2)}mm`}
                 >
                   MAX
                 </button>
               </div>
             </div>
             <EditInput disabled={disabled} label="Speed (%)" value={step.speed} onChange={v => onChange({ speed: safeNumber(v, step.speed ?? 1) })} />
             <EditInput disabled={disabled} label="Force (%)" value={step.force} onChange={v => onChange({ force: safeNumber(v, step.force ?? 0) })} />
           </>
         )}
      </div>
      <button disabled={disabled} onClick={onDelete} className={`p-2 text-white/20 rounded-lg transition-colors ${disabled ? 'cursor-not-allowed' : 'hover:text-red-500 hover:bg-red-500/10'}`}>
         <Trash2 size={14} className="lg:w-4 lg:h-4"/>
      </button>
    </motion.div>
  )
}

function EditInput({ label, value, onChange, disabled }) {
  return (
    <div className="flex flex-col gap-0.5 lg:gap-1">
       <label className="text-[8px] lg:text-[9px] text-white/30 font-bold uppercase">{label}</label>
       <input 
         disabled={disabled}
         type="number" 
         value={value} 
         onChange={(e) => onChange(e.target.value)}
         className={`bg-black/20 border border-white/10 rounded px-1.5 py-0.5 lg:px-2 lg:py-1 text-[10px] lg:text-xs font-mono text-white focus:outline-none transition-colors ${disabled ? 'text-white/50' : 'focus:border-blue-500'}`}
       />
    </div>
  )
}

function AddStepButton({ label, color, onClick }) {
  const bg = color === 'blue' ? 'bg-blue-600' : color === 'green' ? 'bg-green-600' : 'bg-orange-600';
  return (
    <button onClick={onClick} className={`w-full py-2.5 lg:py-3 ${bg} rounded-xl font-bold text-xs lg:text-sm flex items-center justify-center gap-2 hover:brightness-110 active:scale-98 transition-all`}>
       <Plus size={14} className="lg:w-4 lg:h-4"/> {label}
    </button>
  )
}

function EditorToolButton({ icon, label, onClick, disabled }) {
  return (
    <button disabled={disabled} onClick={onClick} className={`flex items-center gap-1.5 px-2.5 py-1.5 bg-white/5 border border-white/5 rounded-lg text-xs font-bold transition-colors ${disabled ? 'opacity-50 cursor-not-allowed' : 'hover:bg-white/10'}`}>
       {icon} {label}
    </button>
  )
}

function AxisControlPanel({
  axis,
  color,
  pos,
  config,
  runtimeConfig,
  busy,
  axisState,
  onChange,
  onDisable,
  onHome,
  onInit,
  onStop,
  onMove,
}) {
  const strokeMax = getAxisStrokeLimit(runtimeConfig, axis);
  const row = config || {};
  const state = axisState || { label: 'SIM', isSimulatedAxis: true, isOnlineAxis: false, isOfflineAxis: false };
  const disableActions = busy || state.isSimulatedAxis || state.isOfflineAxis;
  return (
    <div className="bg-neutral-900/40 border border-white/10 rounded-3xl p-5 lg:p-6 backdrop-blur-sm relative overflow-hidden shadow-[0_8px_28px_-16px_rgba(0,0,0,0.9)]">
      <div className="absolute top-0 right-0 p-24 bg-gradient-to-br from-white/10 to-transparent rounded-full blur-3xl -translate-y-1/2 translate-x-1/2 pointer-events-none" />
      <div className="flex items-center justify-between mb-4">
        <div className="flex items-center gap-3">
          <span className="w-2.5 h-2.5 rounded-full" style={{ backgroundColor: color }} />
          <h3 className="text-base lg:text-lg font-bold tracking-wide">Cylinder {axis}</h3>
        </div>
        <div className="flex items-center gap-2">
          <span className={`text-[10px] px-2 py-1 rounded-full border font-bold tracking-wide ${state.isOnlineAxis ? 'border-emerald-500/35 text-emerald-300 bg-emerald-500/10' : 'border-amber-500/35 text-amber-300 bg-amber-500/10'}`}>
            {state.label}
          </span>
          <div className="font-mono text-lg lg:text-xl font-bold">
            {safeNumber(pos, 0).toFixed(1)} <span className="text-xs text-white/40">mm</span>
          </div>
        </div>
      </div>

      <div className="grid grid-cols-2 gap-2.5 mb-3">
        <label className="text-[11px] text-white/60">
          Target Pos (mm)
          <input
            type="number"
            min={0}
            max={strokeMax}
            value={safeNumber(row.pos, 0)}
            onChange={(e) => onChange('pos', e.target.value)}
            className="mt-1 w-full rounded-lg bg-black/35 border border-white/15 px-2 py-1.5 text-white"
          />
        </label>
        <label className="text-[11px] text-white/60">
          Speed (%)
          <input
            type="number"
            min={0}
            max={100}
            value={safeNumber(row.speed, 50)}
            onChange={(e) => onChange('speed', e.target.value)}
            className="mt-1 w-full rounded-lg bg-black/35 border border-white/15 px-2 py-1.5 text-white"
          />
        </label>
        <label className="text-[11px] text-white/60">
          Accel (%)
          <input
            type="number"
            min={0}
            max={100}
            value={safeNumber(row.accel, 50)}
            onChange={(e) => onChange('accel', e.target.value)}
            className="mt-1 w-full rounded-lg bg-black/35 border border-white/15 px-2 py-1.5 text-white"
          />
        </label>
        <label className="text-[11px] text-white/60">
          Push Stroke (mm)
          <input
            type="number"
            min={0}
            max={strokeMax}
            value={safeNumber(row.push_stroke, 0)}
            onChange={(e) => onChange('push_stroke', e.target.value)}
            className="mt-1 w-full rounded-lg bg-black/35 border border-white/15 px-2 py-1.5 text-white"
          />
        </label>
        <label className="text-[11px] text-white/60 col-span-2">
          Force (%)
          <input
            type="number"
            min={0}
            max={100}
            value={safeNumber(row.force, 50)}
            onChange={(e) => onChange('force', e.target.value)}
            className="mt-1 w-full rounded-lg bg-black/35 border border-white/15 px-2 py-1.5 text-white"
          />
        </label>
      </div>

      <div className="grid grid-cols-2 gap-2">
        <button onClick={onDisable} disabled={disableActions} className="rounded-lg bg-neutral-700 px-2 py-2 text-xs font-bold hover:bg-neutral-600 disabled:opacity-40">Disable</button>
        <button onClick={onHome} disabled={disableActions} className="rounded-lg bg-emerald-700 px-2 py-2 text-xs font-bold hover:bg-emerald-600 disabled:opacity-40">Home</button>
        <button onClick={onInit} disabled={disableActions} className="rounded-lg bg-sky-700 px-2 py-2 text-xs font-bold hover:bg-sky-600 disabled:opacity-40">Init Stroke</button>
        <button onClick={onStop} disabled={disableActions} className="rounded-lg bg-red-700 px-2 py-2 text-xs font-bold hover:bg-red-600 disabled:opacity-40">Stop</button>
        <button onClick={onMove} disabled={disableActions} className="col-span-2 rounded-lg bg-blue-600 px-2 py-2 text-xs font-bold hover:bg-blue-500 disabled:opacity-40">Move</button>
      </div>
      {state.isSimulatedAxis && (
        <div className="mt-3 text-[11px] text-amber-300/80">
          Axis {axis} is in simulation mode. Connect this axis to enable manual actions.
        </div>
      )}
      {state.isOfflineAxis && (
        <div className="mt-3 text-[11px] text-amber-300/80">
          Axis {axis} is offline. Please reconnect this axis (COM/ID) before manual actions.
        </div>
      )}
    </div>
  );
}

function Cylinder3D({ label, color, pos, active, compact }) {
  const height = useSpring(0, { stiffness: 60, damping: 15 });
  useEffect(() => {
    height.set(pos);
  }, [pos, height]);
  // Range 0-30mm mapped to 0-95%
  const hDisplay = useTransform(height, [0, 30], ["0%", "95%"]);
  return (
    <div className="flex flex-col items-center gap-2 lg:gap-3">
       <div className={`relative ${compact ? 'w-12 h-36 lg:w-14 lg:h-48' : 'w-14 h-40 lg:w-16 lg:h-56'} bg-neutral-900/50 rounded-full border border-white/10 flex items-end justify-center p-1.5 shadow-inner transition-all duration-300`}>
          <motion.div 
            className="w-full rounded-full relative z-10" 
            style={{ 
              height: hDisplay,
              backgroundColor: color, 
              boxShadow: `0 0 15px -2px ${color}50`
            }}
          >
             <div className="absolute top-1 left-1 right-1 h-1 bg-white/40 rounded-full" />
             {active && (
                <motion.div 
                 className="absolute inset-0 bg-white/30 rounded-full" 
                 animate={{ opacity: [0, 0.5, 0] }} 
                 transition={{ repeat: Infinity, duration: 1.2 }} 
               />
             )}
          </motion.div>
       </div>
       <div className="text-[9px] lg:text-[10px] font-bold text-white/40 tracking-widest">{label}</div>
    </div>
  )
}

function RealTimeLineChart({ dataA, dataB, colorA, colorB }) {
  const getPath = (data) => {
    if (!data.length) return "";
    const max = 150; 
    const width = 100; 
    const stepX = width / (data.length - 1);
    let d = `M 0 ${100 - (data[0] / max) * 100}`;
    for (let i = 1; i < data.length; i++) {
      const x = i * stepX;
      const y = 100 - (data[i] / max) * 100;
      d += ` L ${x} ${y}`;
    }
    return d;
  };

  return (
    <svg className="w-full h-full" preserveAspectRatio="none" viewBox="0 0 100 100">
       <line x1="0" y1="25" x2="100" y2="25" stroke="white" strokeOpacity="0.05" strokeWidth="0.5" vectorEffect="non-scaling-stroke" />
       <line x1="0" y1="50" x2="100" y2="50" stroke="white" strokeOpacity="0.05" strokeWidth="0.5" vectorEffect="non-scaling-stroke" />
       <line x1="0" y1="75" x2="100" y2="75" stroke="white" strokeOpacity="0.05" strokeWidth="0.5" vectorEffect="non-scaling-stroke" />
       <path d={getPath(dataA)} fill="none" stroke={colorA} strokeWidth="2" vectorEffect="non-scaling-stroke" />
       <path d={getPath(dataB)} fill="none" stroke={colorB} strokeWidth="2" vectorEffect="non-scaling-stroke" strokeDasharray="4 2" />
    </svg>
  )
}

function CompactStatusCard({ label, pos, force, color }) {
  const circumference = 2 * Math.PI * 18;
  const offset = circumference - (force / 100) * circumference;
  return (
    <div className="bg-neutral-900/40 border border-white/5 rounded-2xl p-3 lg:p-4 flex items-center justify-between backdrop-blur-sm relative overflow-hidden group hover:bg-neutral-900/60 transition-colors shrink-0">
       <div className="absolute left-0 top-0 bottom-0 w-1" style={{ backgroundColor: color, opacity: 0.5 }} />
       <div className="flex items-center gap-2 lg:gap-3">
          <div className="relative w-10 h-10 lg:w-12 lg:h-12">
            <svg className="w-full h-full -rotate-90" viewBox="0 0 50 50">
               <circle cx="25" cy="25" r="18" fill="none" stroke="white" strokeOpacity="0.1" strokeWidth="4" />
               <motion.circle 
                 cx="25" cy="25" r="18" fill="none" stroke={color} strokeWidth="4" strokeLinecap="round"
                 strokeDasharray={circumference}
                 animate={{ strokeDashoffset: offset }}
                 transition={{ type: "spring", stiffness: 60, damping: 20 }}
               />
            </svg>
            <div className="absolute inset-0 flex items-center justify-center">
               <span className="text-[9px] lg:text-[10px] font-bold text-white/80">{force.toFixed(0)}</span>
            </div>
          </div>
          <div className="flex flex-col">
             <span className="text-[9px] lg:text-[10px] font-bold text-white/40 uppercase">{label}</span>
             <span className="text-[9px] lg:text-[10px] text-white/30">Output Load</span>
          </div>
       </div>
       <div className="text-right">
          <div className="text-[9px] lg:text-[10px] font-bold text-white/30 uppercase mb-0.5">POS (mm)</div>
          <div className="font-mono text-xl lg:text-2xl font-bold tracking-tighter" style={{ color: color }}>
             {pos?.toFixed(1)}
          </div>
       </div>
    </div>
  )
}


