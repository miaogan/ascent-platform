"""运行时宿主：把现有 Supervisor 包装成一个可被外部编排的进程（P0 迁移用）。

背景
----
Go 编排器（``../control-plane/``）无法创建 Python 的 ``mp.Queue`` / ``mp.Value``——
那是 Python 运行时对象，只能由 Python 侧创建、再通过 spawn 继承给子服务。
所以 P0 阶段保留一个**极薄的** Python 宿主：

* 复用 ``services/supervisor.py`` 的全部既有逻辑（队列、共享状态、模式互斥、
  崩溃全停），一行都不改；
* 额外只暴露一条**语言中立的控制通道**给 Go。

这样做的好处：媒体面与模型面完全不动，风险最低；而这条控制通道正是后续
P1 ``shm_ring`` / 模型 worker 边界要复用的同一套骨架。

控制通道
--------
回环 TCP + 一次性 token 握手，JSON Lines 请求/响应。选回环 TCP 而不是 Unix
Domain Socket，是为了在 Windows 上同样可用（迁移方案 §4.3）。

    Go → Py:  {"id":"1","cmd":"health"}
    Py → Go:  {"id":"1","ok":true,"data":{...}}

命令分工
--------
    ping / health / config / logs / shutdown        —— 宿主自己处理
    start / stop / set_mode / set_pitch / set_buffer
    / mute / set_model                              —— 转发给 Supervisor

用法
----
    python -m services.runtime --config configs/default.yaml --mode mirror \
        --control-addr 127.0.0.1:51234 --control-token <hex>

    # 只验证控制通道、不拉起模型进程（无硬件/无权重时）：
    python -m services.runtime --mode mirror --no-services --control-addr ...
"""
from __future__ import annotations

import argparse
import collections
import json
import logging
import multiprocessing as mp
import socket
import threading
import time

from libs.mode import Mode

# 宿主自己处理的命令；其余一律转发给 Supervisor
_HOST_CMDS = frozenset({"ping", "health", "config", "logs", "shutdown"})

# 最近日志环形缓冲（与 services/control/main.py 的 LOG_BUFFER 行为一致）
LOG_BUFFER: collections.deque[str] = collections.deque(maxlen=2000)
_LOGGING_READY = False


class _RingHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        LOG_BUFFER.append(self.format(record))


def setup_logging() -> None:
    """把全项目日志同时收进环形缓冲。

    注意：子服务是独立进程，它们的日志不会进到这个缓冲里——这与迁移前
    ``services/control/main.py`` 的行为完全一致（那里也是同样的局限）。
    """
    global _LOGGING_READY
    if _LOGGING_READY:
        return
    root = logging.getLogger()
    h = _RingHandler()
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    root.addHandler(h)
    root.setLevel(logging.INFO)
    _LOGGING_READY = True


class RuntimeHost:
    """控制命令的执行者：所有命令都落到既有的 Supervisor 上。"""

    def __init__(self, config_path: str, mode: str, with_services: bool = True) -> None:
        self.config_path = config_path
        self.log = logging.getLogger("runtime")
        self.started = False
        self.stop_reason: str | None = None

        # 延迟导入，避免 --no-services 时也去碰本模块以外的东西
        from services.supervisor import Supervisor

        self.supervisor = Supervisor(config_path)
        if with_services:
            self.supervisor.start(Mode(mode))
            self.started = True
            self.log.info("runtime host up, mode=%s", mode)

    # -- 命令实现 --------------------------------------------------------
    def health(self) -> dict:
        from libs.metrics import GpuMonitor
        from libs.packets import now_ns

        sup = self.supervisor
        stages = [s.__dict__ for s in sup.metrics()] if sup else []
        gpu = GpuMonitor().read()
        # 显存红线：超过 7GB 标红，提示关增强/切模式（与迁移前的阈值一致）
        gpu["over_budget"] = gpu.get("vram_used_mb", 0) > 7000
        state = {
            "running": self.started,
            "mode": sup.mode.value if sup else Mode.IDLE.value,
            "pitch": sup.state.pitch if sup else 0,
            "mute": sup.state.mute if sup else False,
            "buffer_ms": sup.state.buffer_ms if sup else 0,
        }
        return {
            "healthy": self.started and not gpu["over_budget"],
            "state": state,
            "supervisor": sup.health() if sup else {},
            "stages": stages,
            "gpu": gpu,
            "ts_ns": now_ns(),
        }

    def config(self) -> dict:
        from libs.config import load_config

        cfg = load_config(self.config_path)
        return {k: getattr(v, "__dict__") for k, v in cfg.__dict__.items()}

    def logs(self, n: int) -> str:
        return "\n".join(list(LOG_BUFFER)[-n:])

    def control(self, cmd: str, payload: dict) -> dict:
        """start/stop 由宿主直接调 Supervisor；其余转发给 Supervisor.send。"""
        sup = self.supervisor
        if cmd == "start":
            if not self.started:
                sup.start(Mode(payload.get("mode", "mirror")))
                self.started = True
        elif cmd == "stop":
            if self.started:
                sup.stop()
                self.started = False
        else:
            sup.send(cmd, payload)
        return {"ok": True, "state": self.health()["state"]}

    def shutdown(self) -> None:
        try:
            # close() = 停子进程 + 注销队列/信号量：宿主进程即将退出，
            # 若此后被 Go 侧 SIGKILL，仍不会留下 "leaked semaphore"。
            self.supervisor.close(force=True)
        except Exception:                      # noqa: BLE001 - 退出路径不该再抛
            self.log.exception("stop failed during shutdown")

    # -- 分发 ------------------------------------------------------------
    def dispatch(self, raw: bytes) -> tuple[dict, bool]:
        """返回 (响应, 是否退出)。"""
        try:
            req = json.loads(raw)
        except json.JSONDecodeError as exc:
            return {"id": "", "ok": False, "error": f"bad json: {exc}"}, False

        rid = str(req.get("id") or "")
        cmd = str(req.get("cmd") or "")
        payload = req.get("payload") or {}
        try:
            if cmd == "ping":
                return {"id": rid, "ok": True, "data": {"pong": True}}, False
            if cmd == "health":
                return {"id": rid, "ok": True, "data": self.health()}, False
            if cmd == "config":
                return {"id": rid, "ok": True, "data": self.config()}, False
            if cmd == "logs":
                return {"id": rid, "ok": True,
                        "data": {"lines": self.logs(int(payload.get("n", 200)))}}, False
            if cmd == "shutdown":
                self.stop_reason = "shutdown requested"
                return {"id": rid, "ok": True, "data": {"ok": True}}, True
            if cmd in _HOST_CMDS:
                return {"id": rid, "ok": False, "error": f"unknown host cmd {cmd}"}, False
            # 其余全部是控制命令 → Supervisor
            return {"id": rid, "ok": True, "data": self.control(cmd, payload)}, False
        except Exception as exc:               # noqa: BLE001 - 单条命令失败不应拖垮通道
            self.log.exception("cmd %s failed", cmd or "<empty>")
            return {"id": rid, "ok": False, "error": f"{type(exc).__name__}: {exc}"}, False

    # -- 监控 ------------------------------------------------------------
    def monitor(self) -> None:
        """子服务异常退出时，Supervisor.monitor_loop 会全停并返回，这里收尾。"""
        self.supervisor.monitor_loop()
        if self.stop_reason is None:
            self.stop_reason = "a service exited; all stopped"


# ---------------------------------------------------------------------------
# 控制通道
# ---------------------------------------------------------------------------
def connect_control(addr: str, token: str, timeout: float = 15.0) -> socket.socket:
    """连回编排器提供的控制地址，并完成 token 握手。"""
    host, _, port_s = addr.rpartition(":")
    if not host:
        raise SystemExit(f"非法 control-addr: {addr!r}")
    deadline = time.monotonic() + timeout
    last: Exception | None = None
    sock: socket.socket | None = None
    while time.monotonic() < deadline:
        try:
            sock = socket.create_connection((host, int(port_s)), timeout=2.0)
            break
        except OSError as exc:
            last = exc
            time.sleep(0.1)
    if sock is None:
        raise SystemExit(f"无法连接控制通道 {addr}: {last}")

    sock.sendall((json.dumps({"cmd": "hello", "token": token}) + "\n").encode("utf-8"))
    line = _read_line(sock)
    if line is None:
        raise SystemExit("控制通道握手阶段被关闭")
    resp = json.loads(line)
    if not resp.get("ok"):
        raise SystemExit(f"控制通道握手失败: {resp.get('error')}")
    logging.getLogger("runtime").info("control channel ready: %s", addr)
    return sock


def _read_line(sock: socket.socket, buf: bytes = b"") -> str | None:
    """读一行（握手用，握手阶段数据量极小，直接逐字节读）。"""
    while b"\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            return None
        buf += chunk
    return buf.split(b"\n", 1)[0].decode("utf-8")


def serve(host: RuntimeHost, sock: socket.socket) -> str:
    """阻塞服务控制通道，直到收到 shutdown / 监控判定全停 / 通道断开。"""
    buf = b""
    sock.settimeout(0.5)
    while host.stop_reason is None:
        try:
            chunk = sock.recv(65536)
        except socket.timeout:
            continue
        except OSError:
            return "control channel closed"
        if not chunk:
            return "control channel closed"
        buf += chunk
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            if not line.strip():
                continue
            resp, exiting = host.dispatch(line)
            try:
                sock.sendall((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
            except OSError:
                return "control channel closed"
            if exiting:
                return host.stop_reason or "shutdown requested"
    return host.stop_reason or "stopped"


def main() -> None:
    ap = argparse.ArgumentParser(description="Digital Human 运行时宿主（被 Go 编排器拉起）")
    ap.add_argument("--config", default="configs/default.yaml")
    ap.add_argument("--mode", choices=["mirror", "avatar"], default="mirror")
    ap.add_argument("--control-addr", required=True, help="编排器提供的回环地址 host:port")
    ap.add_argument("--control-token", required=True)
    ap.add_argument("--no-services", action="store_true",
                    help="只开控制通道、不拉起模型进程（无硬件/无权重时验证边界）")
    args = ap.parse_args()

    # 与 services/supervisor.py 保持一致：spawn 上下文（必须在建任何 mp 对象前设置）
    mp.set_start_method("spawn", force=True)
    setup_logging()

    host = RuntimeHost(args.config, args.mode, with_services=not args.no_services)
    if host.started:
        threading.Thread(target=host.monitor, name="monitor", daemon=True).start()

    sock = connect_control(args.control_addr, args.control_token)
    try:
        reason = serve(host, sock)
    finally:
        try:
            sock.close()
        except OSError:
            pass
    logging.getLogger("runtime").info("exiting: %s", reason)
    host.shutdown()


if __name__ == "__main__":
    main()
