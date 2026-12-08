# -*- coding: utf-8 -*-
"""零素材 TTS（Kokoro）运行环境自检。

用途
----
回答一个问题：**这台机器现在能不能真的用 Kokoro 出声？**

单独的脚本，理由与 ``check_gpu_env.py`` 一样——这个项目里「装上了」和「能用」
差很远，而且三个失败都是**静默**的：

  * 装到系统 Python 3.13 里 → `import kokoro` 直接 ModuleNotFoundError，
    但主服务只会记一行 WARNING 然后**退到 Edge**，UI 上看不出区别；
  * `kokoro 0.9.4` 默认 repo 是 v1.0（只有英文音色），拿 `zf_001` 去合成会被
    卡在"下载模型"上，几分钟没动静、也不报错；
  * 缺 `en_core_web_sm` 时英文 G2P 为空，**中英混排里的英文词被整段丢掉**，
    只打一行 warning，听感上像"偶尔漏词"。

所以这里逐项检查，不通过就说清缺什么、怎么修，退出码非 0。

用法
----
    .venv-ml\\Scripts\\python.exe scripts\\check_tts_env.py
    .venv-ml\\Scripts\\python.exe scripts\\check_tts_env.py --synth

``--synth`` 会真的合成一句中文 + 一句中英混排并打印时长（首次约 20 秒：
要加载 KPipeline）。不加时只做导入与缓存文件检查，不碰 torch 推理。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

OK = "[ OK ]"
BAD = "[FAIL]"
WARN = "[WARN]"

# 期望的音色分组：v1.1-zh 有 75 个（zf 55 / zm 17 / af 2 / bf 1）。
# 少了不硬失败（上游会加音色），但没有中文音色就是真失败。
EXPECTED_MIN_VOICES = 60


class Report:
    def __init__(self) -> None:
        self.failures: list[str] = []
        self.warnings: list[str] = []

    def ok(self, msg: str) -> None:
        print(f"{OK} {msg}")

    def bad(self, msg: str, fix: str = "") -> None:
        print(f"{BAD} {msg}")
        if fix:
            print(f"       修法: {fix}")
        self.failures.append(msg)

    def warn(self, msg: str) -> None:
        print(f"{WARN} {msg}")
        self.warnings.append(msg)


def check_python(r: Report) -> None:
    v = sys.version_info
    print("\n--- Python ---")
    print(f"     解释器: {sys.executable}")
    if v >= (3, 13):
        # 这里是硬失败（GPU 自检里只是 warn）：torch 2.6 的 cp313 Windows 轮子
        # 还没有 cu124 版本，装上去会静默成 CPU；而且主服务刻意跑 py313，
        # 在它里面做 TTS 自检本身就说明跑错了环境。
        r.bad(f"Python {v.major}.{v.minor} —— Kokoro 环境应为 3.11（.venv-ml）",
              "用 .venv-ml\\Scripts\\python.exe 重跑；没有就先跑 "
              "scripts\\setup_ml_env.bat")
    elif v < (3, 10):
        r.bad(f"Python {v.major}.{v.minor} 过旧，kokoro 需要 >=3.10")
    else:
        r.ok(f"Python {v.major}.{v.minor}.{v.micro}")


def check_torch(r: Report) -> bool:
    print("\n--- PyTorch / CUDA ---")
    try:
        import torch
    except Exception as e:                                     # noqa: BLE001
        r.bad(f"import torch 失败：{e}",
              "uv pip install --python .venv-ml\\Scripts\\python.exe "
              "-r requirements-ml.runtime.txt --find-links outputs\\_cache\\wheels")
        return False
    r.ok(f"torch {torch.__version__}")
    if "+cu" not in torch.__version__:
        r.warn("torch 不是 CUDA 版（无 +cuXXX 后缀）——会纯 CPU 跑，"
               "82M 模型 CPU 也能用，只是慢几倍")
    try:
        if torch.cuda.is_available():
            name = torch.cuda.get_device_name(0)
            free = torch.cuda.mem_get_info()[0] / 1024**3
            r.ok(f"CUDA 可用：{name}（空闲 {free:.1f} GiB）")
            return True
        r.warn("CUDA 不可用，退 CPU（Kokoro 82M 走 CPU 单句约 0.5~1s，可接受）")
    except Exception as e:                                     # noqa: BLE001
        r.warn(f"CUDA 探测异常：{e}")
    return False


def check_deps(r: Report) -> None:
    print("\n--- TTS 依赖 ---")
    for mod, hint in (
        ("kokoro", "kokoro>=0.9.4"),
        ("misaki", "misaki[zh]>=0.9.4"),
    ):
        try:
            __import__(mod)
        except Exception as e:                                 # noqa: BLE001
            r.bad(f"import {mod} 失败：{e}", f"uv pip install {hint}")
        else:
            r.ok(f"{mod} {_version(mod)}")

    # 中文 G2P 的三个实际干活者。jieba 分词、pypinyin 拼音、cn2an 数字读法。
    # 缺任何一个 misaki 都不会 import 失败，只会让中文念得不对——所以要单独查。
    for mod in ("jieba", "pypinyin", "cn2an"):
        try:
            __import__(mod)
        except Exception as e:                                 # noqa: BLE001
            r.bad(f"import {mod} 失败：{e}（中文 G2P 会退化）",
                  "uv pip install jieba pypinyin cn2an")
        else:
            r.ok(f"{mod} {_version(mod)}")


def check_english_g2p(r: Report) -> None:
    """英文 G2P 是可选但强烈建议的——缺了英文词会被静默删掉。"""
    print("\n--- 英文 G2P（中英混排必需）---")
    try:
        import spacy.util
    except Exception as e:                                     # noqa: BLE001
        r.warn(f"import spacy 失败：{e} —— 中英混排里的英文词会被丢掉")
        return
    if not spacy.util.is_package("en_core_web_sm"):
        r.warn("缺 spacy 模型 en_core_web_sm —— 中英混排里的英文词会被丢掉"
               "（实测 43 字符英文只出 0.5 秒）")
        print("       修法: 下本地轮子后装（PyPI 上没有这个名字）")
        print("             curl -sL -o outputs/_cache/wheels/"
              "en_core_web_sm-3.8.0-py3-none-any.whl \\")
        print("               \"https://ghproxy.net/https://github.com/explosion/"
              "spacy-models/releases/download/en_core_web_sm-3.8.0/"
              "en_core_web_sm-3.8.0-py3-none-any.whl\"")
        print("             uv pip install --python .venv-ml\\Scripts\\python.exe "
              "outputs\\_cache\\wheels\\en_core_web_sm-3.8.0-py3-none-any.whl")
        return
    r.ok("en_core_web_sm 已安装")
    try:
        from misaki import en
        en.G2P(trf=False, british=False, fallback=None, unk="")
    except Exception as e:                                     # noqa: BLE001
        r.bad(f"misaki.en.G2P 构造失败：{e}")
    else:
        r.ok("misaki.en.G2P 可构造")


def check_model(r: Report) -> dict[str, str]:
    """查 HF 缓存里的模型快照与音色表。返回 {音色名: 路径}。"""
    print("\n--- 模型与音色 ---")
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        import serve_kokoro
    except Exception as e:                                     # noqa: BLE001
        r.bad(f"import scripts/serve_kokoro.py 失败：{e}")
        return {}
    s = serve_kokoro.KokoroSynth()
    snap = s._local_snapshot()                                 # noqa: SLF001
    if snap is None:
        r.warn(f"HF 缓存里没有 {s.repo} 的完整快照（首次合成会联网下载约 350MB）")
        print("       离线机器可先在有网环境跑一次 serve_kokoro.py 预热")
        return {}
    r.ok(f"模型快照：{snap}")
    try:
        voices = s.voices()
    except Exception as e:                                     # noqa: BLE001
        r.bad(f"音色表不可用：{e}")
        return {}
    groups = s.voice_groups()
    detail = " / ".join(f"{k} {v}" for k, v in groups.items())
    if len(voices) < EXPECTED_MIN_VOICES or not any(
            k.startswith("z") for k in groups):
        r.bad(f"音色 {len(voices)} 个（{detail}）—— 缺中文音色",
              "确认 repo 是 hexgrad/Kokoro-82M-v1.1-zh；默认的 v1.0 没有 zf_*")
    else:
        r.ok(f"音色 {len(voices)} 个（{detail}）")
    return voices


def check_synth(r: Report, voices: dict[str, str]) -> None:
    print("\n--- 实际合成 ---")
    if not voices:
        r.warn("跳过：没有音色表")
        return
    sys.path.insert(0, str(ROOT / "scripts"))
    from serve_kokoro import KokoroSynth
    s = KokoroSynth()
    voice = "zf_001" if "zf_001" in voices else next(iter(voices))
    for label, text in (
        ("纯中文", "你好，我是你的数字分身，现在可以开口说话了。"),
        # 中英混排是英文 G2P 的验收集：缺 en_core_web_sm 时这句话会明显短一截。
        ("中英混排", "我用 Kokoro 和 Python 做了一段 TTS 测试，速度很快。"),
    ):
        try:
            wav = s.synth(text, voice)
        except Exception as e:                                 # noqa: BLE001
            r.bad(f"{label} 合成失败：{e}")
            continue
        secs = max(0.0, (len(wav) - 44) / 2 / 24000)
        # 中文正常语速约 4~6 字/秒。字数/8 是"慢得离谱"的下界，用来抓丢字。
        expect_min = len(text) / 8.0
        if secs < expect_min:
            r.bad(f"{label} 只出 {secs:.2f}s（{len(text)} 字符，短线预期 "
                  f">{expect_min:.1f}s）—— 多半有字被丢掉",
                  "查 en_callable 是否就绪；中文丢字查 jieba/pypinyin")
        else:
            r.ok(f"{label} {secs:.2f}s / {len(text)} 字符（{len(text) / secs:.1f} 字/秒）")


def _version(mod: str) -> str:
    try:
        from importlib.metadata import version
        return version(mod)
    except Exception:                                          # noqa: BLE001
        return "?"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Kokoro 零素材 TTS 环境自检")
    ap.add_argument("--synth", action="store_true",
                    help="实际合成两句话（首次约 20 秒，要加载模型）")
    args = ap.parse_args(argv)

    print("=" * 68)
    print("Digital Human TTS（Kokoro 零素材）环境自检")
    print("=" * 68)

    r = Report()
    check_python(r)
    check_torch(r)
    check_deps(r)
    check_english_g2p(r)
    voices = check_model(r)
    if args.synth:
        check_synth(r, voices)

    print("\n" + "=" * 68)
    if r.failures:
        print(f"结论：{len(r.failures)} 项不通过 —— 现在用不了 Kokoro")
        for f in r.failures:
            print(f"  - {f}")
    else:
        print("结论：Kokoro 零素材 TTS 就绪")
        if not args.synth:
            print("      （加 --synth 做一次真实合成验收）")
        print("      起服务：scripts\\serve_kokoro.bat")
    if r.warnings:
        print(f"另有 {len(r.warnings)} 项提示（不阻塞）")
    print("=" * 68)
    return 1 if r.failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
