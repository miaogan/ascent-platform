# -*- coding: utf-8 -*-
"""用 Whisper 把 TTS 的产出听写回来，跟原文对比，判断"到底说清楚没有"。

    python scripts/check_tts_output.py out/xxx.wav [原文]
    python scripts/check_tts_output.py out/          # 整个目录

为什么需要这个脚本
------------------
TTS 的质量**不能靠时长和 RMS 判断**。下面这些是真的踩过的坑：
  · 0.88 秒念完 9 个字——可能是说得飞快，也可能是含糊一片；
  · 8 秒念完 9 个字——可能是慢慢念，也可能是 7 秒在拖长气；
  · CosyVoice 的 instruct2 通道会把「用兴奋的语气说这句话」当正文念出来，
    而它听起来完全正常。
只有把音频转回文字、和原文比一下，才知道能不能用。
这个脚本就是干这个的：给 CER（字错误率）+ 实际语速（字/秒）。

依赖：pip install openai-whisper（见 requirements-cosyvoice.txt 第 3 步）
"""
from __future__ import annotations

import glob
import os
import re
import sys

import numpy as np
import soundfile as sf


def zh_chars(s: str) -> str:
    """只留中文字符 + 数字，用于比对。"""
    return "".join(re.findall(r"[\u4e00-\u9fff0-9]", s or ""))


def edit_distance(a: str, b: str) -> int:
    """字级别编辑距离（两串都短，用 O(n*m) 足够）。"""
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1,
                           prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def load_16k(path: str) -> tuple[np.ndarray, int]:
    w, sr = sf.read(path)
    if w.ndim > 1:
        w = w.mean(axis=1)
    if sr != 16000:
        n = int(len(w) * 16000 / sr)
        w = np.interp(np.linspace(0, len(w) - 1, n),
                      np.arange(len(w)), w).astype("float32")
    return w.astype("float32"), 16000


def main() -> int:
    import whisper

    args = sys.argv[1:]
    if not args:
        print(__doc__)
        return 2
    # 最后一个参数若不是 .wav，就当作"原文"
    expect = ""
    if args and not args[-1].lower().endswith(".wav"):
        expect = args.pop()

    files: list[str] = []
    for a in args:
        if os.path.isdir(a):
            files.extend(sorted(glob.glob(os.path.join(a, "**", "*.wav"),
                                          recursive=True)))
        else:
            files.append(a)
    if not files:
        print("没有找到 wav")
        return 2

    if expect and len(files) > 1:
        print("⚠ 给了 1 份原文但有 %d 个音频，只对得上其中一个。"
              "要逐个比对请分开跑。" % len(files))
        expect = ""

    print("加载 Whisper small ...", flush=True)
    model = whisper.load_model("small")

    print()
    print("%-30s %7s %7s %6s  %s" % ("文件", "时长", "字/秒", "CER", "听到"))
    print("-" * 100)
    worst = 0.0
    for p in files:
        w, sr = load_16k(p)
        mel = whisper.log_mel_spectrogram(whisper.pad_or_trim(w),
                                          model.dims.n_mels).to(model.device)
        heard = whisper.decode(
            model, mel,
            whisper.DecodingOptions(language="zh", fp16=False,
                                    without_timestamps=True,
                                    # 不加这句 Whisper 会输出**繁体**：
                                    # 完全正确的合成会被算成 45% 错字
                                    # （「谢谢」→「謝謝」）。喂一个简体前缀
                                    # 当上文，它就老老实实出简体。
                                    prompt="简体中文：")).text.strip()
        dur = len(w) / sr
        if expect:
            want, got = zh_chars(expect), zh_chars(heard)
            cer = edit_distance(want, got) / max(len(want), 1)
            worst = max(worst, cer)
            print("%-30s %6.2fs %6.2f %5.0f%%  %s"
                  % (os.path.basename(p), dur, len(want) / max(dur, 0.01),
                     cer * 100, heard))
            if cer > 0.35:
                print("    ⚠ 原文「%s」→ 听到「%s」，对不上" % (want, got))
        else:
            n = len(zh_chars(heard))
            print("%-30s %6.2fs %6.2f        %s"
                  % (os.path.basename(p), dur, n / max(dur, 0.01), heard))

    print()
    if expect:
        print("最差 CER %.0f%%（字错误率；语速按原文汉字数算）" % (worst * 100))
    else:
        print("提示：把原文作为最后一个参数传入，可以算出 CER 和语速。")
        print("      例：python scripts/check_tts_output.py out/a.wav 今天的天气真不错")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
