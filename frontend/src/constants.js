export const COLORS = {
  bg: '#09090b',
  panelBg: 'rgba(24, 24, 27, 0.4)',
  primary: '#3b82f6',
  secondary: '#22c55e',
  accent: '#f97316',
  danger: '#ef4444',
  text: '#FFFFFF',
  border: 'rgba(255, 255, 255, 0.08)'
};

export const INITIAL_SEQUENCE = [
  { id: '1', type: "MOVE_A", pos: 30.0, speed: 50.0, force: 100.0 },
  { id: '2', type: "DELAY", time: 1.0 },
  { id: '3', type: "MOVE_A", pos: 0.0, speed: 50.0, force: 100.0 },
  { id: '4', type: "MOVE_B", pos: 30.0, speed: 50.0, force: 100.0 },
  { id: '5', type: "DELAY", time: 1.0 },
  { id: '6', type: "MOVE_B", pos: 0.0, speed: 50.0, force: 100.0 },
];

export const SIMULATION_TICK_MS = 50;
export const MAX_LOGS = 120;
export const LOCKED_STATES = new Set(['RUNNING', 'PAUSED', 'HOMING']);
export const STARTABLE_STATES = new Set(['IDLE', 'STOPPED', 'FINISHED', 'ERROR']);
export const AXIS_KEYS = ['A', 'B', 'C', 'D'];
export const DEFAULT_CYCLE_TOTAL = 200;
export const MAX_SAFETY_LIMIT_MA = 200000;
export const FLOW_AUTOSAVE_KEY_PREFIX = 'tube_flow:autosave:v3';
export const APP_TITLE = 'mEES Tubing Lifetime Test Tool rev1.0';

export const DEFAULT_ENGINE_CONFIG = {
  simulation_mode: true,
  axisA: { port: 'COM3', slave_id: 1, home_direction: 0, home_timeout_s: 20, stroke_max_mm: 30, housing_max_mm: 30, max_speed_mm_s: 300, accel_pct: 50, axis_mode: 'auto' },
  axisB: { port: 'COM4', slave_id: 2, home_direction: 0, home_timeout_s: 20, stroke_max_mm: 30, housing_max_mm: 30, max_speed_mm_s: 300, accel_pct: 50, axis_mode: 'auto' },
  axisC: { port: 'COM5', slave_id: 3, home_direction: 0, home_timeout_s: 20, stroke_max_mm: 30, housing_max_mm: 30, max_speed_mm_s: 300, accel_pct: 50, axis_mode: 'auto' },
  axisD: { port: 'COM6', slave_id: 4, home_direction: 0, home_timeout_s: 20, stroke_max_mm: 30, housing_max_mm: 30, max_speed_mm_s: 300, accel_pct: 50, axis_mode: 'auto' },
};

export const DEFAULT_SAFETY_LIMITS = {
  axisA: 20000,
  axisB: 20000,
  axisC: 20000,
  axisD: 20000,
};

export const GROUP_AXIS_TYPES = {
  g1: ['MOVE_A', 'MOVE_B'],
  g2: ['MOVE_C', 'MOVE_D'],
};

export const GROUP_TO_AXES = {
  g1: ['A', 'B'],
  g2: ['C', 'D'],
};
