"""立绘检查：统一复用 ``scripts/prepare_portrait.py`` 的检查项。

向导选完候选图后必须过一遍这套检查（构图 / 嘴部 / 光照 / 分辨率 / 背景），
不合格时把每条 ``fix`` 原样带给用户变成「可执行的修改建议」，而不是只说
「图片不合格」。

cv2 或检查器不可用时返回 ``ok=None``（未检查），绝不伪造通过。
"""

from __future__ import annotations

import importlib.util
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any

_PREP_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "prepare_portrait.py"

# 与 prepare_portrait.py 的 CLI 一致：>=0.6 视为可用，>=0.8 视为很好
_PASS_SCORE = 0.6


@lru_cache(maxsize=1)
def _prepare_module() -> Any:
    spec = importlib.util.spec_from_file_location("ldt_prepare_portrait", _PREP_SCRIPT)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载检查脚本: {_PREP_SCRIPT}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def check_image(data: bytes, target_size: tuple[int, int] = (1280, 720)) -> dict[str, Any]:
    """检查一张立绘字节流。

    返回 ``{ok: bool|None, score: float|None, width, height, items, reason}``；
    ``ok=None`` 表示检查器不可用（未检查），前端应显示「未检查」而不是通过。
    """
    try:
        import cv2                                    # noqa: PLC0415  可选依赖
        import numpy as np                            # noqa: PLC0415
    except Exception as e:                            # noqa: BLE001
        return {"ok": None, "score": None, "items": [],
                "reason": f"检查器不可用（缺 cv2/numpy）：{e}"}

    img = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        return {"ok": False, "score": 0.0, "items": [{
            "name": "图片解码", "ok": False, "detail": "无法解码",
            "fix": "换一张 PNG / JPEG 图片",
        }], "reason": "图片解码失败"}

    try:
        res = _prepare_module().inspect(img, target_size)
    except Exception as e:                            # noqa: BLE001
        return {"ok": None, "score": None, "items": [],
                "reason": f"检查器执行失败：{e}"}

    score = float(res.get("score") or 0.0)
    return {
        "ok": score >= _PASS_SCORE,
        "score": round(score, 3),
        "width": res.get("width"), "height": res.get("height"),
        "items": res.get("items") or [],
        "reason": "" if score >= _PASS_SCORE else "部分检查未通过，按每条建议调整后可重新上传",
    }
