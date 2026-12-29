@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在启动「双机通信机械臂 · 视觉工作台」...
py workbench_server.py --port 8899 --open
if errorlevel 1 (
  python workbench_server.py --port 8899 --open
)
pause
