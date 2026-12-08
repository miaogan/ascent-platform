# Digital Human 本地脚本

本目录提供前后端本地开发的一键启停入口。

- `start-dev.bat`：Windows 启动入口；自动检查 Python、Docker、端口并打开后端和前端窗口。
- `start-dev.sh`：Linux、macOS 与 Git Bash 启动入口；前台运行并在退出时清理两个子进程。
- `stop-dev.bat`：Windows 停止入口；按窗口标题和默认端口清理进程，保留 PostgreSQL 容器。
- `stop-dev.sh`：Unix/Git Bash 停止入口；停止 uvicorn 与 vite，保留 PostgreSQL 容器。

从仓库根目录执行：

```powershell
.\digital-human\scripts\start-dev.bat
.\digital-human\scripts\stop-dev.bat
```

```bash
bash digital-human/scripts/start-dev.sh
bash digital-human/scripts/stop-dev.sh
```

脚本会根据自身位置定位 `digital-human/frontend`、`digital-human/backend` 和
`digital-human/docker-compose.yml`。更多后端检查脚本仍在 `backend/scripts/`。
