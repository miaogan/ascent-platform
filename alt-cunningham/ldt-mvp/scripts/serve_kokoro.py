"""Kokoro-82M 零素材 TTS 服务（OpenAI 兼容 /audio/speech）。

为什么要单开一个进程
-------------------
本项目的 API 服务跑在**系统 Python 3.13（没有 torch）**上——这是刻意的：装 torch
会拖好几个 G，还把测试基线搅乱。而任何神经 TTS 都要 torch。所以照 SoulX-Singer
的老办法：**独立环境 + 进程边界**，通过 HTTP 通信。好处是主服务永远不因为
"torch 装没装"而改变行为，坏处是多一跳网络（本地回环，几十微秒，可忽略）。

为什么是 OpenAI 兼容协议
-----------------------
`libs/backends.py:OpenAICompatTTS` 已经实现了这个协议的客户端。服务端照着说同一套话，
将来换成任何别家（LocalLLM、云厂商）都是**零改动 A/B**，不用再写适配器。

跑法
----
    .venv-ml\\Scripts\\python.exe scripts\\serve_kokoro.py --port 9881

首次运行会从 HF 拉权重和音色包（约 350MB）。之后完全离线。

零素材含义
---------
Kokoro 是**预置音色**模型：不需要参考录音、不需要转录、不需要训练，选一个 voice id
就出声。代价是音色不是你本人的——对「不想用自己数据」的场景这正是要的效果
（同时仍受 AI 标识义务约束，见 libs/compliance.py）。

音色不是硬编码的
---------------
v1.1-zh 的中文音色叫 ``zf_001``…``zm_1xx`` 这种编号，**数量上百且随上游变化**。
所以这里在启动后扫本地仓库的 ``voices/`` 目录现取，而不是抄一份写死——
写死一份必然过期，过期的后果是"配了个真实存在的音色却被拒"。
注意编号**不连续**（zf 有 001-008、017-019、021-024…没有 009-016），
别用 range 生成音色名。
"""
from __future__ import annotations

import argparse
import io
import json
import logging
import os
import sys
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

log = logging.getLogger("kokoro")

SAMPLE_RATE = 24000          # Kokoro 固定 24k 单声道

# 默认仓库。**中文必须走 v1.1-zh**：kokoro 0.9.4 的 KPipeline 默认 repo_id 是
# hexgrad/Kokoro-82M（v1.0），那个仓库里只有 54 个英文音色，`zf_xxx` 之类
# **根本不存在**。踩过：按默认仓库跑中文，程序不报错，只是一直在下载模型 +
# 找不到音色，表现为"跑了几分钟没动静"，非常难查。
DEFAULT_REPO = "hexgrad/Kokoro-82M-v1.1-zh"

# 音色首字母 → lang_code。'z' 中文，'a' 美式英语，'b' 英式英语，
# 'j' 日文（v1.1-zh 里没有，但留着让报错信息更准确）。
_LANG_FOR_PREFIX = {"z": "z", "a": "a", "b": "b", "j": "j"}


def lang_code_for(voice: str) -> str:
    """音色首字母就是语言（zf_001 → z，af_maple → a）。"""
    return _LANG_FOR_PREFIX.get((voice or "zf_001")[0], "z")


def _hf_cache_dir() -> Path:
    """按 huggingface_hub 的规则算缓存目录，**但不 import 它**。

    为什么自己算：``HF_HUB_OFFLINE`` 必须在 import huggingface_hub **之前**设好。
    它是在 ``constants.py`` 模块级 `HF_HUB_OFFLINE = _is_true(os.environ.get(...))`
    读进去的，之后再改 ``os.environ`` 只改环境变量、不改常量；而且
    ``file_download.py`` 用的是 ``from .constants import HF_HUB_OFFLINE``，
    连"事后改常量"都补不上已经绑定好的那份引用。

    可我们需要 import 它才能拿到 `HF_HUB_CACHE`，于是成了先有鸡还是先有蛋。
    解法就是这里用标准库把那段路径推导复刻一遍（逻辑很短，且 hf 这块多年没变）。
    """
    env = os.environ.get
    for key in ("HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE"):
        if env(key):
            return Path(env(key))
    home = env("HF_HOME")
    if home:
        return Path(home) / "hub"
    base = env("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "huggingface" / "hub"


def _force_offline() -> None:
    """切到 HF 离线模式，**两层都做**。

    第一层 ``os.environ`` 管住"还没 import 的代码"；第二层改常量管住
    "已经 import 完、常量已定型"的情况（例如调用方先 import 了 huggingface_hub）。
    只做第一层是踩过的坑：`os.environ` 显示 `HF_HUB_OFFLINE=1`，但常量仍是
    False，于是每次加载新音色照样联网校验 etag。
    """
    os.environ["HF_HUB_OFFLINE"] = "1"
    try:
        import huggingface_hub.constants as _c
        _c.HF_HUB_OFFLINE = True
    except Exception:                                          # noqa: BLE001
        pass


_UNSET = object()        # 区分"还没探测过"与"探测过但不可用"


class KokoroSynth:
    """KPipeline 的薄封装：按 lang_code 缓存管道，串行合成，音色表扫目录。"""

    def __init__(self, repo: str = DEFAULT_REPO, device: str = "auto") -> None:
        self.repo = repo
        if device in ("", "auto"):
            try:
                import torch
                self.device = "cuda" if torch.cuda.is_available() else "cpu"
            except Exception:                                      # noqa: BLE001
                self.device = "cpu"
        else:
            self.device = device
            if self.device == "cuda":
                import torch
                if not torch.cuda.is_available():
                    raise RuntimeError(
                        "--device cuda was requested but PyTorch sees no CUDA device"
                    )
        self._pipes: dict[str, Any] = {}
        self._voices: dict[str, str] | None = None      # name → 本地 .pt 路径
        self._repo_dir: str = ""
        self._en: Any = _UNSET
        self._lock = threading.Lock()      # torch 推理不保证线程安全，串行最稳

    # ------------------------------------------------------------ 英文 G2P
    def en_callable(self):
        """中文管道里遇到英文词时的词→音素转换。

        **不接这个，英文会被整段丢掉**：KPipeline 打印
        "Warning: en_callable is None, so English may be removed"，
        实测一句 40 字符英文只出 0.5 秒音频（正常约 3 秒）——听感是"只念了零星几个音"。

        依赖 misaki 的英文 G2P，而它要 spacy 的 ``en_core_web_sm`` 模型。
        模型缺失时 misaki 会**自己去 pip install**（在 venv 里会失败并打印
        "No virtual environment found"），所以这里先探测、拿不到就明确降级，
        不要让它在请求线程里抛一堆无关的错。
        """
        if self._en is not _UNSET:
            return self._en
        try:
            import spacy.util
            if not spacy.util.is_package("en_core_web_sm"):
                raise RuntimeError("缺 en_core_web_sm")
            from misaki import en
            g = en.G2P(trf=False, british=False, fallback=None, unk="")
            self._en = (lambda t: g(t)[0])
            log.info("英文 G2P 就绪（en_core_web_sm）")
        except Exception as e:                                 # noqa: BLE001
            self._en = None
            log.warning("英文 G2P 不可用（%s）——中英混排里的英文词会被丢掉。"
                        "补装：uv pip install <en_core_web_sm 的 whl>", e)
        return self._en

    # ------------------------------------------------------------ 音色表
    def voices(self) -> dict[str, str]:
        """扫本地仓库目录得到可用音色。第一次调用会触发（增量）下载。"""
        if self._voices is not None:
            return self._voices
        rd = self._local_snapshot()
        if rd is None:
            from huggingface_hub import snapshot_download
            log.info("本地没有 %s，开始下载（首次约 350MB）…", self.repo)
            rd = snapshot_download(self.repo)
        self._repo_dir = str(rd)
        found = {p.stem: str(p) for p in sorted((Path(rd) / "voices").glob("*.pt"))}
        if not found:
            raise RuntimeError(f"{self.repo} 里没有 voices/*.pt——模型没下全？")
        self._voices = found
        log.info("音色表就绪：%d 个（%s）", len(found), self.repo)
        return found

    def _local_snapshot(self) -> Path | None:
        """找本地 HF 缓存里能直接用的一份快照，找到就切离线模式。

        为什么不用 ``snapshot_download(local_files_only=True)``：它要求**整个仓库
        完整**，少一个 samples/*.wav 就判定"没有缓存"，然后跑回联网 → 网络一抖
        （实测 hf-mirror 502）服务就起不来，而几百 MB 权重明明就在磁盘上。
        推理只需要 config.json + 主权重 + 用到的 voices/*.pt，所以按这三样判据。

        判定通过后必须**真正**切离线（见 `_force_offline`）：否则每次加载新音色都要
        联网校验一次 etag，实测每个 10.2 秒——换人格的第一句话会卡在那儿，
        而且不报任何错，看起来像"模型很慢"。
        """
        slug = "models--" + self.repo.replace("/", "--")
        snap_root = _hf_cache_dir() / slug / "snapshots"
        if not snap_root.is_dir():
            return None
        for snap in sorted(snap_root.iterdir(), reverse=True):
            if not (snap / "config.json").is_file():
                continue
            if not list(snap.glob("kokoro-*.pth")) and not list(snap.glob("*.pth")):
                continue
            if not any((snap / "voices").glob("*.pt")):
                continue
            _force_offline()
            log.info("使用本地缓存快照：%s（已切离线模式）", snap)
            return snap
        return None

    def voice_groups(self) -> dict[str, int]:
        v = self.voices()
        out: dict[str, int] = {}
        for name in v:
            out[name[:2]] = out.get(name[:2], 0) + 1
        return dict(sorted(out.items()))

    # ------------------------------------------------------------ 合成
    def _pipe(self, lang_code: str):
        if lang_code not in self._pipes:
            from kokoro import KPipeline
            log.info("加载 KPipeline(lang_code=%s, repo=%s)…", lang_code, self.repo)
            self._pipes[lang_code] = KPipeline(
                lang_code=lang_code, repo_id=self.repo, device=self.device,
                # 只有中文管道需要它把英文词转音素；英文管道自带 en G2P
                en_callable=self.en_callable() if lang_code == "z" else None)
            log.info("KPipeline(%s) 就绪", lang_code)
        return self._pipes[lang_code]

    def warm(self, voice: str) -> None:
        """预热：首句要付加载模型的钱（实测数秒），别让第一句话卡在那里。"""
        self.synth("预热一下。", voice, 1.0)

    def _voice_ref(self, voice: str) -> str:
        """把音色名换成本地 .pt 路径。

        **这是"换音色卡 10 秒"的根治手段**。kokoro 的 ``load_single_voice`` 只有在
        ``voice.endswith('.pt')`` 时才直接用该文件，否则一律走
        ``hf_hub_download(repo_id, 'voices/<name>.pt')`` 去 HF 取——即使文件就在本地
        缓存里，也要发一次请求校验 etag。实测在 hf-mirror 下**每个新音色 10.2 秒**。

        症状极具误导性：同一音色第二句只要 0.06 秒，换人格/换音色的第一句就卡 10 秒，
        不报错，看起来像"模型慢"或"显存不够"。而音色文件本来就是我们自己扫出来的。

        直接传 .pt 路径还有第二个好处：**不再依赖 huggingface_hub 的离线开关**
        （那个开关的生效时机很脆，见 `_force_offline`）。
        """
        if voice.endswith(".pt") and Path(voice).is_file():
            return voice
        known = self.voices()
        if voice in known:
            return known[voice]
        raise KeyError(f"未知音色 {voice!r}（共 {len(known)} 个；完整列表见 /voices）")

    def synth(self, text: str, voice: str, speed: float = 1.0) -> bytes:
        import numpy as np
        lang = lang_code_for(voice)
        ref = self._voice_ref(voice)
        with self._lock:
            pipe = self._pipe(lang)
            chunks = []
            # 生成器按标点切段吐 (graphemes, phonemes, audio@24k)
            for _gs, _ps, audio in pipe(text, voice=ref, speed=float(speed) or 1.0):
                if audio is None:
                    continue
                a = audio.detach().cpu().numpy() if hasattr(audio, "detach") else audio
                chunks.append(np.asarray(a, dtype="float32").reshape(-1))
        if not chunks:
            return b""
        pcm = np.concatenate(chunks)
        peak = float(np.max(np.abs(pcm))) or 1.0
        if peak > 1.0:                      # 防削顶（Kokoro 偶尔会略微过冲）
            pcm = pcm / peak
        return _wav_bytes((pcm * 32767.0).astype("<i2").tobytes())


def _wav_bytes(pcm16: bytes) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm16)
    return buf.getvalue()


class Handler(BaseHTTPRequestHandler):
    synth: KokoroSynth
    default_voice = "zf_001"

    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:      # noqa: D401
        """每句合成都打一行会把主服务日志刷烂，只留错误。"""
        return

    def _json(self, code: int, obj: dict[str, Any]) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:                                  # noqa: N802
        if self.path.startswith("/health"):
            try:
                groups = self.synth.voice_groups()
            except Exception as e:                             # noqa: BLE001
                return self._json(503, {"ok": False, "error": f"{type(e).__name__}: {e}"})
            return self._json(200, {
                "ok": True, "engine": "kokoro", "repo": self.synth.repo,
                "model": "kokoro", "device": self.synth.device,
                "sample_rate": SAMPLE_RATE, "default_voice": self.default_voice,
                "voices": sum(groups.values()), "groups": groups,
                "english": self.synth.en_callable() is not None,
                "loaded": sorted(self.synth._pipes),
            })
        if "/voices" in self.path:
            return self._json(200, {"voices": sorted(self.synth.voices()),
                                    "groups": self.synth.voice_groups()})
        self._json(404, {"error": "not found"})

    def do_POST(self) -> None:                                  # noqa: N802
        if not self.path.startswith(("/v1/audio/speech", "/audio/speech")):
            return self._json(404, {"error": "not found"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            req = json.loads(self.rfile.read(n) or b"{}")
        except (ValueError, TypeError) as e:
            return self._json(400, {"error": f"请求体不是合法 JSON：{e}"})
        text = str(req.get("input") or "").strip()
        if not text:
            return self._json(400, {"error": "input 为空"})
        voice = str(req.get("voice") or self.default_voice)
        try:
            known = self.synth.voices()
        except Exception as e:                                 # noqa: BLE001
            return self._json(503, {"error": f"音色表不可用：{e}"})
        if voice not in known:
            # 静默换成默认音色会让"配了个不存在的音色"永远查不出来，所以如实拒绝
            sample = ", ".join(sorted(known)[:5])
            return self._json(400, {"error": f"未知音色 {voice!r}（共 {len(known)} 个，"
                                            f"如 {sample}；完整列表见 /voices）"})
        try:
            speed = float(req.get("speed") or 1.0)
        except (TypeError, ValueError):
            speed = 1.0
        try:
            data = self.synth.synth(text, voice, speed)
        except Exception as e:                                 # noqa: BLE001
            log.exception("合成失败")
            return self._json(500, {"error": f"{type(e).__name__}: {e}"})
        if not data:
            return self._json(500, {"error": "模型没有产出任何音频"})
        self.send_response(200)
        self.send_header("Content-Type", "audio/wav")
        self.send_header("X-Speech-Model", "kokoro")
        self.send_header("X-Speech-Device", self.synth.device)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class KokoroHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request: Any, client_address: Any) -> None:
        import sys
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            log.debug("客户端提前断开：%s", client_address)
            return
        super().handle_error(request, client_address)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Kokoro-82M 零素材 TTS 服务")
    ap.add_argument("--port", type=int, default=9881)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--repo", default=DEFAULT_REPO, help="HF 仓库（换 v1.0 会换成英文音色集）")
    ap.add_argument("--voice", default="zf_001", help="默认音色")
    ap.add_argument("--device", default="auto", choices=("auto", "cuda", "cpu"),
                    help="auto=有 CUDA 就用；与 Wav2Lip 抢显存时可显式给 cpu")
    ap.add_argument("--allow-network", action="store_true",
                    help="允许绑定非回环地址；仅供未暴露端口的内部 Compose 网络使用")
    ap.add_argument("--warm", action="store_true", help="启动时预热一句（首句不卡）")
    ap.add_argument("--log", default="INFO")
    a = ap.parse_args(argv)

    logging.basicConfig(level=getattr(logging, a.log.upper(), logging.INFO),
                        format="%(asctime)s %(levelname)s %(name)s | %(message)s")
    # 控制台代码页是 GBK 而环境变量可能设了 UTF-8 → 中文日志在 cmd 里乱码。
    # 与 setup_gpu_env.bat 同一个坑，这里在进程内兜住。
    try:
        sys.stdout.reconfigure(errors="replace")
    except AttributeError:
        pass

    if a.host not in ("127.0.0.1", "localhost", "::1") and not a.allow_network:
        # 合规红线：控制面只绑回环（同 libs/config.ControlConfig 的约束）
        log.error("非回环地址 %s 需要显式 --allow-network；也请勿暴露公网端口", a.host)
        return 2

    try:
        Handler.synth = KokoroSynth(a.repo, a.device)
    except Exception as e:                                     # noqa: BLE001
        log.error("TTS runtime preflight failed: %s", e)
        return 3
    Handler.default_voice = a.voice
    try:
        groups = Handler.synth.voice_groups()
    except Exception as e:                                     # noqa: BLE001
        log.error("音色表加载失败（模型没下全？）: %s", e)
        return 3
    if a.voice not in Handler.synth.voices():
        log.warning("默认音色 %r 不在音色表里（共 %d 个）；合成时会回 400",
                    a.voice, sum(groups.values()))
    if a.warm:
        try:
            Handler.synth.warm(a.voice)
            log.info("预热完成")
        except Exception as e:                                 # noqa: BLE001
            log.error("TTS warmup failed: %s", e)
            return 4

    srv = KokoroHTTPServer((a.host, a.port), Handler)
    log.info("Kokoro TTS 服务 → http://%s:%d（%d Hz，%d 个音色 %s）",
             a.host, a.port, SAMPLE_RATE, sum(groups.values()), groups)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        log.info("收到中断，退出")
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    sys.exit(main())
