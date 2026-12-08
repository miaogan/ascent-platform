#!/usr/bin/env python3
"""End-to-end proof for one shared voice used by both Ascent products."""

from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

import numpy as np
import requests


def _json(response: requests.Response) -> dict:
    try:
        body = response.json()
    except ValueError:
        body = {"body": response.text}
    if response.status_code >= 400:
        raise RuntimeError(f"HTTP {response.status_code}: {body}")
    return body


def _write_pcm(path: Path, pcm: bytes, sample_rate: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(pcm)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--gateway", default="http://127.0.0.1:18080")
    parser.add_argument("--reference", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--tenant", default="default")
    parser.add_argument("--username", default="admin")
    parser.add_argument("--password", default="admin123")
    parser.add_argument("--repo-root", default=str(Path(__file__).resolve().parents[2]))
    args = parser.parse_args()

    repo = Path(args.repo_root).resolve()
    gateway = args.gateway.rstrip("/")
    output_dir = Path(args.output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    session = requests.Session()

    login = _json(
        session.post(
            gateway + "/v1/auth/login",
            json={
                "tenant_id": args.tenant,
                "username": args.username,
                "password": args.password,
            },
            timeout=30,
        )
    )
    token = login.get("access_token")
    if not token:
        raise RuntimeError(f"login did not return an access token: {login}")
    headers = {"Authorization": "Bearer " + token}

    reference = Path(args.reference)
    with reference.open("rb") as handle:
        uploaded = _json(
            session.post(
                gateway + "/v1/assets",
                headers=headers,
                files={"file": (reference.name, handle, "audio/wav")},
                timeout=60,
            )
        )["asset"]

    profile = _json(
        session.post(
            gateway + "/v1/voices/profiles",
            headers=headers,
            json={
                "name": "ERIS-25 shared E2E voice",
                "account_id": "account-e2e",
                "persona_id": "persona-e2e",
                "project_id": "project-e2e",
                "reference_asset_id": uploaded["asset_id"],
                "reference_source": "local consented smoke fixture",
                "authorization": {
                    "status": "verified",
                    "source": "ERIS-25 local E2E authorization",
                },
            },
            timeout=60,
        )
    )["profile"]

    for product in ("code_learning", "alt_cunningham"):
        _json(
            session.post(
                f"{gateway}/v1/voices/profiles/{profile['voice_profile_id']}/grants",
                headers=headers,
                json={
                    "product_id": product,
                    "account_id": "account-e2e",
                    "persona_id": "persona-e2e",
                    "project_id": "project-e2e",
                    "permissions": ["preview", "inference"],
                },
                timeout=30,
            )
        )

    version = _json(
        session.post(
            f"{gateway}/v1/voices/profiles/{profile['voice_profile_id']}/versions",
            headers=headers,
            json={
                "engine": "voxcpm2",
                "mode": "zero_shot",
                "status": "ready",
                "quality": {"evaluator": "real-local-e2e"},
            },
            timeout=30,
        )
    )["version"]
    version = _json(
        session.post(
            f"{gateway}/v1/voices/profiles/{profile['voice_profile_id']}/versions/"
            f"{version['voice_model_version_id']}/publish",
            headers=headers,
            json={},
            timeout=30,
        )
    )["version"]

    code_learning_script = repo / "code_learning" / "scripts" / "tts" / "synthesize.py"
    with tempfile.TemporaryDirectory(prefix="eris25-code-learning-") as temp:
        plan_dir = Path(temp) / "plans"
        plan_dir.mkdir()
        plan = {
            "chapterId": "eris25-e2e",
            "title": "ERIS-25 shared voice",
            "form": "solo",
            "voice": {"model": "shared-voxcpm2"},
            "sections": [
                {
                    "sectionId": "shared-voice",
                    "title": "Shared voice",
                    "src": "ERIS-25 local E2E plan",
                    "estimateMs": 2500,
                    "units": [
                        {
                            "lines": ["共享语音底座已完成两个产品的真实端到端验证。"],
                            "speaker": "narrator",
                            "emotion": "setup",
                            "pauseBeforeMs": 0,
                            "pauseAfterMs": 0,
                        }
                    ],
                }
            ],
        }
        (plan_dir / "eris25-e2e.json").write_text(
            json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        code_out = output_dir / "code-learning"
        command = [
            sys.executable,
            str(code_learning_script),
            "--backend",
            "nexusflow",
            "--plan-dir",
            str(plan_dir),
            "--out-audio",
            str(code_out),
            "--limit-sections",
            "1",
            "--no-trim-edges",
            "--nexusflow-url",
            gateway,
            "--nexusflow-token",
            token,
            "--nexusflow-voice-profile",
            profile["voice_profile_id"],
            "--nexusflow-voice-model",
            version["voice_model_version_id"],
            "--nexusflow-product",
            "code_learning",
            "--nexusflow-account",
            "account-e2e",
            "--nexusflow-persona",
            "persona-e2e",
            "--nexusflow-project",
            "project-e2e",
        ]
        completed = subprocess.run(
            command,
            cwd=str(repo / "code_learning"),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
            check=False,
        )
        (output_dir / "code-learning.log").write_text(
            completed.stdout + completed.stderr, encoding="utf-8"
        )
        if completed.returncode != 0:
            raise RuntimeError(
                "code_learning E2E failed:\n" + completed.stdout + completed.stderr
            )

    ldt_root = repo / "alt-cunningham" / "ldt-mvp"
    spec = importlib.util.spec_from_file_location(
        "eris25_ldt_tts", ldt_root / "services" / "audio" / "tts.py"
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("could not load digital-human TTS adapter")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    try:
        engine = module.NexusFlowTTS(
            base_url=gateway,
            token=token,
            voice_profile_id=profile["voice_profile_id"],
            voice_model_id=version["voice_model_version_id"],
            product_id="alt_cunningham",
            account_id="account-e2e",
            persona_id="persona-e2e",
            project_id="project-e2e",
            timeout=300,
        )
        chunks = list(engine.stream("数字人共享语音入口已完成真实模型验证。", 48000))
    except TypeError as exc:
        if "timeout" not in str(exc):
            raise
        engine = module.NexusFlowTTS(
            base_url=gateway,
            token=token,
            voice_profile_id=profile["voice_profile_id"],
            voice_model_id=version["voice_model_version_id"],
            product_id="alt_cunningham",
            account_id="account-e2e",
            persona_id="persona-e2e",
            project_id="project-e2e",
        )
        chunks = list(engine.stream("数字人共享语音入口已完成真实模型验证。", 48000))
    audio = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)
    if audio.size == 0 or float(np.max(np.abs(audio))) <= 0:
        raise RuntimeError("digital-human adapter returned silent audio")
    _write_pcm(
        output_dir / "digital-human.wav",
        (np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes(),
        48000,
    )

    audit = _json(
        session.get(
            gateway + "/v1/voices/audit",
            headers=headers,
            params={"profile_id": profile["voice_profile_id"], "limit": 100},
            timeout=30,
        )
    )["events"]
    allowed = [
        event
        for event in audit
        if event.get("action") == "voice.tts.inference"
        and event.get("decision") == "allow"
    ]
    if len(allowed) != 2:
        raise RuntimeError(f"expected two allowed inference audit events, got {audit}")

    training_response = session.post(
        f"{gateway}/v1/voices/profiles/{profile['voice_profile_id']}/training-jobs",
        headers=headers,
        json={
            "engine": "rvc",
            "executor": "local_gpu",
            "config": {"epochs": 1, "smoke": True},
        },
        timeout=30,
    )
    if training_response.status_code == 201:
        job_id = training_response.json()["training_job"]["training_job_id"]
        training_job = {}
        for _ in range(10):
            training_job = _json(
                session.get(
                    f"{gateway}/v1/voices/training-jobs/{job_id}",
                    headers=headers,
                    timeout=30,
                )
            )["training_job"]
            if training_job.get("status") in ("succeeded", "failed", "cancelled"):
                break
            time.sleep(1)
        if training_job.get("status") != "failed":
            raise RuntimeError(f"training worker failure was not persisted: {training_job}")
        training_evidence = {
            "job_id": job_id,
            "status": training_job.get("status"),
            "error_code": training_job.get("error_code"),
        }
    else:
        try:
            error = training_response.json().get("error", {})
        except ValueError:
            error = {"message": training_response.text}
        training_evidence = {
            "status": "rejected",
            "http_status": training_response.status_code,
            "error_code": error.get("code", ""),
        }
    if not training_evidence.get("error_code"):
        raise RuntimeError(f"training failure lacked a stable code: {training_evidence}")

    result = {
        "status": "ok",
        "voice_profile_id": profile["voice_profile_id"],
        "voice_model_version_id": version["voice_model_version_id"],
        "reference_asset_id": uploaded["asset_id"],
        "products": ["code_learning", "alt_cunningham"],
        "code_learning_output": str(code_out),
        "digital_human_output": str(output_dir / "digital-human.wav"),
        "audit_events": len(allowed),
        "training_dispatch": training_evidence,
        "real_model": True,
    }
    (output_dir / "result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
