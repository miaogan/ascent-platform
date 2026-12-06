#!/usr/bin/env python3
"""Submit and collect one real VoxCPM2 LoRA worker smoke job.

This client targets the shared worker contract directly. It uses only files
listed by a generated manifest whose provenance explicitly says the corpus is
synthetic and contains no human voice.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path


def _request(
    url: str,
    *,
    token: str,
    method: str = "GET",
    body: bytes | None = None,
    content_type: str | None = None,
) -> tuple[int, bytes, dict[str, str]]:
    headers = {"Authorization": "Bearer " + token}
    if content_type:
        headers["Content-Type"] = content_type
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            return response.status, response.read(), dict(response.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), dict(exc.headers)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", default="http://127.0.0.1:19910")
    parser.add_argument("--token", required=True)
    parser.add_argument("--corpus", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--steps", type=int, default=1)
    parser.add_argument("--timeout", type=int, default=3600)
    parser.add_argument(
        "--cancel-after",
        type=float,
        default=0,
        help="request cancellation after this many seconds; expects cancelled state",
    )
    args = parser.parse_args()

    corpus = Path(args.corpus).resolve()
    output = Path(args.output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    provenance = json.loads((corpus / "manifest.json").read_text(encoding="utf-8"))
    if provenance.get("contains_human_voice") is not False:
        raise SystemExit("training smoke only accepts an explicitly non-human corpus")
    samples = provenance.get("samples") or []
    reference = provenance["reference"]["path"]
    job_id = str(uuid.uuid4())
    boundary = "eris29-" + uuid.uuid4().hex
    metadata = {
        "job_id": job_id,
        "tenant_id": "eris29-local-tenant",
        "profile_id": "eris29-synthetic-profile",
        "engine": "voxcpm2",
        "executor": "voxcpm2_lora",
        "language": "zh",
        "framework": "voxcpm2",
        "framework_version": provenance.get("license", "synthetic-test-data"),
        "idempotency_key": "eris29-smoke-" + job_id,
        "reference_asset_id": "eris29-synthetic-reference",
        "reference_sha256": provenance["reference"]["sha256"],
        "samples": [
            {
                "asset_id": item["asset_id"],
                "sha256": item["sha256"],
                "transcript": item["transcript"],
                "language": item["language"],
            }
            for item in samples
        ],
        "hyperparameters": {
            "steps": args.steps,
            "batch_size": 1,
            "grad_accum": 1,
            "learning_rate": 0.0001,
            "lora_r": 2,
            "lora_alpha": 2,
            "save_interval": args.steps,
            "val_ratio": 0.0,
        },
        "authorization": {
            "status": "documented",
            "source": "deterministic synthetic corpus; no human voice",
        },
    }
    chunks: list[bytes] = []

    def field(name: str, value: str) -> None:
        chunks.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                f"{value}\r\n"
            ).encode()
        )

    def file_part(name: str, source: Path) -> None:
        chunks.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"; '
                f'filename="{source.name}"\r\n'
                "Content-Type: audio/wav\r\n\r\n"
            ).encode("ascii")
        )
        chunks.append(source.read_bytes())
        chunks.append(b"\r\n")

    field("metadata", json.dumps(metadata, ensure_ascii=False))
    file_part("reference", Path(reference))
    for index, item in enumerate(samples):
        file_part(f"sample_{index:04d}", Path(item["path"]))
    chunks.append(f"--{boundary}--\r\n".encode("ascii"))
    body = b"".join(chunks)
    status, raw, _ = _request(
        args.worker.rstrip("/") + "/v1/training-jobs",
        token=args.token,
        method="POST",
        body=body,
        content_type=f"multipart/form-data; boundary={boundary}",
    )
    if status not in (200, 201, 202):
        raise SystemExit(
            f"submit failed HTTP {status}: {raw.decode('utf-8', 'replace')}"
        )

    last_status = ""
    started = time.monotonic()
    state = {}
    cancel_sent = False
    while time.monotonic() - started < args.timeout:
        if (
            args.cancel_after > 0
            and not cancel_sent
            and (time.monotonic() - started >= args.cancel_after)
        ):
            cancel_status, cancel_raw, _ = _request(
                args.worker.rstrip("/") + "/v1/training-jobs/" + job_id + "/cancel",
                token=args.token,
                method="POST",
            )
            if cancel_status not in (200, 202):
                raise SystemExit(
                    f"cancel failed HTTP {cancel_status}: "
                    f"{cancel_raw.decode('utf-8', 'replace')}"
                )
            cancel_sent = True
            print("cancel requested", flush=True)
        status, raw, _ = _request(
            args.worker.rstrip("/") + "/v1/training-jobs/" + job_id,
            token=args.token,
        )
        if status != 200:
            raise SystemExit(
                f"status failed HTTP {status}: {raw.decode('utf-8', 'replace')}"
            )
        state = json.loads(raw)["training_job"]
        summary = f"{state.get('status')} {state.get('progress')}%"
        if summary != last_status:
            print(summary, flush=True)
            last_status = summary
        if state.get("status") in ("succeeded", "failed", "cancelled"):
            break
        time.sleep(2)
    else:
        raise SystemExit("training smoke timed out while polling")

    evidence = {
        "training_job_id": job_id,
        "worker": args.worker,
        "steps_requested": args.steps,
        "terminal": state,
        "corpus_contains_human_voice": False,
        "submitted_samples": len(samples),
    }
    if state.get("status") == "succeeded":
        status, raw, _ = _request(
            args.worker.rstrip("/") + "/v1/training-jobs/" + job_id + "/artifact",
            token=args.token,
        )
        if status != 200:
            raise SystemExit(f"artifact failed HTTP {status}")
        artifact = output / "artifact.zip"
        artifact.write_bytes(raw)
        evidence["artifact"] = {
            "path": str(artifact),
            "size_bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
        }
        print(f"artifact sha256 {evidence['artifact']['sha256']}", flush=True)
    if state.get("status") in ("failed", "cancelled"):
        artifact_status, _, _ = _request(
            args.worker.rstrip("/") + "/v1/training-jobs/" + job_id + "/artifact",
            token=args.token,
        )
        evidence["terminal_artifact_http_status"] = artifact_status
        if artifact_status == 200:
            raise SystemExit(
                "terminal non-success job unexpectedly exposed an artifact"
            )
    (output / "evidence.json").write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(evidence, ensure_ascii=False, indent=2))
    expected = "cancelled" if args.cancel_after > 0 else "succeeded"
    return 0 if state.get("status") == expected else 1


if __name__ == "__main__":
    raise SystemExit(main())
