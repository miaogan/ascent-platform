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
import hashlib
import io
import json
import logging
import os
import sys
import threading
import wave
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar

log = logging.getLogger("kokoro")

SAMPLE_RATE = 24000          # Kokoro 固定 24k 单声道

# 默认仓库。**中文必须走 v1.1-zh**：kokoro 0.9.4 的 KPipeline 默认 repo_id 是
# hexgrad/Kokoro-82M（v1.0），那个仓库里只有 54 个英文音色，`zf_xxx` 之类
# **根本不存在**。踩过：按默认仓库跑中文，程序不报错，只是一直在下载模型 +
# 找不到音色，表现为"跑了几分钟没动静"，非常难查。
DEFAULT_REPO = "hexgrad/Kokoro-82M-v1.1-zh"
DEFAULT_RELEASE = "v1.1-zh"
DEFAULT_MODEL_SHA256 = (
    "b1d8410fa44dfb5c15471fd6c4225ea6b4e9ac7fa03c98e8bea47a9928476e2b"
)
DEFAULT_VOICE = "zf_001"
DEFAULT_VOICE_SHA256 = (
    "9bdc9a87e13e9bb1ea3e7803259c2ecbfebaeeb2ff80b5d0c76df1a464c1c962"
)
DEFAULT_LICENSE = "Apache-2.0"
MAX_TEXT_CHARS = 500
MAX_SPEED = 2.0
MIN_SPEED = 0.5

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
    except Exception as exc:                                  # noqa: BLE001
        log.debug("无法更新 huggingface_hub 离线常量：%s", exc)


_UNSET = object()        # 区分"还没探测过"与"探测过但不可用"


class ServiceError(RuntimeError):
    """A deterministic service failure with an API-level error code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def runtime_capabilities(requested_device: str = "auto") -> dict[str, Any]:
    """Probe CPU/GPU availability without loading the model."""
    requested = (requested_device or "auto").lower()
    if requested not in {"auto", "cpu", "cuda"}:
        raise ServiceError("INVALID_INPUT", f"未知 device：{requested_device!r}")
    result: dict[str, Any] = {
        "requested_device": requested,
        "cpu_available": True,
        "cuda_available": False,
        "effective_device": "cpu",
        "torch_version": "",
        "gpu_name": "",
        "gpu_free_bytes": 0,
    }
    try:
        import torch
    except Exception as exc:
        if requested == "cuda":
            raise ServiceError(
                "CAPABILITY_UNAVAILABLE",
                f"请求 CUDA，但 PyTorch 不可用：{type(exc).__name__}: {exc}",
            ) from exc
        result["reason"] = f"PyTorch 不可用，TTS 无法运行：{exc}"
        result["torch_available"] = False
        return result

    result["torch_available"] = True
    result["torch_version"] = str(torch.__version__)
    try:
        result["cuda_available"] = bool(torch.cuda.is_available())
        if result["cuda_available"]:
            result["gpu_name"] = str(torch.cuda.get_device_name(0))
            result["gpu_free_bytes"] = int(torch.cuda.mem_get_info()[0])
    except Exception as exc:                                  # noqa: BLE001
        result["cuda_error"] = f"{type(exc).__name__}: {exc}"

    if requested == "cuda":
        if not result["cuda_available"]:
            raise ServiceError(
                "CAPABILITY_UNAVAILABLE",
                "请求 CUDA，但当前 PyTorch 没有可用 CUDA 设备",
            )
        result["effective_device"] = "cuda"
    elif requested == "cpu":
        result["effective_device"] = "cpu"
    elif requested == "auto":
        result["effective_device"] = "cuda" if result["cuda_available"] else "cpu"
    return result


class KokoroSynth:
    """KPipeline 的薄封装：按 lang_code 缓存管道，串行合成，音色表扫目录。"""

    def __init__(
        self,
        repo: str = DEFAULT_REPO,
        device: str = "auto",
        *,
        release: str = DEFAULT_RELEASE,
        model_sha256: str = DEFAULT_MODEL_SHA256,
        voice: str = DEFAULT_VOICE,
        voice_sha256: str = DEFAULT_VOICE_SHA256,
        offline: bool = False,
    ) -> None:
        self.repo = repo
        self.release = release
        self.expected_model_sha256 = model_sha256.lower()
        self.default_voice = voice
        self.expected_voice_sha256 = voice_sha256.lower()
        self.offline = bool(offline)
        self.runtime = runtime_capabilities(device)
        self.device = self.runtime["effective_device"]
        self._pipes: dict[str, Any] = {}
        self._voices: dict[str, str] | None = None      # name → 本地 .pt 路径
        self._repo_dir: str = ""
        self._model_file: str = ""
        self._model_sha256: str = ""
        self._voice_sha256: str = ""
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
            if self.offline:
                raise ServiceError(
                    "MODEL_NOT_INSTALLED",
                    f"离线模式未找到 {self.repo} 的本地快照；"
                    "请先在联网环境完成模型下载",
                )
            from huggingface_hub import snapshot_download
            log.info("本地没有 %s，开始下载（首次约 350MB）…", self.repo)
            rd = Path(snapshot_download(
                self.repo,
                allow_patterns=["config.json", "*.pth", "voices/*.pt"],
            ))
            rd = self._verify_snapshot(rd)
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
            model_files = list(snap.glob("kokoro-*.pth")) or list(snap.glob("*.pth"))
            if not model_files:
                continue
            if not any((snap / "voices").glob("*.pt")):
                continue
            _force_offline()
            log.info("使用本地缓存快照：%s（已切离线模式）", snap)
            return self._verify_snapshot(snap)
        return None

    def _verify_snapshot(self, snapshot: Path) -> Path:
        """Require the pinned model checkpoint when the default repo is used."""
        model_files = list(snapshot.glob("kokoro-*.pth")) or list(snapshot.glob("*.pth"))
        if not model_files:
            raise ServiceError("MODEL_NOT_INSTALLED", f"{snapshot} 缺少模型权重")
        model_file = min(model_files)
        digest = _sha256_file(model_file)
        self._model_file = str(model_file)
        self._model_sha256 = digest
        if (
            self.repo == DEFAULT_REPO
            and self.expected_model_sha256
            and digest != self.expected_model_sha256
        ):
            raise ServiceError(
                "MODEL_MISMATCH",
                f"模型哈希不符：{model_file.name} 期望 "
                f"{self.expected_model_sha256}，实际 {digest}",
            )
        return snapshot

    def _verify_selected_voice(self, voices: dict[str, str]) -> str:
        path = voices.get(self.default_voice)
        if not path:
            raise ServiceError("UNKNOWN_VOICE", f"默认音色不存在：{self.default_voice}")
        digest = _sha256_file(Path(path))
        self._voice_sha256 = digest
        if self.expected_voice_sha256 and digest != self.expected_voice_sha256:
            raise ServiceError(
                "VOICE_MISMATCH",
                f"音色哈希不符：{self.default_voice} 期望 "
                f"{self.expected_voice_sha256}，实际 {digest}",
            )
        return digest

    def capabilities(self) -> dict[str, Any]:
        """Return a diagnostic snapshot suitable for `/capabilities`."""
        try:
            voices = self.voices()
            self._verify_selected_voice(voices)
        except Exception as exc:                               # noqa: BLE001
            code = exc.code if isinstance(exc, ServiceError) else "CAPABILITY_UNAVAILABLE"
            return {
                "ok": False,
                "engine": "kokoro",
                "code": code,
                "reason": f"{type(exc).__name__}: {exc}",
                "model": {
                    "repo": self.repo,
                    "release": self.release,
                    "license": DEFAULT_LICENSE,
                    "sha256_expected": self.expected_model_sha256,
                    "sha256_actual": self._model_sha256,
                    "path": self._model_file,
                },
                "device": self.runtime,
            }
        return {
            "ok": True,
            "engine": "kokoro",
            "code": "OK",
            "repo": self.repo,
            "release": self.release,
            "license": DEFAULT_LICENSE,
            "voice": self.default_voice,
            "voice_sha256": self._voice_sha256,
            "voice_license": DEFAULT_LICENSE,
            "voices": len(voices),
            "groups": self.voice_groups(),
            "sample_rate": SAMPLE_RATE,
            "model": {
                "repo": self.repo,
                "release": self.release,
                "license": DEFAULT_LICENSE,
                "sha256_expected": self.expected_model_sha256,
                "sha256_actual": self._model_sha256,
                "path": self._model_file,
                "offline": self.offline,
            },
            "device": self.runtime,
        }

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
    default_voice = DEFAULT_VOICE
    allowed_origins: ClassVar[set[str]] = set()
    synth_timeout_s = 60.0
    executor: ThreadPoolExecutor

    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        """每句合成都打一行会把主服务日志刷烂，只留错误。"""
        return

    def _cors_headers(self) -> None:
        origin = self.headers.get("Origin", "")
        if origin and origin in self.allowed_origins:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Max-Age", "600")

    def _json(self, code: int, obj: dict[str, Any]) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors_headers()
        self.end_headers()
        self.wfile.write(body)

    def _audio(self, data: bytes) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "audio/wav")
        self.send_header("X-Speech-Model", "kokoro")
        self.send_header("X-Speech-Device", getattr(self.synth, "device", "unknown"))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self._cors_headers()
        self.end_headers()
        self.wfile.write(data)

    def do_OPTIONS(self) -> None:
        origin = self.headers.get("Origin", "")
        if origin and origin not in self.allowed_origins:
            return self._json(403, {
                "ok": False,
                "code": "ORIGIN_NOT_ALLOWED",
                "error": f"origin 不在允许列表：{origin}",
            })
        self.send_response(204)
        self._cors_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        if self.path.startswith("/health"):
            info = self.synth.capabilities()
            code = 200 if info.get("ok") else 503
            return self._json(code, {
                **info,
                "default_voice": self.default_voice,
                "english": self.synth.en_callable() is not None,
                "loaded": sorted(self.synth._pipes),
            })
        if self.path.startswith("/capabilities"):
            info = self.synth.capabilities()
            return self._json(200 if info.get("ok") else 503, info)
        if "/voices" in self.path:
            try:
                voices = sorted(self.synth.voices())
            except Exception as exc:                           # noqa: BLE001
                return self._json(503, {
                    "ok": False,
                    "code": getattr(exc, "code", "CAPABILITY_UNAVAILABLE"),
                    "error": f"{type(exc).__name__}: {exc}",
                })
            return self._json(200, {
                "ok": True,
                "voices": voices,
                "default_voice": self.default_voice,
                "license": DEFAULT_LICENSE,
                "groups": self.synth.voice_groups(),
            })
        self._json(404, {"error": "not found"})

    def do_POST(self) -> None:
        if not self.path.startswith(("/v1/audio/speech", "/audio/speech")):
            return self._json(404, {"error": "not found"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            req = json.loads(self.rfile.read(n) or b"{}")
        except (ValueError, TypeError) as e:
            return self._json(400, {"error": f"请求体不是合法 JSON：{e}"})
        text = str(req.get("input") or "").strip()
        if not text:
            return self._json(400, {
                "ok": False, "code": "INVALID_INPUT", "error": "input 为空",
            })
        if len(text) > MAX_TEXT_CHARS:
            return self._json(400, {
                "ok": False,
                "code": "INVALID_INPUT",
                "error": f"input 超过 {MAX_TEXT_CHARS} 字符上限",
            })
        voice = str(req.get("voice") or self.default_voice)
        try:
            known = self.synth.voices()
        except Exception as e:                                 # noqa: BLE001
            return self._json(503, {
                "ok": False,
                "code": getattr(e, "code", "CAPABILITY_UNAVAILABLE"),
                "error": f"音色表不可用：{e}",
            })
        if voice not in known:
            # 静默换成默认音色会让"配了个不存在的音色"永远查不出来，所以如实拒绝
            sample = ", ".join(sorted(known)[:5])
            return self._json(400, {
                "ok": False,
                "code": "UNKNOWN_VOICE",
                "error": f"未知音色 {voice!r}（共 {len(known)} 个，"
                         f"如 {sample}；完整列表见 /voices）",
            })
        try:
            speed = float(req.get("speed") or 1.0)
        except (TypeError, ValueError):
            speed = 1.0
        if not MIN_SPEED <= speed <= MAX_SPEED:
            return self._json(400, {
                "ok": False,
                "code": "INVALID_INPUT",
                "error": f"speed 必须在 [{MIN_SPEED}, {MAX_SPEED}]",
            })
        try:
            future = self.executor.submit(self.synth.synth, text, voice, speed)
            data = future.result(timeout=self.synth_timeout_s)
        except FutureTimeoutError:
            return self._json(504, {
                "ok": False,
                "code": "TTS_TIMEOUT",
                "error": f"合成超过 {self.synth_timeout_s:g} 秒",
            })
        except Exception as e:
            log.exception("合成失败")
            return self._json(500, {
                "ok": False,
                "code": getattr(e, "code", "SYNTHESIS_FAILED"),
                "error": f"{type(e).__name__}: {e}",
            })
        if not data:
            return self._json(500, {
                "ok": False, "code": "SYNTHESIS_FAILED", "error": "模型没有产出任何音频",
            })
        self._audio(data)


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
    ap.add_argument("--release", default=DEFAULT_RELEASE, help="已核验的模型发布标签")
    ap.add_argument("--model-sha256", default=DEFAULT_MODEL_SHA256,
                    help="默认仓库主权重的 SHA-256")
    ap.add_argument("--voice", default=DEFAULT_VOICE, help="默认音色")
    ap.add_argument("--device", default="auto", choices=("auto", "cuda", "cpu"),
                    help="auto=有 CUDA 就用；与 Wav2Lip 抢显存时可显式给 cpu")
    ap.add_argument("--allow-network", action="store_true",
                    help="允许绑定非回环地址；仅供未暴露端口的内部 Compose 网络使用")
    ap.add_argument("--offline", action="store_true",
                    help="只允许本地模型快照，缺失时直接失败，不联网下载")
    ap.add_argument("--timeout", type=float, default=60.0,
                    help="单次模型合成的 API 超时秒数（默认 60）")
    ap.add_argument("--allow-origin", action="append", default=[],
                    help="额外允许的浏览器 Origin；可重复")
    ap.add_argument("--warm", action="store_true", help="启动时预热一句（首句不卡）")
    ap.add_argument("--check-only", action="store_true",
                    help="只打印运行时/模型能力 JSON，不启动 HTTP 服务")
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
        Handler.synth = KokoroSynth(
            a.repo,
            a.device,
            release=a.release,
            model_sha256=a.model_sha256,
            voice=a.voice,
            voice_sha256=DEFAULT_VOICE_SHA256 if a.voice == DEFAULT_VOICE else "",
            offline=a.offline,
        )
    except ServiceError as exc:
        print(json.dumps({
            "ok": False, "engine": "kokoro", "code": exc.code, "error": str(exc),
        }, ensure_ascii=False))
        return 3
    Handler.default_voice = a.voice
    Handler.synth_timeout_s = max(1.0, float(a.timeout))
    Handler.allowed_origins = {
        "http://127.0.0.1:5173", "http://localhost:5173",
        "http://127.0.0.1:4173", "http://localhost:4173",
        *[item.rstrip("/") for item in a.allow_origin if item.strip()],
    }
    Handler.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="kokoro-synth")
    try:
        info = Handler.synth.capabilities()
    except Exception as e:                                     # noqa: BLE001
        log.error("音色表加载失败（模型没下全？）: %s", e)
        return 3
    if not info.get("ok"):
        log.error("TTS 能力不可用：%s", info.get("reason"))
        print(json.dumps(info, ensure_ascii=False))
        Handler.executor.shutdown(wait=False, cancel_futures=True)
        return 3
    groups = info["groups"]
    if a.voice not in Handler.synth.voices():
        log.warning("默认音色 %r 不在音色表里（共 %d 个）；合成时会回 400",
                    a.voice, sum(groups.values()))
    if a.check_only:
        print(json.dumps(info, ensure_ascii=False, indent=2))
        Handler.executor.shutdown(wait=False, cancel_futures=True)
        return 0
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
        Handler.executor.shutdown(wait=False, cancel_futures=True)
    return 0


if __name__ == "__main__":
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    sys.exit(main())
