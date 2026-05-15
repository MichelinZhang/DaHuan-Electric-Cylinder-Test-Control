import asyncio
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Literal, Optional, Union

import uvicorn
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from driver import enumerate_serial_ports
from engine import ACTIVE_STATES, DualGroupEngine

MAX_SAFETY_LIMIT_MA = 200000.0

engine: Optional[DualGroupEngine] = None
runtime_config = None
connect_lock = asyncio.Lock()


@asynccontextmanager
async def lifespan(app: FastAPI):
    global engine, runtime_config

    app.state.loop = asyncio.get_running_loop()

    runtime_config = EngineConfig()
    engine = DualGroupEngine(
        broadcast_func=sync_broadcast,
        config=runtime_config.model_dump(),
    )

    try:
        auto_result = await asyncio.to_thread(
            engine.auto_connect,
            1,
            8,
            runtime_config.model_dump(),
        )
    except Exception as exc:
        auto_result = {"connected": False, "config": runtime_config.model_dump(), "logs": [f"Startup auto-connect exception: {exc}"]}

    for line in auto_result.get("logs", []):
        sync_broadcast("log", f"[AUTO_CONNECT] {line}")

    if auto_result.get("connected"):
        try:
            runtime_config = EngineConfig.model_validate(auto_result["config"])
            _broadcast_config()
        except Exception as exc:
            sync_broadcast("log", f"[AUTO_CONNECT] Config apply skipped due to validation error: {exc}")

    yield

    if engine is not None:
        engine.shutdown()


app = FastAPI(lifespan=lifespan)


class ConnectionManager:
    def __init__(self) -> None:
        self.active_connections: List[WebSocket] = []

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self.active_connections.append(websocket)

    def disconnect(self, websocket: WebSocket) -> None:
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)

    async def broadcast_json(self, type_: str, payload: object) -> None:
        message = {"type": type_, "payload": payload}
        to_remove: List[WebSocket] = []
        for connection in self.active_connections:
            try:
                await connection.send_json(message)
            except Exception:
                to_remove.append(connection)

        for conn in to_remove:
            self.disconnect(conn)


manager = ConnectionManager()


def sync_broadcast(type_: str, payload: object) -> None:
    loop = getattr(app.state, "loop", None)
    if loop and loop.is_running():
        asyncio.run_coroutine_threadsafe(manager.broadcast_json(type_, payload), loop)


def _broadcast_config() -> None:
    if runtime_config is not None:
        sync_broadcast("config", runtime_config.model_dump())


def _groups_active() -> bool:
    if engine is None:
        return False
    try:
        snapshots = engine.get_groups_snapshot()
        return any(row.get("state") in ACTIVE_STATES for row in snapshots.values())
    except Exception:
        return False


def _build_axis_binding(config_obj: "EngineConfig", axis_status: Optional[dict] = None) -> dict:
    axis_status = axis_status or {}
    payload: dict[str, dict] = {}
    for axis in ("A", "B", "C", "D"):
        cfg = getattr(config_obj, f"axis{axis}")
        status_row = axis_status.get(axis, {})
        connected = status_row.get("connected")
        if connected is None:
            connected = str(cfg.axis_mode).lower() == "hardware"
        payload[axis] = {
            "axis": axis,
            "group": "g1" if axis in {"A", "B"} else "g2",
            "port": cfg.port,
            "slave_id": int(cfg.slave_id),
            "axis_mode": cfg.axis_mode,
            "connected": bool(connected),
            "identity_hint": f"Axis {axis} -> ID{int(cfg.slave_id)}",
        }
    return payload


def _build_safety_limits_payload(req: "RunRequest") -> dict:
    if req.safety_limits is None:
        return {}
    raw = req.safety_limits.model_dump()
    payload: dict[str, float] = {}
    for key, value in raw.items():
        if value is None:
            continue
        val = float(value)
        if val <= 0:
            continue
        payload[str(key)] = val
    return payload


def _validate_sequence_positions(sequence: List["StepItem"], config: "EngineConfig", group: str = "g1") -> Optional[str]:
    axis_limits = {
        "MOVE_A": config.axisA.housing_max_mm,
        "MOVE_B": config.axisB.housing_max_mm,
        "MOVE_C": config.axisC.housing_max_mm,
        "MOVE_D": config.axisD.housing_max_mm,
    }
    for idx, step in enumerate(sequence):
        step_type = step.type
        if step_type in axis_limits and step.pos is not None:
            limit = axis_limits[step_type]
            if step.pos > limit:
                return (
                    f"Step {idx + 1} ({step_type}): position {step.pos:.2f}mm "
                    f"exceeds axis limit {limit:.2f}mm."
                )
    return None


class AxisConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    port: str = Field(default="COM3", min_length=3, max_length=64)
    slave_id: int = Field(default=1, ge=1, le=247)
    home_direction: int = Field(default=0, ge=0, le=1)
    home_timeout_s: float = Field(default=20.0, ge=0.5, le=120.0)
    stroke_max_mm: float = Field(default=30.0, ge=1.0, le=1000.0)
    housing_max_mm: float = Field(default=30.0, ge=1.0, le=1000.0)
    max_speed_mm_s: float = Field(default=300.0, ge=1.0, le=1000.0)
    accel_pct: float = Field(default=50.0, ge=0.0, le=100.0)
    axis_mode: Literal["auto", "hardware", "simulation"] = "auto"

    @model_validator(mode="after")
    def sync_housing_and_stroke(self):
        fields_set = set(getattr(self, "model_fields_set", set()))
        if "housing_max_mm" in fields_set:
            value = float(self.housing_max_mm)
        elif "stroke_max_mm" in fields_set:
            value = float(self.stroke_max_mm)
        else:
            value = float(self.housing_max_mm)
        self.housing_max_mm = value
        self.stroke_max_mm = value
        return self


class EngineConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    simulation_mode: bool = True
    axisA: AxisConfig = Field(default_factory=lambda: AxisConfig(port="COM3", slave_id=1))
    axisB: AxisConfig = Field(default_factory=lambda: AxisConfig(port="COM4", slave_id=2))
    axisC: AxisConfig = Field(default_factory=lambda: AxisConfig(port="COM5", slave_id=3))
    axisD: AxisConfig = Field(default_factory=lambda: AxisConfig(port="COM6", slave_id=4))


class ConnectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["auto", "manual"] = "auto"
    axisA: Optional[AxisConfig] = None
    axisB: Optional[AxisConfig] = None
    axisC: Optional[AxisConfig] = None
    axisD: Optional[AxisConfig] = None
    slave_scan_start: int = Field(default=1, ge=1, le=247)
    slave_scan_end: int = Field(default=8, ge=1, le=247)

    @model_validator(mode="after")
    def validate_connect_request(self):
        if self.slave_scan_start > self.slave_scan_end:
            raise ValueError("slave_scan_start must be <= slave_scan_end.")
        if self.mode == "manual":
            if any(item is None for item in (self.axisA, self.axisB, self.axisC, self.axisD)):
                raise ValueError("Manual mode requires axisA/axisB/axisC/axisD.")
            seen: dict[tuple[str, int], str] = {}
            for axis_label, axis_cfg in {
                "A": self.axisA,
                "B": self.axisB,
                "C": self.axisC,
                "D": self.axisD,
            }.items():
                key = (str(axis_cfg.port).strip().upper(), int(axis_cfg.slave_id))
                if key in seen:
                    other = seen[key]
                    raise ValueError(
                        f"Manual connect conflict: axis {axis_label} duplicates axis {other} on {key[0]}/ID{key[1]}."
                    )
                seen[key] = axis_label
        return self


class StepItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: Optional[Union[int, str]] = None
    type: Literal["MOVE_A", "MOVE_B", "MOVE_C", "MOVE_D", "DELAY"]
    pos: Optional[float] = None
    speed: Optional[float] = None
    force: Optional[float] = None
    time: Optional[float] = None

    @model_validator(mode="after")
    def validate_by_type(self):
        if self.type in {"MOVE_A", "MOVE_B", "MOVE_C", "MOVE_D"}:
            if self.pos is None or self.speed is None or self.force is None:
                raise ValueError("MOVE_* steps require pos/speed/force.")
            if not 0 <= self.pos <= 1000:
                raise ValueError("Position must be within 0..1000 mm.")
            if not 0 <= self.speed <= 100:
                raise ValueError("Speed percent must be within 0..100.")
            if not 0 <= self.force <= 100:
                raise ValueError("Force percent must be within 0..100.")

        if self.type == "DELAY":
            if self.time is None:
                raise ValueError("DELAY step requires time.")
            if not 0 <= self.time <= 600:
                raise ValueError("Delay must be within 0..600 s.")

        return self


class SafetyLimits(BaseModel):
    model_config = ConfigDict(extra="forbid")

    axisA: Optional[float] = Field(default=None, ge=0.0, le=MAX_SAFETY_LIMIT_MA)
    axisB: Optional[float] = Field(default=None, ge=0.0, le=MAX_SAFETY_LIMIT_MA)
    axisC: Optional[float] = Field(default=None, ge=0.0, le=MAX_SAFETY_LIMIT_MA)
    axisD: Optional[float] = Field(default=None, ge=0.0, le=MAX_SAFETY_LIMIT_MA)


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sequence: List[StepItem] = Field(min_length=1)
    cycles: int = Field(ge=1, le=100000)
    safety_limits: Optional[SafetyLimits] = None
    run_snapshot: Optional[Dict[str, Any]] = None
    auto_home: bool = False


class ManualMoveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    axis: Literal["A", "B", "C", "D"]
    pos: float = Field(ge=0, le=1000)
    speed: float = Field(ge=0, le=100)
    force: float = Field(ge=0, le=100)
    accel_pct: Optional[float] = Field(default=None, ge=0, le=100)
    push_stroke_mm: float = Field(default=0.0, ge=0, le=1000)


class ManualHomeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    axis: Literal["A", "B", "C", "D"]
    direction: Optional[int] = Field(default=None, ge=0, le=1)


class AlarmResetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    axis: Literal["A", "B", "C", "D", "ALL"] = "ALL"


class ManualAxisRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    axis: Literal["A", "B", "C", "D", "ALL"] = "ALL"


class GroupView(BaseModel):
    group: Literal["g1", "g2"]
    axes: List[Literal["A", "B", "C", "D"]]




app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket) -> None:
    await manager.connect(websocket)
    try:
        if engine is not None:
            groups_snapshot = engine.get_groups_snapshot()
            for group_key, snapshot in groups_snapshot.items():
                await websocket.send_json(
                    {
                        "type": "group_status",
                        "payload": {
                            "group": group_key,
                            "state": snapshot["state"],
                            "reason": snapshot["reason"],
                            "progress": snapshot["progress"],
                            "step_idx": snapshot["step_idx"],
                        },
                    }
                )
            g1_snapshot = groups_snapshot.get("g1", {})
            await websocket.send_json(
                {
                    "type": "status",
                    "payload": {
                        "state": g1_snapshot.get("state", "IDLE"),
                        "reason": g1_snapshot.get("reason"),
                        "progress": g1_snapshot.get("progress", {"current": 0, "total": 0}),
                        "step_idx": g1_snapshot.get("step_idx", -1),
                    },
                }
            )
            await websocket.send_json({"type": "groups_status", "payload": groups_snapshot})
            await websocket.send_json({"type": "telemetry_all", "payload": engine.get_telemetry_snapshot()})
        if runtime_config is not None:
            await websocket.send_json({"type": "config", "payload": runtime_config.model_dump()})

        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(websocket)
    except Exception:
        manager.disconnect(websocket)

@app.get("/api/config")
async def get_config() -> dict:
    if runtime_config is None:
        raise HTTPException(status_code=503, detail="Engine config not ready")
    return {"status": "ok", "config": runtime_config.model_dump()}


@app.post("/api/config")
async def update_config(req: EngineConfig) -> dict:
    global runtime_config

    if engine is None:
        raise HTTPException(status_code=503, detail="Engine not ready")

    if _groups_active():
        raise HTTPException(status_code=409, detail="Cannot update config while group is active")

    try:
        await asyncio.to_thread(engine.apply_config, req.model_dump())
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    runtime_config = req
    _broadcast_config()
    return {"status": "ok"}


@app.get("/api/ports")
async def get_ports() -> dict:
    return {"status": "ok", "ports": enumerate_serial_ports()}


@app.post("/api/connect")
async def connect_device(req: ConnectRequest) -> dict:
    global runtime_config

    if engine is None:
        raise HTTPException(status_code=503, detail="Engine not ready")

    if _groups_active():
        raise HTTPException(status_code=409, detail="Cannot connect while group is active")

    if connect_lock.locked():
        raise HTTPException(status_code=409, detail="Connection is already in progress")

    async with connect_lock:
        if req.mode == "auto":
            preferred = runtime_config.model_dump() if runtime_config is not None else EngineConfig().model_dump()
            preferred["axisA"]["slave_id"] = 1
            preferred["axisB"]["slave_id"] = 2
            try:
                result = await asyncio.to_thread(
                    engine.auto_connect,
                    req.slave_scan_start,
                    req.slave_scan_end,
                    preferred,
                )
            except Exception as exc:
                result = {
                    "connected": False,
                    "config": preferred,
                    "logs": [f"Auto-connect exception: {exc}"],
                    "mode": "none",
                    "axis_status": {},
                }
            if result.get("connected"):
                try:
                    runtime_config = EngineConfig.model_validate(result["config"])
                    _broadcast_config()
                except Exception as exc:
                    result = {
                        **result,
                        "connected": False,
                        "logs": [*(result.get("logs", [])), f"Auto-connect config validation failed: {exc}"],
                    }
            axis_status = result.get("axis_status", {}) if isinstance(result, dict) else {}
            return {
                "status": "ok",
                **result,
                "axis_binding": _build_axis_binding(runtime_config, axis_status) if runtime_config is not None else {},
            }

        manual_config = {
            "simulation_mode": False,
            "axisA": req.axisA.model_dump(),
            "axisB": req.axisB.model_dump(),
            "axisC": req.axisC.model_dump(),
            "axisD": req.axisD.model_dump(),
        }

        try:
            await asyncio.to_thread(engine.apply_config, manual_config)
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        runtime_config = EngineConfig.model_validate(manual_config)
        _broadcast_config()
        axis_status = {}
        try:
            axis_status = (await asyncio.to_thread(engine.get_diagnostics)).get("axis_status", {})
        except Exception:
            axis_status = {}
        return {
            "status": "ok",
            "connected": True,
            "config": runtime_config.model_dump(),
            "logs": ["Manual connect succeeded."],
            "mode": "manual",
            "axis_status": axis_status,
            "axis_binding": _build_axis_binding(runtime_config, axis_status),
        }


@app.get("/api/diagnostics")
async def get_diagnostics() -> dict:
    if engine is None:
        raise HTTPException(status_code=503, detail="Engine not ready")
    diagnostics = await asyncio.to_thread(engine.get_diagnostics)
    axis_status = diagnostics.get("axis_status", {}) if isinstance(diagnostics, dict) else {}
    return {
        "status": "ok",
        "diagnostics": diagnostics,
        "axis_binding": _build_axis_binding(runtime_config, axis_status) if runtime_config is not None else {},
    }


@app.get("/api/groups")
async def get_groups() -> dict:
    if runtime_config is None:
        raise HTTPException(status_code=503, detail="Engine config not ready")
    return {
        "status": "ok",
        "groups": [
            GroupView(group="g1", axes=["A", "B"]).model_dump(),
            GroupView(group="g2", axes=["C", "D"]).model_dump(),
        ],
        "config": runtime_config.model_dump(),
    }


@app.get("/api/groups/{group}/status")
async def get_group_status(group: Literal["g1", "g2"]) -> dict:
    if engine is None:
        raise HTTPException(status_code=503, detail="Engine not ready")
    try:
        snapshot = await asyncio.to_thread(engine.get_snapshot, group)
        return {"status": "ok", "group": group, "snapshot": snapshot}
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/manual/move")
async def manual_move(req: ManualMoveRequest) -> dict:
    if engine is None:
        raise HTTPException(status_code=503, detail="Engine not ready")

    ok, msg = await asyncio.to_thread(
        engine.manual_move,
        req.axis,
        req.pos,
        req.speed,
        req.force,
        req.accel_pct,
        req.push_stroke_mm,
    )
    if not ok:
        raise HTTPException(status_code=409, detail=msg)
    return {"status": "ok"}


@app.post("/api/manual/home")
async def manual_home(req: ManualHomeRequest) -> dict:
    if engine is None:
        raise HTTPException(status_code=503, detail="Engine not ready")

    ok, msg = await asyncio.to_thread(engine.manual_home, req.axis, req.direction)
    if not ok:
        raise HTTPException(status_code=409, detail=msg)
    return {"status": "ok"}


@app.post("/api/manual/init")
async def manual_init(req: ManualHomeRequest) -> dict:
    if engine is None:
        raise HTTPException(status_code=503, detail="Engine not ready")

    ok, msg = await asyncio.to_thread(engine.manual_init, req.axis, req.direction)
    if not ok:
        raise HTTPException(status_code=409, detail=msg)
    return {"status": "ok"}


@app.post("/api/manual/disable")
async def manual_disable(req: ManualAxisRequest) -> dict:
    if engine is None:
        raise HTTPException(status_code=503, detail="Engine not ready")

    ok, msg = await asyncio.to_thread(engine.manual_disable, req.axis)
    if not ok:
        raise HTTPException(status_code=409, detail=msg)
    return {"status": "ok"}


@app.post("/api/manual/stop")
async def manual_stop(req: ManualAxisRequest) -> dict:
    if engine is None:
        raise HTTPException(status_code=503, detail="Engine not ready")

    axis = str(req.axis).upper()
    groups_to_stop: list[str] = []
    if axis in {"A", "B"}:
        groups_to_stop.append("g1")
    elif axis in {"C", "D"}:
        groups_to_stop.append("g2")
    else:
        groups_to_stop = ["g1", "g2"]

    for group in groups_to_stop:
        ok, msg = await asyncio.to_thread(engine.stop, group)
        if not ok and "already" not in msg.lower():
            raise HTTPException(status_code=409, detail=msg)

    ok, msg = await asyncio.to_thread(engine.manual_disable, axis)
    if not ok:
        raise HTTPException(status_code=409, detail=msg)
    return {"status": "ok"}


@app.post("/api/alarm/reset")
async def reset_alarm(req: AlarmResetRequest) -> dict:
    if engine is None:
        raise HTTPException(status_code=503, detail="Engine not ready")

    ok, msg = await asyncio.to_thread(engine.reset_alarm, req.axis)
    if not ok:
        raise HTTPException(status_code=409, detail=msg)
    return {"status": "ok"}


@app.post("/api/start")
async def start_test(req: RunRequest) -> dict:
    if engine is None:
        raise HTTPException(status_code=503, detail="Engine not ready")
    if runtime_config is not None:
        pos_error = _validate_sequence_positions(req.sequence, runtime_config, "g1")
        if pos_error:
            raise HTTPException(status_code=422, detail=pos_error)

    seq_data = [step.model_dump() for step in req.sequence]
    safety_limits = _build_safety_limits_payload(req)
    ok, msg = await asyncio.to_thread(
        engine.start_sequence,
        seq_data,
        req.cycles,
        "g1",
        safety_limits,
        req.run_snapshot or {},
        req.auto_home,
    )
    if not ok:
        raise HTTPException(status_code=409, detail=msg)
    return {"status": "ok"}


@app.post("/api/pause")
async def pause_test() -> dict:
    if engine is None:
        raise HTTPException(status_code=503, detail="Engine not ready")

    ok, msg = await asyncio.to_thread(engine.pause, "g1")
    if not ok:
        raise HTTPException(status_code=409, detail=msg)
    return {"status": "ok"}


@app.post("/api/resume")
async def resume_test() -> dict:
    if engine is None:
        raise HTTPException(status_code=503, detail="Engine not ready")

    ok, msg = await asyncio.to_thread(engine.resume, "g1")
    if not ok:
        raise HTTPException(status_code=409, detail=msg)
    return {"status": "ok"}


@app.post("/api/stop")
async def stop_test() -> dict:
    if engine is None:
        raise HTTPException(status_code=503, detail="Engine not ready")

    ok, msg = await asyncio.to_thread(engine.stop, "g1")
    if not ok:
        raise HTTPException(status_code=409, detail=msg)
    return {"status": "ok"}


@app.post("/api/groups/{group}/start")
async def start_group(group: Literal["g1", "g2"], req: RunRequest) -> dict:
    if engine is None:
        raise HTTPException(status_code=503, detail="Engine not ready")
    if runtime_config is not None:
        pos_error = _validate_sequence_positions(req.sequence, runtime_config, group)
        if pos_error:
            raise HTTPException(status_code=422, detail=pos_error)

    seq_data = [step.model_dump() for step in req.sequence]
    safety_limits = _build_safety_limits_payload(req)
    ok, msg = await asyncio.to_thread(
        engine.start_sequence,
        seq_data,
        req.cycles,
        group,
        safety_limits,
        req.run_snapshot or {},
        req.auto_home,
    )
    if not ok:
        raise HTTPException(status_code=409, detail=msg)
    return {"status": "ok"}


@app.post("/api/groups/{group}/pause")
async def pause_group(group: Literal["g1", "g2"]) -> dict:
    if engine is None:
        raise HTTPException(status_code=503, detail="Engine not ready")

    ok, msg = await asyncio.to_thread(engine.pause, group)
    if not ok:
        raise HTTPException(status_code=409, detail=msg)
    return {"status": "ok"}


@app.post("/api/groups/{group}/resume")
async def resume_group(group: Literal["g1", "g2"]) -> dict:
    if engine is None:
        raise HTTPException(status_code=503, detail="Engine not ready")

    ok, msg = await asyncio.to_thread(engine.resume, group)
    if not ok:
        raise HTTPException(status_code=409, detail=msg)
    return {"status": "ok"}


@app.post("/api/groups/{group}/stop")
async def stop_group(group: Literal["g1", "g2"]) -> dict:
    if engine is None:
        raise HTTPException(status_code=503, detail="Engine not ready")

    ok, msg = await asyncio.to_thread(engine.stop, group)
    if not ok:
        raise HTTPException(status_code=409, detail=msg)
    return {"status": "ok"}


@app.get("/api/runs")
async def list_runs(limit: int = 50) -> dict:
    if engine is None:
        raise HTTPException(status_code=503, detail="Engine not ready")
    safe_limit = max(1, min(200, int(limit)))
    rows = await asyncio.to_thread(engine.list_runs, safe_limit)
    return {"status": "ok", "runs": rows}


@app.get("/api/runs/{run_id}")
async def get_run(run_id: str) -> dict:
    if engine is None:
        raise HTTPException(status_code=503, detail="Engine not ready")
    row = await asyncio.to_thread(engine.get_run, run_id)
    if not row:
        raise HTTPException(status_code=404, detail=f"Run not found: {run_id}")
    return {"status": "ok", **row}


@app.get("/api/runs/{run_id}/summary")
async def get_run_summary(run_id: str) -> dict:
    if engine is None:
        raise HTTPException(status_code=503, detail="Engine not ready")
    row = await asyncio.to_thread(engine.get_run, run_id)
    if not row:
        raise HTTPException(status_code=404, detail=f"Run not found: {run_id}")
    return {"status": "ok", "run_id": run_id, "summary": row.get("summary", {})}


@app.get("/api/runs/{run_id}/steps.csv")
async def get_run_steps_csv(run_id: str):
    if engine is None:
        raise HTTPException(status_code=503, detail="Engine not ready")
    row = await asyncio.to_thread(engine.get_run, run_id)
    if not row:
        raise HTTPException(status_code=404, detail=f"Run not found: {run_id}")
    steps_path = ((row.get("files") or {}).get("steps_csv") or "").strip()
    if not steps_path:
        raise HTTPException(status_code=404, detail=f"Run {run_id} has no steps.csv")
    return FileResponse(
        steps_path,
        media_type="text/csv; charset=utf-8",
        filename=f"{run_id}_steps.csv",
    )


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)
