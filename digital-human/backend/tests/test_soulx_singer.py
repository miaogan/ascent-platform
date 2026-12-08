"""SoulX-Singer SVC 引擎（services/singing/soulx_singer.py）的契约测试。

为什么用假子进程而不是真跑
--------------------------
SoulX 跑在独立 conda 环境（torch 2.2.0），且权重 >1GB——单测既不装环境也不下权重。
这组测试钉住的是**编排契约**：引擎在缺仓库 / 缺解释器 / 缺权重 / 体检失败时
必须抛 SingingEngineError 并给出可读原因；子进程桥接的命令行必须拼对；
stream 必须把"子进程产出的 wav"切成 40ms 块流式回放。
用 monkeypatch 把 subprocess.run / Path.is_file 换掉，与
test_avatar_engines.py 测降级契约是同思路。
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from libs.singing_packets import MelodySegment  # noqa: E402
from services.singing import soulx_singer as sx  # noqa: E402
from services.singing.engine import build_singing_engine  # noqa: E402


def _cfg(**over):
    """最小 singing 配置（SimpleNamespace 模拟 cfg.singing）。"""
    base = dict(
        engine="soulx_singer",
        soulx_repo="", soulx_python="", soulx_model="", soulx_rmvpe="",
        soulx_prompt_wav="", soulx_device="cuda", soulx_fp16=True,
    )
    base.update(over)
    return SimpleNamespace(**base)


class TestLoadRejectsBadSetup:
    """load() 在环境不齐时必须显式报错，绝不假装 ready。"""

    def test_missing_repo_raises(self, tmp_path, monkeypatch):
        monkeypatch.setattr(sx.SoulXSingerEngine, "_default_repo",
                            staticmethod(lambda: str(tmp_path / "no_such_repo")))
        eng = sx.SoulXSingerEngine()
        with pytest.raises(sx.SingingEngineError, match="仓库不存在"):
            eng.load(_cfg())

    def test_missing_python_raises(self, tmp_path, monkeypatch):
        repo = tmp_path / "repo"
        repo.mkdir()
        monkeypatch.setattr(sx.SoulXSingerEngine, "_default_python", staticmethod(lambda: ""))
        eng = sx.SoulXSingerEngine()
        # 2026-11-20 起报错改说"解释器未找到"并给出 setup 脚本——
        # 旧文案只说 conda python.exe 未找到，conda 卸载后看不出该装什么。
        with pytest.raises(sx.SingingEngineError, match="解释器未找到"):
            eng.load(_cfg(soulx_repo=str(repo)))

    def test_missing_weights_lists_both(self, tmp_path):
        repo = tmp_path / "repo"
        (repo / "soulxsinger" / "config").mkdir(parents=True)
        py = tmp_path / "python.exe"
        py.write_text("x")  # 只验证 is_file，不真跑
        eng = sx.SoulXSingerEngine()
        with pytest.raises(sx.SingingEngineError, match="权重缺失") as exc:
            eng.load(_cfg(soulx_repo=str(repo), soulx_python=str(py)))
        assert "model-svc.pt" in str(exc.value)
        assert "rmvpe.pt" in str(exc.value)

    def test_probe_failure_raises_with_stderr(self, tmp_path, monkeypatch):
        repo, py = self._mk_ready_fs(tmp_path)
        monkeypatch.setattr(sx.subprocess, "run",
                            lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr="No module named 'torch'"))
        eng = sx.SoulXSingerEngine()
        with pytest.raises(sx.SingingEngineError, match="就绪体检失败"):
            eng.load(_cfg(soulx_repo=str(repo), soulx_python=str(py)))
        # 必须把子进程 stderr 带进异常，便于定位是缺依赖还是别的
        try:
            eng.load(_cfg(soulx_repo=str(repo), soulx_python=str(py)))
        except sx.SingingEngineError as e:
            assert "torch" in str(e)

    def test_probe_ok_marks_ready(self, tmp_path, monkeypatch):
        repo, py = self._mk_ready_fs(tmp_path)
        monkeypatch.setattr(sx.subprocess, "run",
                            lambda *a, **k: SimpleNamespace(returncode=0, stdout="ok True\n", stderr=""))
        eng = sx.SoulXSingerEngine()
        eng.load(_cfg(soulx_repo=str(repo), soulx_python=str(py)))
        assert eng.ready is True
        assert eng.produces_audio() is True   # IMPLEMENTED=True 且 ready
        assert eng.hint == ""

    # ---- 造一套"文件齐全"的假文件系统，返回 (repo, python) ----
    @staticmethod
    def _mk_ready_fs(tmp_path):
        repo = tmp_path / "repo"
        (repo / "soulxsinger" / "config").mkdir(parents=True)
        (repo / "soulxsinger" / "config" / "soulxsinger.yaml").write_text("x")
        (repo / "pretrained_models" / "SoulX-Singer").mkdir(parents=True)
        (repo / "pretrained_models" / "SoulX-Singer" / "model-svc.pt").write_text("x")
        (repo / "pretrained_models" / "SoulX-Singer-Preprocess" / "rmvpe").mkdir(parents=True)
        (repo / "pretrained_models" / "SoulX-Singer-Preprocess" / "rmvpe" / "rmvpe.pt").write_text("x")
        py = tmp_path / "python.exe"
        py.write_text("x")
        return repo, py


class TestStreamContract:
    """stream() 的输入校验与 40ms 分块回放。"""

    def _loaded_engine(self, tmp_path, monkeypatch):
        repo, py = TestLoadRejectsBadSetup._mk_ready_fs(tmp_path)
        monkeypatch.setattr(sx.subprocess, "run",
                            lambda *a, **k: SimpleNamespace(returncode=0, stdout="ok True", stderr=""))
        eng = sx.SoulXSingerEngine()
        eng.load(_cfg(soulx_repo=str(repo), soulx_python=str(py),
                      soulx_prompt_wav=str(tmp_path / "prompt.wav")))
        return eng

    def test_stream_requires_ready(self):
        eng = sx.SoulXSingerEngine()
        seg = MelodySegment(0.0, 1.0)
        with pytest.raises(sx.SingingEngineError, match="未就绪"):
            list(eng.stream(seg, "你好", {}))

    def test_stream_requires_target_dry(self, tmp_path, monkeypatch):
        eng = self._loaded_engine(tmp_path, monkeypatch)
        seg = MelodySegment(0.0, 1.0)
        with pytest.raises(sx.SingingEngineError, match="source_dry_path"):
            list(eng.stream(seg, "你好", {}))

    def test_stream_requires_prompt_wav(self, tmp_path, monkeypatch):
        eng = self._loaded_engine(tmp_path, monkeypatch)
        target = tmp_path / "dry.wav"
        target.write_bytes(b"x")
        # prompt_wav 配置指向不存在的文件
        seg = MelodySegment(0.0, 1.0)
        with pytest.raises(sx.SingingEngineError, match="prompt_wav"):
            list(eng.stream(seg, "你好", {"source_dry_path": str(target)}))

    def test_stream_yields_40ms_blocks(self, tmp_path, monkeypatch):
        """端到端假跑：子进程"产出"一个 wav，引擎必须切成 40ms 块流式回放。"""
        eng = self._loaded_engine(tmp_path, monkeypatch)
        target = tmp_path / "dry.wav"
        prompt = tmp_path / "prompt.wav"
        target.write_bytes(b"x")
        prompt.write_bytes(b"x")
        eng._prompt_wav_default = str(prompt)

        # 假音频：1 秒 24kHz 正弦，由假 _read_wav_mono 返回（绕开真实 wav IO）
        sr = sx.SOULX_SAMPLE_RATE
        fake_audio = np.sin(2 * np.pi * 220 * np.arange(sr) / sr).astype("float32")
        monkeypatch.setattr(sx.SoulXSingerEngine, "_read_wav_mono",
                            staticmethod(lambda p: fake_audio))
        # 子进程调用全部假成功（切分/提F0/推理都是 _run_soulx 内部）
        monkeypatch.setattr(sx.SoulXSingerEngine, "_run_soulx",
                            lambda self, args, timeout, what: None)
        monkeypatch.setattr(sx.SoulXSingerEngine, "_cut_segment",
                            staticmethod(lambda s, a, b, o: None))
        # _run_svc 假造出 generated.wav 的路径即可（_read_wav_mono 已被换掉）
        # **kwargs 是必须的：实现会传 auto_shift，假实现签名不同会 TypeError。
        monkeypatch.setattr(
            sx.SoulXSingerEngine, "_run_svc",
            lambda self, pw, tw, pf, gf, out_dir, pitch, **kw: (
                out_dir.mkdir(exist_ok=True),
                (out_dir / "generated.wav").write_text("x")))

        seg = MelodySegment(0.0, 1.0)
        blocks = list(eng.stream(seg, "你好", {"source_dry_path": str(target), "pitch": 2}))
        step = int(sr * 0.04)
        assert len(blocks) == (sr + step - 1) // step  # 1 秒 / 40ms = 25 块
        assert all(isinstance(b, np.ndarray) and b.dtype == np.float32 for b in blocks)
        assert all(len(b) <= step for b in blocks)
        # 拼回总长 ≈ 1 秒
        assert sum(len(b) for b in blocks) == sr


class TestFactoryRegistration:
    """build_singing_engine 必须认识 soulx_singer，且加载失败时降级 passthrough。"""

    def test_soulx_registered_and_degrades_on_bad_setup(self, tmp_path, monkeypatch):
        # 强制 repo 不存在 → load 抛 SingingEngineError → 工厂降级 passthrough
        monkeypatch.setattr(sx.SoulXSingerEngine, "_default_repo",
                            staticmethod(lambda: str(tmp_path / "nope")))
        eng = build_singing_engine(_cfg(engine="soulx_singer"))
        assert eng.engine_name == "passthrough"
        assert eng.ready is True            # passthrough 占位总是 ready
        assert eng.produces_audio() is False  # 但明确不出声
