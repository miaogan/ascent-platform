# -*- coding: utf-8 -*-
"""两套记忆后端的接口一致性（防漂移闸门）。

为什么需要这个测试：PG 后端（``libs/memory_pg.py``）是后加的，靠人肉保持与
SQLite 后端（``libs/memory.py``）接口一致。已经出过一次真实事故：

    ``MemoryStorePG.add_fact()`` 没有 ``actor`` 参数，而 API 层
    （``services/api/main.py`` 的 ``_write_fact``）按 SQLite 的签名传了它，
    结果 ``/memory/fact`` 直接 500 —— 写入记忆的核心端点完全不可用。

更糟的是**全量测试当时是绿的**：conftest 把 ``LDT_USE_PG`` 关成了 0，
测试根本走不到 PG 这条路径。和「Go 验证必须 -count=1」是同一类假绿。

所以这里把「接口一致性」写成可执行的断言，而不是靠记忆和纪律。
"""

from __future__ import annotations

import inspect

from libs.memory import MemoryStore
from libs.memory_pg import MemoryStorePG


def _public_methods(cls: type) -> set[str]:
    return {
        n for n in dir(cls)
        if not n.startswith("_") and callable(getattr(cls, n, None))
    }


def _params(cls: type, name: str) -> set[str] | None:
    fn = getattr(cls, name, None)
    if fn is None or not callable(fn):
        return None
    try:
        return set(inspect.signature(fn).parameters)
    except (TypeError, ValueError):
        return None


def test_pg_implements_every_sqlite_public_method() -> None:
    """PG 后端不能缺方法——SQLite 有的它都得有。"""
    missing = sorted(_public_methods(MemoryStore) - _public_methods(MemoryStorePG))
    assert not missing, f"MemoryStorePG 缺少方法：{missing}"


def _exposed_params(sig: inspect.Signature) -> set[str]:
    """调用方可能会传的参数名（含带默认值的可选参数）。"""
    return {
        p.name for p in sig.parameters.values()
        if p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD,
                      inspect.Parameter.KEYWORD_ONLY)
        and p.name != "self"
    }


def test_shared_methods_accept_the_same_arguments() -> None:
    """同名方法必须接受同样的参数——**可选参数也算**。

    事故复盘：``actor`` 是带默认值的可选参数，如果只校验必填参数就漏了。
    PG 版可以是 SQLite 版的**超集**（多带可选参数无害），
    但**缺任何一个**都会让调用方拿到 TypeError → 500。
    """
    problems: list[str] = []
    for name in sorted(_public_methods(MemoryStore) & _public_methods(MemoryStorePG)):
        sq = _exposed_params(inspect.signature(getattr(MemoryStore, name)))
        pgp = _exposed_params(inspect.signature(getattr(MemoryStorePG, name)))
        missing = sq - pgp
        if missing:
            problems.append(f"{name}(): PG 缺少参数 {sorted(missing)}")
    assert not problems, "接口漂移：\n  " + "\n  ".join(problems)
