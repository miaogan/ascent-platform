"""对话与反思的共享路径：改错一处必须在启动时报错，而不是静默读空库。

历史上 memory_path / persona_path 在 dialogue 和 reflect 里各写一份，注释只
"建议"保持一致。写错一处时反思照常跑、日报是空的，没有任何异常或日志。
现在默认校验一致性；真要指向归档库/测试库，必须显式打开 allow_divergent_paths。

注意 llm_* 双写是**有意**的（反思用离线小模型），不在这里校验。
"""
from pathlib import Path

import pytest

from libs.config import AppConfig, load_config


def test_default_paths_are_consistent():
    AppConfig().validate()          # 不抛即通过


def test_default_voice_paths_use_shared_voxcpm2():
    cfg = AppConfig()
    assert cfg.dialogue.tts_engine == "nexusflow"
    assert not hasattr(cfg.dialogue, "voice_ref_backend")
    assert cfg.dialogue.tts_nexusflow_engine == "voxcpm2"


def test_legacy_voice_ref_backend_key_is_ignored(tmp_path):
    path = tmp_path / "legacy.yaml"
    path.write_text("dialogue:\n  voice_ref_backend: local\n", encoding="utf-8")
    cfg = load_config(path)
    assert cfg.dialogue.tts_engine == "nexusflow"
    assert not hasattr(cfg.dialogue, "voice_ref_backend")


def test_product_local_voice_control_plane_files_are_removed():
    root = Path(__file__).resolve().parents[1]
    assert not (root / "libs" / "voice_model_pg.py").exists()
    assert not (root / "libs" / "voice_train_runner.py").exists()
    assert not (root.parent / "initdb" / "002_voice_model.sql").exists()


def test_divergent_memory_path_is_rejected():
    cfg = AppConfig()
    cfg.reflect.memory_path = "data/memory/archive.db"
    with pytest.raises(ValueError, match="memory_path") as ei:
        cfg.validate()
    msg = str(ei.value)
    assert "反思会看不到对话记录" in msg
    assert "allow_divergent_paths" in msg      # 告诉用户怎么合法地分叉


def test_divergent_persona_path_is_rejected():
    cfg = AppConfig()
    cfg.reflect.persona_path = "data/persona/other.yaml"
    with pytest.raises(ValueError, match="persona_path"):
        cfg.validate()


def test_explicit_divergence_is_allowed():
    cfg = AppConfig()
    cfg.reflect.memory_path = "data/memory/archive.db"
    cfg.reflect.allow_divergent_paths = True
    cfg.validate()                  # 刻意归档，放行


def test_llm_models_may_differ_by_design():
    """dialogue 7b / reflect 3b 是有意设计——别把这条当成双写缺陷误伤。"""
    cfg = AppConfig()
    cfg.dialogue.llm_model = "qwen2.5:7b-instruct"
    cfg.reflect.llm_model = "qwen2.5:3b-instruct"
    assert cfg.dialogue.llm_model != cfg.reflect.llm_model
    cfg.validate()


def test_validation_survives_python_O():
    """真用 python -O 起一个子进程，确认校验没有被整段剥离。

    这是 P2-3 的核心回归：原来 22 处裸 assert 在 -O 下全部消失，错误配置
    一路跑到运行时才炸（或静默用错值）。只测当前进程测不出这个。
    """
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    code = (
        "import sys; sys.path.insert(0, '.');"
        "from libs.config import AppConfig;"
        "c = AppConfig(); c.video.fps = 99; c.validate()"
    )
    r = subprocess.run([sys.executable, "-O", "-c", code], check=False,
                       capture_output=True, text=True, cwd=root, timeout=30)
    assert r.returncode != 0, "python -O 下非法配置竟然通过了校验"
    assert "ValueError" in r.stderr, r.stderr[-500:]
    assert "fps 仅支持 24/25/30" in r.stderr, r.stderr[-500:]
