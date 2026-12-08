"""按域拆分的 APIRouter 集合。

背景
----
`services/api/main.py` 曾是 6260 行单文件、122 路由。按域把路由搬到这里，
main.py 只保留全局状态 / helper / Pydantic 模型 / app / lifespan / 挂载。

为什么路由函数体写 ``api.xxx`` 而不是 ``from main import xxx``
--------------------------------------------------------------
测试大量 ``monkeypatch.setattr(api_main, "require_role", ...)`` 与
``api_main._state[...]``。若用 `from main import require_role`，函数绑定的是
导入时刻的符号副本，patch 到 api_main 上的新对象不会被看到，测试全崩。
所有 router 顶部统一 ``from services.api import _app_ctx as api``，函数体
``api.require_role(...)`` 经 _app_ctx 的 __getattr__ 做运行时属性查找，patch 生效。

循环导入（曾踩坑，务必保持）
----------------------------
不能直接 ``import services.api.main as api``：文档化的启动方式
``python -m services.api.main`` 会把 main.py 先当 __main__ 执行，末尾
include_router 时 router 再 import services.api.main 触发第二次加载，拿到
部分初始化的模块 → AttributeError。`_app_ctx` 惰性代理运行时从 sys.modules
挑出已初始化（带 _state + app）的那份 main，兼容 -m 与 import 两种路径。
"""
