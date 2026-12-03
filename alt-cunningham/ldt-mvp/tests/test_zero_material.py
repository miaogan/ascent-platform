# -*- coding: utf-8 -*-
"""零素材路线盘点口径测试。

守的是一条很容易回退的契约：**能力做完了，盘点脚本不能还在说缺素材**。
`check_assets.py` / `bootstrap_min_assets.py` 过去写死只认 portrait.jpg 和
prompt_10s.wav，用户按零素材配好后跑盘点仍被报缺口。这里把判定口径钉住。

同时守住另一面：仓库里有 synthetic 底图**不等于**零素材已生效——
配置仍选 cosyvoice 时，参考音就是真缺口，不能为了"看起来全绿"而漏报。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / ".."
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from zero_material import zero_material_flags  # noqa: E402


def _write_cfg(tmp_path: Path, *, source: str, engine: str,
               name: str = "default.yaml") -> None:
    cfgdir = tmp_path / "configs"
    cfgdir.mkdir(exist_ok=True)
    (cfgdir / name).write_text(
        f"avatar:\n  portrait_source: {source}\n"
        f"dialogue:\n  tts_engine: {engine}\n",
        encoding="utf-8",
    )


def _fake_portrait(tmp_path: Path) -> None:
    p = tmp_path / "data" / "figure"
    p.mkdir(parents=True, exist_ok=True)
    (p / "portrait_synthetic.jpg").write_bytes(b"x" * 30000)


class TestZeroMaterialFlags:
    def test_full_zero_material(self, tmp_path):
        _write_cfg(tmp_path, source="synthetic", engine="kokoro")
        _fake_portrait(tmp_path)
        assert zero_material_flags(tmp_path) == (True, True)

    def test_edge_is_zero_material_too(self, tmp_path):
        _write_cfg(tmp_path, source="synthetic", engine="edge")
        _fake_portrait(tmp_path)
        assert zero_material_flags(tmp_path) == (True, True)

    def test_cosyvoice_still_needs_reference(self, tmp_path):
        """有 synthetic 底图但配置仍要克隆音色 —— 参考音是真缺口，不能漏报。"""
        _write_cfg(tmp_path, source="synthetic", engine="cosyvoice")
        _fake_portrait(tmp_path)
        assert zero_material_flags(tmp_path) == (True, False)

    def test_portrait_source_not_synthetic(self, tmp_path):
        _write_cfg(tmp_path, source="file", engine="kokoro")
        _fake_portrait(tmp_path)
        assert zero_material_flags(tmp_path) == (False, True)

    def test_synthetic_configured_but_file_missing(self, tmp_path):
        """只配了 synthetic 但没有产物，不能算就绪。"""
        _write_cfg(tmp_path, source="synthetic", engine="kokoro")
        assert zero_material_flags(tmp_path) == (False, True)

    def test_falls_back_to_example(self, tmp_path):
        """干净 clone 只有 default.example.yaml，也要能判定。"""
        _write_cfg(tmp_path, source="synthetic", engine="kokoro",
                   name="default.example.yaml")
        _fake_portrait(tmp_path)
        assert zero_material_flags(tmp_path) == (True, True)

    def test_missing_config_is_conservative(self, tmp_path):
        """读不到配置就照旧报缺口，不把"未知"当成"零素材已生效"。"""
        assert zero_material_flags(tmp_path) == (False, False)


class TestAssetScripts:
    def test_check_assets_targets_synthetic(self, monkeypatch, tmp_path):
        """盘点脚本的 portrait 项要指向 synthetic，不再写死本人照片。"""
        import check_assets
        monkeypatch.setattr(check_assets, "ROOT", tmp_path)
        monkeypatch.setattr(check_assets, "zero_material_flags",
                            lambda root=None: (True, True))
        items = {it.key: it for it in check_assets.build_items()}
        assert items["portrait"].target.endswith("portrait_synthetic.jpg")
        assert items["prompt_10s"].kind == check_assets.INFO   # 不计入阻塞

    def test_check_assets_keeps_personal_when_configured(self, monkeypatch, tmp_path):
        """反例：配置要克隆音色时，参考音必须仍是 MANUAL 阻塞项。"""
        import check_assets
        monkeypatch.setattr(check_assets, "ROOT", tmp_path)
        monkeypatch.setattr(check_assets, "zero_material_flags",
                            lambda root=None: (False, False))
        items = {it.key: it for it in check_assets.build_items()}
        assert items["portrait"].target.endswith("portrait.jpg")
        assert items["prompt_10s"].kind == check_assets.MANUAL

    def test_bootstrap_rows_follow_flags(self, monkeypatch):
        """bootstrap 的 --check 也走同一口径。"""
        import bootstrap_min_assets as b
        monkeypatch.setattr(b, "zero_material_flags", lambda root=None: (True, True))
        labels = [(label, needed) for label, _p, needed, _n in b._rows()]
        assert any("零素材" in label and needed for label, needed in labels)
        tts = [needed for label, needed in labels if "TTS 参考音" in label]
        assert tts == [False]
