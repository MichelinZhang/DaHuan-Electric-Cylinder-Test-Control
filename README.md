# Tube Lifetime Tester

Web-based controller for dual MCEA electric cylinders (A/B) with a React frontend and a FastAPI backend.

## Architecture

- Frontend: React + Vite. Sends control requests and renders runtime state from WebSocket packets.
- Backend: FastAPI. Validates requests, manages state machine, and runs the Modbus driver layer.
- Driver/Engine:
  - `backend/driver.py`: MCEA Modbus register read/write, homing, enable/disable, alarm reset.
  - `backend/engine.py`: `HOMING -> RUNNING -> PAUSED/STOPPED/FINISHED/ERROR` state machine.

## Safety Boundaries (MCEA-3G 30mm)

- Position: `0..30 mm`
- Speed: `1..100 %`
- Force: `1..100 %`
- Delay: `0..600 s`
- Cycles: `1..100000`
- Startup enforces homing before movement.

## Runtime APIs

### REST

- `POST /api/start`
  - Body: `{ sequence: StepItem[], cycles: int }`
  - `StepItem.type` in `MOVE_A | MOVE_B | DELAY`
  - `MOVE_*` requires `pos/speed/force`
  - `DELAY` requires `time`
- `POST /api/pause`
- `POST /api/resume`
- `POST /api/stop`
- `GET /api/config`
- `POST /api/config`
  - Body: `{ simulation_mode, axisA{port,slave_id,home_direction,home_timeout_s}, axisB{...} }`

### WebSocket

- Endpoint: `/ws`
- Message shape: `{ type, payload }`
- Types: `status`, `telemetry`, `progress`, `step_update`, `alarm`, `log`, `config`

## Modbus Registers Used

- Write/control:
  - `0x1600` target position (`0.01 mm`)
  - `0x0104` speed (`%`)
  - `0x1604` force (`%`)
  - `0x1605` control word (`Bit0 locate`, `Bit1 home`, `Bit4 reset`, `Bit5 enable`)
  - `0x0301` home direction
  - `0x0100` base home trigger
- Read/status:
  - `0x0200` homing state (`2 in-progress`, `1 done`)
  - `0x160C` position feedback (`0.01 mm`)
  - `0x160E` speed feedback (`0.01 mm/s`)
  - `0x160D` current (`mA`)
  - `0x160F` alarm code
  - `0x1611` status word (`Bit5 reached`, `Bit6 homed`, `Bit8 moving`, `Bit9 alarm`, `Bit10 enabled`, `Bit15 estop`)

## Local Development

1. Backend dependencies:
   - `pip install -r backend/requirements.txt`
2. Frontend dependencies:
   - `cd frontend && npm install`
3. Run backend:
   - `python backend/main.py`
4. Run frontend:
   - `npm --prefix frontend run dev`

Or use `start_project.bat`.

## Quality Checks

- Backend syntax check:
  - `python -m py_compile backend/main.py backend/engine.py backend/driver.py`
- Frontend lint:
  - `npm --prefix frontend run lint`
- Frontend build:
  - `npm --prefix frontend run build`
