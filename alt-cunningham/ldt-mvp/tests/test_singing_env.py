r"""torch 解释器探测：统一到 .venv-ml，别让写死的路径回归。

2026-11-20 之前 soulx_singer / rvc_cover 把解释器写死在 miniconda3\envs\soulxsinger，
conda 卸载后整条唱歌链路失效，报错只说"python.exe 未找到"。11-21 三套 venv
（gpu/tts/singing）合并为 .venv-ml，探测逻辑收敛到 ``libs.pyenv`` 单一事实源。

测试在系统 py313 下跑（不 import torch），只验路径逻辑。用 monkeypatch 控制
"哪个 venv 存在"，不依赖真实机器上到底装了哪套——旧环境将来会被删掉。
"""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT.parent
ML_PY = ROOT / ".venv-ml" / "Scripts" / "python.exe"

# 旧三套 venv 已于 2026-11-21 清理，只剩 .venv-ml 一条路
pytestmark = pytest.mark.skipif(
    not ML_PY.is_file(),
    reason="未装 torch 环境（跑 scripts/setup_ml_env.bat 建 .venv-ml）")


def _pyenv():
    import sys
    sys.path.insert(0, str(WORKSPACE))
    import libs.pyenv as m
    return m


def test_detector_returns_an_existing_file():
    """探测器必须返回一个真实存在的解释器，绝不返回空或当前解释器。"""
    from services.singing.soulx_singer import SoulXSingerEngine
    found = SoulXSingerEngine._default_python()
    assert found and Path(found).is_file()
    # 绝不回退到测试进程自己的 py313（无 torch）
    assert Path(found).resolve() != Path(__import__("sys").executable).resolve()


def test_ml_env_is_the_default(monkeypatch):
    """没有环境变量时，唯一命中就是 .venv-ml——统一之后不该有第二个候选。"""
    m = _pyenv()
    monkeypatch.delenv("LDT_ML_PYTHON", raising=False)
    monkeypatch.delenv("LDT_SINGING_PYTHON", raising=False)
    found = m.find_ml_python()
    assert found and ".venv-ml" in Path(found).as_posix()


def test_env_override_wins(monkeypatch):
    """显式环境变量优先于默认探测——换机器/多版本时用。"""
    from services.singing.soulx_singer import SoulXSingerEngine

    monkeypatch.setenv("LDT_ML_PYTHON", str(ML_PY))
    assert Path(SoulXSingerEngine._default_python()) == ML_PY.resolve()


def test_legacy_singing_env_var_still_works(monkeypatch):
    """旧环境变量 LDT_SINGING_PYTHON 兼容保留——老脚本/老 CI 别突然失效。"""
    m = _pyenv()
    monkeypatch.delenv("LDT_ML_PYTHON", raising=False)
    monkeypatch.setenv("LDT_SINGING_PYTHON", str(ML_PY))
    assert Path(m.find_ml_python()) == ML_PY.resolve()


def test_new_env_var_beats_old(monkeypatch, tmp_path):
    """两个环境变量都在时，新的 LDT_ML_PYTHON 优先（用两个真实假文件比优先级）。"""
    m = _pyenv()
    new_py = tmp_path / "new" / "python.exe"
    old_py = tmp_path / "old" / "python.exe"
    for p in (new_py, old_py):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x")
    monkeypatch.setenv("LDT_ML_PYTHON", str(new_py))
    monkeypatch.setenv("LDT_SINGING_PYTHON", str(old_py))
    assert Path(m.find_ml_python()) == new_py.resolve()


def test_default_repo_uses_workspace_relative_path():
    """别把工作区名写进路径——beta_cunningham 改名的坑。"""
    from services.singing.soulx_singer import SoulXSingerEngine

    repo = Path(SoulXSingerEngine._default_repo())
    assert repo.is_dir()
    assert repo.name == "SoulX-Singer"
    assert "beta_cunningham" not in str(repo)


def test_rvc_cover_reuses_same_detection():
    from services.singing import rvc_cover
    from services.singing.soulx_singer import SoulXSingerEngine

    assert rvc_cover.DEF_SOULX_PY == SoulXSingerEngine._default_python()


def test_setup_and_check_scripts_present():
    # 旧三套 setup_gpu/tts/singing_env.bat 已于 2026-11-21 随旧 venv 一起删除，
    # 统一入口是 setup_ml_env.bat；check_* 子自检仍被 check_ml_env.py 复用。
    for name in ("setup_ml_env.bat", "check_ml_env.py",
                 "check_singing_env.py", "check_tts_env.py"):
        assert (ROOT / "scripts" / name).is_file(), name
