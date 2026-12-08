"""RVC singing 引擎——用训练好的 RVC 模型把任意干声转成目标音色唱歌。

与 services/audio/main.py 的实时变声共用 RVC-WebUI 的推理核心（infer.vc.modules.VC），
但走**离线翻唱**路线：给一段别人唱的干声 → 输出目标音色（如剑魔）唱的同一段。

为什么是子进程而不是同进程 import（2026-11-21 重构）
----------------------------------------------------
RVC 推理依赖 torch，而本项目的 API 主进程刻意跑系统 Python 3.13 且**不装
torch**（装了会搅乱测试基线）。之前这里同进程 ``import torch``，py313 主进程
下引擎加载必然失败 → 静默降级 passthrough（假成功）。现在照 ``soulx_singer``
同一模式拆成两层：

    RVCInferCore   —— 进程内 torch 内核。只能在 ml venv（.venv-ml，有 torch）
                      里用；离线 CLI ``rvc_cover.py`` 直接用它。
    RVCSingEngine  —— 主进程编排器（引擎槽位）。只做路径解析 + 子进程调用：
                      启动期探活一次，每段切好干声后调 ``rvc_worker.py``
                      在 ml 解释器下跑完整转换，读回 wav 切 40ms 块回放。

顺带修掉旧实现的一个副作用：老 load() 在主进程里 ``os.chdir(rvc_root)``
且从不恢复——API 整个进程的相对路径语义都被 RVC 拐走了。现在 chdir 只
发生在子进程里。

流水线（与手工跑通的剑魔 Teeth 全曲版一致）：
    干声 → RVC vc_single 转换 → 噪声门(压静音段电流声) → [可选净化混音]
    → float32 mono 按 40ms 块流式 yield。

输入契约（voice_ctx，主进程编排器与内核一致）：
    source_dry_path : str  —— 目标干声（任意人唱的原调干声），必填
    ref_dry_path    : str  —— 噪声门参考干声；默认同 source_dry_path
    pitch           : int  —— 半音变调，默认 0（保原调，靠训练模型够高音）
    index_rate      : float—— 索引检索占比，默认 0.75
    protect         : float—— 清辅音/呼吸保护 0~0.5，默认 0.33
    f0_method       : str  —— 默认 rmvpe
输出：目标音色唱该段，float32 mono，按 40ms 块 yield。
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Iterator

import numpy as np

from .engine import BaseSingingEngine, SingingEngineError
from . import rvc_pipeline

# 后处理固定参数（与 rvc_cover.py 的 CLI 默认值一致）
_LOWPASS_CUTOFF = 9000.0


# ==================================================================== #
# torch 内核：只能在有 torch 的 ml venv 里 import / 用
# ==================================================================== #
class RVCInferCore:
    """RVC-WebUI 推理内核（进程内，需要 torch）。

    运行环境：``.venv-ml``（统一 ML 环境，torch 2.6.0+cu124）。**不要**在
    py313 主进程里实例化它——import torch 那一行就会 ModuleNotFoundError。
    主进程走 ``RVCSingEngine``（子进程编排），离线 CLI ``rvc_cover.py``
    直接用本类。
    """

    def __init__(self, log=None):
        self.log = log
        self.ready = False
        self._vc = None

    # ------------------------------------------------------------------ #
    def load(self, cfg, log=None) -> None:
        log = log or self.log
        # RVC-WebUI 项目根（含 infer/ configs/ assets/）。
        # 默认按仓库相对位置推：<repo>/third_party/Retrieval-based-Voice-Conversion-WebUI。
        # 默认值由项目根派生，避免目录迁移后写死路径失效。
        _repo = os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))))
        self._rvc_root = getattr(cfg, "rvc_root", "") or os.environ.get(
            "RVC_ROOT",
            os.path.normpath(os.path.join(_repo, "..", "third_party",
                                          "Retrieval-based-Voice-Conversion-WebUI")),
        )
        ckpt = getattr(cfg, "rvc_model", "") or os.environ.get(
            "RVC_MODEL", r"assets/weights/voice-model.pth"
        )
        index = getattr(cfg, "rvc_index", "") or os.environ.get("RVC_INDEX", "")

        if not os.path.isdir(self._rvc_root):
            raise SingingEngineError(f"RVC-WebUI 根目录不存在: {self._rvc_root}")
        # ckpt 相对路径 → 相对 rvc_root
        if not os.path.isabs(ckpt):
            ckpt = os.path.join(self._rvc_root, ckpt)
        if not os.path.exists(ckpt):
            raise SingingEngineError(f"RVC 模型不存在: {ckpt}")

        try:
            # 必须把 rvc_root 放 sys.path 首位，否则 infer/configs 解析不到
            if self._rvc_root not in sys.path:
                sys.path.insert(0, self._rvc_root)
            # weight_root 供 VC 内部按模型名找权重
            os.environ["weight_root"] = os.path.dirname(ckpt)
            self._model_name = os.path.basename(ckpt)
            # rmvpe.pt 目录（pipeline.get_f0 读 os.environ["rmvpe_root"]）
            os.environ.setdefault("rmvpe_root", os.path.join(self._rvc_root, "assets", "rmvpe"))
            # i18n / configs 用相对路径读 ./i18n/locale/*.json → 工作目录须在 rvc_root
            # （本类只在子进程/离线 CLI 里跑，chdir 不会污染 API 主进程）
            os.chdir(self._rvc_root)

            from configs.config import Config
            from infer.vc.modules import VC
        except Exception as exc:  # noqa: BLE001
            raise SingingEngineError(f"RVC 推理核心导入失败: {exc}") from exc

        # Config() 会读 sys.argv，先清空防 argparse 干扰
        orig_argv = sys.argv[:]
        sys.argv = [sys.argv[0]]
        try:
            config = Config()
        finally:
            sys.argv = orig_argv

        try:
            vc = VC(config)
            vc.get_vc(self._model_name)
        except Exception as exc:  # noqa: BLE001
            raise SingingEngineError(f"RVC 模型加载失败: {exc}") from exc

        # 索引：显式给 → 用之；否则按模型名自动匹配 added 索引
        self._index_path = ""
        if index:
            self._index_path = index if os.path.isabs(index) else os.path.join(self._rvc_root, index)
        else:
            try:
                from infer.vc.utils import get_index_path_from_model
                spk = int(getattr(cfg, "speaker_id", 0))
                self._index_path = get_index_path_from_model(self._model_name, spk) or ""
            except Exception:  # noqa: BLE001
                self._index_path = ""

        self._vc = vc
        self._ckpt = ckpt
        self._speaker_id = int(getattr(cfg, "speaker_id", 0))
        self.ready = True
        if log:
            log.info(
                "RVC singing 就绪: model=%s spk=%d index=%s device=%s",
                self._model_name, self._speaker_id,
                os.path.basename(self._index_path) if self._index_path else "(auto/none)",
                getattr(config, "device", "?"),
            )

    # ------------------------------------------------------------------ #
    def _convert(self, dry_path: str, pitch: int, f0_method: str,
                 index_rate: float, rms_mix: float, protect: float):
        """对整段干声跑一次 RVC 转换，返回 (sr, audio_float32_mono)。"""
        status, result = self._vc.vc_single(
            self._speaker_id,
            dry_path,
            pitch,
            f0_method,
            self._index_path,
            index_rate,
            0,          # resample_sr=0 → 用模型采样率
            rms_mix,
            protect,
        )
        if not result or result[0] is None or result[1] is None:
            raise SingingEngineError(f"RVC 转换失败: {status}")
        sr, audio = result[0], result[1]
        audio = np.asarray(audio)
        if audio.ndim > 1:
            audio = audio.mean(axis=-1) if audio.shape[-1] <= 2 else audio[0]
        # pipeline 末段产出 int16（(x*32768).astype(int16)）→ 归一化回 float32 [-1,1]
        if audio.dtype == np.int16:
            audio = audio.astype(np.float32) / 32768.0
        elif audio.dtype != np.float32:
            audio = audio.astype(np.float32)
            if np.abs(audio).max() > 1.5:   # 仍是 int 量程的保险
                audio = audio / 32768.0
        return sr, audio

    # ------------------------------------------------------------------ #
    def convert_full(self, dry_path: str, ref_dry_path: str, pitch: int,
                     f0_method: str, index_rate: float, rms_mix: float,
                     protect: float, start_s: float = 0.0, end_s: float = 0.0):
        """转换 + 低通柔化 + 噪声门 + 段切片，返回 (sr, vocal_float32_mono)。

        start_s/end_s 指定输出区间（秒）；end<=start 视为整段。
        """
        if not self.ready or self._vc is None:
            raise SingingEngineError("RVC singing 未就绪")

        # 1) RVC 转换（整段一次）
        sr, vocal = self._convert(dry_path, pitch, f0_method, index_rate, rms_mix, protect)

        # 2) 低通柔化（剑魔沙哑音色，去高频毛刺/电音）
        try:
            vocal = rvc_pipeline.lowpass(vocal, sr, cutoff=_LOWPASS_CUTOFF)
        except Exception:  # noqa: BLE001
            pass

        # 3) 噪声门：用参考干声包络压掉静音段电流声
        try:
            import librosa
            ref, _ = librosa.load(ref_dry_path, sr=sr, mono=True)
            n = min(len(vocal), len(ref))
            ref = ref[:n]
            vocal = vocal[:n]
            vocal, _gate = rvc_pipeline.noise_gate(vocal, ref, sr)
        except Exception:  # noqa: BLE001
            if self.log:
                self.log.warning("噪声门跳过（%s 读取失败）", ref_dry_path)

        # 4) 若指定了 segment 区间，只取该段
        s0 = max(0.0, start_s); s1 = end_s
        if s1 > s0:
            i0 = int(s0 * sr); i1 = min(len(vocal), int(s1 * sr))
            vocal = vocal[i0:i1] if i1 > i0 else vocal
        return sr, np.asarray(vocal, dtype=np.float32)

    # ------------------------------------------------------------------ #
    def stream(self, segment, lyrics_text, voice_ctx=None) -> Iterator[np.ndarray]:
        """对一段：转换 + 后处理 → 按 40ms 块流式 yield（进程内用法）。"""
        ctx = voice_ctx or {}
        dry = ctx.get("source_dry_path") or ""
        if not dry or not os.path.exists(dry):
            raise SingingEngineError(
                "SVC 需要 source_dry_path（目标干声），当前: " + (dry or "(空)"))
        ref_dry_path = ctx.get("ref_dry_path") or dry
        pitch = int(ctx.get("pitch", 0))
        f0_method = ctx.get("f0_method", "rmvpe")
        index_rate = float(ctx.get("index_rate", 0.75))
        rms_mix = float(ctx.get("rms_mix_rate", 1.0))
        protect = float(ctx.get("protect", 0.33))

        sr, vocal = self.convert_full(
            dry, ref_dry_path, pitch, f0_method, index_rate, rms_mix, protect,
            start_s=max(0.0, segment.start_s), end_s=segment.end_s,
        )

        # 按 40ms 块流式 yield（与 audio.block_ms 对齐）
        step = int(sr * 0.04)
        for i in range(0, len(vocal), step):
            yield vocal[i:i + step].astype(np.float32)

    def close(self) -> None:
        self._vc = None
        self.ready = False


# ==================================================================== #
# 主进程编排器：子进程桥接（照 soulx_singer 同一模式）
# ==================================================================== #
class RVCSingEngine(BaseSingingEngine):
    """RVC singing 分支引擎（子进程桥接版，py313 主进程可用）。

    load() 只做路径解析 + 在 ml 解释器下探活一次（import torch + VC 核心）；
    stream() 把干声切片 → 子进程跑 ``rvc_worker.py`` 完整转换 → 读回 wav
    切 40ms 块 yield。模型权重在每次子进程里加载（与 SoulX 同一取舍）。
    """

    engine_name = "svc_rvc_sing"

    # 推理真的会出声（子进程桥接跑通后保持 True）。
    IMPLEMENTED = True

    # ---------------------------------------------------------------- load
    def load(self, cfg) -> None:
        # ---- 路径解析（主进程就能做的部分；模型/索引匹配留给子进程）----
        _repo = os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))))
        self._rvc_root = os.path.normpath(getattr(cfg, "rvc_root", "") or os.environ.get(
            "RVC_ROOT",
            os.path.join(_repo, "..", "third_party",
                         "Retrieval-based-Voice-Conversion-WebUI"),
        ))
        if not os.path.isdir(self._rvc_root):
            raise SingingEngineError(f"RVC-WebUI 根目录不存在: {self._rvc_root}")

        ckpt = getattr(cfg, "rvc_model", "") or os.environ.get(
            "RVC_MODEL", r"assets/weights/voice-model.pth")
        if not os.path.isabs(ckpt):
            ckpt = os.path.join(self._rvc_root, ckpt)
        if not os.path.exists(ckpt):
            raise SingingEngineError(f"RVC 模型不存在: {ckpt}")
        self._ckpt = os.path.normpath(ckpt)

        index = getattr(cfg, "rvc_index", "") or os.environ.get("RVC_INDEX", "")
        self._index = index if os.path.isabs(index) else (
            os.path.normpath(os.path.join(self._rvc_root, index)) if index else "")
        self._speaker_id = int(getattr(cfg, "speaker_id", 0))

        # ---- ml 解释器：绝不回退当前解释器（py313 主进程无 torch）----
        from libs.pyenv import find_ml_python
        py = find_ml_python()
        if not py or not Path(py).is_file():
            raise SingingEngineError(
                "ML 解释器未找到（RVC singing 需要 torch）。"
                "先跑 scripts\\setup_ml_env.bat 建 .venv-ml；"
                "或显式设置环境变量 LDT_ML_PYTHON。"
            )
        self._python = str(py)

        # ---- 就绪体检：在 ml 解释器下 import torch + RVC 推理核心 ----
        # 只 import 不加载权重（VC 实例化/get_vc 留给 worker，探活要快）。
        env = dict(os.environ)
        env["weight_root"] = os.path.dirname(self._ckpt)
        env.setdefault("rmvpe_root", os.path.join(self._rvc_root, "assets", "rmvpe"))
        probe = (
            "import sys; sys.path.insert(0, r'%s');"
            "import torch;"
            "from configs.config import Config;"
            "from infer.vc.modules import VC;"
            "print('ok', torch.cuda.is_available())"
        ) % (self._rvc_root.replace("\\", "\\\\"))
        try:
            out = subprocess.run(
                [self._python, "-c", probe],
                capture_output=True, text=True, timeout=180,
                cwd=self._rvc_root, env=env,
            )
        except Exception as exc:  # noqa: BLE001
            raise SingingEngineError(f"RVC 就绪体检子进程失败: {exc}") from exc
        if out.returncode != 0 or "ok" not in out.stdout:
            raise SingingEngineError(
                "RVC 就绪体检失败（.venv-ml 缺依赖 / 权重缺失？）。stderr: "
                + (out.stderr.strip()[-400:] or "(空)")
            )

        self._worker = str(Path(__file__).with_name("rvc_worker.py").resolve())
        self.ready = True
        self._hint = ""
        if self.log:
            self.log.info(
                "RVC singing 就绪（子进程桥接）: python=%s model=%s spk=%d rvc_root=%s",
                self._python, os.path.basename(self._ckpt), self._speaker_id,
                self._rvc_root,
            )

    # ---------------------------------------------------------------- stream
    def stream(self, segment, lyrics_text, voice_ctx=None) -> Iterator[np.ndarray]:
        """对一段：切干声 → 子进程转换 → 读回 wav → 切 40ms 块 yield。

        "流式"是合成完再分块回放——调用方逐段消费，段内同步等待是预期。
        """
        if not self.ready:
            raise SingingEngineError(f"RVC 引擎未就绪: {self._hint}")
        ctx = voice_ctx or {}
        dry = ctx.get("source_dry_path") or ""
        if not dry or not Path(dry).is_file():
            raise SingingEngineError(
                "SVC 需要 source_dry_path（目标干声），当前: " + (dry or "(空)"))
        ref = ctx.get("ref_dry_path") or dry
        pitch = int(ctx.get("pitch", 0))
        f0_method = ctx.get("f0_method", "rmvpe")
        index_rate = float(ctx.get("index_rate", 0.75))
        rms_mix = float(ctx.get("rms_mix_rate", 1.0))
        protect = float(ctx.get("protect", 0.33))

        # 复用 SoulX 的切片/读回小工具（soundfile，主进程就有，无 torch）
        from .soulx_singer import SoulXSingerEngine

        with tempfile.TemporaryDirectory(prefix="rvc_sing_") as td:
            tdp = Path(td)
            dry_seg = tdp / "dry_seg.wav"
            ref_seg = tdp / "ref_seg.wav"
            SoulXSingerEngine._cut_segment(dry, segment.start_s, segment.end_s, dry_seg)
            if Path(ref).is_file():
                SoulXSingerEngine._cut_segment(ref, segment.start_s, segment.end_s, ref_seg)
            else:
                ref_seg = dry_seg   # 噪声门参考缺失 → 退回用干声自己
            out_wav = tdp / "converted.wav"
            self._run_worker(dry_seg, ref_seg, out_wav,
                             pitch, f0_method, index_rate, rms_mix, protect)
            if not out_wav.is_file():
                raise SingingEngineError("RVC 子进程未产出 converted.wav")
            import soundfile as sf
            sr = int(sf.info(str(out_wav)).samplerate)
            audio = SoulXSingerEngine._read_wav_mono(out_wav)

        # 按 40ms 块流式回放（与 audio.block_ms 对齐）
        step = int(sr * 0.04)
        for i in range(0, audio.shape[0], step):
            yield audio[i:i + step]

    # ---------------------------------------------------------------- 子进程
    def _run_worker(self, dry_seg: Path, ref_seg: Path, out_wav: Path,
                    pitch: int, f0_method: str, index_rate: float,
                    rms_mix: float, protect: float) -> None:
        """在 ml 解释器下跑 rvc_worker.py；失败转成 SingingEngineError。"""
        args = [
            self._python, self._worker,
            "--input", str(dry_seg.resolve()),
            "--ref", str(ref_seg.resolve()),
            "--output", str(out_wav.resolve()),
            "--rvc-root", self._rvc_root,
            "--model", self._ckpt,
            "--index", self._index,
            "--speaker-id", str(self._speaker_id),
            "--pitch", str(pitch),
            "--f0-method", f0_method,
            "--index-rate", str(index_rate),
            "--rms-mix-rate", str(rms_mix),
            "--protect", str(protect),
        ]
        try:
            out = subprocess.run(args, capture_output=True, text=True, timeout=600)
        except subprocess.TimeoutExpired as exc:
            raise SingingEngineError("RVC 转换超时（>600s）") from exc
        except Exception as exc:  # noqa: BLE001
            raise SingingEngineError(f"RVC 转换子进程失败: {exc}") from exc
        if out.returncode != 0 or "RVC_WORKER_OK" not in out.stdout:
            raise SingingEngineError(
                "RVC 转换退出码 %d。stderr: %s" % (
                    out.returncode, out.stderr.strip()[-500:] or "(空)")
            )

    def close(self) -> None:
        self.ready = False
