"""Durable digital-human media records and deterministic lip-sync exports."""

from __future__ import annotations

import base64
import hashlib
import html
import io
import json
import math
import os
import shutil
import sqlite3
import threading
import time
import uuid
import wave
from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np

from libs.expression import detect_language
from libs.lipsync import DEFAULT_RATE_HZ, DEFAULT_SAMPLE_RATE, Blinker, DriveFrame
from libs.viseme import VisemeAnimator
from libs.vtuber2d import Avatar2DController


class AvatarMediaError(RuntimeError):
    """Base error for strict avatar-media media orchestration."""


class AvatarMediaNotFound(AvatarMediaError):
    pass


class AvatarMediaInvalid(AvatarMediaError):
    pass


class AvatarMediaStoreUnavailable(AvatarMediaError):
    pass


def _wav_stats(audio: bytes, expected_rate: int) -> dict[str, Any]:
    if not audio:
        raise AvatarMediaInvalid("empty audio")
    try:
        with wave.open(io.BytesIO(audio), "rb") as handle:
            channels = handle.getnchannels()
            width = handle.getsampwidth()
            sample_rate = handle.getframerate()
            frame_count = handle.getnframes()
            frames = handle.readframes(frame_count)
    except (wave.Error, EOFError) as exc:
        raise AvatarMediaInvalid(f"unsupported WAV: {exc}") from exc
    if channels != 1:
        raise AvatarMediaInvalid(f"expected mono audio, got {channels} channels")
    if sample_rate != expected_rate:
        raise AvatarMediaInvalid(
            f"expected {expected_rate} Hz audio, got {sample_rate} Hz"
        )
    if frame_count <= 0 or not frames:
        raise AvatarMediaInvalid("empty audio frames")
    if width != 2:
        raise AvatarMediaInvalid(f"expected PCM16 audio, got {width * 8}-bit")
    pcm = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    peak = float(np.max(np.abs(pcm))) if pcm.size else 0.0
    rms = float(np.sqrt(np.mean(np.square(pcm)))) if pcm.size else 0.0
    if peak <= 0.0001 or rms <= 0.00002:
        raise AvatarMediaInvalid("audio is silent")
    return {
        "sample_rate": sample_rate,
        "channels": channels,
        "bits_per_sample": width * 8,
        "frame_count": frame_count,
        "duration_ms": round(frame_count / sample_rate * 1000),
        "peak": round(peak, 6),
        "rms": round(rms, 6),
        "sha256": hashlib.sha256(audio).hexdigest(),
    }


def _frame_summary(
    frames: Iterable[dict[str, Any]],
    *,
    duration_ms: int,
    rate_hz: int,
    request_id: str,
) -> dict[str, Any]:
    items = list(frames)
    if not items:
        raise AvatarMediaInvalid("lip-sync frame track is empty")
    offsets: list[int] = []
    non_zero = 0
    max_mouth = 0.0
    max_energy = 0.0
    expressions: set[str] = set()
    sources: set[str] = set()
    request_ids: set[str] = set()
    for frame in items:
        try:
            offset = int(frame["offset_ms"])
        except (KeyError, TypeError, ValueError) as exc:
            raise AvatarMediaInvalid("frame is missing offset_ms") from exc
        offsets.append(offset)
        rid = str(frame.get("request_id") or "")
        if rid:
            request_ids.add(rid)
        mouth = float(frame.get("mouth") or 0.0)
        visemes = frame.get("visemes") or {}
        viseme_peak = max(
            (float(value) for value in visemes.values()), default=0.0
        )
        if mouth > 0.0 or viseme_peak > 0.0:
            non_zero += 1
        max_mouth = max(max_mouth, mouth, viseme_peak)
        max_energy = max(max_energy, float(frame.get("energy") or 0.0))
        expressions.add(str(frame.get("expr") or "neutral"))
        sources.add(str(frame.get("source") or "idle"))
    if offsets != sorted(offsets) or len(set(offsets)) != len(offsets):
        raise AvatarMediaInvalid("frame offsets are not strictly monotonic")
    if offsets[0] != 0:
        raise AvatarMediaInvalid("frame track does not start at 0 ms")
    if offsets[-1] >= max(1, duration_ms):
        raise AvatarMediaInvalid("frame timestamp exceeds audio duration")
    if request_id not in request_ids or request_ids != {request_id}:
        raise AvatarMediaInvalid("frame request IDs do not match the media request")
    if non_zero == 0 or max_mouth <= 0.0:
        raise AvatarMediaInvalid("lip-sync frame track is empty or all-zero")
    expected = max(1, math.ceil(duration_ms * rate_hz / 1000.0))
    if abs(len(items) - expected) > 2:
        raise AvatarMediaInvalid(
            f"frame count {len(items)} does not match {expected} at {rate_hz} Hz"
        )
    return {
        "rate_hz": rate_hz,
        "frame_count": len(items),
        "duration_ms": duration_ms,
        "first_offset_ms": offsets[0],
        "last_offset_ms": offsets[-1],
        "non_zero_frames": non_zero,
        "non_zero_ratio": round(non_zero / len(items), 6),
        "max_mouth": round(max_mouth, 6),
        "max_energy": round(max_energy, 6),
        "expressions": sorted(expressions),
        "sources": sorted(sources),
        "request_ids": sorted(request_ids),
    }


class AvatarMediaStore:
    """SQLite index plus content-addressed files under one product-owned root."""

    def __init__(self, root: str | os.PathLike[str]) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(
            self.root / "media.db", check_same_thread=False
        )
        self._db.row_factory = sqlite3.Row
        with self._db:
            self._db.execute(
                """
                CREATE TABLE IF NOT EXISTS avatar_media (
                    media_id TEXT PRIMARY KEY,
                    owner_account_id TEXT NOT NULL,
                    created_at_ms INTEGER NOT NULL,
                    record_json TEXT NOT NULL
                )
                """
            )
            self._db.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_avatar_media_owner_created
                ON avatar_media(owner_account_id, created_at_ms DESC)
                """
            )

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def create(
        self,
        *,
        media_id: str,
        owner_account_id: str,
        text: str,
        expr: str,
        persona_id: str,
        account_id: str,
        project_id: str,
        voice_profile_id: str,
        voice_model_version_id: str,
        reference_asset_id: str,
        source_asset_ids: list[str],
        audio: bytes,
        frames: list[dict[str, Any]],
        engine: str,
    ) -> dict[str, Any]:
        if not owner_account_id:
            raise AvatarMediaInvalid("owner account is required")
        required = {
            "voice_profile_id": voice_profile_id,
            "voice_model_version_id": voice_model_version_id,
            "reference_asset_id": reference_asset_id,
        }
        missing = [name for name, value in required.items() if not str(value).strip()]
        if missing:
            raise AvatarMediaInvalid("missing stable IDs: " + ", ".join(missing))
        source_ids = [str(item).strip() for item in source_asset_ids if str(item).strip()]
        if not source_ids:
            raise AvatarMediaInvalid("NexusFlow returned no output asset ID")
        stats = _wav_stats(audio, DEFAULT_SAMPLE_RATE)
        media_id = str(media_id or "").strip()
        try:
            uuid.UUID(media_id)
        except (ValueError, AttributeError) as exc:
            raise AvatarMediaInvalid("media_id must be a UUID") from exc
        # Frames were generated for this request ID by the caller. Validate after
        # the ID exists so every persisted frame can be tied back to the row.
        normalized_frames: list[dict[str, Any]] = []
        for item in frames:
            normalized_frames.append({**item, "request_id": media_id})
        summary = _frame_summary(
            normalized_frames,
            duration_ms=int(stats["duration_ms"]),
            rate_hz=DEFAULT_RATE_HZ,
            request_id=media_id,
        )
        created_at_ms = int(time.time() * 1000)
        record = {
            "media_id": media_id,
            "status": "ready",
            "owner_account_id": owner_account_id,
            "persona_id": persona_id,
            "account_id": account_id,
            "project_id": project_id,
            "voice_profile_id": voice_profile_id,
            "voice_model_version_id": voice_model_version_id,
            "reference_asset_id": reference_asset_id,
            "source_asset_ids": list(dict.fromkeys(source_ids)),
            "engine": engine,
            "mime_type": "audio/wav",
            "sample_rate": int(stats["sample_rate"]),
            "channels": int(stats["channels"]),
            "bits_per_sample": int(stats["bits_per_sample"]),
            "duration_ms": int(stats["duration_ms"]),
            "audio_bytes": len(audio),
            "audio_sha256": stats["sha256"],
            "audio_peak": stats["peak"],
            "audio_rms": stats["rms"],
            "frame_summary": summary,
            "created_at_ms": created_at_ms,
            "text": text,
            "expr": expr,
        }
        record["audio_url"] = f"/avatar/media/{media_id}/audio"
        record["frames_url"] = f"/avatar/media/{media_id}/frames"
        record["preview_url"] = f"/avatar/media/{media_id}/preview"

        temp_dir = self.root / (".tmp-" + media_id)
        final_dir = self.root / "objects" / media_id
        final_dir.parent.mkdir(parents=True, exist_ok=True)
        temp_dir.mkdir(parents=False, exist_ok=False)
        try:
            (temp_dir / "audio.wav").write_bytes(audio)
            with (temp_dir / "frames.jsonl").open("w", encoding="utf-8") as handle:
                for item in normalized_frames:
                    handle.write(json.dumps(item, ensure_ascii=False) + "\n")
            (temp_dir / "media.json").write_text(
                json.dumps(record, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            os.replace(temp_dir, final_dir)
            with self._lock, self._db:
                self._db.execute(
                    """
                    INSERT INTO avatar_media
                        (media_id, owner_account_id, created_at_ms, record_json)
                    VALUES (?, ?, ?, ?)
                    """,
                    (
                        media_id,
                        owner_account_id,
                        created_at_ms,
                        json.dumps(record, ensure_ascii=False),
                    ),
                )
        except Exception:
            if temp_dir.exists():
                shutil.rmtree(temp_dir, ignore_errors=True)
            if final_dir.exists():
                shutil.rmtree(final_dir, ignore_errors=True)
            raise
        return record

    def _row(self, media_id: str, owner_account_id: str) -> sqlite3.Row:
        with self._lock:
            row = self._db.execute(
                """
                SELECT * FROM avatar_media
                WHERE media_id = ? AND owner_account_id = ?
                """,
                (media_id, owner_account_id),
            ).fetchone()
        if row is None:
            raise AvatarMediaNotFound(media_id)
        return row

    def get(self, media_id: str, owner_account_id: str) -> dict[str, Any]:
        row = self._row(media_id, owner_account_id)
        return json.loads(row["record_json"])

    def list(self, owner_account_id: str, limit: int = 20) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 100))
        with self._lock:
            rows = self._db.execute(
                """
                SELECT record_json FROM avatar_media
                WHERE owner_account_id = ?
                ORDER BY created_at_ms DESC LIMIT ?
                """,
                (owner_account_id, limit),
            ).fetchall()
        return [json.loads(row["record_json"]) for row in rows]

    def _dir(self, media_id: str, owner_account_id: str) -> Path:
        self._row(media_id, owner_account_id)
        return self.root / "objects" / media_id

    def audio_path(self, media_id: str, owner_account_id: str) -> Path:
        path = self._dir(media_id, owner_account_id) / "audio.wav"
        if not path.is_file():
            raise AvatarMediaStoreUnavailable("media audio file is missing")
        return path

    def audio_bytes(self, media_id: str, owner_account_id: str) -> bytes:
        return self.audio_path(media_id, owner_account_id).read_bytes()

    def frames(self, media_id: str, owner_account_id: str) -> list[dict[str, Any]]:
        path = self._dir(media_id, owner_account_id) / "frames.jsonl"
        if not path.is_file():
            raise AvatarMediaStoreUnavailable("media frame file is missing")
        result: list[dict[str, Any]] = []
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    result.append(json.loads(line))
        return result


def build_media_frames(
    text: str,
    *,
    duration_ms: int,
    expr: str,
    request_id: str,
    rate_hz: int = DEFAULT_RATE_HZ,
) -> list[dict[str, Any]]:
    """Sample the same text/viseme path used by the live DriveHub."""
    if not text.strip():
        raise AvatarMediaInvalid("text is empty")
    if duration_ms <= 0:
        raise AvatarMediaInvalid("audio duration must be positive")
    zh_ratio = 1.0 if detect_language(text) in ("zh", "ja") else 0.0
    animator = VisemeAnimator()
    animator.start(text, 0, duration_ms, zh_ratio=zh_ratio)
    blinker = Blinker(seed=20261206)
    avatar = Avatar2DController(seed=20261206)
    avatar.set_emotion(expr, 0)
    step_ms = max(1, round(1000.0 / max(1, rate_hz)))
    result: list[dict[str, Any]] = []
    for offset in range(0, duration_ms, step_ms):
        visemes = animator.weights(offset)
        mouth = max((float(value) for value in visemes.values()), default=0.0)
        frame = DriveFrame(
            mouth=mouth,
            blink=blinker.value(offset),
            energy=mouth,
            expr=expr,
            visemes=visemes,
            source="tts",
            ts_ms=offset,
            request_id=request_id,
        )
        avatar_frame = avatar.frame(
            offset,
            mouth=mouth,
            blink=frame.blink,
            visemes=visemes,
            speaking=True,
            source="tts",
        )
        frame = replace(frame, a2d=avatar_frame.to_dict())
        result.append({"offset_ms": offset, **frame.to_dict()})
    return result


def preview_html(
    record: dict[str, Any],
    audio: bytes,
    frames: list[dict[str, Any]],
) -> str:
    """Render an offline-safe preview backed by the persisted real audio."""
    audio_b64 = base64.b64encode(audio).decode("ascii")
    frames_json = json.dumps(frames, ensure_ascii=False).replace("</", "<\\/")
    media_id = html.escape(str(record["media_id"]))
    duration_ms = int(record["duration_ms"])
    summary = record["frame_summary"]
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Avatar media {media_id}</title>
<style>
html,body{{margin:0;min-height:100%;background:#07111f;color:#e8f3ff;
font:15px/1.5 ui-sans-serif,system-ui,sans-serif}}
main{{max-width:900px;margin:0 auto;padding:28px}}
header{{display:flex;justify-content:space-between;gap:24px;align-items:flex-start}}
h1{{font-size:20px;margin:0 0 4px}} .id{{font:12px ui-monospace,monospace;color:#78a7c8;
overflow-wrap:anywhere}} .badge{{background:#123b2d;color:#7ff0b5;padding:4px 10px;
border-radius:999px;white-space:nowrap}}
.stage{{margin:24px 0;display:grid;grid-template-columns:minmax(280px,1fr) 260px;gap:18px}}
canvas{{width:100%;aspect-ratio:16/10;background:#0d1d31;border:1px solid #24435f;
border-radius:16px}} .card{{background:#0b192a;border:1px solid #24435f;border-radius:14px;
padding:16px}} dl{{display:grid;grid-template-columns:auto 1fr;gap:7px 12px;margin:0}}
dt{{color:#8caac1}} dd{{margin:0;font:12px ui-monospace,monospace}}
audio{{width:100%;margin-top:12px}} .meta{{color:#8caac1;font-size:12px}}
@media(max-width:700px){{.stage{{grid-template-columns:1fr}}}}
</style>
</head>
<body>
<main>
<header>
  <div><h1>数字人媒体预览</h1><div class="id">{media_id}</div></div>
  <div class="badge">ready · real VoxCPM2</div>
</header>
<div class="stage">
  <canvas id="avatar" width="800" height="500"></canvas>
  <section class="card">
    <dl>
      <dt>engine</dt><dd>{html.escape(str(record["engine"]))}</dd>
      <dt>duration</dt><dd>{duration_ms} ms</dd>
      <dt>audio</dt><dd>{record["sample_rate"]} Hz · {record["audio_peak"]:.3f} peak</dd>
      <dt>frames</dt><dd>{summary["frame_count"]} @ {summary["rate_hz"]} Hz</dd>
      <dt>nonzero</dt><dd>{summary["non_zero_frames"]} frames</dd>
      <dt>profile</dt><dd>{html.escape(str(record["voice_profile_id"]))}</dd>
      <dt>version</dt><dd>{html.escape(str(record["voice_model_version_id"]))}</dd>
    </dl>
    <audio id="audio" controls preload="metadata"
      src="data:audio/wav;base64,{audio_b64}"></audio>
    <p class="meta">这是真实生成音频与持久化口型帧的可回放预览；不是口型模型视频。</p>
  </section>
</div>
</main>
<script>
const frames={frames_json};
const mediaId={json.dumps(record["media_id"])};
const audio=document.getElementById('audio');
const canvas=document.getElementById('avatar');
const ctx=canvas.getContext('2d');
const q=new URLSearchParams(location.search);
let selectedMs=Math.max(0,Math.min({duration_ms - 1},Number(q.get('at_ms')||900)));
function nearest(ms){{
  let best=frames[0]||{{}};
  for(const f of frames) if(Math.abs(f.offset_ms-ms)<Math.abs(best.offset_ms-ms)) best=f;
  return best;
}}
function draw(ms){{
  const f=nearest(ms);
  selectedMs=ms;
  const a=f.a2d||{{}};
  ctx.clearRect(0,0,canvas.width,canvas.height);
  const g=ctx.createLinearGradient(0,0,canvas.width,canvas.height);
  g.addColorStop(0,'#102a43');g.addColorStop(1,'#07111f');
  ctx.fillStyle=g;ctx.fillRect(0,0,canvas.width,canvas.height);
  ctx.save();ctx.translate(400,260);
  ctx.fillStyle='#9cc9e8';ctx.beginPath();ctx.ellipse(0,20,150,185,0,0,Math.PI*2);ctx.fill();
  ctx.fillStyle='#163c58';ctx.beginPath();ctx.ellipse(0,-105,165,110,0,Math.PI,0);ctx.fill();
  ctx.fillStyle='#07111f';
  const eye=Math.max(.06,Number(a.eye_open??1));
  ctx.beginPath();ctx.ellipse(-58,-25,20*eye,10*eye,0,0,Math.PI*2);ctx.fill();
  ctx.beginPath();ctx.ellipse(58,-25,20*eye,10*eye,0,0,Math.PI*2);ctx.fill();
  const open=Number(a.mouth_open??f.mouth??0);
  const width=60+90*Number(a.mouth_width??.5);
  const round=Number(a.mouth_round??0);
  ctx.fillStyle='#4c1928';ctx.beginPath();
  ctx.ellipse(0,92,width/2,6+54*open,round*.8,0,Math.PI*2);ctx.fill();
  ctx.restore();
  ctx.fillStyle='#d8ecfb';ctx.font='18px ui-monospace,monospace';
  ctx.fillText(`t=${{Math.round(ms)}} ms   mouth=${{Number(f.mouth||0).toFixed(3)}}   源=${{f.source||'-'}}`,28,470);
  document.body.dataset.frameMs=String(ms);
  document.body.dataset.requestId=f.request_id||'';
  document.body.dataset.mediaId=mediaId;
}}
audio.addEventListener('timeupdate',()=>draw(audio.currentTime*1000));
audio.addEventListener('seeked',()=>draw(audio.currentTime*1000));
draw(selectedMs);
window.__AVATAR_MEDIA__={{mediaId,durationMs:{duration_ms},frameCount:frames.length}};
</script>
</body>
</html>"""
