#!/usr/bin/env python3
"""Refresh the red/yellow local-media inventory from an explicitly named source tree."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path

MEDIA_OR_LOCAL_PATH = re.compile(
    r"(^|/)(third_party|samples?|source|data|outputs|models|public/models|assets?)/|"
    r"\.(png|jpe?g|webp|gif|svg|vrm|vroid|moc3|model3\.json|motion3\.json|"
    r"wav|mp3|m4a|flac|ogg|mp4|webm|mov|ttf|otf|woff2?|glb|gltf|fbx|obj|"
    r"blend|safetensors|pth|pt|onnx|ckpt)$",
    re.IGNORECASE,
)

RESTRICTED_PATH_GLOBS = [
    "alt-cunningham/ldt-mvp/data/consent/**",
    "alt-cunningham/ldt-mvp/data/figure/**",
    "alt-cunningham/ldt-mvp/data/persona/**",
    "alt-cunningham/ldt-mvp/data/voices/**",
    "alt-cunningham/ldt-mvp/models/**",
    "alt-cunningham/ldt-mvp/out/**",
    "alt-cunningham/ldt-mvp/outputs/**",
    "alt-cunningham/ldt-mvp/docs/evidence/lipsync_check*",
    "alt-cunningham/ldt-mvp-desktop/public/models/personas/**",
    "alt-cunningham/ldt-mvp-desktop/public/models/whale-girl/**",
    "alt-cunningham/ldt-mvp-desktop/public/vendor/models/**",
    "**/live2dcubismcore.min.js",
]
RESTRICTED_REFERENCE_TOKENS = [
    "whale-girl",
    "live2dcubismcore",
    "VRM1_Constraint_Twist_Sample",
    "Wav2Lip",
    "wav2lip.pth",
    "lipsync_check.mp4",
    "data/consent",
    "data/figure",
    "data/persona",
    "data/voices",
    "prompt_10s.wav",
    "prompt_30s.wav",
]


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def record_rights(
    relative: str,
    evidence_hash: str | None,
) -> dict:
    whale = relative.startswith("ldt-mvp-desktop/public/models/whale-girl/")
    fetch_script = relative.endswith("public/models/whale-girl/_fetch.mjs")
    lipsync = "lipsync_check" in relative
    portrait = relative.startswith("ldt-mvp/data/figure/portrait")
    voice = relative.startswith("ldt-mvp/data/consent/") or "prompt_" in relative
    persona = relative.startswith("ldt-mvp/data/persona/")
    vrm_sample = relative.endswith("VRM1_Constraint_Twist_Sample.vrm")

    record = {
        "source": {
            "type": "unknown",
            "revision": "39f1a41ee76b4df98c0de3aeb02537440779b5c9",
        },
        "creator": "unknown",
        "license": "NOASSERTION",
        "rights": {
            "commercial": "requires_review",
            "public_redistribution": "requires_review",
            "modification": "requires_review",
            "ai_synthesis": "requires_review",
        },
        "territory": "unknown",
        "term": "unknown",
        "attribution_required": True,
        "attribution_text": "",
        "consent": {
            "portrait": "required_missing" if portrait else "not_applicable",
            "voice": "required_missing" if voice else "not_applicable",
        },
        "evidence": [],
    }
    if whale:
        record.update({
            "source": {
                "type": "upstream",
                "url": "https://github.com/a8chann/dsh-pet-live2d",
                "revision": "2b48355",
            },
            "creator": "上善无形 (Uesugi), ZipZipPipe, 水六青",
            "license": "CC-BY-NC-SA-4.0",
            "rights": {
                "commercial": "not_allowed",
                "public_redistribution": "allowed",
                "modification": "allowed",
                "ai_synthesis": "requires_review",
            },
            "attribution_required": True,
            "attribution_text": "上善无形、ZipZipPipe、水六青；CC BY-NC-SA 4.0；未经商业授权。",
            "consent": {"portrait": "not_applicable", "voice": "not_applicable"},
        })
        if fetch_script:
            record.update({
                "source": {
                    "type": "upstream",
                    "url": "https://github.com/a8chann/dsh-pet-live2d",
                    "revision": "2b48355",
                },
                "creator": "A8Chann contributors",
                "license": "MIT",
                "rights": {
                    "commercial": "allowed",
                    "public_redistribution": "allowed",
                    "modification": "allowed",
                    "ai_synthesis": "not_applicable",
                },
                "attribution_required": True,
                "attribution_text": "dsh-pet-live2d, Copyright 2026 A8Chann, MIT.",
            })
    elif lipsync:
        record.update({
            "source": {
                "type": "generated",
                "revision": "local evidence captured 2026-11-09",
            },
            "creator": "local Wav2Lip pipeline",
            "license": "Wav2Lip-NC",
            "rights": {
                "commercial": "not_allowed",
                "public_redistribution": "requires_review",
                "modification": "requires_review",
                "ai_synthesis": "requires_review",
            },
            "consent": {"portrait": "required_missing", "voice": "required_missing"},
        })
    elif vrm_sample:
        record.update({
            "source": {
                "type": "upstream",
                "url": "https://github.com/pixiv/three-vrm",
                "revision": "unrecorded sample snapshot",
            },
            "creator": "unknown sample author",
            "license": "NOASSERTION",
        })
    elif portrait:
        record.update({
            "source": {"type": "unknown", "revision": "local file, provenance absent"},
            "creator": "unknown",
            "consent": {"portrait": "required_missing", "voice": "not_applicable"},
        })
    elif persona:
        record.update({
            "source": {"type": "local_config", "revision": "local template"},
            "creator": "local operator; identity not recorded",
            "license": "NOASSERTION",
            "consent": {"portrait": "not_applicable", "voice": "not_applicable"},
        })
    if evidence_hash:
        record["evidence"] = [{
            "path": "ldt-mvp-desktop/public/models/whale-girl/LICENSE-upstream",
            "sha256": evidence_hash,
            "description": "Local upstream license/notice snapshot",
        }]
    return record


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--source-head", required=True)
    args = parser.parse_args()
    source = args.source.resolve()
    output = args.output.resolve()

    result = subprocess.run(
        ["git", "-C", str(source), "ls-files", "-z"],
        check=True,
        stdout=subprocess.PIPE,
    )
    tracked = [item for item in result.stdout.decode("utf-8").split("\0") if item]
    upstream_license = source / "ldt-mvp-desktop/public/models/whale-girl/LICENSE-upstream"
    upstream_license_hash = sha256_file(upstream_license) if upstream_license.is_file() else None
    rows = []
    for relative in tracked:
        if not MEDIA_OR_LOCAL_PATH.search(relative):
            continue
        path = source / relative
        if not path.is_file():
            continue
        row = {
            "path": relative,
            "bytes": path.stat().st_size,
            "sha256": sha256_file(path),
            "tier": "red",
            "reason": "Source, identity, model, or derivative usage is not evidenced for public/commercial reuse.",
        }
        row.update(record_rights(relative, upstream_license_hash))
        rows.append(row)

    document = {
        "source_repository": "alt_cunningham",
        "source_branch": "master",
        "source_head": args.source_head,
        "generated_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
        "policy_version": "2026-12-04",
        "restricted_path_globs": RESTRICTED_PATH_GLOBS,
        "restricted_reference_tokens": RESTRICTED_REFERENCE_TOKENS,
        "public_sample_roots": [
            "alt-cunningham/ldt-mvp-desktop/src/pages/QuickCasePage.tsx",
            "alt-cunningham/ldt-mvp-desktop/src/quickCase.ts",
            "alt-cunningham/ldt-mvp-desktop/src/quick-case",
            "assets/attribution.md",
        ],
        "files": sorted(rows, key=lambda item: item["path"]),
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {len(rows)} local-only records to {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
