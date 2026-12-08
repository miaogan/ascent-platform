import type { VoiceArtifact, VoiceModelVersion, VoiceTrainingJob } from "../../types";
import { APIRequestError } from "../../api/client";

export const MAX_VOICE_REFERENCE_BYTES = 50 * 1024 * 1024;
export const AUDIO_EXTENSIONS = [".wav", ".mp3", ".m4a", ".ogg", ".flac", ".webm"];

export function voiceErrorMessage(error: unknown): string {
  if (error instanceof APIRequestError) {
    const parts = [error.code, error.message].filter(Boolean);
    return parts.join(" · ");
  }
  return error instanceof Error ? error.message : String(error);
}

export function validateVoiceFile(file: File): string | null {
  const lower = file.name.toLowerCase();
  if (!AUDIO_EXTENSIONS.some((extension) => lower.endsWith(extension))) {
    return "仅支持 WAV、MP3、M4A、OGG、FLAC 或 WebM";
  }
  if (file.size <= 0) return "文件为空";
  if (file.size > MAX_VOICE_REFERENCE_BYTES) return "文件不能超过 50 MiB";
  return null;
}

export function probeAudioDuration(file: File): Promise<number> {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file);
    const audio = new Audio();
    const cleanup = () => {
      audio.removeAttribute("src");
      audio.load();
      URL.revokeObjectURL(url);
    };
    audio.preload = "metadata";
    audio.onloadedmetadata = () => {
      const duration = audio.duration;
      cleanup();
      if (!Number.isFinite(duration)) {
        reject(new Error("无法读取音频时长"));
        return;
      }
      resolve(duration);
    };
    audio.onerror = () => {
      cleanup();
      reject(new Error("音频格式无法解析"));
    };
    audio.src = url;
  });
}

export async function sha256Blob(blob: Blob): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", await blob.arrayBuffer());
  return Array.from(new Uint8Array(digest))
    .map((byte) => byte.toString(16).padStart(2, "0"))
    .join("");
}

export function isActiveTrainingStatus(status: string): boolean {
  return status === "queued" || status === "running" || status === "cancelling";
}

export function jobTimeline(job: VoiceTrainingJob): Array<{ label: string; at?: string | null }> {
  return [
    { label: "已创建", at: job.created_at },
    { label: "开始执行", at: job.started_at },
    {
      label:
        job.status === "succeeded"
          ? "训练成功"
          : job.status === "cancelled"
            ? "已取消"
            : "结束",
      at: job.finished_at,
    },
  ];
}

export function versionDiff(
  left: VoiceModelVersion,
  right: VoiceModelVersion,
): Array<{ field: string; left: string; right: string }> {
  const value = (input: unknown) =>
    typeof input === "string" ? input || "未设置" : JSON.stringify(input ?? null);
  const rows = [
    ["version", left.version, right.version],
    ["status", left.status, right.status],
    ["engine", left.engine, right.engine],
    ["mode", left.mode, right.mode],
    ["artifact", left.artifact_asset_id, right.artifact_asset_id],
    ["training job", left.training_job_id, right.training_job_id],
    ["quality", left.quality, right.quality],
    ["metadata", left.metadata, right.metadata],
  ];
  return rows
    .map(([field, a, b]) => ({
      field: String(field),
      left: value(a),
      right: value(b),
    }))
    .filter((row) => row.left !== row.right);
}

export function artifactIntegrityLabel(artifact: VoiceArtifact): string {
  if (artifact.completeness === "missing") return "完整性无法确认：资产元数据缺失";
  if (artifact.completeness === "incomplete") return artifact.problem || "产物不完整";
  return artifact.sha256 ? "元数据完整，可执行本地 SHA-256 核对" : "缺少 SHA-256";
}

export function formatDuration(ms: number): string {
  if (!ms) return "未知";
  return `${(ms / 1000).toFixed(1)} 秒`;
}
