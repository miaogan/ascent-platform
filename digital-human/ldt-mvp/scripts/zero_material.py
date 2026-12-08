# -*- coding: utf-8 -*-
"""零素材路线判定：给素材盘点脚本一个统一的口径。

背景
----
项目早就支持「不用任何本人素材」：

* 形象 ``avatar.portrait_source: synthetic`` + 仓库自带的
  ``data/figure/portrait_synthetic.jpg``；
* 音色 ``dialogue.tts_engine: kokoro``（或 ``edge``）——模型预置音色，
  不要本人参考音和逐字稿。

但 ``check_assets.py`` / ``bootstrap_min_assets.py`` 很久以前写死只认
``portrait.jpg`` 和 ``prompt_10s.wav``，于是用户按零素材路线配好后跑盘点，
仍被报「缺必需素材」。**能力做完了，验收工具还在说没做完**——这类问题最伤信任。

为什么要读配置而不是"文件在就算"
--------------------------------
本机可能同时存在 synthetic 底图和旧配置。若只看文件存在就宣布零素材生效，
用户其实还在用 cosyvoice（要参考音），盘点就会漏报真实缺口。所以两个条件都看：
配置选了零素材 **且** 对应产物存在。配置读不到时保守返回 False（照旧报缺口），
不把"读不到配置"当成"已零素材"。

本模块只依赖标准库 + PyYAML（配置层已依赖），不 import 项目业务模块，
这样盘点脚本在最小环境里也能跑。
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SYNTHETIC_PORTRAIT = "data/figure/portrait_synthetic.jpg"
PERSONAL_PORTRAIT = "data/figure/portrait.jpg"
PROMPT_WAV = "data/consent/prompt_10s.wav"

# 这些引擎不需要本人录音。cosyvoice / gptsovits 是克隆路线，要参考音 + 逐字稿。
_ZERO_TTS_ENGINES = frozenset({"kokoro", "edge", "none"})


def zero_material_flags(root: Path | None = None) -> tuple[bool, bool]:
    """返回 ``(零素材形象已生效, 零素材音色已生效)``。

    ``root`` 可注入，便于测试用临时目录造配置而不碰真实 default.yaml。
    """
    base = Path(root) if root is not None else ROOT
    cfg = base / "configs" / "default.yaml"
    if not cfg.is_file():
        cfg = base / "configs" / "default.example.yaml"
    try:
        import yaml
        data = yaml.safe_load(cfg.read_text(encoding="utf-8")) or {}
    except Exception:                                  # noqa: BLE001
        return False, False

    avatar = data.get("avatar") or {}
    dialogue = data.get("dialogue") or {}

    portrait_source = str(avatar.get("portrait_source", "")).strip().lower()
    portrait_ok = portrait_source == "synthetic" and (
        (base / SYNTHETIC_PORTRAIT).is_file()
    )

    engine = str(dialogue.get("tts_engine", "")).strip().lower()
    tts_ok = engine in _ZERO_TTS_ENGINES

    return portrait_ok, tts_ok
