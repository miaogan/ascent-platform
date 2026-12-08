"""控制面：本地 FastAPI（仅绑定 127.0.0.1）。

端点
----
GET  /api/health           整体健康 + 各阶段指标 + GPU
GET  /api/config           当前生效配置（脱敏）
POST /api/control          {cmd, payload}  start|stop|set_model|set_pitch|set_buffer|mute
GET  /api/logs             最近 N 行日志
POST /api/shutdown         一键全停（合规要求：随时可停）
GET  /                     极简 Web UI

安全：默认不联网、不鉴权——因为只监听回环地址；一旦检测到非法 host 直接拒绝启动。
"""
from __future__ import annotations

import collections
import os
import threading

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, PlainTextResponse
from pydantic import BaseModel

from libs.config import AppConfig


class ControlBody(BaseModel):
    cmd: str
    payload: dict = {}


LOG_BUFFER: collections.deque[str] = collections.deque(maxlen=2000)


def attach_log_handler() -> None:
    import logging

    class _Buf(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            LOG_BUFFER.append(self.format(record))

    h = _Buf()
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logging.getLogger().addHandler(h)
    logging.getLogger().setLevel(logging.INFO)


def create_app(cfg: AppConfig, supervisor=None) -> FastAPI:
    app = FastAPI(title="Digital Human Control", version="0.1.0")
    state = {"running": False, "pitch": cfg.audio.pitch, "mute": cfg.audio.mute, "buffer_ms": cfg.sync.audio_buffer_ms}

    @app.on_event("startup")
    def _check_bind():
        if cfg.control.host not in ("127.0.0.1", "localhost", "::1"):
            raise RuntimeError("拒绝启动：控制面必须绑定回环地址")

    @app.get("/api/health")
    def health():
        from libs.metrics import GpuMonitor
        from libs.packets import now_ns

        stages = supervisor.metrics() if supervisor else []
        sup_health = supervisor.health() if supervisor and hasattr(supervisor, "health") else {}
        gpu = GpuMonitor().read()
        # 显存红线：超过 7GB 时前端标红，提示关增强/切模式
        gpu["over_budget"] = gpu.get("vram_used_mb", 0) > 7000
        return {
            "healthy": state["running"] and not gpu["over_budget"],
            "state": state,
            "supervisor": sup_health,
            "stages": [s.__dict__ for s in stages],
            "gpu": gpu,
            "ts_ns": now_ns(),
        }

    @app.get("/api/config")
    def get_config():
        d = cfg.__dict__
        return {k: getattr(v, "__dict__") for k, v in d.items()}

    @app.post("/api/control")
    def control(body: ControlBody):
        cmd, p = body.cmd, body.payload
        if cmd == "start":
            state["running"] = True
            if supervisor:
                supervisor.start()
        elif cmd == "stop":
            state["running"] = False
            if supervisor:
                supervisor.stop()
        elif cmd == "set_pitch":
            state["pitch"] = int(p.get("value", 0))
            if supervisor:
                supervisor.send("set_pitch", {"value": state["pitch"]})
        elif cmd == "set_buffer":
            state["buffer_ms"] = int(p.get("ms", 80))
            if supervisor:
                supervisor.send("set_buffer", {"ms": state["buffer_ms"]})
        elif cmd == "set_mode":
            mode = p.get("mode", "mirror")
            if mode not in ("mirror", "avatar", "idle"):
                raise HTTPException(400, f"unknown mode {mode}")
            state["mode"] = mode
            if supervisor:
                supervisor.send("set_mode", {"mode": mode})
        elif cmd == "set_model":
            if supervisor:
                supervisor.send("set_model", {"path": p.get("path")})
        elif cmd == "mute":
            state["mute"] = bool(p.get("value", True))
            if supervisor:
                supervisor.send("mute", {"value": state["mute"]})
        else:
            raise HTTPException(400, f"unknown cmd {cmd}")
        return {"ok": True, "state": state}

    @app.get("/api/logs", response_class=PlainTextResponse)
    def logs(n: int = 200):
        return "\n".join(list(LOG_BUFFER)[-n:])

    @app.post("/api/shutdown")
    def shutdown():
        if supervisor:
            # 走 close() 而不是 stop()：下面 os._exit 会跳过解释器的 atexit 终结器，
            # 必须在之前显式停子进程并注销信号量，否则退出时报 "leaked semaphore"。
            supervisor.close(force=True)
        threading.Timer(0.3, lambda: os._exit(0)).start()
        return {"ok": True}

    @app.get("/", response_class=HTMLResponse)
    def index():
        return _INDEX_HTML

    return app


_INDEX_HTML = """<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><title>Digital Human</title>
<style>
 body{font:14px/1.6 system-ui;max-width:680px;margin:40px auto;color:#222}
 button{padding:6px 14px;margin:4px;border:1px solid #ccc;border-radius:6px;background:#fff;cursor:pointer}
 pre{background:#f6f6f6;padding:12px;border-radius:8px;font-size:12px;overflow:auto}
</style>
<h2>Digital Human 控制台</h2>
<p>仅本机可访问。所有处理均在本地完成。</p>
<div>
 <button onclick="ctl('start')">启动</button>
 <button onclick="ctl('stop')">停止</button>
 <button onclick="ctl('set_mode',{mode:'mirror'})">替身模式</button>
 <button onclick="ctl('set_mode',{mode:'avatar'})">自主对话</button>
 <button onclick="ctl('mute',{value:true})">静音</button>
 <button onclick="ctl('mute',{value:false})">取消静音</button>
 <button onclick="ctl('set_pitch',{value:Number(prompt('pitch 半音',0)||0)})">设置音高</button>
</div>
<p id="mode"></p>
<pre id="out">loading...</pre>
<script>
async function refresh(){
  const j=await (await fetch('/api/health')).json();
  const g=j.gpu||{};
  document.getElementById('mode').textContent =
    `模式：${(j.supervisor||{}).mode||'-'} ｜ GPU：${g.vram_used_mb||'?'}/${g.vram_total_mb||'?'} MB ${g.over_budget?'⚠️ 超 7GB':''}`;
  document.getElementById('out').textContent=JSON.stringify(j,null,2);
}
async function ctl(cmd,payload={}){await fetch('/api/control',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({cmd,payload})});refresh()}
refresh();setInterval(refresh,2000)
</script>
</html>
"""
