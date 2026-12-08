#!/usr/bin/env python3
"""Run one real synthesis request against an isolated voice worker."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import requests


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default=os.getenv("VOICE_WORKER_URL", "http://127.0.0.1:9910"))
    parser.add_argument("--token", default=os.getenv("VOICE_WORKER_TOKEN", ""))
    parser.add_argument("--engine", required=True)
    parser.add_argument("--reference", required=True)
    parser.add_argument("--text", default="共享语音底座真实推理验证。")
    parser.add_argument("--output", required=True)
    parser.add_argument("--timeout", type=float, default=240)
    args = parser.parse_args()

    metadata = {
        "text": args.text,
        "format": "wav",
        "engine": args.engine,
        "voice_profile_id": "voice-profile-smoke",
        "voice_model_version_id": "voice-model-version-smoke",
        "voice_model_version": 1,
        "reference_asset_id": "reference-asset-smoke",
        "product_id": "code_learning",
        "operation": "inference",
        "tenant_id": "tenant-smoke",
    }
    headers = {}
    if args.token:
        headers["Authorization"] = "Bearer " + args.token
    reference = Path(args.reference)
    with reference.open("rb") as handle:
        response = requests.post(
            args.url.rstrip("/") + "/v1/synthesize",
            headers=headers,
            data={"metadata": json.dumps(metadata, ensure_ascii=False)},
            files={"reference": (reference.name, handle, "audio/wav")},
            timeout=args.timeout,
        )
    if response.status_code != 200:
        raise SystemExit(
            f"worker returned HTTP {response.status_code}: {response.text[:2000]}"
        )
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(response.content)
    print(
        json.dumps(
            {
                "status": "ok",
                "output": str(output.resolve()),
                "bytes": len(response.content),
                "sample_rate": response.headers.get("x-voice-sample-rate"),
                "device": response.headers.get("x-voice-device"),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
