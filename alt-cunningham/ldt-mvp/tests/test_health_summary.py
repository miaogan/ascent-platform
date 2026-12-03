"""/health 的 summary：关键结论不能被 memory.by_* 统计桶淹没。

P2-1/P2-4：状态页要能一眼看出"当前真正用哪个引擎、为什么退到 Edge、
配置改了没重启"。这两个用例钉住字段存在与类型，具体降级原因由
_tts_status 的 fallback_reason 提供（真机上已实测带出 "No module named torch"）。
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / ".."
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from services.api import _app_ctx as api


@pytest.fixture
def client():
    """只清空 _state，不预置任何键。

    lifespan 第一行就会调 _load_state()；如果这里先塞了 memory_path 等值，
    守卫 `if _state: return` 会让它跳过，config_path / config_loaded_at 就永远
    不会被记录——测试会得到假象（source 走 fallback 字符串）而不是真实路径。
    """
    import services.api.main as m
    m._state.clear()
    with TestClient(m.app) as c:
        yield c


def test_health_exposes_summary(client):
    d = client.get("/health").json()
    s = d["summary"]
    assert isinstance(s["tts"]["speaks"], bool)
    assert isinstance(s["tts"]["fallback"], bool)
    assert isinstance(s["degraded"], list)
    assert s["config"]["source"]          # 配置来源不能为空
    assert s["memory"]["backend"]         # PG / SQLite 要如实报
    assert "ready" in s["asr"]


def test_summary_reports_config_source_actually_loaded(client):
    """summary.config.source 必须来自 _load_state 记下的真实路径，别写死文件名。"""
    api._load_state()
    d = client.get("/health").json()
    src = d["summary"]["config"]["source"]
    assert src.endswith(".yaml")
    assert api._state.get("config_path"), "_load_state 没有记录实际配置路径"
    assert src == api._state["config_path"].replace("\\", "/").split("/")[-1]
