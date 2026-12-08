# -*- coding: utf-8 -*-
"""生成一段"干净"的 TTS 克隆参考音（用于临时验证链路）。

    python scripts/make_tts_reference.py [输出.wav]

为什么需要这个脚本
------------------
CosyVoice2 的 LLM 是从参考音里学**说话节奏**的，不只是学音色。
曾经用一段 15 秒、里面有 6 段 0.3~0.7 秒长停顿的参考音，结果合成的每一句
都继承了这种拖沓：9 个字要说 8 秒、中间插 17~22 段停顿，实测只有 1.1 字/秒
（中文正常语速约 4~5 字/秒）。垃圾进，垃圾出。

所以这里刻意做两件事：
1. 文本里**一个标点都不放**，让 Edge 一口气读完，不在句间插停顿；
2. 生成后按能量掐掉首尾静音，并报告内部停顿结构，方便一眼确认干净程度。

⚠ 这是**临时方案**：产出的是 EdgeTTS 晓晓的音色，不是你自己的声音。
   真正要用必须自己录 5~10 秒干净普通话（见 data/consent/README.md），
   录好直接覆盖 data/consent/prompt_10s.wav 即可——那才是克隆的目标。
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys

VOICE = "zh-CN-XiaoxiaoNeural"
# 不用任何标点：Edge 遇到标点会插入停顿，而停顿会被 CosyVoice 学走。
# 这段内容和输出文件名一起打印，方便你直接抄进 configs 的 tts_prompt_text。
TEXT = (
    "今天天气真不错"
    "我们一起去外面走一走吧"
    "沿着江边慢慢地往前走"
    "风很轻天空也很蓝"
    "路边的花开得正好"
    "这样的日子让人心情很好"
)
RATE = "+8%"


def _silence_report(wav, sr, thr_ratio=0.03):
    """返回 (内部静音段列表)。短于 0.12s 的不算"停顿"。"""
    import numpy as np
    win = int(sr * 0.01)
    e = np.array([np.abs(wav[i:i + win]).mean()
                  for i in range(0, len(wav) - win, win)])
    loud = e > max(e.max() * thr_ratio, 1e-3)
    gaps, run = [], 0
    for v in loud:
        if not v:
            run += 1
        else:
            if run:
                gaps.append(run * win / sr)
            run = 0
    if run:
        gaps.append(run * win / sr)
    return gaps


def main() -> int:
    import numpy as np
    import soundfile as sf

    out = sys.argv[1] if len(sys.argv) > 1 else "data/consent/prompt_10s.wav"
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)

    import edge_tts

    raw = out + ".raw.mp3"
    asyncio.run(edge_tts.Communicate(TEXT, VOICE, rate=RATE).save(raw))

    wav_path = raw.replace(".mp3", ".wav")
    try:
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error",
                        "-i", raw, wav_path], check=True)
        path = wav_path
    except Exception:                                       # noqa: BLE001
        # 没有 ffmpeg 就直接读 mp3（libsndfile >= 1.1 能解码）
        path = raw

    w, sr = sf.read(path)
    if w.ndim > 1:
        w = w.mean(axis=1)
    print("原始 %.2fs / %dHz" % (len(w) / sr, sr))

    # 掐头去尾
    import numpy as np
    win = int(sr * 0.01)
    e = np.array([np.abs(w[i:i + win]).mean() for i in range(0, len(w) - win, win)])
    thr = max(e.max() * 0.03, 1e-3)
    idx = np.where(e > thr)[0]
    if len(idx) == 0:
        print("整段都是静音，放弃")
        return 1
    w = w[idx[0] * win:min((idx[-1] + 1) * win, len(w))]

    gaps = _silence_report(w, sr)
    big = [g for g in gaps if g >= 0.12]
    print("剪静音后 %.2fs / %dHz  内部静音 %d 段  ≥0.12s 的 %d 段  最长 %.2fs"
          % (len(w) / sr, sr, len(gaps), len(big), max(gaps) if gaps else 0))
    if len(big) > 6:
        print("⚠ 长停顿偏多，这段参考音会让合成结果变拖沓——建议换一段连贯的")

    if sr != 16000:                       # CosyVoice 要求 16kHz 单声道
        n = int(len(w) * 16000 / sr)
        w = np.interp(np.linspace(0, len(w) - 1, n),
                      np.arange(len(w)), w).astype("float32")
        sr = 16000
    w = (w / max(np.abs(w).max(), 1e-6) * 0.92).astype("float32")
    sf.write(out, w, sr)

    print()
    print("写出: %s  (%.2fs)" % (out, len(w) / sr))
    print("把这段一字不差地填进 configs 的 tts_prompt_text：")
    print("    %s" % TEXT)
    for p in (raw, wav_path):
        if os.path.exists(p):
            os.remove(p)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
