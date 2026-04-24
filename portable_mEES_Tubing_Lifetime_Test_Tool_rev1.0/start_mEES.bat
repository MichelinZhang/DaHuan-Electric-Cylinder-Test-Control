@echo off
setlocal EnableDelayedExpansion
set "ROOT=%~dp0"
set "PY=%ROOT%runtime\.venv\Scripts\python.exe"
set "BACKEND=%ROOT%backend\main.py"
set "APP=%ROOT%mEES Tubing Lifetime Test Tool rev1.0.html"

if not exist "%PY%" (
  echo [ERROR] Bundled Python not found: %PY%
  pause
  exit /b 1
)
if not exist "%BACKEND%" (
  echo [ERROR] Backend file not found: %BACKEND%
  pause
  exit /b 1
)
if not exist "%APP%" (
  echo [ERROR] HTML app not found: %APP%
  pause
  exit /b 1
)

for /f "tokens=5" %%p in ('netstat -ano ^| findstr ":8000" ^| findstr "LISTENING"') do (
  echo [INFO] Port 8000 occupied by PID %%p. Killing...
  taskkill /PID %%p /T /F >nul 2>&1
)

echo [1/3] Starting backend on http://localhost:8000 ...
start "mEES_Backend" "%PY%" "%BACKEND%"

echo [2/3] Waiting backend port 8000 ...
set "READY=0"
for /L %%i in (1,1,20) do (
  netstat -ano | findstr ":8000" | findstr "LISTENING" >nul
  if !errorlevel! EQU 0 (
    set "READY=1"
    goto open_app
  )
  timeout /t 1 /nobreak >nul
)

echo [WARN] Backend port 8000 not detected after timeout.
echo [WARN] Run backend manually to inspect errors:
echo        "%PY%" "%BACKEND%"

:open_app
echo [3/3] Opening app ...
where msedge >nul 2>&1
if !errorlevel! EQU 0 (
  start "" msedge "%APP%"
) else (
  start "" "%APP%"
)

echo.
echo To stop backend: run stop_mEES.bat
echo.
exit /b 0
