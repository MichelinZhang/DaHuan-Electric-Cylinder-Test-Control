@echo off
setlocal

echo Stopping process listening on port 8000 ...
for /f "tokens=5" %%p in ('netstat -ano ^| findstr ":8000" ^| findstr "LISTENING"') do (
  echo Killing PID %%p
  taskkill /PID %%p /T /F >nul 2>&1
)

echo Done.
exit /b 0
