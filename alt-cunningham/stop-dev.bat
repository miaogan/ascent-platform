@echo off
REM LDT 数字人 · 停止前后端开发服务
REM
REM   Windows 上 vite/uvicorn 会各自开窗口，这里是按进程名收尾，
REM   同时释放 8766 / 5173 端口。

echo [stop-dev] 停止前端 dev (vite / node)...
taskkill /F /FI "WINDOWTITLE eq LDT-Frontend*" >nul 2>&1
for /f "tokens=5" %%p in ('netstat -ano ^| findstr ":5173" ^| findstr "LISTENING"') do (
    taskkill /F /PID %%p >nul 2>&1
)

echo [stop-dev] 停止后端 API (uvicorn / python)...
taskkill /F /FI "WINDOWTITLE eq LDT-Backend*" >nul 2>&1
for /f "tokens=5" %%p in ('netstat -ano ^| findstr ":8766" ^| findstr "LISTENING"') do (
    taskkill /F /PID %%p >nul 2>&1
)

echo.
echo [stop-dev] 已停止。PostgreSQL 容器保持运行（数据持久化，无需每次重启）。
echo           若要连容器一起停：docker stop ldt-postgres
echo.
