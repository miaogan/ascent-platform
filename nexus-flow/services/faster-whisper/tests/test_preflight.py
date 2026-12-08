from __future__ import annotations

from pathlib import Path

import pytest

from app.server import Config, validate_model


def test_missing_model_is_a_preflight_failure(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="does not exist"):
        validate_model(tmp_path / "missing")


def test_incomplete_model_lists_missing_runtime_files(tmp_path: Path) -> None:
    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    with pytest.raises(FileNotFoundError, match="model.bin"):
        validate_model(tmp_path)


def test_invalid_capacity_config_is_rejected() -> None:
    with pytest.raises(ValueError, match="WHISPER_MAX_CONCURRENCY"):
        Config(max_concurrency=0).validate()
