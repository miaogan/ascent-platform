"""Go 编排器 ↔ Python 运行时宿主的控制协议契约测试（P0 迁移）。

对应 Go 侧的 control-plane/internal/api 与 internal/proto 测试。这里只钉住
Python 这一端的行为，避免两边协议悄悄漂移：

* 命令分发：宿主命令（ping/health/config/logs/shutdown）与转发命令（start/
  stop/set_*）必须各归各位；
* 响应形状：/api/health 的字段必须与迁移前的 FastAPI 版本一致；
* 转发命令必须真的落到 Supervisor 的共享状态上（不是假动作）。

用 ``--no-services`` 等价形态构造，所以不依赖模型、摄像头、声卡。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CONFIG = str(ROOT / "configs" / "default.yaml")


def make_host():
    """构造一个只开控制通道、不拉起模型进程的宿主。"""
    from services.runtime import RuntimeHost

    return RuntimeHost(CONFIG, "mirror", with_services=False)


def call(host, cmd: str, payload: dict | None = None, rid: str = "1"):
    req = {"id": rid, "cmd": cmd}
    if payload is not None:
        req["payload"] = payload
    return host.dispatch(json.dumps(req).encode("utf-8"))


class TestDispatch:
    def test_ping(self):
        resp, exiting = call(make_host(), "ping")
        assert resp["ok"] is True and resp["data"]["pong"] is True
        assert exiting is False

    def test_bad_json_is_reported_not_raised(self):
        host = make_host()
        resp, exiting = host.dispatch(b"{not json")
        assert resp["ok"] is False and "bad json" in resp["error"]
        assert exiting is False
        assert host.stop_reason is None

    def test_response_echoes_request_id(self):
        resp, _ = call(make_host(), "ping", rid="abc-42")
        assert resp["id"] == "abc-42"


class TestHealthShape:
    def test_fields_match_legacy_control_plane(self):
        """字段必须与迁移前 services/control/main.py 的 /api/health 对齐。"""
        resp, _ = call(make_host(), "health")
        data = resp["data"]
        assert {"healthy", "state", "supervisor", "stages", "gpu", "ts_ns"} <= set(data)
        assert {"running", "mode", "pitch", "mute", "buffer_ms"} <= set(data["state"])

    def test_no_services_flag_spawns_nothing(self):
        resp, _ = call(make_host(), "health")
        assert resp["data"]["state"]["running"] is False
        assert resp["data"]["state"]["mode"] == "idle"
        assert resp["data"]["supervisor"]["processes"] == {}
        assert resp["data"]["healthy"] is False


class TestForwardedCommands:
    def test_set_buffer_reaches_shared_state(self):
        """转发命令必须真的改到 Supervisor 的共享状态，而不是只回个 ok。"""
        host = make_host()
        before = host.supervisor.state.buffer_ms

        resp, _ = call(host, "set_buffer", {"ms": 120})
        assert resp["ok"] is True
        assert host.supervisor.state.buffer_ms == 120
        assert resp["data"]["state"]["buffer_ms"] == 120

        call(host, "set_buffer", {"ms": before})          # 还原
        assert host.supervisor.state.buffer_ms == before

    def test_set_pitch_and_mute(self):
        host = make_host()
        call(host, "set_pitch", {"value": 5})
        call(host, "mute", {"value": True})
        assert host.supervisor.state.pitch == 5
        assert host.supervisor.state.mute is True

    def test_start_stop_toggle_running_flag(self):
        host = make_host()
        resp, _ = call(host, "stop")
        assert resp["ok"] is True
        assert host.started is False


class TestConfigAndLogs:
    def test_config_sections(self):
        resp, _ = call(make_host(), "config")
        data = resp["data"]
        assert {"video", "audio", "sync", "control", "avatar", "dialogue"} <= set(data)
        assert data["video"]["width"] == 1280

    def test_logs_returns_string(self):
        resp, _ = call(make_host(), "logs", {"n": 5})
        assert isinstance(resp["data"]["lines"], str)


class TestShutdown:
    def test_shutdown_requests_exit(self):
        host = make_host()
        resp, exiting = call(host, "shutdown")
        assert resp["ok"] is True and exiting is True
        assert host.stop_reason == "shutdown requested"
