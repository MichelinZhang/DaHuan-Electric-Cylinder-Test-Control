# DaHuan Electric Cylinder Test Control v2.0

基于 Web 的双组四轴 MCEA 电缸测试控制平台，支持 React 前端实时监控 + FastAPI 后端 Modbus RTU 通信。

![Architecture](https://img.shields.io/badge/Frontend-React_18_+_Vite_7-61DAFB?style=flat-square)
![Backend](https://img.shields.io/badge/Backend-FastAPI_+_Uvicorn-009688?style=flat-square)
![Protocol](https://img.shields.io/badge/Protocol-Modbus_RTU-orange?style=flat-square)
![Python](https://img.shields.io/badge/Python-3.12+-3776AB?style=flat-square)

## v2.0 更新亮点

- **状态机完善**：完整实现 HOMING → RUNNING 状态流转，支持可选自动归零
- **G2 组功能补全**：双组独立运行、WebSocket 双组快照、合并运行记录
- **配置校验统一**：后端动态位置范围校验，前端读取轴限位实时验证
- **错误处理增强**：告警描述映射表、前端告警历史面板、通信丢失自动重连、WebSocket 指数退避重连
- **前端组件化**：提取 constants/api/utils/hooks 模块，新增 AlarmHistory 面板、双组概览面板
- **切组动画**：G1/G2 切换时带有 Spring 动画和连接状态指示
- **测试覆盖**：从 5 个测试模块扩展到 9 个，76 个测试用例全通过

## 架构

```
┌─────────────────────┐         ┌─────────────────────────────┐
│   React Frontend    │◄──WS──►│      FastAPI Backend         │
│   (Vite dev/build)  │  REST   │   (Uvicorn + asyncio)       │
└─────────────────────┘         └──────────┬──────────────────┘
                                           │ Modbus RTU (RS-485)
                                ┌──────────┴──────────────────┐
                                │  MCEA Electric Cylinders     │
                                │  G1: Axis A + B (COM3/COM4)  │
                                │  G2: Axis C + D (COM5/COM6)  │
                                └─────────────────────────────┘
```

- **前端**：React 18 + Vite 7 + Tailwind CSS + Framer Motion + lucide-react
- **后端**：FastAPI + Uvicorn，Modbus RTU 通过 minimalmodbus/pyserial
- **引擎**：`PairEngine`（单组状态机）+ `MultiGroupEngine`（双组编排器）

## 状态机

```
IDLE ─► HOMING ─► RUNNING ─► FINISHED
                     │
                     ├─► PAUSED ─► RUNNING (resume)
                     ├─► STOPPED
                     └─► ERROR
```

| 状态 | 说明 |
|------|------|
| IDLE | 空闲，等待指令 |
| HOMING | 自动归零中（`auto_home=True` 时） |
| RUNNING | 正在执行测试序列 |
| PAUSED | 暂停，可恢复 |
| STOPPED | 用户主动停止 |
| FINISHED | 全部循环完成 |
| ERROR | 故障（过流/通信丢失/告警） |

## 安全边界

| 参数 | 范围 | 说明 |
|------|------|------|
| Position | 0 ~ `housing_max_mm` | 每轴可配置，默认 30mm |
| Speed | 0 ~ 100% | - |
| Force | 0 ~ 100% | - |
| Delay | 0 ~ 600s | 步骤间延时 |
| Cycles | 1 ~ 100,000 | 总循环次数 |
| Current limit | 可配置 mA | 过流保护 |

## API 接口

### REST API

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/start` | 启动 g1 测试 |
| POST | `/api/pause` | 暂停 g1 |
| POST | `/api/resume` | 恢复 g1 |
| POST | `/api/stop` | 停止 g1 |
| POST | `/api/groups/{g1\|g2}/start` | 启动指定组测试 |
| POST | `/api/groups/{g1\|g2}/pause` | 暂停指定组 |
| POST | `/api/groups/{g1\|g2}/resume` | 恢复指定组 |
| POST | `/api/groups/{g1\|g2}/stop` | 停止指定组 |
| GET | `/api/groups/{g1\|g2}/status` | 获取指定组状态 |
| GET | `/api/config` | 获取配置 |
| POST | `/api/config` | 更新配置 |
| GET | `/api/ports` | 列出可用串口 |
| POST | `/api/connect` | 连接电缸 |
| POST | `/api/manual/move` | 手动移动 |
| POST | `/api/manual/home` | 手动归零 |
| POST | `/api/manual/init` | 初始化（满行程+归零） |
| POST | `/api/manual/disable` | 禁用电机 |
| POST | `/api/manual/stop` | 紧急停止 |
| POST | `/api/alarm/reset` | 清除告警 |
| GET | `/api/diagnostics` | 诊断信息 |
| GET | `/api/groups` | 组信息 |
| GET | `/api/runs?limit=50` | 运行记录列表 |
| GET | `/api/runs/{run_id}` | 运行详情 |
| GET | `/api/runs/{run_id}/summary` | 运行摘要 |
| GET | `/api/runs/{run_id}/steps.csv` | 步骤数据 CSV |

### WebSocket (`/ws`)

消息格式：`{ type, payload }`

| type | 说明 |
|------|------|
| `status` | g1 状态更新 |
| `group_status` | 指定组状态更新 |
| `groups_status` | 全组状态快照 |
| `telemetry` | g1 遥测数据 |
| `telemetry_all` | 全组遥测数据 |
| `progress` | 进度更新 |
| `step_update` | 步骤切换 |
| `alarm` | 告警事件（含描述文本） |
| `log` | 日志消息 |
| `config` | 配置变更 |
| `group_event` | 组事件 |

## Modbus 寄存器

| 地址 | 类型 | 说明 |
|------|------|------|
| 0x1600 | W | 目标位置 (0.01mm) |
| 0x1601 | W | 推压行程 (0.01mm) |
| 0x1602 | W | 速度 (0.01mm/s) |
| 0x1603 | W | 加速度 (%) |
| 0x1604 | W | 推力 (%) |
| 0x1605 | W | 控制字 (Bit0定位/Bit1归零/Bit4复位/Bit5使能) |
| 0x0301 | W | 归零方向 |
| 0x160C | R | 位置反馈 (0.01mm) |
| 0x160D | R | 电流 (mA) |
| 0x160E | R | 速度反馈 (0.01mm/s) |
| 0x160F | R | 告警码 |
| 0x1611 | R | 状态字 (Bit5到位/Bit6已归零/Bit8运动中/Bit9告警/Bit10使能) |

## 快速开始

### 环境要求

- Python 3.12+
- Node.js 18+
- Windows（串口通信）

### 安装

```bash
# 后端依赖
cd DaHuan-Electric-Cylinder-Test-Control
uv sync  # 或 pip install -e .

# 前端依赖
cd frontend
npm install
```

### 启动

**方式一：一键启动**
```bash
start_project.bat
```

**方式二：手动启动**
```bash
# 终端 1 - 后端
uv run python backend/main.py

# 终端 2 - 前端
cd frontend && npm run dev
```

访问地址：
- 前端界面：http://localhost:5173
- 后端 API：http://localhost:8000
- API 文档：http://localhost:8000/docs

### 模拟模式

默认以模拟模式启动，无需实际硬件即可测试全部功能。在前端界面点击连接按钮可切换到实际硬件模式。

## 测试

```bash
# 运行全部后端测试（76 个用例）
uv run python -m unittest discover -s backend/tests -p "test_*.py" -v

# 前端构建检查
cd frontend && npm run build
```

## 项目结构

```
DaHuan-Electric-Cylinder-Test-Control/
├── backend/
│   ├── main.py            # FastAPI 应用入口（路由、WebSocket、lifespan）
│   ├── engine.py          # 引擎核心（PairEngine + MultiGroupEngine）
│   ├── driver.py          # Modbus RTU 驱动（CylinderDriver）
│   ├── data/              # 运行记录（JSON + CSV）
│   └── tests/             # 后端测试（9 个模块，76 个用例）
│       ├── test_alarm_handling.py
│       ├── test_connect_api.py
│       ├── test_driver_probe.py
│       ├── test_engine_connectivity.py
│       ├── test_engine_g2.py
│       ├── test_engine_sequence.py
│       ├── test_engine_state.py
│       ├── test_run_recording.py
│       └── test_validation.py
├── frontend/
│   ├── src/
│   │   ├── App.jsx        # 主应用组件
│   │   ├── constants.js   # 常量和配置
│   │   ├── api.js         # API 请求封装
│   │   ├── utils.js       # 工具函数
│   │   ├── components/    # 可复用 UI 组件
│   │   └── hooks/         # 自定义 React Hooks
│   └── package.json
├── pyproject.toml          # Python 项目配置
├── start_project.bat       # 一键启动脚本
└── README.md
```

## License

Michelin_Zhang
