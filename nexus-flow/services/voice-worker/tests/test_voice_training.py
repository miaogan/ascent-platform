from __future__ import annotations

import importlib.util
import io
import json
import math
import struct
import sys
import tempfile
import threading
import unittest
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from voice_training import (
    TrainingConfig,
    TrainingExecutionError,
    TrainingExecutor,
    parse_training_request,
    validate_runtime,
)


def wav_bytes(duration_s: float = 0.2) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(16000)
        frames = bytearray()
        for index in range(int(16000 * duration_s)):
            sample = int(4000 * math.sin(2 * math.pi * 220 * index / 16000))
            frames.extend(sample.to_bytes(2, "little", signed=True))
        stream.writeframes(bytes(frames))
    return out.getvalue()


def metadata(**overrides):
    value = {
        "job_id": "job-contract-1",
        "tenant_id": "t1",
        "profile_id": "p1",
        "engine": "voxcpm2",
        "executor": "voxcpm2_lora",
        "language": "zh",
        "framework": "voxcpm2",
        "idempotency_key": "idem-1",
        "reference_asset_id": "ref-1",
        "samples": [
            {
                "asset_id": "sample-1",
                "transcript": "authorized transcript",
                "language": "zh",
            }
        ],
        "hyperparameters": {"steps": 1, "batch_size": 1, "grad_accum": 1},
        "authorization": {"status": "verified", "source": "signed release"},
    }
    value.update(overrides)
    return value


def write_lora_weights(path: Path, b_value: float) -> None:
    tensors = {
        "layer.lora_A": (1.0, -0.5),
        "layer.lora_B": (b_value, -b_value),
    }
    payload = bytearray()
    header = {}
    for name, values in tensors.items():
        start = len(payload)
        payload.extend(struct.pack("<2f", *values))
        header[name] = {
            "dtype": "F32",
            "shape": [1, 2],
            "data_offsets": [start, len(payload)],
        }
    raw_header = json.dumps(header, separators=(",", ":")).encode("utf-8")
    raw_header = raw_header.ljust(2048, b" ")
    path.write_bytes(struct.pack("<Q", len(raw_header)) + raw_header + payload)


class TrainingRequestTests(unittest.TestCase):
    def test_reference_only_is_rejected(self):
        with self.assertRaises(TrainingExecutionError) as raised:
            parse_training_request(
                metadata(samples=[]), {"reference": ("ref.wav", wav_bytes())}
            )
        self.assertEqual(raised.exception.code, "VOICE_TRAINING_DATASET_REQUIRED")

    def test_sha_mismatch_is_rejected(self):
        request = metadata()
        request["samples"][0]["sha256"] = "0" * 64
        with self.assertRaises(TrainingExecutionError) as raised:
            parse_training_request(
                request,
                {
                    "reference": ("ref.wav", wav_bytes()),
                    "sample_0000": ("sample.wav", wav_bytes()),
                },
            )
        self.assertEqual(raised.exception.code, "VOICE_TRAINING_SHA256_MISMATCH")

    def test_dry_run_is_rejected(self):
        with self.assertRaises(TrainingExecutionError) as raised:
            parse_training_request(
                metadata(hyperparameters={"dry_run": True}),
                {
                    "reference": ("ref.wav", wav_bytes()),
                    "sample_0000": ("sample.wav", wav_bytes()),
                },
            )
        self.assertEqual(raised.exception.code, "VOICE_TRAINING_INVALID_REQUEST")

    def test_runtime_requires_explicit_paths(self):
        ready, reason = validate_runtime(TrainingConfig.from_env())
        self.assertFalse(ready)
        self.assertIn("configuration is incomplete", reason)


class TrainingExecutorContractTests(unittest.TestCase):
    def _write_scripts(
        self, root: Path, b_value: float = 0.25
    ) -> tuple[Path, Path, Path]:
        dataset = root / "fake_dataset.py"
        dataset.write_text(
            """
import json, pathlib, sys
args = sys.argv
out = pathlib.Path(args[args.index("--out") + 1])
(out / "train.jsonl").write_text('{"text":"hello","audio":"sample.wav"}\\n', encoding="utf-8")
(out / "stats.json").write_text(json.dumps({"kept": 1, "train": 1, "val": 0}), encoding="utf-8")
print("dataset ready")
""",
            encoding="utf-8",
        )
        train = root / "fake_train.py"
        train.write_text(
            """
import json, pathlib, struct, sys
args = sys.argv
out = pathlib.Path(args[args.index("--out") + 1])
ckpt = out / "checkpoints" / "latest"
ckpt.mkdir(parents=True)
(ckpt / "lora_config.json").write_text('{"lora_config":{"r":2,"alpha":2}}', encoding="utf-8")
tensors = {
    "layer.lora_A": (1.0, -0.5),
    "layer.lora_B": (B_VALUE, -B_VALUE),
}
payload = bytearray()
header = {}
for name, values in tensors.items():
    start = len(payload)
    payload.extend(struct.pack("<2f", *values))
    header[name] = {
        "dtype": "F32",
        "shape": [1, 2],
        "data_offsets": [start, len(payload)],
    }
raw_header = json.dumps(header, separators=(",", ":")).encode("utf-8")
raw_header = raw_header.ljust(2048, b" ")
(ckpt / "lora_weights.safetensors").write_bytes(
    struct.pack("<Q", len(raw_header)) + raw_header + payload
)
print("step=0 loss/diff=1.250000 lr=0.000100")
print("step=1 loss/diff=1.100000 lr=0.000090")
""".replace("B_VALUE", repr(b_value)),
            encoding="utf-8",
        )
        evaluate = root / "fake_eval.py"
        evaluate.write_text(
            """
import json, math, pathlib, sys, wave
args = sys.argv
out = pathlib.Path(args[args.index("--out") + 1])
out.mkdir(parents=True)
(out / "eval.json").write_text("{}", encoding="utf-8")
with wave.open(str(out / "00_lora.wav"), "wb") as stream:
    stream.setnchannels(1)
    stream.setsampwidth(2)
    stream.setframerate(48000)
    frames = bytearray()
    for i in range(24000):
        value = int(5000 * math.sin(2 * math.pi * 220 * i / 48000))
        frames.extend(value.to_bytes(2, "little", signed=True))
    stream.writeframes(bytes(frames))
print("lora loaded")
""",
            encoding="utf-8",
        )
        return dataset, train, evaluate

    def test_executor_builds_real_command_chain_and_allowlisted_archive(self):
        with tempfile.TemporaryDirectory(prefix="eris29-training-contract-") as temp:
            root = Path(temp)
            dataset, train, evaluate = self._write_scripts(root)
            cfg = TrainingConfig(
                training_dir=str(root / "jobs"),
                voxcpm_python=sys.executable,
                voxcpm_repo=str(root),
                voxcpm_model_dir=str(root / "model"),
                dataset_script=str(dataset),
                train_script=str(train),
                eval_script=str(evaluate),
                idle_timeout_s=5,
                total_timeout_s=30,
                queue_timeout_s=5,
                exit_timeout_s=5,
            )
            (root / "model").mkdir()
            files = {
                "reference": ("ref.wav", wav_bytes()),
                "sample_0000": ("sample.wav", wav_bytes()),
            }
            request = parse_training_request(metadata(), files)
            states = []
            executor = TrainingExecutor(
                cfg, lambda **changes: states.append(changes), threading.Event()
            )
            result = executor.run(request, files)
            self.assertTrue(result.artifact.is_file())
            self.assertEqual(result.metrics["inference"]["non_silent"], True)
            self.assertIn(
                "checkpoint/lora_weights.safetensors",
                result.metrics["artifact_members"],
            )
            self.assertTrue(any(item.get("status") == "succeeded" for item in states))
            self.assertFalse((root / "jobs" / request.job_id / "dataset").exists())

    def test_cancelled_job_never_starts_training(self):
        with tempfile.TemporaryDirectory(prefix="eris29-training-cancel-") as temp:
            root = Path(temp)
            event = threading.Event()
            event.set()
            cfg = TrainingConfig(
                training_dir=str(root / "jobs"),
                voxcpm_python=sys.executable,
                voxcpm_repo=str(root),
                voxcpm_model_dir=str(root),
                dataset_script=str(root / "missing"),
                train_script=str(root / "missing"),
                eval_script=str(root / "missing"),
            )
            files = {
                "reference": ("ref.wav", wav_bytes()),
                "sample_0000": ("sample.wav", wav_bytes()),
            }
            request = parse_training_request(metadata(), files)
            executor = TrainingExecutor(cfg, lambda **changes: None, event)
            with self.assertRaises(TrainingExecutionError) as raised:
                executor.run(request, files)
            self.assertEqual(raised.exception.code, "VOICE_TRAINING_CANCELLED")

    def test_idle_timeout_kills_silent_child(self):
        with tempfile.TemporaryDirectory(prefix="eris29-training-idle-") as temp:
            root = Path(temp)
            cfg = TrainingConfig(
                training_dir=str(root),
                voxcpm_python=sys.executable,
                voxcpm_repo=str(root),
                voxcpm_model_dir=str(root),
                dataset_script="unused",
                train_script="unused",
                eval_script="unused",
                idle_timeout_s=0.2,
                total_timeout_s=5,
            )
            executor = TrainingExecutor(cfg, lambda **changes: None, threading.Event())
            with self.assertRaises(TrainingExecutionError) as raised:
                executor._run_command(
                    [sys.executable, "-c", "import time; time.sleep(5)"],
                    cwd=root,
                    log_path=root / "idle.log",
                    phase="training",
                    progress_start=0,
                    progress_end=100,
                )
            self.assertEqual(raised.exception.code, "VOICE_TRAINING_IDLE_TIMEOUT")

    def test_nonzero_child_exit_fails_training(self):
        with tempfile.TemporaryDirectory(prefix="eris29-training-exit-") as temp:
            root = Path(temp)
            cfg = TrainingConfig(
                training_dir=str(root),
                voxcpm_python=sys.executable,
                voxcpm_repo=str(root),
                voxcpm_model_dir=str(root),
                dataset_script="unused",
                train_script="unused",
                eval_script="unused",
            )
            executor = TrainingExecutor(cfg, lambda **changes: None, threading.Event())
            with self.assertRaises(TrainingExecutionError) as raised:
                executor._run_command(
                    [sys.executable, "-c", "import sys; print('boom'); sys.exit(3)"],
                    cwd=root,
                    log_path=root / "exit.log",
                    phase="training",
                    progress_start=0,
                    progress_end=100,
                )
            self.assertEqual(raised.exception.code, "VOICE_TRAINING_EXECUTOR_FAILED")

    def test_missing_checkpoint_is_not_success(self):
        with tempfile.TemporaryDirectory(prefix="eris29-training-empty-") as temp:
            root = Path(temp)
            cfg = TrainingConfig(
                training_dir=str(root),
                voxcpm_python=sys.executable,
                voxcpm_repo=str(root),
                voxcpm_model_dir=str(root),
                dataset_script="unused",
                train_script="unused",
                eval_script="unused",
            )
            executor = TrainingExecutor(cfg, lambda **changes: None, threading.Event())
            with self.assertRaises(TrainingExecutionError) as raised:
                executor._checkpoint(root / "output")
            self.assertEqual(raised.exception.code, "VOICE_TRAINING_EMPTY_ARTIFACT")

    def test_zero_lora_b_checkpoint_is_rejected_before_archive(self):
        with tempfile.TemporaryDirectory(prefix="eris30-training-zero-b-") as temp:
            root = Path(temp)
            dataset, train, evaluate = self._write_scripts(root, b_value=0.0)
            cfg = TrainingConfig(
                training_dir=str(root / "jobs"),
                voxcpm_python=sys.executable,
                voxcpm_repo=str(root),
                voxcpm_model_dir=str(root / "model"),
                dataset_script=str(dataset),
                train_script=str(train),
                eval_script=str(evaluate),
                idle_timeout_s=5,
                total_timeout_s=30,
                queue_timeout_s=5,
                exit_timeout_s=5,
            )
            (root / "model").mkdir()
            files = {
                "reference": ("ref.wav", wav_bytes()),
                "sample_0000": ("sample.wav", wav_bytes()),
            }
            request = parse_training_request(metadata(), files)
            states = []
            executor = TrainingExecutor(
                cfg, lambda **changes: states.append(changes), threading.Event()
            )
            with self.assertRaises(TrainingExecutionError) as raised:
                executor.run(request, files)
            self.assertEqual(
                raised.exception.code, "VOICE_TRAINING_LORA_NOT_UPDATED"
            )
            self.assertFalse(any(item.get("status") == "succeeded" for item in states))
            output = root / "jobs" / request.job_id / "output"
            self.assertFalse((output / "eval").exists())
            self.assertFalse(
                (root / "jobs" / request.job_id / "artifact.zip").exists()
            )

    def test_nonzero_lora_b_is_recorded_in_checkpoint_metrics(self):
        with tempfile.TemporaryDirectory(prefix="eris30-training-valid-b-") as temp:
            root = Path(temp)
            checkpoint = root / "checkpoints" / "latest"
            checkpoint.mkdir(parents=True)
            (checkpoint / "lora_config.json").write_text("{}", encoding="utf-8")
            write_lora_weights(checkpoint / "lora_weights.safetensors", 0.25)
            executor = TrainingExecutor(
                TrainingConfig(
                    training_dir=str(root),
                    voxcpm_python=sys.executable,
                    voxcpm_repo=str(root),
                    voxcpm_model_dir=str(root),
                    dataset_script="unused",
                    train_script="unused",
                    eval_script="unused",
                ),
                lambda **changes: None,
                threading.Event(),
            )
            _, metrics = executor._checkpoint(root)
            self.assertTrue(metrics["changed_from_initialization"])
            self.assertGreater(metrics["lora_b_l2_norm"], 0)
            self.assertEqual(metrics["initial_lora_b_abs_max"], 0.0)

    def test_one_step_wrapper_does_not_warm_up_past_the_only_update(self):
        wrapper = (
            Path(__file__).resolve().parents[4]
            / "code-learning"
            / "scripts"
            / "tts"
            / "train_voxcpm_lora.py"
        )
        spec = importlib.util.spec_from_file_location("train_voxcpm_lora", wrapper)
        self.assertIsNotNone(spec)
        self.assertIsNotNone(spec.loader)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(module.short_run_warmup_steps(1), 0)
        self.assertEqual(module.short_run_warmup_steps(2), 1)
        self.assertEqual(module.short_run_warmup_steps(1500), 75)


if __name__ == "__main__":
    unittest.main()
