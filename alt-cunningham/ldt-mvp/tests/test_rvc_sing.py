"""RVC singing 引擎（services/singing/svc_rvc_sing.py）的契约测试。

为什么用假子进程而不是真跑
--------------------------
RVC 推理需要 torch（统一环境 .venv-ml）与本地模型权重——单测既不依赖
真实权重也不真跑推理。这组测试钉住的是**编排契约**（2026-11-21 起引擎
改为子进程桥接，与 test_soulx_singer.py 同一思路）：

    - load()：缺 RVC 根目录 / 缺权重 / 缺 ml 解释器 / 探活失败 →
      必须抛 SingingEngineError 并给出可读原因；探活成功 → ready。
    - stream()：缺干声必须显式报错（不许静音假成功）；子进程产出的
      wav 必须按真实采样率切成 40ms 块流式回放。
    - rvc_cover.py 必须引用 RVCInferCore（进程内内核），而不是编排器——
      它本来就在 ml venv 里跑，绕一层子进程是浪费。
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from libs.singing_packets import MelodySegment  # noqa: E402
from services.singing import svc_rvc_sing as rvc  # noqa: E402
from services.singing.engine import build_singing_engine  # noqa: E402


def _cfg(**over):
    """最小 singing 配置（SimpleNamespace 模拟 cfg.singing）。"""
    base = dict(
        engine="svc_rvc_sing",
        rvc_root="", rvc_model="", rvc_index="", speaker_id=0,
    )
    base.update(over)
    return SimpleNamespace(**base)


class TestLoadRejectsBadSetup:
    """load() 在环境不齐时必须显式报错，绝不假装 ready。"""

    def test_missing_rvc_root_raises(self, tmp_path):
        eng = rvc.RVCSingEngine()
        with pytest.raises(rvc.SingingEngineError, match="根目录不存在"):
            eng.load(_cfg(rvc_root=str(tmp_path / "no_such_rvc")))

    def test_missing_ckpt_raises(self, tmp_path):
        root = tmp_path / "rvc"
        root.mkdir()
        eng = rvc.RVCSingEngine()
        with pytest.raises(rvc.SingingEngineError, match="模型不存在"):
            eng.load(_cfg(rvc_root=str(root), rvc_model="assets/weights/none.pth"))

    def test_missing_ml_python_raises(self, tmp_path, monkeypatch):
        root = tmp_path / "rvc"
        root.mkdir()
        (root / "assets" / "weights").mkdir(parents=True)
        (root / "assets" / "weights" / "voice-model.pth").write_text("x")
        monkeypatch.setattr("libs.pyenv.find_ml_python", lambda: "")
        eng = rvc.RVCSingEngine()
        with pytest.raises(rvc.SingingEngineError, match="解释器未找到"):
            eng.load(_cfg(rvc_root=str(root)))

    def test_probe_failure_raises_with_stderr(self, tmp_path, monkeypatch):
        root, py = self._mk_ready_fs(tmp_path)
        monkeypatch.setattr("libs.pyenv.find_ml_python", lambda: str(py))
        monkeypatch.setattr(rvc.subprocess, "run",
                            lambda *a, **k: SimpleNamespace(
                                returncode=1, stdout="", stderr="No module named 'torch'"))
        eng = rvc.RVCSingEngine()
        with pytest.raises(rvc.SingingEngineError, match="就绪体检失败") as exc:
            eng.load(_cfg(rvc_root=str(root), rvc_model=str(root / "assets" / "weights" / "voice-model.pth")))
        assert "torch" in str(exc.value)  # 子进程 stderr 必须带进异常

    def test_probe_ok_marks_ready(self, tmp_path, monkeypatch):
        root, py = self._mk_ready_fs(tmp_path)
        monkeypatch.setattr("libs.pyenv.find_ml_python", lambda: str(py))
        monkeypatch.setattr(rvc.subprocess, "run",
                            lambda *a, **k: SimpleNamespace(
                                returncode=0, stdout="ok True\n", stderr=""))
        eng = rvc.RVCSingEngine()
        eng.load(_cfg(rvc_root=str(root), rvc_model=str(root / "assets" / "weights" / "voice-model.pth")))
        assert eng.ready is True
        assert eng.produces_audio() is True   # IMPLEMENTED=True 且 ready
        assert eng.hint == ""

    # ---- 造一套"文件齐全"的假文件系统，返回 (rvc_root, ml_python) ----
    @staticmethod
    def _mk_ready_fs(tmp_path):
        root = tmp_path / "rvc"
        (root / "assets" / "weights").mkdir(parents=True)
        (root / "assets" / "weights" / "voice-model.pth").write_text("x")
        py = tmp_path / "python.exe"
        py.write_text("x")
        return root, py


class TestStreamContract:
    """stream() 的输入校验与 40ms 分块回放。"""

    def _loaded_engine(self, tmp_path, monkeypatch):
        root, py = TestLoadRejectsBadSetup._mk_ready_fs(tmp_path)
        monkeypatch.setattr("libs.pyenv.find_ml_python", lambda: str(py))
        monkeypatch.setattr(rvc.subprocess, "run",
                            lambda *a, **k: SimpleNamespace(
                                returncode=0, stdout="ok True", stderr=""))
        eng = rvc.RVCSingEngine()
        eng.load(_cfg(rvc_root=str(root), rvc_model=str(root / "assets" / "weights" / "voice-model.pth")))
        return eng

    @staticmethod
    def _write_wav(path: Path, dur_s: float, sr: int) -> None:
        audio = np.sin(2 * np.pi * 220 * np.arange(int(sr * dur_s)) / sr)
        sf.write(str(path), audio.astype("float32"), sr)

    def test_stream_requires_ready(self):
        eng = rvc.RVCSingEngine()
        with pytest.raises(rvc.SingingEngineError, match="未就绪"):
            list(eng.stream(MelodySegment(0.0, 1.0), "歌词", {}))

    def test_stream_requires_dry(self, tmp_path, monkeypatch):
        eng = self._loaded_engine(tmp_path, monkeypatch)
        with pytest.raises(rvc.SingingEngineError, match="source_dry_path"):
            list(eng.stream(MelodySegment(0.0, 1.0), "歌词", {}))

    def test_stream_yields_40ms_blocks(self, tmp_path, monkeypatch):
        """端到端假跑：子进程"产出"一个 wav，引擎按真实 sr 切 40ms 块回放。"""
        eng = self._loaded_engine(tmp_path, monkeypatch)
        dry = tmp_path / "dry.wav"
        ref = tmp_path / "ref.wav"
        self._write_wav(dry, 1.0, 24000)
        self._write_wav(ref, 1.0, 24000)

        # 假 worker：真实写出 2 秒 24kHz wav（用真 soundfile IO，绕开 torch）
        sr_out = 24000
        fake_audio = np.sin(2 * np.pi * 330 * np.arange(sr_out * 2) / sr_out)
        monkeypatch.setattr(
            rvc.RVCSingEngine, "_run_worker",
            lambda self, dry_seg, ref_seg, out_wav, *rest: sf.write(str(out_wav), fake_audio, sr_out))

        blocks = list(eng.stream(MelodySegment(0.0, 1.0), "歌词",
                                 {"source_dry_path": str(dry), "ref_dry_path": str(ref), "pitch": 2}))
        step = int(sr_out * 0.04)
        assert len(blocks) == (len(fake_audio) + step - 1) // step
        assert all(isinstance(b, np.ndarray) and b.dtype == np.float32 for b in blocks)
        assert all(len(b) <= step for b in blocks)
        assert sum(len(b) for b in blocks) == len(fake_audio)

    def test_run_worker_command_assembly(self, tmp_path, monkeypatch):
        """_run_worker 拼出的命令行：ml 解释器 + worker 脚本 + 全部转换参数。"""
        root, py = TestLoadRejectsBadSetup._mk_ready_fs(tmp_path)
        monkeypatch.setattr("libs.pyenv.find_ml_python", lambda: str(py))
        monkeypatch.setattr(rvc.subprocess, "run",
                            lambda *a, **k: SimpleNamespace(
                                returncode=0, stdout="ok True", stderr=""))
        eng = rvc.RVCSingEngine()
        ckpt = root / "assets" / "weights" / "voice-model.pth"
        eng.load(_cfg(rvc_root=str(root), rvc_model=str(ckpt), speaker_id=1))

        captured = {}

        def fake_run(args, **kwargs):
            captured["args"] = args
            return SimpleNamespace(returncode=0, stdout="RVC_WORKER_OK sr=40000 samples=1", stderr="")

        monkeypatch.setattr(rvc.subprocess, "run", fake_run)
        out_wav = tmp_path / "out.wav"
        eng._run_worker(tmp_path / "dry.wav", tmp_path / "ref.wav", out_wav,
                        3, "rmvpe", 0.75, 1.0, 0.33)
        argv = captured["args"]
        assert argv[0] == str(py)
        assert argv[1].endswith("rvc_worker.py")
        assert argv[argv.index("--model") + 1] == str(ckpt)
        assert argv[argv.index("--pitch") + 1] == "3"
        assert argv[argv.index("--speaker-id") + 1] == "1"

        # worker 假失败（无 OK 标记）必须上浮
        monkeypatch.setattr(rvc.subprocess, "run",
                            lambda *a, **k: SimpleNamespace(
                                returncode=0, stdout="", stderr="boom"))
        with pytest.raises(rvc.SingingEngineError, match="boom"):
            eng._run_worker(tmp_path / "dry.wav", tmp_path / "ref.wav", out_wav,
                            0, "rmvpe", 0.75, 1.0, 0.33)


class TestCoreAndFactory:
    """RVCInferCore 与工厂注册。"""

    def test_core_convert_requires_ready(self):
        core = rvc.RVCInferCore()
        with pytest.raises(rvc.SingingEngineError, match="未就绪"):
            core.convert_full("dry.wav", "ref.wav", 0, "rmvpe", 0.75, 1.0, 0.33)

    def test_factory_registered_and_degrades_on_bad_setup(self, tmp_path):
        # rvc_root 不存在 → load 抛 SingingEngineError → 工厂降级 passthrough
        eng = build_singing_engine(_cfg(rvc_root=str(tmp_path / "nope")))
        assert eng.engine_name == "passthrough"
        assert eng.ready is True             # passthrough 占位总是 ready
        assert eng.produces_audio() is False  # 但明确不出声

    def test_rvc_cover_uses_infer_core(self):
        """rvc_cover.py 在 ml venv 里进程内跑，必须直用内核而非编排器。"""
        import inspect
        from services.singing import rvc_cover
        src = inspect.getsource(rvc_cover)
        assert "RVCInferCore" in src
        assert "RVCSingEngine" not in src
