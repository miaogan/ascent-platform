"""r153 P0 修复回归：内置 Key 配额原子化。

`consume_ai_usage_quota` 把 check+写放进同一事务，并发调用不得突破上限。
（RAG 检索卸载出事件循环的回归见 tests/test_rag_api.py）
"""

import threading

import pytest

from app.core import repository
from app.core.config import get_settings
from app.core.errors import AI_QUOTA_EXCEEDED
from app.services.ai import user_ai


def test_quota_atomic_under_concurrency(tmp_db, monkeypatch: pytest.MonkeyPatch) -> None:
    """并发消费内置 Key 配额：n 个并发请求只能放行 limit 次，不多一次。

    旧实现 count→record 是两次独立事务，并发时多个线程可同时读到 used<limit
    再各自写入，导致放行次数 > limit。本用例用线程池制造真实并发来钉死该回归。
    """
    monkeypatch.setenv("SHARED_AI_DAILY_LIMIT", "3")
    get_settings.cache_clear()
    day = "2026-11-26"

    limit = 3
    attempts = 12
    barrier = threading.Barrier(attempts)
    results: list[bool] = []

    def worker() -> None:
        barrier.wait()  # 尽量同时冲过检查点，放大旧实现的竞态窗口
        results.append(repository.consume_ai_usage_quota("u-quota", day, limit))

    threads = [threading.Thread(target=worker) for _ in range(attempts)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sum(results) == limit, f"只允许放行 {limit} 次，实际 {sum(results)}"
    assert repository.count_ai_usage("u-quota", day) == limit, "落库条数必须等于放行数"


def test_quota_unlimited_when_limit_zero(tmp_db) -> None:
    """limit=0 表示不限量：任意次消费都成功且如实落库。"""
    day = "2026-11-26"
    for _ in range(5):
        assert repository.consume_ai_usage_quota("u-free", day, 0) is True
    assert repository.count_ai_usage("u-free", day) == 5


def test_consume_shared_quota_raises_when_exhausted(tmp_db, monkeypatch: pytest.MonkeyPatch) -> None:
    """user_ai 层：配额耗尽时把 False 转成 429 AI_QUOTA_EXCEEDED（文案保持中文）。"""
    monkeypatch.setenv("SHARED_AI_DAILY_LIMIT", "1")
    get_settings.cache_clear()
    user = {"id": "u-exhaust", "key_mode": "shared"}
    user_ai.consume_shared_quota(user)
    with pytest.raises(Exception) as exc:
        user_ai.consume_shared_quota(user)
    assert getattr(exc.value, "code", "") == AI_QUOTA_EXCEEDED
    assert "内置 AI" in getattr(exc.value, "message", "")
