"""Controlled VoxCPM2 LoRA execution for the shared voice worker.

The Go speech service owns tenant authorization and turns tenant-scoped asset
IDs into a bounded multipart request. This module owns only the ephemeral
training workspace, process supervision, validation, and artifact collection.
It never resolves a tenant or accepts an arbitrary host path from a request.
"""

from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import shutil
import signal
import struct
import subprocess
import threading
import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MAX_SAMPLE_BYTES = 50 * 1024 * 1024
MAX_TOTAL_INPUT_BYTES = 1024 * 1024 * 1024
MAX_SAMPLES = 2000
ALLOWED_AUDIO_SUFFIXES = {".wav", ".flac", ".ogg", ".mp3", ".m4a", ".webm"}
JOB_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
METRIC_RE = re.compile(
    r"(?:^|\s)(?:train/)?(?P<name>loss(?:/[A-Za-z0-9_-]+)?|grad_norm|lr|epoch)"
    r"\s*[:=]\s*(?P<value>-?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)"
)
STEP_RE = re.compile(
    r"(?:^|\s)(?:global_)?step\s*(?::|=|\s)\s*(?P<step>\d+)", re.IGNORECASE
)
_GPU_EXECUTION_LOCK = threading.Lock()
_BASE_MODEL_CACHE_LOCK = threading.Lock()
_BASE_MODEL_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}
SAFETENSORS_MAX_HEADER_BYTES = 16 * 1024 * 1024
SAFETENSORS_DTYPE_BYTES = {
    "F64": 8,
    "F32": 4,
    "F16": 2,
    "BF16": 2,
}
NUMPY_FLOAT_DTYPES = {
    "F64": "<f8",
    "F32": "<f4",
    "F16": "<f2",
}


class TrainingExecutionError(Exception):
    def __init__(self, code: str, message: str, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable


@dataclass(frozen=True)
class TrainingConfig:
    training_dir: str
    voxcpm_python: str
    voxcpm_repo: str
    voxcpm_model_dir: str
    dataset_script: str
    train_script: str
    eval_script: str
    idle_timeout_s: float = 1800.0
    total_timeout_s: float = 24 * 60 * 60.0
    queue_timeout_s: float = 6 * 60 * 60.0
    exit_timeout_s: float = 60.0

    @classmethod
    def from_env(cls) -> TrainingConfig:
        return cls(
            training_dir=os.getenv("VOICE_TRAINING_DIR", "").strip(),
            voxcpm_python=os.getenv("VOICE_VOXCPM_PYTHON", "").strip(),
            voxcpm_repo=os.getenv("VOICE_VOXCPM_REPO", "").strip(),
            voxcpm_model_dir=os.getenv("VOICE_VOXCPM_MODEL_DIR", "").strip(),
            dataset_script=os.getenv("VOICE_VOXCPM_DATASET_SCRIPT", "").strip(),
            train_script=os.getenv("VOICE_VOXCPM_TRAIN_SCRIPT", "").strip(),
            eval_script=os.getenv("VOICE_VOXCPM_EVAL_SCRIPT", "").strip(),
            idle_timeout_s=float(os.getenv("VOICE_TRAINING_IDLE_TIMEOUT_S", "1800")),
            total_timeout_s=float(
                os.getenv("VOICE_TRAINING_TOTAL_TIMEOUT_S", str(24 * 60 * 60))
            ),
            queue_timeout_s=float(
                os.getenv("VOICE_TRAINING_QUEUE_TIMEOUT_S", str(6 * 60 * 60))
            ),
            exit_timeout_s=float(os.getenv("VOICE_TRAINING_EXIT_TIMEOUT_S", "60")),
        )


@dataclass
class TrainingSample:
    index: int
    asset_id: str
    sha256: str
    transcript: str
    language: str
    suffix: str
    data: bytes


@dataclass
class TrainingRequest:
    job_id: str
    tenant_id: str
    profile_id: str
    engine: str
    executor: str
    language: str
    framework: str
    framework_version: str
    idempotency_key: str
    reference_asset_id: str
    reference_sha256: str
    reference_suffix: str
    reference_data: bytes
    samples: list[TrainingSample]
    hyperparameters: dict[str, Any]
    authorization: dict[str, Any]
    raw: dict[str, Any]


@dataclass
class TrainingResult:
    artifact: Path
    metrics: dict[str, Any]


def _safe_suffix(filename: str, fallback: str = ".wav") -> str:
    suffix = Path(str(filename or "")).suffix.lower()
    if suffix not in ALLOWED_AUDIO_SUFFIXES:
        return fallback
    return suffix


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safetensors_entries(path: Path) -> tuple[dict[str, dict[str, Any]], int]:
    file_size = path.stat().st_size
    with path.open("rb") as stream:
        prefix = stream.read(8)
        if len(prefix) != 8:
            raise TrainingExecutionError(
                "VOICE_TRAINING_INVALID_CHECKPOINT",
                "LoRA checkpoint is not a valid safetensors file",
            )
        header_size = struct.unpack("<Q", prefix)[0]
        if header_size <= 0 or header_size > SAFETENSORS_MAX_HEADER_BYTES:
            raise TrainingExecutionError(
                "VOICE_TRAINING_INVALID_CHECKPOINT",
                "LoRA checkpoint has an invalid safetensors header size",
            )
        raw_header = stream.read(header_size)
    if len(raw_header) != header_size:
        raise TrainingExecutionError(
            "VOICE_TRAINING_INVALID_CHECKPOINT",
            "LoRA checkpoint has a truncated safetensors header",
        )
    try:
        header = json.loads(raw_header.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise TrainingExecutionError(
            "VOICE_TRAINING_INVALID_CHECKPOINT",
            "LoRA checkpoint has malformed safetensors metadata",
        ) from exc
    if not isinstance(header, dict):
        raise TrainingExecutionError(
            "VOICE_TRAINING_INVALID_CHECKPOINT",
            "LoRA checkpoint safetensors header must be an object",
        )
    payload_start = 8 + header_size
    payload_size = file_size - payload_start
    entries: dict[str, dict[str, Any]] = {}
    for name, info in header.items():
        if name == "__metadata__":
            continue
        if not isinstance(info, dict):
            raise TrainingExecutionError(
                "VOICE_TRAINING_INVALID_CHECKPOINT",
                f"LoRA tensor {name} has invalid metadata",
            )
        dtype = str(info.get("dtype") or "")
        dtype_size = SAFETENSORS_DTYPE_BYTES.get(dtype)
        if dtype_size is None:
            raise TrainingExecutionError(
                "VOICE_TRAINING_INVALID_CHECKPOINT",
                f"LoRA tensor {name} uses unsupported dtype {dtype or '(empty)'}",
            )
        shape = info.get("shape")
        offsets = info.get("data_offsets")
        if (
            not isinstance(shape, list)
            or any(not isinstance(value, int) or value < 0 for value in shape)
            or not isinstance(offsets, list)
            or len(offsets) != 2
            or any(not isinstance(value, int) for value in offsets)
        ):
            raise TrainingExecutionError(
                "VOICE_TRAINING_INVALID_CHECKPOINT",
                f"LoRA tensor {name} has invalid shape or offsets",
            )
        start, end = offsets
        expected = dtype_size
        for dimension in shape:
            expected *= dimension
        if start < 0 or end < start or end > payload_size or end - start != expected:
            raise TrainingExecutionError(
                "VOICE_TRAINING_INVALID_CHECKPOINT",
                f"LoRA tensor {name} has inconsistent storage bounds",
            )
        entries[name] = {
            "dtype": dtype,
            "shape": shape,
            "offset": payload_start + start,
            "size": end - start,
        }
    return entries, payload_start


def _decode_lora_tensor(raw: bytes, dtype: str) -> Any:
    import numpy as np

    if dtype == "BF16":
        bits = np.frombuffer(raw, dtype="<u2").astype(np.uint32)
        values = (bits << 16).view(np.float32)
    else:
        values = np.frombuffer(raw, dtype=NUMPY_FLOAT_DTYPES[dtype])
    values = np.asarray(values, dtype=np.float32)
    if not bool(np.all(np.isfinite(values))):
        raise TrainingExecutionError(
            "VOICE_TRAINING_INVALID_CHECKPOINT",
            "LoRA checkpoint contains non-finite weights",
        )
    return values


def _validate_lora_weights(weights: Path) -> dict[str, Any]:
    """Reject a structurally valid LoRA checkpoint that did not train.

    VoxCPM2 initializes every lora_B matrix to exact zero. Its forward path is
    ``base + scale * B(A(x))``; if B remains zero, the adapter is functionally
    identical to the base model even though the checkpoint and optimizer files
    are well formed. This gate runs before inference and artifact collection, so
    a no-op adapter can never become publishable model evidence.
    """
    import numpy as np

    entries, _ = _safetensors_entries(weights)
    a_entries = sorted(
        (name, info) for name, info in entries.items() if name.endswith(".lora_A")
    )
    b_entries = sorted(
        (name, info) for name, info in entries.items() if name.endswith(".lora_B")
    )
    if not a_entries or not b_entries or len(a_entries) != len(b_entries):
        raise TrainingExecutionError(
            "VOICE_TRAINING_INVALID_CHECKPOINT",
            "LoRA checkpoint must contain paired lora_A and lora_B tensors",
        )

    a_nonzero = 0
    b_nonzero = 0
    b_abs_max = 0.0
    b_square_sum = 0.0
    fingerprint = hashlib.sha256()
    with weights.open("rb") as stream:
        for name, info in a_entries:
            stream.seek(info["offset"])
            values = _decode_lora_tensor(stream.read(info["size"]), info["dtype"])
            a_nonzero += int(np.count_nonzero(values))
        for name, info in b_entries:
            stream.seek(info["offset"])
            raw = stream.read(info["size"])
            values = _decode_lora_tensor(raw, info["dtype"])
            b_nonzero += int(np.count_nonzero(values))
            if values.size:
                b_abs_max = max(b_abs_max, float(np.max(np.abs(values))))
                b_square_sum += float(np.sum(np.square(values), dtype=np.float64))
            fingerprint.update(name.encode("utf-8"))
            fingerprint.update(b"\0")
            fingerprint.update(raw)
    if a_nonzero == 0:
        raise TrainingExecutionError(
            "VOICE_TRAINING_INVALID_CHECKPOINT",
            "LoRA checkpoint has no non-zero lora_A weights",
        )
    if b_nonzero == 0 or b_abs_max == 0.0 or b_square_sum == 0.0:
        raise TrainingExecutionError(
            "VOICE_TRAINING_LORA_NOT_UPDATED",
            "all lora_B tensors are zero; the adapter is still at its initial "
            "state and produced no functional LoRA update",
        )
    return {
        "valid": True,
        "tensor_count": len(entries),
        "lora_a_tensors": len(a_entries),
        "lora_b_tensors": len(b_entries),
        "lora_a_nonzero_elements": a_nonzero,
        "lora_b_nonzero_elements": b_nonzero,
        "lora_b_abs_max": b_abs_max,
        "lora_b_l2_norm": b_square_sum**0.5,
        "lora_b_sha256": fingerprint.hexdigest(),
        "initial_lora_b_abs_max": 0.0,
        "changed_from_initialization": True,
    }


def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    os.replace(temporary, path)


def _base_model_metadata(model_dir: Path) -> dict[str, Any]:
    """Fingerprint the immutable base files once, ahead of artifact collection.

    Reading the 4.5 GiB base checkpoint inside the final archive step can make
    the worker's status endpoint slow enough for callers to open a capability
    circuit. Training starts a daemon prewarm so this work overlaps the real
    dataset/training/inference phases and later jobs reuse the fingerprint.
    """
    weights = [
        item
        for item in (model_dir / "model.safetensors", model_dir / "audiovae.pth")
        if item.is_file()
    ]
    files = ([model_dir / "config.json"] if (model_dir / "config.json").is_file() else []) + weights
    signature = tuple(
        (str(item.resolve()), item.stat().st_size, item.stat().st_mtime_ns)
        for item in files
    )
    cache_key = (str(model_dir.resolve()), signature)
    with _BASE_MODEL_CACHE_LOCK:
        cached = _BASE_MODEL_CACHE.get(cache_key)
        if cached is not None:
            return cached
        payload = {
            "name": model_dir.name,
            "config_sha256": (
                _sha256_file(model_dir / "config.json")
                if (model_dir / "config.json").is_file()
                else ""
            ),
            "weights": [
                {
                    "name": item.name,
                    "size_bytes": item.stat().st_size,
                    "sha256": _sha256_file(item),
                }
                for item in weights
            ],
        }
        _BASE_MODEL_CACHE[cache_key] = payload
        return payload


def _prewarm_base_model_metadata(model_dir: Path) -> None:
    try:
        _base_model_metadata(model_dir)
    except Exception:  # noqa: BLE001, S110
        # The archive path retries under the same lock and reports a useful
        # training error if the base model remains unreadable.
        pass


def _int_param(
    values: dict[str, Any], name: str, default: int, minimum: int, maximum: int
) -> int:
    raw = values.get(name, default)
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise TrainingExecutionError(
            "VOICE_TRAINING_INVALID_REQUEST", f"{name} must be an integer"
        ) from exc
    if value < minimum or value > maximum:
        raise TrainingExecutionError(
            "VOICE_TRAINING_INVALID_REQUEST",
            f"{name} must be between {minimum} and {maximum}",
        )
    return value


def _float_param(
    values: dict[str, Any], name: str, default: float, minimum: float, maximum: float
) -> float:
    raw = values.get(name, default)
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise TrainingExecutionError(
            "VOICE_TRAINING_INVALID_REQUEST", f"{name} must be a number"
        ) from exc
    if value < minimum or value > maximum:
        raise TrainingExecutionError(
            "VOICE_TRAINING_INVALID_REQUEST",
            f"{name} must be between {minimum} and {maximum}",
        )
    return value


def parse_training_request(
    metadata: dict[str, Any], files: dict[str, tuple[str, bytes]]
) -> TrainingRequest:
    job_id = str(metadata.get("job_id") or "").strip()
    if not JOB_ID_RE.fullmatch(job_id):
        raise TrainingExecutionError(
            "VOICE_TRAINING_INVALID_REQUEST", "job_id is missing or invalid"
        )
    engine = str(metadata.get("engine") or "").strip().lower()
    executor = str(metadata.get("executor") or "").strip().lower()
    if engine != "voxcpm2":
        raise TrainingExecutionError(
            "VOICE_TRAINING_EXECUTOR_UNSUPPORTED",
            "this worker supports only voxcpm2 LoRA training",
        )
    if executor not in ("voxcpm2_lora", "local_gpu", "voxcpm2"):
        raise TrainingExecutionError(
            "VOICE_TRAINING_EXECUTOR_UNSUPPORTED",
            f"unsupported VoxCPM2 executor: {executor or '(empty)'}",
        )
    authorization = metadata.get("authorization")
    if not isinstance(authorization, dict):
        authorization = {}
    if str(authorization.get("status") or "").lower() not in (
        "documented",
        "verified",
    ):
        raise TrainingExecutionError(
            "VOICE_AUTHORIZATION_MISSING",
            "a documented or verified voice authorization is required",
        )

    reference = files.get("reference")
    if reference is None or not reference[1]:
        raise TrainingExecutionError(
            "VOICE_INVALID_REFERENCE", "reference audio is required"
        )
    reference_data = reference[1]
    if len(reference_data) > MAX_SAMPLE_BYTES:
        raise TrainingExecutionError(
            "VOICE_TRAINING_INPUT_TOO_LARGE", "reference audio exceeds 50 MiB"
        )
    samples_meta = metadata.get("samples")
    if not isinstance(samples_meta, list) or not samples_meta:
        raise TrainingExecutionError(
            "VOICE_TRAINING_DATASET_REQUIRED",
            "LoRA training needs uploaded samples with transcripts; a reference "
            "audio clip alone is only valid for zero-shot inference",
        )
    if len(samples_meta) > MAX_SAMPLES:
        raise TrainingExecutionError(
            "VOICE_TRAINING_INVALID_REQUEST",
            f"at most {MAX_SAMPLES} training samples are allowed",
        )

    language = str(metadata.get("language") or "zh").strip()
    samples: list[TrainingSample] = []
    total_bytes = len(reference_data)
    for position, item in enumerate(samples_meta):
        if not isinstance(item, dict):
            raise TrainingExecutionError(
                "VOICE_TRAINING_INVALID_REQUEST", "sample metadata must be objects"
            )
        index = position
        transcript = str(item.get("transcript") or "").strip()
        if not transcript:
            raise TrainingExecutionError(
                "VOICE_TRAINING_TRANSCRIPT_REQUIRED",
                f"sample {index} has no transcript",
            )
        field = f"sample_{index:04d}"
        uploaded = files.get(field)
        if uploaded is None or not uploaded[1]:
            raise TrainingExecutionError(
                "VOICE_TRAINING_SAMPLE_MISSING",
                f"training sample {index} is missing from the worker request",
            )
        data = uploaded[1]
        if len(data) > MAX_SAMPLE_BYTES:
            raise TrainingExecutionError(
                "VOICE_TRAINING_INPUT_TOO_LARGE",
                f"training sample {index} exceeds 50 MiB",
            )
        total_bytes += len(data)
        if total_bytes > MAX_TOTAL_INPUT_BYTES:
            raise TrainingExecutionError(
                "VOICE_TRAINING_INPUT_TOO_LARGE",
                "training inputs exceed the 1 GiB request limit",
            )
        expected_sha = str(item.get("sha256") or "").strip().lower()
        actual_sha = _sha256(data)
        if expected_sha and expected_sha != actual_sha:
            raise TrainingExecutionError(
                "VOICE_TRAINING_SHA256_MISMATCH",
                f"training sample {index} does not match its asset SHA-256",
            )
        asset_id = str(item.get("asset_id") or "").strip()
        if not asset_id:
            raise TrainingExecutionError(
                "VOICE_TRAINING_INVALID_REQUEST",
                f"training sample {index} has no asset_id",
            )
        samples.append(
            TrainingSample(
                index=index,
                asset_id=asset_id,
                sha256=actual_sha,
                transcript=transcript,
                language=str(item.get("language") or language).strip(),
                suffix=_safe_suffix(uploaded[0]),
                data=data,
            )
        )

    hyperparameters = metadata.get("hyperparameters")
    if not isinstance(hyperparameters, dict):
        hyperparameters = {}
    if bool(hyperparameters.get("dry_run")):
        raise TrainingExecutionError(
            "VOICE_TRAINING_INVALID_REQUEST",
            "dry-run is not accepted as real training",
        )
    return TrainingRequest(
        job_id=job_id,
        tenant_id=str(metadata.get("tenant_id") or "").strip(),
        profile_id=str(metadata.get("profile_id") or "").strip(),
        engine=engine,
        executor=executor,
        language=language,
        framework=str(metadata.get("framework") or "voxcpm2"),
        framework_version=str(metadata.get("framework_version") or ""),
        idempotency_key=str(metadata.get("idempotency_key") or "").strip(),
        reference_asset_id=str(metadata.get("reference_asset_id") or "").strip(),
        reference_sha256=_sha256(reference_data),
        reference_suffix=_safe_suffix(reference[0]),
        reference_data=reference_data,
        samples=samples,
        hyperparameters=hyperparameters,
        authorization=authorization,
        raw=metadata,
    )


def validate_runtime(cfg: TrainingConfig) -> tuple[bool, str]:
    required = {
        "VOICE_TRAINING_DIR": cfg.training_dir,
        "VOICE_VOXCPM_PYTHON": cfg.voxcpm_python,
        "VOICE_VOXCPM_REPO": cfg.voxcpm_repo,
        "VOICE_VOXCPM_MODEL_DIR": cfg.voxcpm_model_dir,
        "VOICE_VOXCPM_DATASET_SCRIPT": cfg.dataset_script,
        "VOICE_VOXCPM_TRAIN_SCRIPT": cfg.train_script,
        "VOICE_VOXCPM_EVAL_SCRIPT": cfg.eval_script,
    }
    missing = [name for name, value in required.items() if not value]
    if missing:
        return False, "training configuration is incomplete: " + ", ".join(missing)
    checks = (
        ("training Python", Path(cfg.voxcpm_python)),
        ("VoxCPM repository", Path(cfg.voxcpm_repo) / "src" / "voxcpm"),
        ("VoxCPM base model", Path(cfg.voxcpm_model_dir) / "config.json"),
        ("dataset builder", Path(cfg.dataset_script)),
        ("LoRA trainer", Path(cfg.train_script)),
        ("LoRA evaluator", Path(cfg.eval_script)),
    )
    for label, path in checks:
        if not path.exists():
            return False, f"{label} is missing or inaccessible"
    return True, "VoxCPM2 training runtime preflight passed"


def _terminate_process(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15,
                check=False,
            )
        else:
            os.killpg(proc.pid, signal.SIGTERM)
    except Exception:  # noqa: BLE001
        try:
            proc.terminate()
        except Exception:  # noqa: BLE001, S110
            pass
    try:
        proc.wait(timeout=10)
    except Exception:  # noqa: BLE001
        try:
            proc.kill()
        except Exception:  # noqa: BLE001, S110
            pass
    try:
        if proc.stdout is not None:
            proc.stdout.close()
    except Exception:  # noqa: BLE001, S110
        pass


class TrainingExecutor:
    def __init__(
        self,
        cfg: TrainingConfig,
        update: Callable[..., None],
        cancel_event: threading.Event,
    ) -> None:
        self.cfg = cfg
        self.update = update
        self.cancel_event = cancel_event
        self.deadline = float("inf")

    def run(
        self,
        request: TrainingRequest,
        files: dict[str, tuple[str, bytes]],
    ) -> TrainingResult:
        del files
        root = Path(self.cfg.training_dir).resolve() / "jobs" / request.job_id
        root.mkdir(parents=True, exist_ok=True)
        input_dir = root / "inputs"
        dataset_dir = root / "dataset"
        output_dir = root / "output"
        input_dir.mkdir()
        dataset_dir.mkdir()
        output_dir.mkdir()
        log_path = root / "training.log"

        self._acquire_gpu()
        self.deadline = time.monotonic() + self.cfg.total_timeout_s
        try:
            if self.cancel_event.is_set():
                raise TrainingExecutionError(
                    "VOICE_TRAINING_CANCELLED", "training was cancelled"
                )
            runtime = self._runtime_environment()
            threading.Thread(
                target=_prewarm_base_model_metadata,
                args=(Path(self.cfg.voxcpm_model_dir),),
                name=f"voice-base-model-hash-{request.job_id}",
                daemon=True,
            ).start()
            reference = input_dir / ("reference" + request.reference_suffix)
            reference.write_bytes(request.reference_data)
            lines: list[str] = []
            for sample in request.samples:
                audio = input_dir / f"sample_{sample.index:04d}{sample.suffix}"
                audio.write_bytes(sample.data)
                lines.append(
                    f"{audio}|{request.profile_id}|{sample.language}|"
                    f"{sample.transcript}"
                )
            manifest = input_dir / "samples.txt"
            manifest.write_text("\n".join(lines) + "\n", encoding="utf-8")

            steps = _int_param(request.hyperparameters, "steps", 100, 1, 100_000)
            batch_size = _int_param(request.hyperparameters, "batch_size", 1, 1, 16)
            grad_accum = _int_param(request.hyperparameters, "grad_accum", 16, 1, 256)
            learning_rate = _float_param(
                request.hyperparameters, "learning_rate", 1e-4, 1e-6, 0.1
            )
            lora_r = _int_param(request.hyperparameters, "lora_r", 32, 1, 256)
            lora_alpha = _int_param(request.hyperparameters, "lora_alpha", 32, 1, 512)
            save_interval = _int_param(
                request.hyperparameters, "save_interval", steps, 1, steps
            )
            val_ratio = (
                0.0
                if steps < 20 or len(request.samples) < 8
                else _float_param(request.hyperparameters, "val_ratio", 0.05, 0.0, 0.2)
            )

            self.update(status="running", progress=3, output_dir=str(output_dir))
            build_cmd = [
                self.cfg.voxcpm_python,
                self.cfg.dataset_script,
                "--list",
                str(manifest),
                "--out",
                str(dataset_dir),
                "--ref",
                str(reference),
                "--val-ratio",
                str(val_ratio),
                "--seed",
                "7",
            ]
            self._run_command(
                build_cmd,
                cwd=Path(self.cfg.voxcpm_repo),
                log_path=log_path,
                phase="dataset",
                progress_start=3,
                progress_end=15,
            )
            stats_path = dataset_dir / "stats.json"
            if not stats_path.is_file():
                raise TrainingExecutionError(
                    "VOICE_TRAINING_EMPTY_ARTIFACT",
                    "dataset builder did not produce stats.json",
                )
            stats = json.loads(stats_path.read_text(encoding="utf-8"))
            kept = int(stats.get("kept") or 0)
            if kept < 1:
                raise TrainingExecutionError(
                    "VOICE_TRAINING_DATASET_INVALID",
                    "no training samples passed 16 kHz, transcript, duration and CPS checks",
                )
            if not (dataset_dir / "train.jsonl").is_file():
                raise TrainingExecutionError(
                    "VOICE_TRAINING_EMPTY_ARTIFACT",
                    "dataset builder produced no train manifest",
                )

            self.update(
                status="running",
                progress=15,
                metrics={"dataset": stats},
                output_dir=str(output_dir),
            )
            train_cmd = [
                self.cfg.voxcpm_python,
                self.cfg.train_script,
                "--dataset",
                str(dataset_dir),
                "--out",
                str(output_dir),
                "--model",
                self.cfg.voxcpm_model_dir,
                "--repo",
                self.cfg.voxcpm_repo,
                "--steps",
                str(steps),
                "--batch-size",
                str(batch_size),
                "--grad-accum",
                str(grad_accum),
                "--lr",
                str(learning_rate),
                "--lora-r",
                str(lora_r),
                "--lora-alpha",
                str(lora_alpha),
                "--save-interval",
                str(save_interval),
                "--valid-interval",
                str(max(steps, 1)),
                "--log-interval",
                "1",
            ]
            if val_ratio <= 0:
                train_cmd.append("--no-val")
            train_metrics = self._run_command(
                train_cmd,
                cwd=Path(self.cfg.voxcpm_repo),
                log_path=log_path,
                phase="training",
                progress_start=15,
                progress_end=85,
                target_steps=steps,
            )

            checkpoint, checkpoint_metrics = self._checkpoint(output_dir)
            self.update(
                status="running",
                progress=86,
                metrics={
                    "dataset": stats,
                    **train_metrics,
                    "checkpoint": checkpoint_metrics,
                },
                output_dir=str(output_dir),
            )
            eval_dir = output_dir / "eval"
            eval_cmd = [
                self.cfg.voxcpm_python,
                self.cfg.eval_script,
                "--ckpt",
                str(checkpoint),
                "--out",
                str(eval_dir),
                "--model-dir",
                self.cfg.voxcpm_model_dir,
                "--repo",
                self.cfg.voxcpm_repo,
                "--ref",
                str(reference),
                "--texts-from",
                str(dataset_dir / "train.jsonl"),
                "--n-texts",
                "1",
                "--timesteps",
                "4",
            ]
            eval_metrics = self._run_command(
                eval_cmd,
                cwd=Path(self.cfg.voxcpm_repo),
                log_path=log_path,
                phase="inference",
                progress_start=86,
                progress_end=94,
            )
            inference = self._validate_demo(eval_dir)
            self.update(
                status="running",
                progress=95,
                metrics={
                    "dataset": stats,
                    **train_metrics,
                    "inference": inference,
                    "eval": eval_metrics,
                },
                output_dir=str(output_dir),
            )
            artifact, artifact_metrics = self._archive(
                request=request,
                root=root,
                dataset_dir=dataset_dir,
                output_dir=output_dir,
                checkpoint=checkpoint,
                checkpoint_metrics=checkpoint_metrics,
                log_path=log_path,
                train_metrics=train_metrics,
                eval_metrics=eval_metrics,
                inference=inference,
                runtime=runtime,
            )
            metrics = {
                "dataset": stats,
                **train_metrics,
                "eval": eval_metrics,
                "inference": inference,
                "checkpoint": checkpoint_metrics,
                "runtime": runtime,
                **artifact_metrics,
            }
            self.update(status="succeeded", progress=100, metrics=metrics)
            return TrainingResult(artifact=artifact, metrics=metrics)
        except TrainingExecutionError:
            raise
        except Exception as exc:
            raise TrainingExecutionError(
                "VOICE_TRAINING_EXECUTOR_FAILED",
                f"training executor failed: {exc}",
            ) from exc
        finally:
            _GPU_EXECUTION_LOCK.release()
            self._cleanup_inputs(root)

    def _acquire_gpu(self) -> None:
        if _GPU_EXECUTION_LOCK.acquire(blocking=False):
            return
        deadline = time.monotonic() + self.cfg.queue_timeout_s
        self.update(status="queued", progress=0)
        while time.monotonic() < deadline:
            if self.cancel_event.is_set():
                raise TrainingExecutionError(
                    "VOICE_TRAINING_CANCELLED",
                    "queued training was cancelled before GPU execution",
                )
            if _GPU_EXECUTION_LOCK.acquire(timeout=0.5):
                return
        raise TrainingExecutionError(
            "VOICE_TRAINING_QUEUE_TIMEOUT",
            "the previous GPU training job did not release the executor in time",
            retryable=True,
        )

    def _run_command(
        self,
        command: list[str],
        *,
        cwd: Path,
        log_path: Path,
        phase: str,
        progress_start: int,
        progress_end: int,
        target_steps: int = 0,
    ) -> dict[str, Any]:
        if self.cancel_event.is_set():
            raise TrainingExecutionError(
                "VOICE_TRAINING_CANCELLED", f"{phase} was cancelled before start"
            )
        env = dict(os.environ)
        env.setdefault("PYTHONIOENCODING", "utf-8")
        env.setdefault("PYTHONUTF8", "1")
        env.setdefault("HF_HUB_OFFLINE", "1")
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        with log_path.open("a", encoding="utf-8") as log:
            log.write(f"\n[worker] phase={phase} command={json.dumps(command)}\n")
            log.flush()
            proc = subprocess.Popen(
                command,
                cwd=str(cwd),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                start_new_session=os.name != "nt",
                creationflags=creationflags,
            )
            assert proc.stdout is not None
            lines: queue.Queue[str | None] = queue.Queue()

            def pump() -> None:
                try:
                    for line in proc.stdout or ():
                        lines.put(line)
                finally:
                    lines.put(None)

            threading.Thread(
                target=pump, name=f"voice-train-pump-{phase}", daemon=True
            ).start()
            started = time.monotonic()
            last_output = started
            metrics: dict[str, Any] = {
                "phase": phase,
                "steps": [],
                "target_steps": target_steps,
            }
            while True:
                if self.cancel_event.is_set():
                    _terminate_process(proc)
                    raise TrainingExecutionError(
                        "VOICE_TRAINING_CANCELLED", f"{phase} was cancelled"
                    )
                if time.monotonic() > self.deadline:
                    _terminate_process(proc)
                    raise TrainingExecutionError(
                        "VOICE_TRAINING_TIMEOUT",
                        f"{phase} exceeded the total timeout",
                    )
                try:
                    raw = lines.get(timeout=1.0)
                except queue.Empty:
                    if time.monotonic() - last_output > self.cfg.idle_timeout_s:
                        _terminate_process(proc)
                        raise TrainingExecutionError(
                            "VOICE_TRAINING_IDLE_TIMEOUT",
                            f"{phase} produced no output for "
                            f"{self.cfg.idle_timeout_s:.0f}s",
                        )
                    continue
                if raw is None:
                    break
                last_output = time.monotonic()
                line = raw.rstrip()
                log.write(line + "\n")
                log.flush()
                self._collect_metrics(line, metrics)
                step = int(metrics.get("step") or 0)
                if step > 0:
                    fraction = min(
                        1.0, step / max(int(metrics.get("target_steps") or step), 1)
                    )
                    progress = round(
                        progress_start + (progress_end - progress_start) * fraction
                    )
                    self.update(
                        status="running",
                        progress=max(progress_start, min(progress_end, progress)),
                        metrics={"current_phase": phase, **metrics},
                    )
            try:
                code = proc.wait(timeout=self.cfg.exit_timeout_s)
            except subprocess.TimeoutExpired as exc:
                _terminate_process(proc)
                raise TrainingExecutionError(
                    "VOICE_TRAINING_EXIT_TIMEOUT",
                    f"{phase} closed stdout but did not exit",
                ) from exc
            if self.cancel_event.is_set():
                raise TrainingExecutionError(
                    "VOICE_TRAINING_CANCELLED", f"{phase} was cancelled"
                )
            if code != 0:
                if proc.stdout is not None:
                    proc.stdout.close()
                raise TrainingExecutionError(
                    "VOICE_TRAINING_EXECUTOR_FAILED",
                    f"{phase} exited with code {code}; see training.log",
                )
            metrics["exit_code"] = code
            metrics["elapsed_seconds"] = round(time.monotonic() - started, 2)
            if proc.stdout is not None:
                proc.stdout.close()
            return metrics

    def _collect_metrics(self, line: str, metrics: dict[str, Any]) -> None:
        step_match = STEP_RE.search(line)
        if step_match:
            step = int(step_match.group("step"))
            metrics["step"] = step
            if metrics.get("target_steps") and step >= int(metrics["target_steps"]):
                metrics["progress_fraction"] = 1.0
        found: dict[str, float] = {}
        for match in METRIC_RE.finditer(line):
            try:
                found[match.group("name")] = float(match.group("value"))
            except ValueError:
                continue
        if found:
            rows = metrics.setdefault("steps", [])
            if isinstance(rows, list):
                rows.append({"step": int(metrics.get("step") or 0), **found})
                del rows[:-200]
            metrics["latest"] = found

    def _checkpoint(self, output_dir: Path) -> tuple[Path, dict[str, Any]]:
        candidates = (
            output_dir / "checkpoints" / "latest",
            output_dir / "checkpoints",
        )
        for candidate in candidates:
            config = candidate / "lora_config.json"
            weights = candidate / "lora_weights.safetensors"
            if config.is_file() and weights.is_file() and weights.stat().st_size > 1024:
                return candidate, _validate_lora_weights(weights)
        step_dirs = sorted((output_dir / "checkpoints").glob("step_*"))
        for candidate in reversed(step_dirs):
            config = candidate / "lora_config.json"
            weights = candidate / "lora_weights.safetensors"
            if config.is_file() and weights.is_file() and weights.stat().st_size > 1024:
                return candidate, _validate_lora_weights(weights)
        raise TrainingExecutionError(
            "VOICE_TRAINING_EMPTY_ARTIFACT",
            "training exited successfully but no complete LoRA checkpoint was saved",
        )

    def _runtime_environment(self) -> dict[str, Any]:
        code = (
            "import json,sys;"
            "out={'python':sys.version.split()[0]};"
            "\ntry:\n"
            " import torch\n"
            " out.update({'torch':torch.__version__,'cuda':torch.version.cuda,"
            "'cuda_available':torch.cuda.is_available(),"
            "'device':torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'cpu'})\n"
            "except Exception as exc:\n"
            " out['torch_error']=str(exc)\n"
            "print(json.dumps(out))"
        )
        try:
            proc = subprocess.run(
                [self.cfg.voxcpm_python, "-c", code],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
                check=False,
            )
            if proc.returncode == 0:
                payload = json.loads(proc.stdout.strip().splitlines()[-1])
                if isinstance(payload, dict):
                    return payload
        except Exception:  # noqa: BLE001, S110
            pass
        return {"python": default_python_version(self.cfg.voxcpm_python)}

    def _validate_demo(self, eval_dir: Path) -> dict[str, Any]:
        wavs = sorted(eval_dir.glob("*_lora.wav"))
        if not wavs:
            raise TrainingExecutionError(
                "VOICE_TRAINING_INFERENCE_FAILED",
                "the trained LoRA did not produce a demo WAV",
            )
        try:
            import numpy as np
            import soundfile as sf

            audio, sample_rate = sf.read(str(wavs[0]), dtype="float32")
            audio = np.asarray(audio, dtype=np.float32).reshape(-1)
        except Exception as exc:
            raise TrainingExecutionError(
                "VOICE_TRAINING_INFERENCE_FAILED",
                f"demo WAV could not be decoded: {exc}",
            ) from exc
        rms = float(np.sqrt(np.mean(np.square(audio)))) if audio.size else 0.0
        peak = float(np.max(np.abs(audio))) if audio.size else 0.0
        duration = float(audio.size / sample_rate) if sample_rate else 0.0
        if duration < 0.15 or peak < 0.005 or rms < 0.0005:
            raise TrainingExecutionError(
                "VOICE_TRAINING_SILENT_OUTPUT",
                "the trained LoRA loaded but generated silent or invalid audio",
            )
        return {
            "demo_file": wavs[0].name,
            "sample_rate": int(sample_rate),
            "duration_seconds": round(duration, 3),
            "peak": round(peak, 6),
            "rms": round(rms, 6),
            "non_silent": True,
        }

    def _archive(
        self,
        *,
        request: TrainingRequest,
        root: Path,
        dataset_dir: Path,
        output_dir: Path,
        checkpoint: Path,
        checkpoint_metrics: dict[str, Any],
        log_path: Path,
        train_metrics: dict[str, Any],
        eval_metrics: dict[str, Any],
        inference: dict[str, Any],
        runtime: dict[str, Any],
    ) -> tuple[Path, dict[str, Any]]:
        model_dir = Path(self.cfg.voxcpm_model_dir)
        base_model = _base_model_metadata(model_dir)
        metrics_path = root / "metrics.json"
        _atomic_json(
            metrics_path,
            {
                "training_job_id": request.job_id,
                "engine": request.engine,
                "framework": request.framework,
                "framework_version": request.framework_version,
                "reference_asset_id": request.reference_asset_id,
                "sample_asset_ids": [sample.asset_id for sample in request.samples],
                "base_model": base_model,
                "dataset": json.loads(
                    (dataset_dir / "stats.json").read_text(encoding="utf-8")
                ),
                "training": train_metrics,
                "checkpoint": checkpoint_metrics,
                "evaluation": eval_metrics,
                "inference": inference,
                "runtime": runtime,
            },
        )
        stream = os.environ.get("CUDA_VISIBLE_DEVICES", "")
        provenance = {
            "training_job_id": request.job_id,
            "tenant_id": request.tenant_id,
            "voice_profile_id": request.profile_id,
            "engine": request.engine,
            "executor": request.executor,
            "framework": request.framework,
            "framework_version": request.framework_version,
            "base_model": base_model,
            "idempotency_key": request.idempotency_key,
            "reference": {
                "asset_id": request.reference_asset_id,
                "sha256": request.reference_sha256,
            },
            "samples": [
                {
                    "asset_id": sample.asset_id,
                    "sha256": sample.sha256,
                    "language": sample.language,
                    "transcript": sample.transcript,
                }
                for sample in request.samples
            ],
            "authorization": request.authorization,
            "hyperparameters": request.hyperparameters,
            "device": {
                "cuda_visible_devices": stream,
                **runtime,
            },
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        provenance_path = root / "provenance.json"
        _atomic_json(provenance_path, provenance)

        allowlist = [
            (
                checkpoint / "lora_weights.safetensors",
                "checkpoint/lora_weights.safetensors",
            ),
            (checkpoint / "lora_config.json", "checkpoint/lora_config.json"),
            (output_dir / "train_config.yaml", "train/train_config.yaml"),
            (output_dir / "train_config.json", "train/train_config.json"),
            (log_path, "logs/training.log"),
            (metrics_path, "metrics.json"),
            (provenance_path, "provenance.json"),
            (dataset_dir / "stats.json", "dataset/stats.json"),
            (output_dir / "eval" / "eval.json", "eval/eval.json"),
        ]
        allowlist.extend(
            (path, f"eval/{path.name}") for path in (output_dir / "eval").glob("*.wav")
        )
        mime_types = {
            ".json": "application/json",
            ".safetensors": "application/octet-stream",
            ".wav": "audio/wav",
            ".yaml": "application/yaml",
            ".log": "text/plain",
        }
        items: list[dict[str, Any]] = []
        artifact = root / "artifact.zip"
        with zipfile.ZipFile(
            artifact, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True
        ) as bundle:
            for source, archive_name in allowlist:
                if not source.is_file() or source.stat().st_size <= 0:
                    continue
                bundle.write(source, archive_name)
                items.append(
                    {
                        "name": archive_name,
                        "sha256": _sha256_file(source),
                        "size_bytes": source.stat().st_size,
                        "mime": mime_types.get(
                            source.suffix.lower(), "application/octet-stream"
                        ),
                    }
                )
            manifest = {
                "schema": "voice-training-artifact/v1",
                "training_job_id": request.job_id,
                "items": items,
            }
            bundle.writestr(
                "artifact_manifest.json",
                json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            )
        required = {
            "checkpoint/lora_weights.safetensors",
            "checkpoint/lora_config.json",
            "metrics.json",
            "provenance.json",
        }
        present = {item["name"] for item in items}
        missing = sorted(required - present)
        if missing:
            raise TrainingExecutionError(
                "VOICE_TRAINING_EMPTY_ARTIFACT",
                "artifact allowlist is incomplete: " + ", ".join(missing),
            )
        return artifact, {
            "artifact_bytes": artifact.stat().st_size,
            "artifact_sha256": _sha256_file(artifact),
            "artifact_members": [item["name"] for item in items],
            "base_model": base_model,
        }

    @staticmethod
    def _cleanup_inputs(root: Path) -> None:
        for name in ("inputs", "dataset"):
            target = root / name
            if target.is_dir():
                shutil.rmtree(target, ignore_errors=True)


def default_python_version(python: str) -> str:
    try:
        proc = subprocess.run(
            [python, "-c", "import sys; print(sys.version.split()[0])"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            check=False,
        )
        return proc.stdout.strip() if proc.returncode == 0 else ""
    except Exception:  # noqa: BLE001
        return ""
