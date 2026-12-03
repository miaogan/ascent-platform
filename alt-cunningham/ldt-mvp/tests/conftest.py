# -*- coding: utf-8 -*-
"""全局测试夹具：强制记忆/人格层走 SQLite/YAML，与真实 PG 隔离。

背景（2026-10-25 PG 容器实测抓到的串扰）：`libs/personas._USE_PG` 缺省开，
容器在跑时 `_pg_available()` 返回 True——没显式传 root 的测试会读写真实 PG
（审核器装进 PG、沙箱晋级写 PG 行、快照从 PG 导出），污染真实库且断言失败
（tmp YAML 里没有晋级产物）。此前全绿只是因为容器没起。

修法：会话级 `LDT_USE_PG=0`，在任何 libs 模块被导入前设置（conftest 先于
测试模块加载）。需要真实 PG 的测试文件（test_ip_project.py）不受影响——
它显式连 PG（ip_project_pg 直连，不看该开关）且自带 skipif。
"""
import os
from pathlib import Path

os.environ.setdefault("LDT_USE_PG", "0")

# numba 默认把编译缓存写进**被装饰函数所在包**的 __pycache__（这里是
# site-packages/librosa/...）。它建探测文件时带 O_TEMPORARY（Windows
# 关闭即删），而 conda 环境目录对这类创建返回 PermissionError；tempfile
# 会换个随机名重试 TMP_MAX(10000) 次，每次几秒——表现就是"整套测试串跑
# 卡在某个用例上十几分钟不动"（实测卡点：test_avatar_engines 里 wav2lip
# 推理懒加载 librosa.feature）。把缓存目录指到项目内可写路径即可绕开。
_NUMBA_CACHE = Path(__file__).resolve().parents[2] / "outputs" / "_cache" / "numba"
_NUMBA_CACHE.mkdir(parents=True, exist_ok=True)
os.environ.setdefault("NUMBA_CACHE_DIR", str(_NUMBA_CACHE))


# ---------------------------------------------------------------- 测试基线落盘
# 为什么要在 conftest 里写文件：`/proposal/today/state` 想展示"当前测试基线"，
# 但跑一次全量要 80 秒，不可能每次开页面都跑。所以让 pytest 自己在结束时落一次盘，
# 页面读缓存——基线是"最近一次真实跑出来的"，不是谁手填的。
#
# 只在收集到足够多用例时才写：单跑一个文件（collected=5）不该把全量基线覆盖成
# "上次 5 条通过"，那会让「今天」档显示一个误导性的绿。
_BASELINE_MIN_CASES = 100
_BASELINE_PATH = Path(__file__).resolve().parents[1] / "data" / "pytest_baseline.json"


def pytest_sessionfinish(session, exitstatus):  # noqa: ARG001
    try:
        collected = int(getattr(session, "testscollected", 0) or 0)
        if collected < _BASELINE_MIN_CASES:
            return
        rep = session.config.pluginmanager.getplugin("terminalreporter")
        stats = getattr(rep, "stats", None) or {}
        payload = {
            "ts": int(__import__("time").time() * 1000),
            "passed": len(stats.get("passed", [])),
            "failed": len(stats.get("failed", [])) + len(stats.get("error", [])),
            "skipped": len(stats.get("skipped", [])),
            "collected": collected,
        }
        _BASELINE_PATH.parent.mkdir(parents=True, exist_ok=True)
        import json
        _BASELINE_PATH.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:                                      # noqa: BLE001
        pass                                               # 落盘失败绝不影响测试
