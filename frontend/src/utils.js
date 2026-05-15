export const safeNumber = (value, fallback = 0) => {
  const n = Number(value);
  return Number.isFinite(n) ? n : fallback;
};

export const getAxisStrokeLimit = (config, axisLabel) => {
  const axisKey = `axis${String(axisLabel || '').toUpperCase()}`;
  const housing = safeNumber(config?.[axisKey]?.housing_max_mm, NaN);
  const legacy = safeNumber(config?.[axisKey]?.stroke_max_mm, 30);
  const maxMm = Number.isFinite(housing) ? housing : legacy;
  return Math.max(1, maxMm);
};

export const isMoveStep = (stepType) =>
  stepType === 'MOVE_A' || stepType === 'MOVE_B' || stepType === 'MOVE_C' || stepType === 'MOVE_D';

export const normalizeStepTypeForGroup = (stepType, group) => {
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

export const cloneSequenceForGroup = (sequence, group) => (
  Array.isArray(sequence)
    ? sequence.map((step, index) => ({
      ...step,
      id: step?.id ?? `${group}-${index}-${Date.now()}`,
      type: normalizeStepTypeForGroup(step?.type, group),
    }))
    : []
);

export const normalizeRunState = (state) => {
  const text = String(state || 'IDLE').trim().toUpperCase();
  return text || 'IDLE';
};

export const sanitizeFileName = (name, fallback = 'run_result') => {
  const trimmed = String(name || '').trim();
  const cleaned = trimmed.replace(/[\\/:*?"<>|]+/g, '_');
  return cleaned || fallback;
};

export const buildSequenceStorageKey = (name, group = 'g1') => {
  const normalized = String(name || 'sequence_01').trim() || 'sequence_01';
  const normalizedGroup = String(group || 'g1').toLowerCase() === 'g2' ? 'g2' : 'g1';
  return `tube_sequence:${normalizedGroup}:${normalized}`;
};

export const buildLastSequenceStorageKey = (group = 'g1') => {
  const normalizedGroup = String(group || 'g1').toLowerCase() === 'g2' ? 'g2' : 'g1';
  return `tube_sequence:last_name:${normalizedGroup}`;
};

export const buildFlowAutosaveKey = (group = 'g1') => {
  const FLOW_AUTOSAVE_KEY_PREFIX = 'tube_flow:autosave:v3';
  const normalizedGroup = String(group || 'g1').toLowerCase() === 'g2' ? 'g2' : 'g1';
  return `${FLOW_AUTOSAVE_KEY_PREFIX}:${normalizedGroup}`;
};

export const buildConnectFormFromConfig = (config) => {
  const DEFAULT_ENGINE_CONFIG = {
    axisA: { port: 'COM3', slave_id: 1 },
    axisB: { port: 'COM4', slave_id: 2 },
    axisC: { port: 'COM5', slave_id: 3 },
    axisD: { port: 'COM6', slave_id: 4 },
  };
  const cfg = config || DEFAULT_ENGINE_CONFIG;
  return {
    A: { port: cfg?.axisA?.port || 'COM3', slave_id: safeNumber(cfg?.axisA?.slave_id, 1) },
    B: { port: cfg?.axisB?.port || 'COM4', slave_id: safeNumber(cfg?.axisB?.slave_id, 2) },
    C: { port: cfg?.axisC?.port || 'COM5', slave_id: safeNumber(cfg?.axisC?.slave_id, 3) },
    D: { port: cfg?.axisD?.port || 'COM6', slave_id: safeNumber(cfg?.axisD?.slave_id, 4) },
  };
};

export const validateSequence = (sequence, totalCycles, runtimeConfig) => {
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

  return errors;
};
