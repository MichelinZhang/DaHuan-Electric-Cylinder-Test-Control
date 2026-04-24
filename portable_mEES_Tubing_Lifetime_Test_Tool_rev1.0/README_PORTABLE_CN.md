# mEES Tubing Lifetime Test Tool rev1.0 便携版使用指南（Windows，无需 Python）

## 1. 适用环境与前置条件

本指南适用于 Windows 10/11 同事使用 `portable_mEES_Tubing_Lifetime_Test_Tool_rev1.0` 压缩包。

- 不需要安装 Python（压缩包已内置运行环境 `runtime\.venv`）。
- 建议使用 Edge 或 Chrome。
- 如需连接硬件，请提前确认：
  - 串口驱动已安装；
  - 设备已上电并通过 USB/串口线连接电脑；
  - 设备管理器中可看到对应 `COM` 口。

## 2. 同事侧 3 步快速启动

### 第 1 步：解压

将压缩包解压到本地目录（建议英文路径，避免权限和路径兼容问题），例如：

```powershell
D:\Tools\portable_mEES_Tubing_Lifetime_Test_Tool_rev1.0
```

### 第 2 步：启动程序

进入解压后的文件夹，双击：

```text
start_mEES.bat
```

预期结果：

- 弹出命令行窗口并显示 `Starting backend on http://localhost:8000`；
- 浏览器自动打开 `mEES Tubing Lifetime Test Tool rev1.0.html` 页面。

### 第 3 步：确认页面与连接状态

- 页面打开后，优先确认状态不是 `OFFLINE`；
- 如已连接设备，可在连接区执行 `Auto Connect` 或手动配置 COM/ID 后 `Manual Connect`；
- 若暂时无硬件，也可先用模拟模式查看页面功能。

## 3. 正常关闭流程

使用完成后，双击：

```text
stop_mEES.bat
```

预期结果：

- 命令行显示 `Stopping process listening on port 8000 ...`；
- 显示 `Done.` 后表示已执行停止流程。

## 4. 常见问题排查

### 4.1 端口 8000 被占用

现象：

- 启动后无法正常连接后端；
- 或日志提示端口占用/后端未就绪。

排查命令（PowerShell）：

```powershell
netstat -ano | Select-String ":8000"
```

若有输出，说明 8000 端口被占用。可继续查看进程：

```powershell
Get-Process -Id <PID>
```

处理建议：

- 先关闭占用端口的软件（推荐）；
- 然后重新双击 `start_mEES.bat` 启动。

### 4.2 `taskkill` 权限不足，无法结束占用进程

现象：

- `stop_mEES.bat` 运行后端口仍被占用；
- 或提示 `Access denied` / 无法结束 PID。

处理建议：

1. 右键“以管理员身份运行” PowerShell 或命令提示符，再执行：

```powershell
taskkill /PID <PID> /T /F
```

2. 若仍无法结束，说明该进程属于更高权限服务或受管控软件：
   - 联系 IT 或管理员关闭对应服务；
   - 或先停止占用程序后再启动本工具。

### 4.3 浏览器未自动打开

现象：

- 启动脚本执行了，但页面未弹出。

处理建议：

1. 手动双击文件打开页面：

```text
mEES Tubing Lifetime Test Tool rev1.0.html
```

2. 若页面打开但显示后端离线，请先检查 8000 端口与后端状态（见 4.1）。

3. 可用以下命令确认后端是否有响应：

```powershell
Invoke-WebRequest -UseBasicParsing http://localhost:8000/api/config | Select-Object -ExpandProperty Content
```

返回 JSON（含 `"status":"ok"`）表示后端正常。

### 4.4 被杀毒软件/安全策略拦截

现象：

- `.bat` 无法执行；
- 内置运行时（`runtime\.venv`）被拦截；
- 浏览器或系统弹出风险提示。

处理建议：

1. 将整个解压目录加入企业白名单或信任目录；
2. 使用公司标准流程申请放行 `start_mEES.bat`、`stop_mEES.bat` 与 `runtime\.venv\Scripts\python.exe`；
3. 放行后重新解压一份干净目录再启动。

## 5. 分享者发包前自检清单

在把压缩包发给同事前，建议按下面清单检查：

- [ ] 压缩包中包含以下文件/目录：
  - `mEES Tubing Lifetime Test Tool rev1.0.html`
  - `start_mEES.bat`
  - `stop_mEES.bat`
  - `backend\`
  - `runtime\.venv\`
- [ ] `runtime\.venv\Scripts\python.exe` 存在；
- [ ] 本机双击 `start_mEES.bat` 可打开页面；
- [ ] `http://localhost:8000/api/config` 可返回 `"status":"ok"`；
- [ ] 双击 `stop_mEES.bat` 后能正常结束本工具后端。

## 6. 备注

- 本便携版固定使用本机 `localhost:8000`。
- 若执行 `stop_mEES.bat` 后 8000 端口仍占用，通常是以下两类原因：
  - 占用端口的不是本工具进程；
  - 当前账号权限不足，无法结束目标进程。
