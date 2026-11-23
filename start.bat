@echo off
title 智能疏导仓
cd /d "%~dp0"

if /i "%~1"=="stop" goto :stop

echo ==========================================================
echo   智能疏导仓 - 一个窗口跑全部
echo.
echo   后端 API   http://127.0.0.1:8000     (文档 /docs)
echo   前端大屏   http://localhost:5173
echo   感知桥     runtime\state.json
echo.
echo   实时情绪状态识别系统请自行启动（8899 或 8900），
echo   桥接会自动识别；没开也能进大屏，只是没有新情绪数据。
echo.
echo   停止：按 Ctrl+C，或直接关掉本窗口
echo ==========================================================
echo.

if not exist ".venv\Scripts\python.exe" (
    echo [错误] 找不到虚拟环境 .venv
    echo        请先执行:  python -m venv .venv
    echo                   .venv\Scripts\python.exe -m pip install -r backend\requirements.txt
    pause
    exit /b 1
)

if not exist "runtime" mkdir "runtime"

call :cleanup

".venv\Scripts\python.exe" -u scripts\run_all.py

echo.
echo 服务已退出。按任意键关闭窗口。
pause >nul
exit /b 0

:stop
echo 正在停止服务 ...
call :cleanup
echo 已停止，不影响你自己开的情绪识别系统。
timeout /t 3 /nobreak >nul
exit /b 0

:cleanup
for %%P in (8000 5173) do (
    for /f "tokens=5" %%A in ('netstat -ano ^| findstr /R /C:"LISTENING" ^| findstr /C:":%%P "') do (
        taskkill /F /PID %%A >nul 2>&1
    )
)
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'emotion_bridge|scripts.run_all' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }" >nul 2>&1
exit /b 0