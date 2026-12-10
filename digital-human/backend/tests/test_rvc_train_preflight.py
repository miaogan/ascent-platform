# -*- coding: utf-8 -*-
"""rvc_train.py 的前置校验：缺什么必须立刻 [ERROR]，尤其是不许静默从零训练。

为什么值得单独测：底模 ``f0G/f0D`` 缺失时 ``train.py`` 只是不带 ``-pg/-pd``，
**不报错也不告警**，用户会花几十分钟训出一个音色完全不对的模型，而且无从察觉。
这类"成功但结果废了"的失败必须由前置校验拦住。

测试不依赖 torch / cv2：直接调 ``_preflight``，并把 torch 探测打桩成"有"。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "rvc_train.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("rvc_train_under_test", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def mod(monkeypatch):
    m = _load_module()
    # 解释器探测打桩：本测试只关心权重与模板，不要求测试环境装 torch。
    monkeypatch.setattr(m.importlib.util, "find_spec", lambda name: object())
    return m


def _fake_rvc(root: Path, *, hubert=True, rmvpe=True, template=True,
              pretrained=True, sr: str = "40k") -> Path:
    """搭一个只含校验所需文件的假 RVC 根目录。"""
    for rel in ("train/preprocess.py", "train/dataset/extract_f0.py",
                "train/dataset/extract_hubert_feature.py", "train/train.py",
                "train/train_index.py"):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("", encoding="utf-8")

    if hubert:
        d = root / "assets" / "hubert_base"
        d.mkdir(parents=True, exist_ok=True)
        (d / "config.json").write_text("{}", encoding="utf-8")
        (d / "pytorch_model.bin").write_bytes(b"")
    if rmvpe:
        d = root / "assets" / "rmvpe"
        d.mkdir(parents=True, exist_ok=True)
        (d / "rmvpe.pt").write_bytes(b"")
    if template:
        d = root / "configs" / "v1"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{sr}.json").write_text("{}", encoding="utf-8")
    if pretrained:
        d = root / "assets" / "pretrained_v2"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"f0G{sr}.pth").write_bytes(b"")
        (d / f"f0D{sr}.pth").write_bytes(b"")
    return root


def _dataset(root: Path) -> tuple[Path, list[Path]]:
    ds = root / "ds"
    ds.mkdir(parents=True, exist_ok=True)
    wav = ds / "a.wav"
    wav.write_bytes(b"")
    return ds, [wav]


def test_全部齐备时返回底模(tmp_path, mod):
    rvc = _fake_rvc(tmp_path / "rvc")
    ds, files = _dataset(tmp_path)
    pg, pd = mod._preflight(rvc, ds, files, "40k", "v2", allow_scratch=False)
    assert pg is not None and pg.name == "f0G40k.pth"
    assert pd is not None and pd.name == "f0D40k.pth"


def test_缺底模默认拒绝而不是静默从零训练(tmp_path, mod):
    rvc = _fake_rvc(tmp_path / "rvc", pretrained=False)
    ds, files = _dataset(tmp_path)
    with pytest.raises(SystemExit) as e:
        mod._preflight(rvc, ds, files, "40k", "v2", allow_scratch=False)
    assert e.value.code == 2


def test_显式_allow_scratch_才允许从零训练(tmp_path, mod, capsys):
    rvc = _fake_rvc(tmp_path / "rvc", pretrained=False)
    ds, files = _dataset(tmp_path)
    pg, pd = mod._preflight(rvc, ds, files, "40k", "v2", allow_scratch=True)
    assert pg is None and pd is None          # 调用方据此不加 -pg/-pd
    assert "从随机初始化" in capsys.readouterr().out


def test_缺_hubert_权重被拒(tmp_path, mod):
    rvc = _fake_rvc(tmp_path / "rvc")
    (rvc / "assets" / "hubert_base" / "pytorch_model.bin").unlink()
    ds, files = _dataset(tmp_path)
    with pytest.raises(SystemExit):
        mod._preflight(rvc, ds, files, "40k", "v2", allow_scratch=False)


def test_只有_config_没有权重也算缺(tmp_path, mod):
    """config.json 在但权重不在时，Transformers 仍会失败——不能只看 config。"""
    rvc = _fake_rvc(tmp_path / "rvc", hubert=False)
    d = rvc / "assets" / "hubert_base"
    d.mkdir(parents=True, exist_ok=True)
    (d / "config.json").write_text("{}", encoding="utf-8")
    ds, files = _dataset(tmp_path)
    with pytest.raises(SystemExit):
        mod._preflight(rvc, ds, files, "40k", "v2", allow_scratch=False)


def test_缺_rmvpe_被拒(tmp_path, mod):
    rvc = _fake_rvc(tmp_path / "rvc", rmvpe=False)
    ds, files = _dataset(tmp_path)
    with pytest.raises(SystemExit):
        mod._preflight(rvc, ds, files, "40k", "v2", allow_scratch=False)


def test_缺配置模板被拒(tmp_path, mod):
    rvc = _fake_rvc(tmp_path / "rvc", template=False)
    ds, files = _dataset(tmp_path)
    with pytest.raises(SystemExit):
        mod._preflight(rvc, ds, files, "40k", "v2", allow_scratch=False)


def test_解释器没有_torch_时拒绝(tmp_path, monkeypatch):
    """不给 torch 打桩：测试环境本来就没有 torch，必须拦住。"""
    m = _load_module()
    monkeypatch.setattr(m.importlib.util, "find_spec", lambda name: None)
    rvc = _fake_rvc(tmp_path / "rvc")
    ds, files = _dataset(tmp_path)
    with pytest.raises(SystemExit) as e:
        m._preflight(rvc, ds, files, "40k", "v2", allow_scratch=False)
    assert e.value.code == 2


def test_时长优先读_audit_audio_清单(tmp_path, mod):
    """manifest.json 存在时用它的净值，而不是按文件大小猜。"""
    import json

    rvc = _fake_rvc(tmp_path / "rvc")
    ds = tmp_path / "ds"
    ds.mkdir()
    wav = ds / "a.wav"
    wav.write_bytes(b"")
    (ds / "manifest.json").write_text(json.dumps({
        "segments": [
            {"start_s": 0.0, "end_s": 300.0},
            {"start_s": 400.0, "end_s": 700.0},
        ]
    }), encoding="utf-8")
    assert mod._dataset_seconds(ds, [wav]) == pytest.approx(600.0)


def test_清单损坏时退回按_wav_头统计(tmp_path, mod):
    rvc = _fake_rvc(tmp_path / "rvc")
    ds = tmp_path / "ds"
    ds.mkdir()
    (ds / "manifest.json").write_text("{ 不是 JSON", encoding="utf-8")
    # 没有可读 wav 时返回 None，调用方会提示"数不出时长"而不是报错
    assert mod._dataset_seconds(ds, [ds / "missing.wav"]) is None


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
