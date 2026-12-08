# -*- coding: utf-8 -*-
"""统一 Python 解释器探测（所有需要 torch 的子进程共用）。

为什么要有这个文件
------------------
项目里有三套跑在独立 venv 的重负载能力，曾经各自写死解释器路径：

* ``.venv-gpu``    —— Wav2Lip（cv2 / librosa）
* ``.venv-tts``    —— Kokoro 零素材 TTS
* ``.venv-singing``—— SoulX-Singer / RVC 唱歌

2026-11-21 把它们合并成一套 ``.venv-ml``（151 包，py3.11 + torch 2.6.0+cu124），
之后旧三套已实际删除（省约 15GB）。为避免"又冒出一个写死路径"，探测逻辑
收敛到这里，**唯一事实源**。

探测顺序（从上到下，命中即用）
------------------------------
1. ``LDT_ML_PYTHON``        —— 新环境变量，最高优先级
2. ``LDT_SINGING_PYTHON``   —— 旧环境变量，兼容保留（老脚本/老 CI）
3. ``.venv-ml``             —— 统一环境

旧三套 venv 与 conda 老路径的兼容回退已于 2026-11-21 清理时移除——
留着只会让人以为"还能跑"。conda 也早已卸载。

**绝不回退当前解释器**：API 主进程跑 py313 且刻意不装 torch，回退只会得到
更隐蔽的导入错误（这是唱歌引擎踩过的坑）。

用法
----
    from libs.pyenv import find_ml_python
    py = find_ml_python()          # 返回 str 路径，找不到返回 ""
"""
from __future__ import annotations

import os
from pathlib import Path


def _project_root() -> Path:
    """libs/ 的上一级是 backend/。"""
    return Path(__file__).resolve().parents[1]


def _venv_candidates(root: Path, name: str):
    """一个 venv 名在 Windows / POSIX 下的两种解释器布局。"""
    yield root / name / "Scripts" / "python.exe"
    yield root / name / "bin" / "python"


def find_ml_python() -> str:
    """找到能跑 torch 的解释器绝对路径，找不到返回空串。"""
    root = _project_root()

    # 1+2. 环境变量优先（新的、旧的都认）
    for key in ("LDT_ML_PYTHON", "LDT_SINGING_PYTHON"):
        val = os.environ.get(key, "").strip()
        if val and Path(val).is_file():
            return str(Path(val).resolve())

    # 3. 统一环境
    for c in _venv_candidates(root, ".venv-ml"):
        if c.is_file():
            return str(c.resolve())

    return ""


def ml_venv_dir() -> Path:
    """统一环境根目录（供装依赖 / 自检提示用）。"""
    return _project_root() / ".venv-ml"
