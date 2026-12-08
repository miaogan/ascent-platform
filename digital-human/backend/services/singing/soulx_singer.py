"""SoulX-Singer SVC 引擎——零样本歌声转换，薄封装官方推理，子进程桥接。

为什么是子进程而不是同进程 import
--------------------------------
SoulX-Singer 依赖 torch，而本项目的 API 主进程刻意跑系统 Python 3.13 且**不装
torch**（装了会搅乱测试基线）。因此 SoulX 跑在**独立 venv**
（``backend/.venv-ml``，torch 2.6.0+cu124），本引擎在主进程里只做
**编排 + 子进程调用**：把 ``cli.inference_svc`` 跑在 ml 自己的解释器下，
拿到生成的 wav 后再切 40ms 块流式回放。与 ``libs/expression._try_rubberband``
用 subprocess 调 rubberband 是同一思路。

2026-11-20 之前这里写死 conda 环境 ``soulxsinger``；conda 卸载后整条唱歌链路
直接失效，但报错只说"python.exe 未找到"，看不出该装什么。现在探测委托
``libs/pyenv.py``（优先 ``.venv-ml``）；旧三套 venv 与 conda 回退已于
2026-11-21 清理时移除。

为什么走 SVC 而不是 SVS
----------------------
SoulX 两条路：
    SVS（``cli.inference``）：要 ``prompt_metadata`` + ``target_metadata``
        （歌词逐字转录 + MIDI 音符对齐），由重量级 preprocess 管线产出，
        且自动对齐常错位、需 MIDI Editor 手动校对——首版不接。
    SVC（``cli.inference_svc``）：audio-to-audio，**免转录**——只要
        prompt_wav(本人音色) + target_wav(任意人唱的干声) + 两段各自 F0。
        F0 用官方 ``preprocess/tools/f0_extraction.F0Extractor``(RMVPE) 提取。
首版走 SVC：输入最简单、质量最高（note-timing 由目标干声保证）。

离线、非实时
-----------
SoulX 是整段扩散合成（n_steps 步 flow-matching，1~10× 实时速度），不能逐块流式。
``stream()`` 对每段：同步跑完子进程 → 读 wav → 按 40ms 块 yield。调用方
（SingingService._run_job）本就逐段消费，这段同步等待是预期行为。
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

# 本引擎产出的采样率（SoulX 固定 24kHz，见 soulxsinger.yaml audio.sample_rate）。
# 与 cfg.audio.sample_rate(48k) 不一致时，resample 由下游 sync/mixer 负责——
# 与 svc_rvc_sing 一样，本层只做"原样产出 + 在 voice_ctx 里如实上报"。
SOULX_SAMPLE_RATE = 24000


class SoulXSingerEngine(BaseSingingEngine):
    """SoulX-Singer SVC 分支引擎（子进程桥接）。

    输入契约（voice_ctx）：
        source_dry_path : str  —— 目标干声（任意人唱的原调干声），必填
        prompt_wav      : str  —— 本人参考音色（~30s 干净人声），缺省回落 cfg.soulx_prompt_wav
        pitch           : int  —— 半音整体升降调（映射到官方 --pitch_shift）
    输出：本人音色唱 target 段，float32 mono，24kHz，按 40ms 块 yield。
    """

    engine_name = "soulx_singer"

    # 与占位引擎不同：这一个**真的会出声**（子进程跑通后 IMPLEMENTED 保持 True）。
    IMPLEMENTED = True

    def load(self, cfg) -> None:
        # ---- 定位 SoulX 仓库与独立解释器 ----
        repo = Path(getattr(cfg, "soulx_repo", "") or self._default_repo())
        if not repo.is_dir():
            raise SingingEngineError(
                f"SoulX-Singer 仓库不存在: {repo}（应 clone 到 third_party/SoulX-Singer）"
            )
        self._repo = repo

        # 独立 venv 的 python.exe——绝不回退到当前解释器，主进程无 torch。
        py = getattr(cfg, "soulx_python", "") or self._default_python()
        if not py or not Path(py).is_file():
            raise SingingEngineError(
                "唱歌专用解释器未找到: " + f"{py or '(未配置 singing.soulx_python)'}。"
                "先跑 scripts\\setup_ml_env.bat 建 .venv-ml；"
                "或显式配置 singing.soulx_python / 环境变量 LDT_ML_PYTHON。"
            )
        self._python = str(py)

        # ---- 权重：SVC 本体 + RMVPE(F0 提取) ----
        model_pt = Path(getattr(cfg, "soulx_model", "")
                        or repo / "pretrained_models" / "SoulX-Singer" / "model-svc.pt")
        rmvpe_pt = Path(getattr(cfg, "soulx_rmvpe", "")
                        or repo / "pretrained_models" / "SoulX-Singer-Preprocess" / "rmvpe" / "rmvpe.pt")
        missing = [str(p) for p in (model_pt, rmvpe_pt) if not p.is_file()]
        if missing:
            raise SingingEngineError(
                "SoulX 权重缺失: " + "; ".join(missing) +
                "。下载: hf download Soul-AILab/SoulX-Singer 与 "
                "Soul-AILab/SoulX-Singer-Preprocess 到 pretrained_models/。"
            )
        self._model_pt = str(model_pt)
        self._rmvpe_pt = str(rmvpe_pt)

        self._config = str(repo / "soulxsinger" / "config" / "soulxsinger.yaml")
        self._device = getattr(cfg, "soulx_device", "cuda")
        self._fp16 = bool(getattr(cfg, "soulx_fp16", True))
        self._prompt_wav_default = getattr(cfg, "soulx_prompt_wav", "")
        # HF 镜像端点（whisper-base 首次推理联网拉取用），见 _run_soulx。
        self._hf_endpoint = getattr(cfg, "soulx_hf_endpoint", "")

        # ---- 就绪体检：在 SoulX 解释器下做一次轻量 import，把缺依赖/缺件在启动期就暴露 ----
        probe = (
            "import sys; sys.path.insert(0, r'%s');"
            "import torch;"
            "from soulxsinger.models.soulxsinger_svc import SoulXSingerSVC;"
            "from preprocess.tools.f0_extraction import F0Extractor;"
            "print('ok', torch.cuda.is_available())"
        ) % (str(self._repo).replace("\\", "\\\\"))
        try:
            out = subprocess.run(
                [self._python, "-c", probe],
                capture_output=True, text=True, timeout=120,
                cwd=str(self._repo),
            )
        except Exception as exc:  # noqa: BLE001
            raise SingingEngineError(f"SoulX 就绪体检子进程失败: {exc}") from exc
        if out.returncode != 0 or "ok" not in out.stdout:
            raise SingingEngineError(
                "SoulX 就绪体检失败（soulxsinger 环境缺依赖？）。stderr: "
                + (out.stderr.strip()[-400:] or "(空)")
            )

        self.ready = True
        self._hint = ""

    # ---------------------------------------------------------------- stream
    def stream(self, segment, lyrics_text, voice_ctx=None) -> Iterator[np.ndarray]:
        """对一段：子进程跑 SVC → 读 24kHz wav → 切 40ms 块 yield。

        SoulX 是离线整段合成，这里的"流式"是合成完再分块回放——调用方逐段消费，
        段内同步等待是预期。segment 的 start_s/end_s 用于从 target 干声切片。
        """
        if not self.ready:
            raise SingingEngineError(f"SoulX 引擎未就绪: {self._hint}")
        ctx = voice_ctx or {}
        target_wav = ctx.get("source_dry_path") or ctx.get("accompaniment_path") or ""
        if not target_wav or not Path(target_wav).is_file():
            raise SingingEngineError(
                "SVC 需要 source_dry_path（目标干声），当前: " + (target_wav or "(空)")
            )
        prompt_wav = ctx.get("prompt_wav") or self._prompt_wav_default
        if not prompt_wav or not Path(prompt_wav).is_file():
            raise SingingEngineError(
                "SVC 需要 prompt_wav（本人参考音色）。配置 singing.soulx_prompt_wav "
                "或在 voice_ctx 里传 prompt_wav。"
            )
        pitch = int(ctx.get("pitch", 0))

        with tempfile.TemporaryDirectory(prefix="soulx_") as td:
            tdp = Path(td)
            # 1) 按 segment 切 target 干声（整段太长发散，且对齐 lyric 行）
            seg_wav = tdp / "target_seg.wav"
            self._cut_segment(target_wav, segment.start_s, segment.end_s, seg_wav)
            # 2) 提取两段 F0（RMVPE）——在 SoulX 解释器下跑，复用官方 F0Extractor
            pt_f0 = tdp / "prompt_f0.npy"
            gt_f0 = tdp / "target_f0.npy"
            self._extract_f0(prompt_wav, pt_f0, tdp)
            self._extract_f0(str(seg_wav), gt_f0, tdp)
            # 3) 跑 SVC 推理。auto_shift 默认关（见 _run_svc 的说明），
            #    只有调用方显式要"贴合参考音域"时才在 voice_ctx 里打开。
            out_dir = tdp / "out"
            self._run_svc(prompt_wav, str(seg_wav), pt_f0, gt_f0, out_dir, pitch,
                          auto_shift=bool(ctx.get("auto_shift", False)))
            gen = out_dir / "generated.wav"
            if not gen.is_file():
                raise SingingEngineError("SVC 子进程未产出 generated.wav")
            audio = self._read_wav_mono(gen)

        # 4) 按 40ms 块流式回放（与 audio.block_ms 对齐）
        step = int(SOULX_SAMPLE_RATE * 0.04)
        for i in range(0, audio.shape[0], step):
            yield audio[i:i + step]

    # ---------------------------------------------------------------- 子进程原语
    def _run_soulx(self, args: list[str], timeout: int, what: str) -> None:
        """在 SoulX 解释器 + 仓库根下跑一条命令；失败转成 SingingEngineError。"""
        env = dict(os.environ)
        # 让官方包可导入（等价于 infer.sh 的 export PYTHONPATH=$root_dir）
        env["PYTHONPATH"] = str(self._repo) + os.pathsep + env.get("PYTHONPATH", "")
        # SVC 的 WhisperEncoder 会在首次推理时联网拉 openai/whisper-base。
        # 国内直连 huggingface.co 常被墙/代理拦，给一个可覆盖的镜像端点：
        # 配置 singing.soulx_hf_endpoint，缺省回落环境变量，再回落 hf-mirror。
        # 已在官方源缓存过的环境不受影响（transformers 命中本地缓存即不联网）。
        env.setdefault("HF_ENDPOINT",
                       getattr(self, "_hf_endpoint", "") or "https://hf-mirror.com")
        try:
            out = subprocess.run(
                [self._python] + args,
                capture_output=True, text=True, timeout=timeout,
                cwd=str(self._repo), env=env,
            )
        except subprocess.TimeoutExpired as exc:
            raise SingingEngineError(f"{what} 超时（>{timeout}s）") from exc
        except Exception as exc:  # noqa: BLE001
            raise SingingEngineError(f"{what} 子进程失败: {exc}") from exc
        if out.returncode != 0:
            raise SingingEngineError(
                f"{what} 退出码 {out.returncode}。stderr: "
                + (out.stderr.strip()[-500:] or "(空)")
            )

    def _extract_f0(self, wav_path: str, f0_out: Path, tdp: Path) -> None:
        snippet = (
            "import sys; sys.path.insert(0, r'%s');"
            "from preprocess.tools.f0_extraction import F0Extractor;"
            "pe = F0Extractor(r'%s', device='%s', is_half=%s, verbose=False);"
            "pe.process(r'%s', f0_path=r'%s')"
        ) % (
            str(self._repo).replace("\\", "\\\\"),
            self._rmvpe_pt.replace("\\", "\\\\"),
            self._device,
            "True" if self._fp16 else "False",
            str(Path(wav_path).resolve()).replace("\\", "\\\\"),
            str(f0_out.resolve()).replace("\\", "\\\\"),
        )
        self._run_soulx(["-c", snippet], timeout=180, what=f"F0 提取({Path(wav_path).name})")

    def _run_svc(self, prompt_wav, target_wav, pt_f0, gt_f0, out_dir: Path, pitch: int,
                 auto_shift: bool = False) -> None:
        """跑 cli.inference_svc。

        ``auto_shift`` 默认 **False**，这一点在 2026-11-21 才真正对齐注释——
        以前参数默认是 True（官方 infer_svc.sh 也开着），于是每段都会把目标音高
        整体平移到参考音色的中位 F0：

            * 整首分段时各段算出的位移不同（实测 -13~-20 半音），段间突然变调；
            * 单段也会把旋律整体搬进参考音域，音高差得远时（如男低音 67Hz 的干声
              配女声参考）直接搬到 347Hz，旋律结构被破坏 —— 实测 F0 相关系数
              从应有的高分掉到 **-0.05**，等于"唱得完全不是那首歌"。

        需要升降调用 ``pitch``（半音，全曲统一）显式指定；``auto_shift`` 只在
        "确定目标与参考音域接近、只差一点点"时手动打开。
        """
        args = [
            "-m", "cli.inference_svc",
            "--device", self._device,
            "--model_path", self._model_pt,
            "--config", self._config,
            "--prompt_wav_path", str(Path(prompt_wav).resolve()),
            "--target_wav_path", str(Path(target_wav).resolve()),
            "--prompt_f0_path", str(Path(pt_f0).resolve()),
            "--target_f0_path", str(Path(gt_f0).resolve()),
            "--save_dir", str(out_dir.resolve()),
            "--pitch_shift", str(pitch),
        ]
        if auto_shift:
            args.append("--auto_shift")
        if self._fp16:
            args.append("--fp16")
        # 扩散 n_steps 步 + 逐段，给足超时；长段可能数分钟。
        self._run_soulx(args, timeout=600, what="SVC 推理")

    # ---------------------------------------------------------------- 音频小工具
    @staticmethod
    def _cut_segment(src_wav: str, start_s: float, end_s: float, out_wav: Path) -> None:
        """用 soundfile 切 [start_s, end_s) 段。整段（end<=start）则原样拷贝重采样为 mono。"""
        import soundfile as sf
        data, sr = sf.read(src_wav, dtype="float32", always_2d=True)
        mono = data.mean(axis=1)
        s = max(0, int(start_s * sr))
        e = int(end_s * sr) if end_s > start_s else mono.shape[0]
        seg = mono[s:e] if e > s else mono
        if seg.shape[0] < sr // 10:  # 短于 0.1s 没意义，退回整段
            seg = mono
        sf.write(str(out_wav), seg, sr)

    @staticmethod
    def _read_wav_mono(wav_path: Path) -> np.ndarray:
        import soundfile as sf
        data, _sr = sf.read(str(wav_path), dtype="float32", always_2d=True)
        return np.asarray(data.mean(axis=1), dtype="float32").reshape(-1)

    # ---------------------------------------------------------------- 默认路径
    @staticmethod
    def _default_repo() -> str:
        # 本文件在 backend/services/singing/，third_party 与 backend 同级。
        # 用相对定位，别写工作区名——目录从 beta_cunningham 改名后踩过。
        here = Path(__file__).resolve()
        repo_root = here.parents[3]
        return str(repo_root / "third_party" / "SoulX-Singer")

    @staticmethod
    def _default_python() -> str:
        """找到能跑 torch 的解释器——委托给共用的 ``libs.pyenv`` 探测器。

        2026-11-21 三套 venv 合并为 ``.venv-ml``，探测逻辑收敛到一处
        （``libs/pyenv.py``），避免每个能力各写一份、迁移时漏改。优先级：
        ``LDT_ML_PYTHON`` / ``LDT_SINGING_PYTHON``（兼容）→ ``.venv-ml``。
        **绝不回退当前解释器**（py313 主进程无 torch）。
        """
        from libs.pyenv import find_ml_python
        return find_ml_python()

    def close(self) -> None:
        self.ready = False
