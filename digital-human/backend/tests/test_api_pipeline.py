"""克隆声音流水线 API（/pipeline/*）契约测试。

策略：不真跑 subprocess（fetch_resources 要联网下几个 GB），
status/log 用真实 build_items 与内存态断言；run 用一个会立即返回的假步骤
（monkeypatch _PIPELINE_STEPS 塞一条 echo），验证"白名单触发 + 日志缓冲 + 完成清理"。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / ".."
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


@pytest.fixture
def client():
    import services.api.main as api_main
    api_main._state.clear()
    api_main._state["memory_path"] = ":memory:"
    api_main._state["config_path"] = str(ROOT / "configs" / "default.yaml")
    from libs.cortex import Cortex, ToolGateway
    api_main._state["cortex"] = Cortex(gateway=ToolGateway(memory_path=":memory:"))
    api_main._state["memory_store"] = None
    api_main._state["startup_ts"] = 0
    api_main._PIPELINE_RUNNING.clear()
    with TestClient(api_main.app) as c:
        yield c
    api_main._PIPELINE_RUNNING.clear()


class TestStatus:
    def test_status_shape(self, client):
        r = client.get("/pipeline/status")
        assert r.status_code == 200
        body = r.json()
        assert {"items", "ready", "total", "blocking",
                "manual_blocking", "steps"} <= set(body)
        assert isinstance(body["items"], list) and body["total"] == len(body["items"])
        # 每一项的字段契约
        it = body["items"][0]
        assert {"key", "kind", "title", "ready", "detail",
                "need_for", "how", "target"} <= set(it)
        # 可执行步骤白名单要暴露给前端
        keys = {s["key"] for s in body["steps"]}
        assert "make_reference" in keys and "fetch_resources" in keys

    def test_status_kinds_valid(self, client):
        body = client.get("/pipeline/status").json()
        for it in body["items"]:
            assert it["kind"] in ("AUTO", "MANUAL", "ENV", "INFO")

    def test_ready_item_has_empty_how(self, client):
        """已就绪项不该再回"怎么补"（避免误导用户重装）。"""
        body = client.get("/pipeline/status").json()
        for it in body["items"]:
            if it["ready"]:
                assert it["how"] == ""


class TestRunWhitelist:
    def test_unknown_step_rejected(self, client):
        r = client.post("/pipeline/run", json={"step": "rm_rf"})
        assert r.status_code == 400 and "未知步骤" in r.json()["detail"]

    def test_run_echo_step_and_log(self, client):
        """塞一条立即返回的假步骤，验证触发→日志→完成清理全链。"""
        import asyncio
        import time as _time
        import services.api.main as api_main
        api_main._PIPELINE_STEPS["_echo"] = {
            "title": "测试回显", "note": "",
            "cmd": [sys.executable, "-c", "print('hello-pipeline')"],
        }
        try:
            r = client.post("/pipeline/run", json={"step": "_echo"})
            assert r.status_code == 200 and r.json()["ok"] and r.json()["running"]

            # 轮询直到完成（subprocess 是异步的，最多等 10s）
            final = None
            for _ in range(100):
                lg = client.get("/pipeline/log", params={"step": "_echo"}).json()
                if lg["done"]:
                    final = lg
                    break
                _time.sleep(0.1)
            assert final is not None, "步骤 10s 内未完成"
            assert final["returncode"] == 0
            assert any("hello-pipeline" in ln for ln in final["log"])

            # 读走最终态后应被清理，允许重跑
            lg2 = client.get("/pipeline/log", params={"step": "_echo"}).json()
            assert lg2["running"] is False
        finally:
            api_main._PIPELINE_STEPS.pop("_echo", None)

    def test_duplicate_run_rejected(self, client):
        import services.api.main as api_main
        # 手工占位一个"正在跑"的标记
        api_main._PIPELINE_RUNNING["make_reference"] = {
            "log": [], "done": False, "returncode": None,
            "started_ms": 0, "title": "x"}
        try:
            r = client.post("/pipeline/run", json={"step": "make_reference"})
            assert r.json()["ok"] is False and "正在运行" in r.json()["reason"]
        finally:
            api_main._PIPELINE_RUNNING.clear()

    def test_log_for_idle_step(self, client):
        r = client.get("/pipeline/log", params={"step": "make_reference"})
        assert r.json()["running"] is False and r.json()["done"] is True
