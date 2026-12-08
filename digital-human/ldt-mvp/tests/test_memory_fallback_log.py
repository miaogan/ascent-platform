"""PG → SQLite 降级必须留日志。

项目里其它降级点都有 fallback_reason 或 warning，唯独存储降级原来是
`except Exception: pass`——用户以为数据进了 PG，实际换到 SQLite，事后
没有任何线索。这三个用例钉住"该响的响、不该响的别响"。
"""
import logging
import sys
import types

from libs import memory


def test_pg_failure_logs_actionable_warning(tmp_path, monkeypatch, caplog):
    """连不上 PG 时必须 WARNING，且要说清后果与怎么排查。"""
    # sys.modules 里放 None → from libs.memory_pg import ... 必抛 ImportError
    monkeypatch.setitem(sys.modules, "libs.memory_pg", None)
    with caplog.at_level(logging.WARNING, logger="memory"):
        store = memory.make_memory_store(tmp_path / "m.db", prefer_pg=True)

    assert type(store).__name__ == "MemoryStore", type(store)
    text = caplog.text
    assert "PG 不可用" in text
    assert "回退 SQLite" in text
    # 带上真实异常类型（sys.modules 置 None 时是 ModuleNotFoundError，
    # 真实连不上则是 OperationalError）——别只说"失败了"
    assert "Error" in text
    assert "跨进程" in text                # 说清后果
    assert "localhost:5432" in text       # 说清怎么查


def test_pg_success_stays_quiet(tmp_path, monkeypatch, caplog):
    """PG 正常时不能误报降级——否则告警就成了噪音。"""
    fake = types.ModuleType("libs.memory_pg")

    class FakePG:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    fake.MemoryStorePG = FakePG
    monkeypatch.setitem(sys.modules, "libs.memory_pg", fake)
    with caplog.at_level(logging.WARNING, logger="memory"):
        store = memory.make_memory_store(tmp_path / "m.db", prefer_pg=True)

    assert isinstance(store, FakePG)
    assert "回退 SQLite" not in caplog.text


def test_explicit_sqlite_is_not_a_fallback(tmp_path, monkeypatch, caplog):
    """LDT_USE_PG=0 是主动选择，不是降级，不该打 WARNING 吓人。"""
    monkeypatch.setenv("LDT_USE_PG", "0")
    with caplog.at_level(logging.WARNING, logger="memory"):
        store = memory.make_memory_store(tmp_path / "m.db")

    assert type(store).__name__ == "MemoryStore", type(store)
    assert "回退 SQLite" not in caplog.text
