"""Isolated Ascent voice engine worker.

The Go speech service owns authorization, version resolution, quotas and audit.
This worker owns only model execution. It deliberately accepts tenant-owned
reference/artifact bytes over multipart rather than storing or resolving model
IDs itself.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import zipfile
from dataclasses import dataclass, field
from email.parser import BytesParser
from email.policy import default as email_policy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import numpy as np

from voice_training import (
    TrainingConfig,
    TrainingExecutionError,
    TrainingExecutor,
    default_python_version,
    parse_training_request,
    validate_runtime,
)

MAX_REQUEST_BYTES = 2 * 1024 * 1024 * 1024 + 64 * 1024 * 1024
CV3_PREFIX = "You are a helpful assistant.<|endofprompt|>"


class WorkerError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


@dataclass
class Config:
    engine: str
    host: str
    port: int
    token: str
    device: str
    voxcpm_model_dir: str
    voxcpm_repo: str
    cosyvoice_model_dir: str
    cosyvoice_root: str
    rvc_root: str
    training_dir: str
    voxcpm_inference_timesteps: int
    voxcpm_max_audio_tokens: int
    training: TrainingConfig

    @classmethod
    def from_env(cls) -> Config:
        return cls(
            engine=os.getenv("VOICE_ENGINE", "").strip().lower(),
            host=os.getenv("VOICE_WORKER_HOST", "127.0.0.1"),
            port=int(os.getenv("VOICE_WORKER_PORT", "9910")),
            token=os.getenv("VOICE_WORKER_TOKEN", "").strip(),
            device=os.getenv("VOICE_DEVICE", "auto").strip().lower(),
            voxcpm_model_dir=os.getenv("VOICE_VOXCPM_MODEL_DIR", "").strip(),
            voxcpm_repo=os.getenv("VOICE_VOXCPM_REPO", "").strip(),
            cosyvoice_model_dir=os.getenv("VOICE_COSYVOICE_MODEL_DIR", "").strip(),
            cosyvoice_root=os.getenv("VOICE_COSYVOICE_ROOT", "").strip(),
            rvc_root=os.getenv("VOICE_RVC_ROOT", "").strip(),
            training_dir=os.getenv("VOICE_TRAINING_DIR", "").strip(),
            voxcpm_inference_timesteps=max(
                1, int(os.getenv("VOICE_VOXCPM_INFERENCE_TIMESTEPS", "10"))
            ),
            voxcpm_max_audio_tokens=max(
                8, int(os.getenv("VOICE_VOXCPM_MAX_AUDIO_TOKENS", "2000"))
            ),
            training=TrainingConfig.from_env(),
        )


def _json_bytes(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _device(cfg: Config) -> str:
    if cfg.device not in ("", "auto"):
        return cfg.device
    try:
        import torch

        return "cuda" if torch.cuda.is_available() else "cpu"
    except Exception:  # noqa: BLE001
        return "cpu"


def _weights_present(model_dir: str) -> tuple[bool, str]:
    path = Path(model_dir or "")
    if not path.is_dir():
        return False, f"model directory does not exist: {model_dir or '(not configured)'}"
    total = 0
    count = 0
    incomplete = 0
    corrupt_markers = 0
    for item in path.rglob("*"):
        if not item.is_file():
            continue
        if ".cache" in item.parts:
            continue
        if item.name.endswith(".incomplete"):
            incomplete += 1
            continue
        if item.suffix.lower() in (".safetensors", ".pt", ".bin", ".onnx", ".pth"):
            count += 1
            total += item.stat().st_size
            if item.stat().st_size < 1024:
                head = item.read_bytes()
                if b"Entry not found" in head or b"git-lfs.github.com/spec" in head:
                    corrupt_markers += 1
    if count == 0:
        if incomplete:
            return False, f"{incomplete} incomplete weight files remain"
        return False, "model directory has metadata but no weights"
    if corrupt_markers:
        return False, f"{corrupt_markers} weight files are failed Git LFS placeholders"
    if total < 500 * 1024 * 1024:
        return False, f"model weights are incomplete ({total // (1024 * 1024)} MiB)"
    return True, f"{count} weight files ({total // (1024 * 1024)} MiB)"


def _read_wav(data: bytes) -> tuple[int, np.ndarray]:
    import soundfile as sf

    audio, sample_rate = sf.read(io.BytesIO(data), dtype="float32", always_2d=False)
    if getattr(audio, "ndim", 1) > 1:
        audio = audio.mean(axis=1)
    return int(sample_rate), np.asarray(audio, dtype=np.float32)


def _write_wav(audio: np.ndarray, sample_rate: int) -> bytes:
    import soundfile as sf

    audio = np.asarray(audio, dtype=np.float32).reshape(-1)
    if audio.size == 0:
        raise WorkerError(502, "VOICE_ENGINE_REJECTED", "engine produced empty audio")
    peak = float(np.max(np.abs(audio)))
    if peak > 0.99:
        audio = audio * (0.99 / peak)
    out = io.BytesIO()
    sf.write(out, audio, int(sample_rate), format="WAV", subtype="PCM_16")
    return out.getvalue()


class EngineSynthesizer:
    def synthesize(self, metadata: dict[str, Any], reference: Path, artifact: Path | None) -> tuple[bytes, int]:
        raise NotImplementedError

    def close(self) -> None:
        return


class VoxCPM2Synthesizer(EngineSynthesizer):
    def __init__(self, cfg: Config, artifact: Path | None) -> None:
        self.cfg = cfg
        repo = Path(cfg.voxcpm_repo)
        sys.path.insert(0, str(repo / "src"))
        from voxcpm import VoxCPM

        kwargs: dict[str, Any] = {}
        if artifact is not None:
            root = _extract_artifact(artifact, "voxcpm")
            candidates = (
                root,
                root / "checkpoint" / "latest",
                root / "checkpoint",
            )
            checkpoint = next(
                (item for item in candidates if (item / "lora_config.json").is_file()),
                None,
            )
            if checkpoint is None:
                raise WorkerError(
                    502,
                    "VOICE_ENGINE_REJECTED",
                    "VoxCPM2 artifact must contain lora_config.json",
                )
            config_path = checkpoint / "lora_config.json"
            from voxcpm.model.voxcpm import LoRAConfig as LoRAConfigV1
            from voxcpm.model.voxcpm2 import LoRAConfig as LoRAConfigV2

            info = json.loads(config_path.read_text(encoding="utf-8"))
            arch = json.loads(
                (Path(cfg.voxcpm_model_dir) / "config.json").read_text(encoding="utf-8")
            ).get("architecture", "voxcpm")
            cfg_cls = LoRAConfigV2 if str(arch).lower() == "voxcpm2" else LoRAConfigV1
            kwargs = {
                "lora_config": cfg_cls(**(info.get("lora_config") or {})),
                "lora_weights_path": str(checkpoint),
            }
        self.model = VoxCPM.from_pretrained(
            hf_model_id=cfg.voxcpm_model_dir,
            load_denoiser=False,
            optimize=False,
            device=_device(cfg),
            local_files_only=True,
            **kwargs,
        )

    def synthesize(self, metadata: dict[str, Any], reference: Path, artifact: Path | None) -> tuple[bytes, int]:
        from voxcpm.model.utils import next_and_close

        cache = self.model.tts_model.build_prompt_cache(reference_wav_path=str(reference))
        kwargs: dict[str, Any] = {
            "target_text": str(metadata["text"]),
            "prompt_cache": cache,
            "inference_timesteps": self.cfg.voxcpm_inference_timesteps,
            "max_len": self.cfg.voxcpm_max_audio_tokens,
            "cfg_value": 1.5,
            "seed": 7,
        }
        gen = self.model.tts_model._generate_with_prompt_cache(**kwargs)
        wav, _, _ = next_and_close(gen)
        audio = wav.squeeze(0).cpu().numpy().astype(np.float32)
        return _write_wav(audio, int(self.model.tts_model.sample_rate)), int(self.model.tts_model.sample_rate)


class CosyVoiceSynthesizer(EngineSynthesizer):
    def __init__(self, cfg: Config) -> None:
        import torch

        if os.getenv("VOICE_TRUST_LOCAL_MODEL_PICKLES", "").strip() == "1":
            # Several shipped CosyVoice2 checkpoints contain a legacy
            # spk2info.pt mapping. This opt-in is only for operator-supplied,
            # trusted local model directories; Docker uploads never set it.
            original_load = torch.load

            def trusted_load(*args: Any, **kwargs: Any) -> Any:
                kwargs["weights_only"] = False
                return original_load(*args, **kwargs)

            torch.load = trusted_load
        root = Path(cfg.cosyvoice_root)
        for item in (root, root / "third_party" / "Matcha-TTS"):
            if str(item) not in sys.path:
                sys.path.insert(0, str(item))
        self.cv3 = (Path(cfg.cosyvoice_model_dir) / "cosyvoice3.yaml").is_file()
        if self.cv3:
            from cosyvoice.cli.cosyvoice import AutoModel

            self.model = AutoModel(model_dir=cfg.cosyvoice_model_dir, fp16=True)
        else:
            from cosyvoice.cli.cosyvoice import CosyVoice2

            self.model = CosyVoice2(
                cfg.cosyvoice_model_dir,
                load_jit=False,
                load_trt=False,
                fp16=True,
            )
        self.torch = torch

    def synthesize(self, metadata: dict[str, Any], reference: Path, artifact: Path | None) -> tuple[bytes, int]:
        del artifact
        text = str(metadata["text"])
        prompt_text = str(metadata.get("reference_text") or "").strip()
        prompt_wav = str(reference)
        speed = max(0.75, min(1.30, float(metadata.get("speed") or 1.0)))
        if prompt_text:
            if self.cv3:
                prompt_text = CV3_PREFIX + prompt_text
            generator = self.model.inference_zero_shot(
                text,
                prompt_text,
                prompt_wav,
                stream=False,
                speed=speed,
            )
        else:
            target = CV3_PREFIX + text if self.cv3 else text
            generator = self.model.inference_cross_lingual(
                target,
                prompt_wav,
                stream=False,
                speed=speed,
            )
        chunks = [
            out["tts_speech"].squeeze(0).cpu().numpy().astype(np.float32)
            for out in generator
        ]
        if not chunks:
            raise WorkerError(502, "VOICE_ENGINE_REJECTED", "CosyVoice produced no audio")
        audio = np.concatenate(chunks)
        sample_rate = int(self.model.sample_rate)
        return _write_wav(audio, sample_rate), sample_rate


class RVCSynthesizer(EngineSynthesizer):
    """CosyVoice base speech followed by the tenant's RVC checkpoint."""

    def __init__(self, cfg: Config, artifact: Path | None) -> None:
        if artifact is None:
            raise WorkerError(
                502,
                "VOICE_ENGINE_REJECTED",
                "RVC model version requires an artifact checkpoint bundle",
            )
        self.base = CosyVoiceSynthesizer(cfg)
        self.root = _extract_artifact(artifact, "rvc")
        models = list(self.root.rglob("*.pth"))
        if not models:
            raise WorkerError(
                502, "VOICE_ENGINE_REJECTED", "RVC artifact has no .pth checkpoint"
            )
        self.model = models[0]
        indexes = list(self.root.rglob("*.index"))
        self.index = indexes[0] if indexes else None
        self.rvc_root = Path(cfg.rvc_root)
        if not self.rvc_root.is_dir():
            raise WorkerError(
                503,
                "VOICE_ENGINE_UNAVAILABLE",
                "RVC runtime root is not configured",
            )

    def synthesize(self, metadata: dict[str, Any], reference: Path, artifact: Path | None) -> tuple[bytes, int]:
        del artifact
        dry_bytes, _dry_rate = self.base.synthesize(metadata, reference, None)
        with tempfile.TemporaryDirectory(prefix="ascent-rvc-") as temp:
            root = Path(temp)
            dry = root / "dry.wav"
            out = root / "converted.wav"
            dry.write_bytes(dry_bytes)
            env = dict(os.environ)
            env["weight_root"] = str(self.model.parent)
            env.setdefault("rmvpe_root", str(self.rvc_root / "assets" / "rmvpe"))
            code = r"""
import os, sys
import soundfile as sf
sys.path.insert(0, os.environ['RVC_RUNTIME_ROOT'])
from configs.config import Config
from infer.vc.modules import VC
config = Config()
config.device = os.environ.get('RVC_DEVICE', 'cuda')
vc = VC(config)
vc.get_vc(os.path.basename(os.environ['RVC_MODEL']))
status, result = vc.vc_single(
    0, os.environ['RVC_INPUT'], 0, 'rmvpe',
    os.environ.get('RVC_INDEX', ''), 0.75, 0, 1.0, 0.33,
)
if not result or result[0] is None or result[1] is None:
    raise RuntimeError(status)
sf.write(os.environ['RVC_OUTPUT'], result[1], int(result[0]))
"""
            env.update(
                {
                    "RVC_RUNTIME_ROOT": str(self.rvc_root),
                    "RVC_MODEL": str(self.model),
                    "RVC_INDEX": str(self.index or ""),
                    "RVC_INPUT": str(dry),
                    "RVC_OUTPUT": str(out),
                    "RVC_DEVICE": _device(Config.from_env()),
                }
            )
            proc = subprocess.run(
                [sys.executable, "-c", code],
                cwd=str(self.rvc_root),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=600,
                check=False,
            )
            if proc.returncode != 0 or not out.is_file():
                detail = (proc.stderr or proc.stdout or "RVC worker failed").strip()[-1000:]
                raise WorkerError(502, "VOICE_ENGINE_REJECTED", detail)
            raw = out.read_bytes()
        sample_rate, _ = _read_wav(raw)
        return raw, sample_rate


def _extract_artifact(artifact: Path, prefix: str) -> Path:
    if artifact.suffix.lower() not in (".zip",):
        raise WorkerError(
            502,
            "VOICE_ENGINE_REJECTED",
            "model artifact must be a zip bundle",
        )
    root = Path(tempfile.mkdtemp(prefix=f"ascent-{prefix}-artifact-"))
    with zipfile.ZipFile(artifact) as archive:
        members = archive.infolist()
        if len(members) > 10_000:
            raise WorkerError(
                502, "VOICE_ENGINE_REJECTED", "artifact contains too many files"
            )
        total_size = 0
        for member in members:
            if member.flag_bits & 0x1:
                raise WorkerError(
                    502, "VOICE_ENGINE_REJECTED", "encrypted artifacts are not supported"
                )
            mode = (member.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise WorkerError(
                    502, "VOICE_ENGINE_REJECTED", "artifact contains a symbolic link"
                )
            total_size += member.file_size
            if total_size > 2 * 1024 * 1024 * 1024:
                raise WorkerError(
                    502, "VOICE_ENGINE_REJECTED", "artifact expands beyond 2 GiB"
                )
            target = (root / member.filename).resolve()
            if root.resolve() not in target.parents and target != root.resolve():
                raise WorkerError(
                    502, "VOICE_ENGINE_REJECTED", "artifact contains an unsafe path"
                )
        archive.extractall(root)
    return root


class SynthesizerCache:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.lock = threading.Lock()
        self.items: dict[str, EngineSynthesizer] = {}

    def get(
        self, engine: str, artifact_id: str, artifact: Path | None
    ) -> EngineSynthesizer:
        key = f"{engine}:{artifact_id or 'base'}"
        with self.lock:
            if key not in self.items:
                if engine == "voxcpm2":
                    self.items[key] = VoxCPM2Synthesizer(self.cfg, artifact)
                elif engine == "cosyvoice":
                    self.items[key] = CosyVoiceSynthesizer(self.cfg)
                elif engine == "rvc":
                    self.items[key] = RVCSynthesizer(self.cfg, artifact)
                else:
                    raise WorkerError(
                        503,
                        "VOICE_ENGINE_UNAVAILABLE",
                        f"engine {engine} is not implemented by this worker",
                    )
            return self.items[key]


@dataclass
class TrainingState:
    status: str
    progress: int = 0
    error_code: str = ""
    error: str = ""
    metrics: dict[str, Any] = field(default_factory=dict)
    output_dir: str = ""
    artifact_path: str = ""
    log_tail: str = ""
    updated_at: float = field(default_factory=time.time)


TRAINING: dict[str, TrainingState] = {}
TRAINING_LOCK = threading.Lock()
TRAINING_CANCEL: dict[str, threading.Event] = {}
TRAINING_EXECUTOR: TrainingExecutor | None = None


def _training_state_path(cfg: Config, job_id: str) -> Path:
    return Path(cfg.training_dir or tempfile.gettempdir()) / "jobs" / job_id / "state.json"


def _persist_training(cfg: Config, job_id: str, state: TrainingState) -> None:
    path = _training_state_path(cfg, job_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "status": state.status,
        "progress": state.progress,
        "error_code": state.error_code,
        "error": state.error,
        "metrics": state.metrics,
        "output_dir": state.output_dir,
        "artifact_path": state.artifact_path,
        "log_tail": state.log_tail,
        "updated_at": state.updated_at,
    }
    temporary = path.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    os.replace(temporary, path)


def _load_training(cfg: Config, job_id: str) -> TrainingState | None:
    with TRAINING_LOCK:
        state = TRAINING.get(job_id)
        if state is not None:
            return state
    path = _training_state_path(cfg, job_id)
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    return TrainingState(
        status=str(payload.get("status") or "failed"),
        progress=int(payload.get("progress") or 0),
        error_code=str(payload.get("error_code") or ""),
        error=str(payload.get("error") or ""),
        metrics=payload.get("metrics") if isinstance(payload.get("metrics"), dict) else {},
        output_dir=str(payload.get("output_dir") or ""),
        artifact_path=str(payload.get("artifact_path") or ""),
        log_tail=str(payload.get("log_tail") or ""),
        updated_at=float(payload.get("updated_at") or time.time()),
    )


def _recover_training(cfg: Config) -> None:
    root = Path(cfg.training_dir or tempfile.gettempdir()) / "jobs"
    if not root.is_dir():
        return
    for path in root.glob("*/state.json"):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001, S112
            continue
        if payload.get("status") not in ("queued", "running"):
            continue
        job_id = path.parent.name
        state = TrainingState(
            status="failed",
            progress=int(payload.get("progress") or 0),
            error_code="VOICE_TRAINING_WORKER_RESTARTED",
            error="the worker restarted while this training job was active; retry creates a new job",
            metrics=payload.get("metrics") if isinstance(payload.get("metrics"), dict) else {},
            output_dir=str(payload.get("output_dir") or ""),
        )
        with TRAINING_LOCK:
            TRAINING[job_id] = state
        _persist_training(cfg, job_id, state)


def _update_training(cfg: Config, job_id: str, **changes: Any) -> None:
    with TRAINING_LOCK:
        state = TRAINING.get(job_id) or TrainingState(status="queued")
        for key, value in changes.items():
            setattr(state, key, value)
        state.updated_at = time.time()
        TRAINING[job_id] = state
    _persist_training(cfg, job_id, state)


def _training_worker(
    cfg: Config,
    job_id: str,
    request: dict[str, Any],
    files: dict[str, tuple[str, bytes]],
) -> None:
    cancel_event = TRAINING_CANCEL[job_id]
    log_path = Path(cfg.training_dir or tempfile.gettempdir()) / "jobs" / job_id / "training.log"

    def log_tail() -> str:
        try:
            if log_path.is_file():
                return log_path.read_text(encoding="utf-8", errors="replace")[-12000:]
        except Exception:  # noqa: BLE001, S110
            pass
        return ""

    try:
        request["python_version"] = default_python_version(cfg.training.voxcpm_python)
        parsed = parse_training_request(request, files)
        executor = TrainingExecutor(
            cfg.training,
            lambda **changes: _update_training(cfg, job_id, **changes),
            cancel_event,
        )
        result = executor.run(parsed, files)
        _update_training(
            cfg,
            job_id,
            status="succeeded",
            progress=100,
            metrics=result.metrics,
            artifact_path=str(result.artifact),
            output_dir=str(result.artifact.parent),
            log_tail=log_tail(),
        )
    except TrainingExecutionError as exc:
        cancelled = exc.code == "VOICE_TRAINING_CANCELLED" or cancel_event.is_set()
        current = _load_training(cfg, job_id)
        _update_training(
            cfg,
            job_id,
            status="cancelled" if cancelled else "failed",
            progress=current.progress if current is not None else 0,
            error_code="" if cancelled else exc.code,
            error=exc.message,
            log_tail=log_tail(),
        )
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        _update_training(
            cfg,
            job_id,
            status="failed",
            error_code="VOICE_TRAINING_EXECUTOR_FAILED",
            error=str(exc),
            log_tail=log_tail(),
        )
    finally:
        TRAINING_CANCEL.pop(job_id, None)


class Handler(BaseHTTPRequestHandler):
    server_version = "AscentVoiceWorker/1"
    cfg: Config
    cache: SynthesizerCache

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write(
            "{} [{}] {}\n".format(
                time.strftime("%Y-%m-%dT%H:%M:%S"), self.cfg.engine, fmt % args
            )
        )

    def _authorized(self) -> bool:
        if not self.cfg.token:
            return True
        return self.headers.get("Authorization", "") == "Bearer " + self.cfg.token

    def _json(self, status: int, payload: dict[str, Any]) -> None:
        raw = _json_bytes(payload)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _error(self, exc: WorkerError) -> None:
        self._json(
            exc.status,
            {"error": {"code": exc.code, "message": exc.message}},
        )

    def do_GET(self) -> None:
        if not self._authorized():
            self._error(WorkerError(401, "UNAUTHORIZED", "invalid worker credential"))
            return
        if self.path == "/healthz":
            ready, reason = self._health()
            self._json(
                200,
                {
                    "ready": ready,
                    "reason": reason,
                    "engine": self.cfg.engine,
                    "device": _device(self.cfg),
                    "model_dir": self._model_dir(),
                "training_dir": self.cfg.training.training_dir,
                "training_ready": validate_runtime(self.cfg.training)[0],
                "training_reason": validate_runtime(self.cfg.training)[1],
                },
            )
            return
        prefix = "/v1/training-jobs/"
        if self.path.startswith(prefix):
            suffix = self.path[len(prefix) :]
            job_id, _, tail = suffix.partition("/")
            state = _load_training(self.cfg, job_id)
            if state is None:
                self._error(WorkerError(404, "VOICE_MODEL_NOT_FOUND", "training job not found"))
                return
            if tail == "artifact":
                archive = Path(state.artifact_path or "")
                if state.status != "succeeded" or not archive.is_file():
                    self._error(WorkerError(404, "VOICE_ARTIFACT_NOT_FOUND", "training artifact not found"))
                    return
                raw = archive.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            self._json(
                200,
                {
                    "training_job": {
                        "status": state.status,
                        "progress": state.progress,
                        "error_code": state.error_code,
                        "error": state.error,
                        "metrics": state.metrics,
                        "log_tail": state.log_tail[-12000:],
                    }
                },
            )
            return
        self._error(WorkerError(404, "NOT_FOUND", "route not found"))

    def do_POST(self) -> None:
        if not self._authorized():
            self._error(WorkerError(401, "UNAUTHORIZED", "invalid worker credential"))
            return
        try:
            if self.path == "/v1/synthesize":
                self._synthesize()
                return
            if self.path.startswith("/v1/training-jobs/") and self.path.endswith("/cancel"):
                self._cancel_training()
                return
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > MAX_REQUEST_BYTES:
                raise WorkerError(413, "VOICE_ENGINE_REJECTED", "request size is invalid")
            if self.path == "/v1/training-jobs":
                self._start_training()
                return
            raise WorkerError(404, "NOT_FOUND", "route not found")
        except WorkerError as exc:
            self._error(exc)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._error(WorkerError(502, "VOICE_ENGINE_REJECTED", str(exc)))

    def _health(self) -> tuple[bool, str]:
        engine = self.cfg.engine
        if engine in ("voxcpm2", "rvc") and engine == "voxcpm2":
            ok, reason = _weights_present(self.cfg.voxcpm_model_dir)
            if not ok:
                return False, reason
            if not (Path(self.cfg.voxcpm_repo) / "src" / "voxcpm").is_dir():
                return False, "VoxCPM source repository is missing"
        if engine in ("cosyvoice", "rvc"):
            ok, reason = _weights_present(self.cfg.cosyvoice_model_dir)
            if not ok:
                return False, reason
            if not (Path(self.cfg.cosyvoice_root) / "cosyvoice").is_dir():
                return False, "CosyVoice source repository is missing"
        if engine == "rvc" and not Path(self.cfg.rvc_root).is_dir():
            return False, "RVC runtime root is missing"
        if engine not in ("voxcpm2", "cosyvoice", "rvc"):
            return False, f"unsupported engine: {engine or '(not configured)'}"
        if engine == "voxcpm2":
            training_ready, training_reason = validate_runtime(self.cfg.training)
            if self.cfg.training.training_dir and not training_ready:
                # Inference remains available, but expose the exact training
                # blocker so a configured worker cannot silently downgrade to
                # VOICE_TRAINING_EXECUTOR_UNAVAILABLE after accepting a job.
                return True, f"inference ready; training unavailable: {training_reason}"
        return True, "model runtime preflight passed"

    def _model_dir(self) -> str:
        if self.cfg.engine == "voxcpm2":
            return self.cfg.voxcpm_model_dir
        return self.cfg.cosyvoice_model_dir

    def _synthesize(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ascent-synth-") as temp:
            root = Path(temp)
            fields, files = _parse_multipart(
                self.rfile.read(int(self.headers["Content-Length"])),
                self.headers.get("Content-Type", ""),
            )
            metadata_raw = fields.get("metadata")
            if not metadata_raw:
                raise WorkerError(400, "INVALID_SPEECH_REQUEST", "metadata is required")
            metadata = json.loads(metadata_raw)
            if str(metadata.get("engine") or "").lower() != self.cfg.engine:
                raise WorkerError(
                    409,
                    "VOICE_ENGINE_REJECTED",
                    "requested engine does not match this worker",
                )
            if str(metadata.get("format") or "wav").lower() != "wav":
                raise WorkerError(
                    400,
                    "INVALID_SPEECH_REQUEST",
                    "shared voice engines currently return wav",
                )
            reference_file = files.get("reference")
            if reference_file is None:
                raise WorkerError(
                    400, "VOICE_INVALID_REFERENCE", "reference audio is required"
                )
            reference = root / "reference.wav"
            reference.write_bytes(reference_file[1])
            artifact = None
            if "artifact" in files:
                artifact = root / "artifact.zip"
                artifact.write_bytes(files["artifact"][1])
            synth = self.cache.get(
                self.cfg.engine,
                str(metadata.get("artifact_asset_id") or ""),
                artifact,
            )
            raw, sample_rate = synth.synthesize(metadata, reference, artifact)
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("x-voice-sample-rate", str(sample_rate))
            self.send_header("x-voice-device", _device(self.cfg))
            self.end_headers()
            self.wfile.write(raw)

    def _start_training(self) -> None:
        training_ready, training_reason = validate_runtime(self.cfg.training)
        if not training_ready:
            raise WorkerError(
                503, "VOICE_TRAINING_RUNTIME_UNAVAILABLE", training_reason
            )
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        content_type = self.headers.get("Content-Type", "")
        if not content_type.lower().startswith("multipart/form-data"):
            raise WorkerError(
                400,
                "VOICE_TRAINING_DATASET_REQUIRED",
                "VoxCPM2 LoRA training requires multipart reference and sample "
                "audio with transcripts; a reference clip alone is zero-shot only",
            )
        fields, files = _parse_multipart(raw, content_type)
        metadata_raw = fields.get("metadata")
        if not metadata_raw:
            raise WorkerError(
                400, "VOICE_TRAINING_INVALID_REQUEST", "training metadata is required"
            )
        try:
            request = json.loads(metadata_raw)
        except json.JSONDecodeError as exc:
            raise WorkerError(
                400, "VOICE_TRAINING_INVALID_REQUEST", f"training metadata is invalid: {exc}"
            ) from exc
        if not isinstance(request, dict):
            raise WorkerError(
                400, "VOICE_TRAINING_INVALID_REQUEST", "training metadata must be an object"
            )
        job_id = str(request.get("job_id") or "").strip()
        if not job_id:
            raise WorkerError(400, "INVALID_SPEECH_REQUEST", "job_id is required")
        with TRAINING_LOCK:
            if job_id in TRAINING or _training_state_path(self.cfg, job_id).is_file():
                raise WorkerError(409, "VOICE_ENGINE_REJECTED", "training job already submitted")
            TRAINING[job_id] = TrainingState(status="queued")
            TRAINING_CANCEL[job_id] = threading.Event()
        _persist_training(self.cfg, job_id, TRAINING[job_id])
        threading.Thread(
            target=_training_worker,
            args=(self.cfg, job_id, request, files),
            daemon=True,
            name=f"voice-train-{job_id}",
        ).start()
        self._json(202, {"training_job": {"status": "queued", "progress": 0}})

    def _cancel_training(self) -> None:
        prefix = "/v1/training-jobs/"
        suffix = self.path[len(prefix) :]
        job_id, _, tail = suffix.partition("/")
        if tail != "cancel":
            raise WorkerError(404, "NOT_FOUND", "route not found")
        state = _load_training(self.cfg, job_id)
        if state is None:
            raise WorkerError(404, "VOICE_MODEL_NOT_FOUND", "training job not found")
        if state.status not in ("queued", "running"):
            raise WorkerError(
                409, "VOICE_INVALID_TRAINING_STATE", "training job is already terminal"
            )
        with TRAINING_LOCK:
            event = TRAINING_CANCEL.get(job_id)
            if event is not None:
                event.set()
        self._json(
            202,
            {
                "training_job": {
                    "status": state.status,
                    "progress": state.progress,
                    "cancellation_requested": True,
                }
            },
        )


def _parse_multipart(
    raw: bytes, content_type: str
) -> tuple[dict[str, str], dict[str, tuple[str, bytes]]]:
    if not content_type.lower().startswith("multipart/form-data"):
        raise WorkerError(400, "INVALID_SPEECH_REQUEST", "multipart body is required")
    header = (
        f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n"
    ).encode("ascii")
    message = BytesParser(policy=email_policy).parsebytes(header + raw)
    if not message.is_multipart():
        raise WorkerError(400, "INVALID_SPEECH_REQUEST", "multipart body is required")
    fields: dict[str, str] = {}
    files: dict[str, tuple[str, bytes]] = {}
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if not name:
            continue
        payload = part.get_payload(decode=True) or b""
        filename = part.get_filename()
        if filename:
            files[name] = (filename, payload)
        else:
            fields[name] = payload.decode("utf-8")
    return fields, files


def main() -> int:
    parser = argparse.ArgumentParser(description="Ascent shared voice engine worker")
    parser.add_argument("--host", default=os.getenv("VOICE_WORKER_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("VOICE_WORKER_PORT", "9910")))
    args = parser.parse_args()
    cfg = Config.from_env()
    cfg.host, cfg.port = args.host, args.port
    if not cfg.engine:
        parser.error("VOICE_ENGINE is required")
    Handler.cfg = cfg
    Handler.cache = SynthesizerCache(cfg)
    _recover_training(cfg)
    server = ThreadingHTTPServer((cfg.host, cfg.port), Handler)
    print(
        json.dumps(
            {
                "event": "voice_worker_start",
                "engine": cfg.engine,
                "address": f"{cfg.host}:{cfg.port}",
            }
        ),
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
