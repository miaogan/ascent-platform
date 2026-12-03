#!/usr/bin/env python3
"""最小采集引导：把"跑通链路"所需的素材压到最低，并自动补上能补的占位。

两档
----
- **Tier 0 · 零自采**：不采任何本人素材。脚本自动生成
  占位人像 + 占位 10s 参考音 + 模板人格，让整条 AVATAR 链路立刻能跑起来。
  用途：先看效果 / 验证管线。代价：出来的不是"你"。
- **Tier 1 · 极简自采（约 25 分钟）**：脚本只做脚手架（目录、模板人格），
  **不伪造你的照片和声音**，而是把你要补的 2 个文件 + 命令直接列出来。

不做什么
--------
- 不下载模型权重（那是 `scripts/fetch_resources.py` 的活）。
- 不覆盖已存在的人格文件（要覆盖加 `--force`，会先备份 `.bak`）。
- 不给 Tier 1 造假的 `portrait.jpg` / 参考音（除非显式 `--allow-placeholder`）——
  免得你误把占位当成品。

用法
----
    python scripts/bootstrap_min_assets.py --tier 0
    python scripts/bootstrap_min_assets.py --tier 1
    python scripts/bootstrap_min_assets.py --tier 1 --portrait 我的照片.jpg
    python scripts/bootstrap_min_assets.py --tier 1 --template mirror --name 阿澈
    python scripts/bootstrap_min_assets.py --tier 0 --check      # 只看缺口，不写文件
"""
from __future__ import annotations

import argparse
import shutil
import sys
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PORTRAIT = ROOT / "data" / "figure" / "portrait.jpg"
SYNTHETIC_PORTRAIT = ROOT / "data" / "figure" / "portrait_synthetic.jpg"
PROMPT_WAV = ROOT / "data" / "consent" / "prompt_10s.wav"
PERSONA = ROOT / "data" / "persona" / "persona.yaml"

# 零素材路线判定与 check_assets.py 共用同一口径（见 scripts/zero_material.py）
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))
from zero_material import zero_material_flags  # noqa: E402

VIDEO_W, VIDEO_H = 1280, 720          # 与 configs/default.yaml 对齐
SAMPLE_RATE = 48000                   # configs 里的 audio.sample_rate

# 脚手架目录（空目录即够；模型目录交给 fetch_resources.py 填）
DATA_DIRS = [
    "data/figure", "data/consent", "data/persona", "data/memory", "data/reports",
    "data/raw/photos", "data/raw/videos", "data/raw/voice", "data/raw/singing",
]


def log(msg: str = "") -> None:
    print(msg, flush=True)


# ------------------------------------------------------------------ 生成
def ensure_dirs() -> None:
    for d in DATA_DIRS:
        (ROOT / d).mkdir(parents=True, exist_ok=True)


def make_placeholder_portrait(dst: Path, w: int = VIDEO_W, h: int = VIDEO_H) -> None:
    """画一张平面占位人像（脸宽约占画面 30%，贴合 prepare_portrait 的构图建议）。

    没有 InsightFace 时 libs/face_roi 会退回几何估计，占位图同样能跑；
    有检测器时因为不是真脸，可能仍走回退——这正是"占位"的预期行为。
    """
    import cv2

    img = np.zeros((h, w, 3), dtype="uint8")
    # 背景竖直渐变（浅灰 → 深灰）
    grad = np.linspace(205, 150, h, dtype="float32").reshape(h, 1, 1)
    img[:] = np.repeat(np.repeat(grad, w, axis=1), 3, axis=2).astype("uint8")

    cx, cy = w // 2, int(h * 0.52)
    fw, fh = int(w * 0.30), int(h * 0.52)                 # 脸宽占比 ≈30%
    cv2.ellipse(img, (cx, cy), (fw // 2, fh // 2), 0, 0, 360, (150, 180, 215), -1)  # 肤色(BGR)
    cv2.ellipse(img, (cx - fw // 4, cy - fh // 6), (11, 7), 0, 0, 360, (45, 45, 45), -1)
    cv2.ellipse(img, (cx + fw // 4, cy - fh // 6), (11, 7), 0, 0, 360, (45, 45, 45), -1)
    cv2.ellipse(img, (cx, cy + fh // 4), (int(fw * 0.18), 8), 0, 0, 360, (60, 60, 95), -1)  # 闭合嘴

    dst.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(dst), img)


def import_portrait(src: Path, dst: Path) -> None:
    """把用户指定的人像裁/缩到统一分辨率后落到 avatar.portrait。"""
    import cv2

    raw = cv2.imread(str(src), cv2.IMREAD_COLOR)
    if raw is None:
        raise FileNotFoundError(f"读不出图片: {src}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(dst), cv2.resize(raw, (VIDEO_W, VIDEO_H), interpolation=cv2.INTER_AREA))


def make_placeholder_wav(dst: Path, seconds: float = 10.0, sr: int = SAMPLE_RATE) -> None:
    """生成占位参考音：开头一声提示音 + 其余静音，16bit/48kHz/单声道。

    故意用提示音而不是纯静音——一眼就知道这是占位，不会被误当真实参考音。
    """
    n = int(sr * seconds)
    audio = np.zeros(n, dtype="float32")
    t = np.arange(int(sr * 0.2)) / sr
    audio[:len(t)] = 0.2 * np.sin(2 * np.pi * 440.0 * t)      # 0.2s 提示音

    dst.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(dst), "wb") as wp:
        wp.setnchannels(1)
        wp.setsampwidth(2)
        wp.setframerate(sr)
        wp.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())


def make_persona(dst: Path, template: str, name: str | None, force: bool) -> str:
    """从内置模板生成 persona.yaml。已存在则跳过（force 时先备份）。"""
    if dst.exists() and not force:
        return "exists"
    from libs.persona_compiler import build_from_template, write_persona_yaml, CompileError

    overrides = {"name": name} if name else {}
    try:
        struct = build_from_template(template, **overrides)
    except CompileError as e:
        raise SystemExit(f"模板 {template!r} 编译失败：{e}")
    if dst.exists():
        shutil.copy2(dst, dst.with_suffix(dst.suffix + ".bak"))
    write_persona_yaml(struct, dst)
    return "created"


# ------------------------------------------------------------------ 报告
def _rows() -> list[tuple[str, Path, bool, str]]:
    """(说明, 路径, 是否必需, 备注)。

    必需与否按**当前配置**分流：走零素材路线时不该再报"缺本人照片/录音"。
    但配置若仍是 cosyvoice，报缺参考音是准确的——不能因为仓库里有 synthetic
    底图就一刀切宣布"不用素材"，那样会漏报真实缺口。
    """
    zero_portrait, zero_tts = zero_material_flags(ROOT)
    if zero_portrait:
        portrait_row = ("底图（零素材，已随仓库提供）", SYNTHETIC_PORTRAIT, True,
                        "avatar.portrait_source=synthetic；不碰任何本人照片")
    else:
        portrait_row = ("底图（AVATAR 必需）", PORTRAIT, True,
                        "1 张正脸照 → prepare_portrait.py")
    if zero_tts:
        tts_row = ("TTS 参考音（仅 CosyVoice 克隆需要）", PROMPT_WAV, False,
                   "当前 tts_engine 用预置音色，不需要本人录音")
    else:
        tts_row = ("TTS 参考音（真发声必需）", PROMPT_WAV, True,
                   "10 秒干净录音；无则静音占位")
    return [
        portrait_row,
        tts_row,
        ("人格文件（LLM 必需）", PERSONA, True, "已可从模板生成，再按需微调"),
        ("换脸权重（仅 MIRROR）", ROOT / "models/face/inswapper_128.onnx", False,
         "只做 AVATAR 可不要；研究用途合规"),
        ("变声权重（仅 MIRROR）", ROOT / "models/rvc/self.pth", False,
         "只做 AVATAR 可不要（免录 10–30min + 免训练）"),
        ("ASR 模型（可选）", ROOT / "models/asr/large-v3-turbo", False,
         "fetch_resources.py --only asr"),
        ("TTS 模型（可选）", ROOT / "models/tts/CosyVoice2-0.5B", False,
         "fetch_resources.py --only tts"),
    ]


def report() -> None:
    log("\n素材缺口（✓ 就绪 / ✗ 缺）：")
    for label, p, needed, note in _rows():
        mark = "✓" if (p.exists() and (p.is_dir() or p.stat().st_size > 0)) else "✗"
        tag = "必需" if needed else "可选"
        log(f"  {mark} [{tag}] {label}\n        {p.relative_to(ROOT)}\n        备注：{note}")


# ------------------------------------------------------------------ 入口
def run(args) -> int:
    tier = args.tier
    if args.check:
        report()
        return 0

    ensure_dirs()
    log(f"== Tier {tier}：脚手架就绪 ==")

    # 1) 底图
    if args.portrait:
        import_portrait(Path(args.portrait), PORTRAIT)
        log(f"  ✓ 底图 ← 你的照片 {args.portrait}")
    elif PORTRAIT.exists() and not args.force:
        log(f"  = 底图已存在，跳过（{PORTRAIT.relative_to(ROOT)}）")
    elif tier == 0 or args.allow_placeholder:
        make_placeholder_portrait(PORTRAIT)
        log(f"  + 生成占位底图 → {PORTRAIT.relative_to(ROOT)}（非真脸，仅供跑通）")
    else:
        log("  ✗ 底图缺失：Tier 1 需要你自己的照片（不伪造）。补法：")
        log("      python scripts/prepare_portrait.py --input 你的照片.jpg \\")
        log(f"        --output {PORTRAIT.relative_to(ROOT)} --face-ratio 0.30 --preview")

    # 2) 参考音
    if PROMPT_WAV.exists() and not args.force:
        log(f"  = 参考音已存在，跳过（{PROMPT_WAV.relative_to(ROOT)}）")
    elif tier == 0 or args.allow_placeholder:
        make_placeholder_wav(PROMPT_WAV)
        log(f"  + 生成占位参考音 → {PROMPT_WAV.relative_to(ROOT)}（提示音+静音，非真人声）")
    else:
        log("  ✗ 参考音缺失：Tier 1 需要你录 10 秒（16bit / 48kHz / 单声道）：")
        log(f"      放到 {PROMPT_WAV.relative_to(ROOT)}")
        log("      要点：安静环境、正常语速、一句话完整、别用微信语音。")

    # 3) 人格
    try:
        st = make_persona(PERSONA, args.template, args.name, args.force)
        log({"exists": f"  = 人格已存在，跳过（{PERSONA.relative_to(ROOT)}）",
             "created": f"  + 从模板 {args.template!r} 生成人格 → {PERSONA.relative_to(ROOT)}"
             }.get(st, f"  · 人格：{st}"))
        if st == "created":
            log("      （模板已可通过校验；想更像你，改 voice.base_tone / verbal_tics 即可，"
                "或用 `python -m scripts.persona_builder run-quiz` 走问卷）")
    except SystemExit as e:
        log(f"  ! {e}")

    report()

    if tier == 0:
        log("\nTier 0 完成：零自采即可跑。下一步——")
        log("  1) python scripts/fetch_resources.py --only tts,asr   # 想要真声音再拉模型")
        log("  2) python scripts/fetch_resources.py --only face      # 想要真口型检测")
        log("  3) python -m services.supervisor --config configs/default.yaml --dry-run")
        log("  注：占位素材只是让链路不空转；真要「像你」，请按下面 Tier 1 补 2 个文件。")
    else:
        log("\nTier 1 还差 2 样（约 25 分钟）：底图照片 + 10 秒参考音。补齐即跑。")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        description="最小采集引导：Tier 0（零自采）/ Tier 1（极简自采）",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--tier", type=int, choices=(0, 1), default=1, help="0=零自采，1=极简自采")
    p.add_argument("--portrait", default="", help="你的照片路径（会缩放后落到 data/figure/portrait.jpg）")
    p.add_argument("--template", default="mirror", choices=("ultron", "silverhand", "mirror"),
                   help="人格模板（默认 mirror：像你但不假装是你）")
    p.add_argument("--name", default="", help="人格名字（覆盖模板默认名）")
    p.add_argument("--allow-placeholder", action="store_true",
                   help="Tier 1 下也生成占位底图/参考音（默认不生成，避免误当成品）")
    p.add_argument("--force", action="store_true", help="已存在的目标也重建（人格会先备份 .bak）")
    p.add_argument("--check", action="store_true", help="只检查缺口，不写任何文件")
    args = p.parse_args(argv)
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
