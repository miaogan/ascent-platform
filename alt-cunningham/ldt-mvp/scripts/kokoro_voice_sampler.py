# -*- coding: utf-8 -*-
"""Kokoro 音色试听采样器：同一句话，多个音色，各出一份 wav。

用途
----
`tts_kokoro_voice` 选哪个不该靠猜。75 个音色（zf 55 / zm 17 / af 2 / bf 1）
光看编号没有意义，只能听。这个脚本把**同一句文本**用不同音色各合成一份，
输出到 `out/voice-samples/`，文件名带音色 id，方便逐个听、对比选一个。

为什么写进仓库而不是一次性脚本
------------------------------
1. 选音色是个会反复发生的事（换人格、换场景、给不同角色配音）；
2. `zf_001` 这类编号本身不含语义，过半年没人记得当初为什么选它，
   有脚本就能随时重听一遍；
3. 它顺便是个**冒烟测试**：75 个音色里随便挑一批能全跑通，说明服务端
   的音色表、lang_code 路由、英文 G2P 都是好的。

用法
----
    .venv-ml\\Scripts\\python.exe scripts\\kokoro_voice_sampler.py
    .venv-ml\\Scripts\\python.exe scripts\\kokoro_voice_sampler.py --voices zf_001,zm_010
    .venv-ml\\Scripts\\python.exe scripts\\kokoro_voice_sampler.py --all --out out/voice-samples/all

注意
----
直接 import `serve_kokoro` 在**本进程内**合成，不走 HTTP——省掉起服务那 56 秒，
但要求用 `.venv-ml` 的解释器（有 torch）。想验 HTTP 链路就起服务后跑
`check_tts_env.py --synth`。
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# 默认采样集：中文女声跨整个编号区间取点，中文男声取头/中/尾，外加两个英文音色。
#
# ⚠ v1.1-zh 的编号**不连续**：zf 是 001-008 / 017-019 / 021-024 / 026-028 / 032 /
# 036-040 / 042-049 / 051 / 059 / 060 / 067 / 070-079 / 083-088 / 090-094 / 099，
# 没有 009-016、020、025、029-031 等等。别用 range 生成，会拿到一堆不存在的 id。
# （第一版这份清单就是按 range 猜的，跑起来一半被 WARN 跳过。）
#
# 默认只放**中文**音色。英文音色（af_maple / bf_vale）故意不进默认集：
# 它们念中文会按英文音素硬读（92 字中文出 45 秒），放进对比音轨只会干扰判断。
# 真要听就显式 --voices af_maple,bf_vale。
DEFAULT_VOICES = (
    "zf_001", "zf_008", "zf_021", "zf_040", "zf_070", "zf_092", "zf_099",
    "zm_009", "zm_020", "zm_037",
)

# 两套文本，对应两个用途，别混用：
#
# PICK_TEXT —— 选音色用。短、日常、有句末语气词，主要听**音色本身**。
#   12 个音色串成一条对比音轨只有一分多钟，能一口气听完再决定。
PICK_TEXT = (
    "你好，我是你的数字分身。"
    "最近在做一个会说话的数字人，今天想跟你聊聊进展。"
)

# PROBE_TEXT —— 冒烟/排障用（--probe）。故意塞满容易出问题的东西：
#   数字与百分号（听 cn2an 数字读法）、中英混排（听 en_callable 是否就绪——
#   缺了英文会被整段吞掉）、长句（听断句和呼吸）。
#   它不适合用来选音色：句子太长，听到后面已经忘了前面是什么声音。
PROBE_TEXT = (
    "你好，我是你的数字分身。"
    "现在是晚上十一点，我刚跑完一次回归测试，1622 个用例全部通过，成功率百分之百。"
    "顺便说一句 English sentence，用来确认中英混排没有把英文吃掉。"
)


def _concat(wavs: list[bytes], gap_s: float = 0.5) -> bytes:
    """把多份 wav 按顺序拼成一条对比音轨，中间留空白。

    选音色时要的是"同一句话、不同声音"连着听——分 12 个文件逐个点开，
    听到第 5 个就不记得第 1 个什么样了。所以默认额外产出一条 `_compare.wav`。

    用 wave 模块读帧而不是切 44 字节头：`_wav_bytes` 现在是标准 44 字节头，
    但它将来加个 LIST chunk（比如塞 AI 标识）就会错位——读帧不会。
    """
    import io
    import wave

    sys.path.insert(0, str(ROOT / "scripts"))
    import serve_kokoro

    rate = serve_kokoro.SAMPLE_RATE
    frames = []
    for b in wavs:
        with wave.open(io.BytesIO(b)) as w:
            frames.append(w.readframes(w.getnframes()))
    gap = b"\x00\x00" * int(rate * gap_s)
    return serve_kokoro._wav_bytes(gap.join(frames))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Kokoro 音色试听采样")
    ap.add_argument("--voices", default="", help="逗号分隔的音色 id；不给则用内置采样集")
    ap.add_argument("--all", action="store_true", help="跑服务端报告的全部音色（75 个）")
    ap.add_argument("--text", default="", help="自定义采样文本（优先级最高）")
    ap.add_argument("--probe", action="store_true",
                    help="用诊断文本（含数字与中英混排），排障/冒烟用，不适合选音色")
    ap.add_argument("--no-combine", action="store_true",
                    help="不生成 _compare.wav 对比音轨")
    ap.add_argument("--speed", type=float, default=1.0)
    ap.add_argument("--device", default="auto", help="auto / cuda / cpu")
    ap.add_argument("--out", default="out/voice-samples")
    args = ap.parse_args(argv)

    if str(ROOT / "scripts") not in sys.path:
        sys.path.insert(0, str(ROOT / "scripts"))
    try:
        import serve_kokoro
    except Exception as e:                                     # noqa: BLE001
        print(f"[FAIL] import serve_kokoro 失败：{e}")
        print("       多半是解释器不对——要用 .venv-ml\\Scripts\\python.exe")
        return 1

    text = args.text or (PROBE_TEXT if args.probe else PICK_TEXT)
    s = serve_kokoro.KokoroSynth(device=args.device)
    known = s.voices()
    out = ROOT / args.out
    out.mkdir(parents=True, exist_ok=True)

    if args.all:
        picks = sorted(known)
    elif args.voices:
        picks = [v.strip() for v in args.voices.split(",") if v.strip()]
    else:
        picks = list(DEFAULT_VOICES)

    # 不认识的音色直接列出来并跳过，不静默替换成默认音色——
    # 静默替换会让人以为"就是这个声音"，白听一轮。
    unknown = [v for v in picks if v not in known]
    for v in unknown:
        print(f"[WARN] 没有音色 {v!r}，跳过。用 --all 看全部 {len(known)} 个。")
    picks = [v for v in picks if v in known]
    if not picks:
        print("[FAIL] 没有可用的音色")
        return 1

    print(f"文本：{text}")
    # 语言错配要提前说：lang_code 由音色首字母决定（z=中文，a/b=英文），
    # 拿 af_/bf_ 音色念中文，管道会按英文音素硬读汉字——不报错，
    # 但时长会翻两三倍、听感是乱码。实测 92 字中文用 af_maple 出了 45.7 秒。
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    mismatched = [v for v in picks if cjk >= 4 and v[:1] in ("a", "b")]
    if mismatched:
        print(f"[WARN] {', '.join(mismatched)} 是英语管道音色，念中文会按英文音素硬读，"
              "时长明显偏长、听感是乱码。留着是为了对比，正常别这么配。")
    print(f"共 {len(picks)} 个音色，输出到 {out}\n")
    print(f"{'音色':<10} {'时长':>7} {'字数/秒':>8} {'耗时':>7}  文件")
    print("-" * 72)

    t_all = time.time()
    failed = 0
    made: list[tuple[str, bytes]] = []
    for v in picks:
        t0 = time.time()
        try:
            wav = s.synth(text, v, args.speed)
        except Exception as e:                                 # noqa: BLE001
            print(f"{v:<10} {'--':>7} {'--':>8} {'--':>7}  合成失败：{e}")
            failed += 1
            continue
        cost = time.time() - t0
        if not wav:
            print(f"{v:<10} {'--':>7} {'--':>8} {cost:>6.2f}s  空音频")
            failed += 1
            continue
        secs = max(0.0, (len(wav) - 44) / 2 / serve_kokoro.SAMPLE_RATE)
        # 每字时长 = 判"漏字"的硬指标：中文正常 4~7 字/秒，明显偏高说明字被吞了。
        cps = len(text) / secs if secs else 0.0
        path = out / f"{v}.wav"
        path.write_bytes(wav)
        made.append((v, wav))
        flag = "" if cps <= 9.0 else "  ← 字/秒偏高，疑有漏字"
        print(f"{v:<10} {secs:>6.2f}s {cps:>8.1f} {cost:>6.2f}s  {path.name}{flag}")

    compare = None
    if len(made) > 1 and not args.no_combine:
        compare = out / "_compare.wav"
        compare.write_bytes(_concat([w for _v, w in made]))
    print("-" * 72)
    print(f"总计 {time.time() - t_all:.1f}s，成功 {len(picks) - failed} / {len(picks)}")
    if failed:
        print(f"失败 {failed} 个（上面已标原因）")
    if compare is not None:
        order = " → ".join(v for v, _w in made)
        print(f"\n对比音轨（音色间留 0.5s 空白，一条听完）：{compare}")
        print(f"  顺序：{order}")
    print(f"\n单独重听：{out} 下按音色 id 命名的 wav。选定后写进 configs/default.yaml：")
    print("  dialogue:")
    print("    tts_engine: kokoro")
    print(f"    tts_kokoro_voice: {picks[0]}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
