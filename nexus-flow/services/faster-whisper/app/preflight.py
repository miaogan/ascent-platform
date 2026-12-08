"""Startup capability and model preflight for faster-whisper."""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import sys
from pathlib import Path

from .server import Config, load_engine, resolve_runtime, validate_model


def package_version(name: str) -> str:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return "missing"


def run(model_dir: Path, load: bool) -> dict[str, object]:
    config = Config.from_env()
    config = Config(
        **{
            **config.__dict__,
            "model_dir": model_dir,
        }
    )
    runtime = resolve_runtime(config.device, config.compute_type)
    model_sha256 = validate_model(config.model_dir, config.model_sha256)
    result: dict[str, object] = {
        "model": config.model_name,
        "model_sha256": model_sha256,
        "model_bytes": (model_dir / "model.bin").stat().st_size,
        "device_requested": config.device,
        "device_resolved": runtime.device,
        "compute_type": runtime.compute_type,
        "cuda_device_count": runtime.cuda_device_count,
        "faster_whisper": package_version("faster-whisper"),
        "ctranslate2": package_version("ctranslate2"),
        "loaded": False,
    }
    if load:
        engine = load_engine(config)
        result["loaded"] = True
        result["device_resolved"] = engine.device
        result["compute_type"] = engine.compute_type
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check the local faster-whisper runtime")
    parser.add_argument(
        "--model-dir",
        type=Path,
        default=Path("../../../alt-cunningham/ldt-mvp/models/asr/large-v3-turbo"),
    )
    parser.add_argument("--load", action="store_true", help="also load the model once")
    args = parser.parse_args(argv)
    try:
        result = run(args.model_dir.resolve(), args.load)
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps({"ok": True, **result}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
