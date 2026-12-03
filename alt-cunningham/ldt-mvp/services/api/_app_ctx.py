"""路由模块访问 app 全局的惰性代理（消除循环导入，保住 monkeypatch）。

背景
----
按域拆分后，routers/*.py 需要访问 main.py 的全局（_state / _load_state /
require_role / ROLE_* / voice_model_pg ...）。早期写法是模块顶部
``import services.api.main as api``，但有两种加载路径会踩循环导入：

1. ``python -m services.api.main``（文档化的正式启动方式）：文件先作为
   ``__main__`` 执行，末尾 include_router 时 router 再 import
   ``services.api.main``，触发第二次加载；第一次还没走完 → 部分初始化模块。
2. pytest 里 ``import services.api.main``（正常单次加载）：本无问题，但要与
   路径 1 用同一套写法。

为什么不能用 ``from main import require_role``：那是导入时刻的符号副本，
测试 ``monkeypatch.setattr(api_main, "require_role", ...)`` 改的是模块属性，
副本看不到 → 测试崩。必须运行时属性查找。

本代理的方案
------------
router 顶部改为 ``from services.api import _app_ctx as api``。所有 ``api.xxx``
经过本模块的 ``__getattr__``，运行时从 sys.modules 里挑出**已初始化**的那份
main 模块（``-m`` 下是 ``__main__``，import 下是 ``services.api.main``），再取
属性。因为每次都是动态查属性，monkeypatch 到真正 main 模块对象上的新值可见。

判定"已初始化"：main 在定义完 _state / app 后才 include_router，所以当 router
首次请求属性时，正确的那份一定有 ``_state`` 与 ``app``。部分加载的那份没有。
"""
from __future__ import annotations

import sys
from types import ModuleType
from typing import Any


def _real_main() -> ModuleType:
    """返回已完成初始化的 api.main 模块对象（兼容 -m / import 两种加载路径）。"""
    # 候选：__main__ 与 services.api.main，取第一个带 _state + app 的（已初始化）。
    for name in ("services.api.main", "__main__"):
        mod = sys.modules.get(name)
        if mod is not None and hasattr(mod, "_state") and hasattr(mod, "app"):
            return mod
    # 兜底：都不完整（理论不该发生——router 只在 main 末尾被 import）。
    # 返回 services.api.main 让报错指向明确位置，而不是静默 None。
    mod = sys.modules.get("services.api.main")
    if mod is not None:
        return mod
    raise RuntimeError("api.main 尚未加载：router 只能由 main.py 挂载后使用")


def __getattr__(name: str) -> Any:
    return getattr(_real_main(), name)


def __dir__() -> list[str]:
    return sorted(dir(_real_main()))
