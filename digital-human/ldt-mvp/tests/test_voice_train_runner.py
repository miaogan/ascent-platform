# -*- coding: utf-8 -*-
"""RVC 训练执行器（libs/voice_train_runner.py）的路径与 demo 契约。

背景：2026-11-21 首次真训练跑通前，这条链路从没被端到端验证过，连查出四个坑：
1. 训练子进程缺 PYTHONPATH / 用 `python train/xxx.py` 造成 `import train` 循环导入；
2. `.venv-ml` 缺 tensorboard；
3. 训练成功不生成 demo（`demo_audio_path=None`）→ 试听必 404；
4. `_rel()` 先按仓库根算，而 demo 端点按 ldt-mvp 解析 → 路径多一层 `ldt-mvp/`。

本文件钉住第 4 条与第 3 条的降级语义（demo 失败不能把训练判失败）。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from libs import voice_train_runner as vtr  # noqa: E402


def test_rel_prefers_ldt_mvp_root():
    """demo 在 ldt-mvp 下时，落库路径必须是相对 ldt-mvp 的。

    消费方 `api.ROOT` 就是 ldt-mvp；若这里先按仓库根返回 `ldt-mvp\\out\\...`，
    端点拼完会变成 `ldt-mvp\\ldt-mvp\\out\\...` → 试听 404（实测踩过）。
    """
    p = ROOT / "out" / "voice-models" / "vm-x" / "demo.wav"
    rel = vtr._rel(str(p))
    assert not rel.startswith("ldt-mvp"), rel
    assert rel.replace("\\", "/").endswith("out/voice-models/vm-x/demo.wav")


def test_rel_falls_back_to_repo_root_for_third_party():
    """权重在 third_party（ldt-mvp 外）→ 退到仓库根相对路径。"""
    p = vtr.REPO / "third_party" / "Retrieval-based-Voice-Conversion-WebUI" / "assets" / "weights" / "x.pth"
    rel = vtr._rel(str(p)).replace("\\", "/")
    assert rel.startswith("third_party/"), rel


def test_rel_passthrough_outside_repo(tmp_path):
    p = tmp_path / "somewhere" / "demo.wav"
    assert vtr._rel(str(p)) == str(p)


def test_render_demo_returns_empty_when_model_missing(monkeypatch):
    """模型取不到 / 没有参考音 → 安静返回空，绝不抛（训练已成功不能翻车）。"""
    monkeypatch.setattr(vtr.voice_model_pg, "get",
                        lambda mid: (_ for _ in ()).throw(RuntimeError("db down")))
    assert vtr._render_demo("vm-none", "/tmp/x.pth", "") == ("", "")


def test_render_demo_returns_empty_when_ref_missing(monkeypatch, tmp_path):
    class _M:
        ref_audio_path = str(tmp_path / "nope.wav")
        ref_text = ""

    monkeypatch.setattr(vtr.voice_model_pg, "get", lambda mid: _M())
    assert vtr._render_demo("vm-none", "/tmp/x.pth", "") == ("", "")
