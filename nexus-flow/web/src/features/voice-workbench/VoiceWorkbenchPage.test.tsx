import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type {
  VoiceArtifact,
  VoiceCapabilityResponse,
  VoiceProfileDetail,
  VoiceTrainingJob,
} from "../../types";

const api = vi.hoisted(() => ({
  archiveVoiceProfile: vi.fn(),
  cancelVoiceTrainingJob: vi.fn(),
  createVoiceGrant: vi.fn(),
  createVoiceProfile: vi.fn(),
  createVoiceTrainingJob: vi.fn(),
  createVoiceVersion: vi.fn(),
  fetchVoiceAssetBlob: vi.fn(),
  getVoiceCapabilities: vi.fn(),
  getVoiceProfile: vi.fn(),
  getVoiceTrainingLog: vi.fn(),
  hasPermission: vi.fn(),
  listAuthorizedVoices: vi.fn(),
  listVoiceArtifacts: vi.fn(),
  listVoiceAudit: vi.fn(),
  listVoiceProfiles: vi.fn(),
  listVoiceTrainingJobs: vi.fn(),
  previewVoice: vi.fn(),
  publishVoiceVersion: vi.fn(),
  restoreVoiceProfile: vi.fn(),
  rollbackVoiceVersion: vi.fn(),
  updateVoiceAuthorization: vi.fn(),
  uploadVoiceAsset: vi.fn(),
}));

vi.mock("../../api/client", () => ({
  ...api,
  APIRequestError: class APIRequestError extends Error {
    status = 0;
    code = "";
    retryable = false;
  },
}));

import VoiceWorkbenchPage from "./VoiceWorkbenchPage";

const profileID = "vp-1";
const versionID = "vv-1";

const capabilities: VoiceCapabilityResponse = {
  default_engine: "voxcpm2",
  engines: [
    {
      engine: "voxcpm2",
      label: "VoxCPM2",
      primary: true,
      advanced: false,
      device: "cuda",
      modes: {
        zero_shot: {
          available: true,
          parameters: {
            type: "object",
            properties: {
              speed: {
                type: "number",
                title: "语速",
                default: 1,
                minimum: 0.5,
                maximum: 2,
              },
              output_format: {
                type: "string",
                title: "输出格式",
                default: "wav",
                enum: ["wav", "mp3"],
              },
            },
          },
        },
        trained: {
          available: false,
          reason: "voice training executor is not configured",
          parameters: { type: "object", properties: {} },
        },
      },
    },
  ],
};

const detail: VoiceProfileDetail = {
  profile: {
    voice_profile_id: profileID,
    tenant_id: "default",
    owner_id: "admin",
    account_id: "account-1",
    persona_id: "persona-1",
    project_id: "project-1",
    name: "产品旁白",
    reference_asset_id: "asset-ref",
    reference_content_type: "audio/wav",
    reference_sha256: "a".repeat(64),
    reference_duration_ms: 4200,
    reference_source: "studio",
    authorization: { status: "verified", source: "release-v1" },
    state: "active",
    created_at: "2026-12-06T10:00:00Z",
    updated_at: "2026-12-06T10:00:00Z",
  },
  grants: [],
  versions: [
    {
      voice_model_version_id: versionID,
      tenant_id: "default",
      voice_profile_id: profileID,
      version: 1,
      engine: "voxcpm2",
      mode: "zero_shot",
      status: "ready",
      quality: { similarity: 0.91 },
      created_by: "admin",
      created_at: "2026-12-06T10:10:00Z",
    },
  ],
};

const failedJob: VoiceTrainingJob = {
  training_job_id: "job-1",
  tenant_id: "default",
  voice_profile_id: profileID,
  engine: "voxcpm2",
  executor: "local_gpu",
  status: "failed",
  progress: 0,
  error_code: "VOICE_TRAINING_EXECUTOR_UNAVAILABLE",
  error: "training dispatcher is unavailable",
  config: { steps: 5000 },
  metrics: {},
  created_by: "admin",
  created_at: "2026-12-06T11:00:00Z",
  updated_at: "2026-12-06T11:01:00Z",
  finished_at: "2026-12-06T11:01:00Z",
};

const artifact: VoiceArtifact = {
  asset_id: "artifact-1",
  file_name: "voice.zip",
  content_type: "application/zip",
  size_bytes: 1024,
  sha256: "b".repeat(64),
  created_at: "2026-12-06T11:05:00Z",
  voice_profile_id: profileID,
  voice_model_version_id: versionID,
  version: 1,
  engine: "voxcpm2",
  mode: "trained",
  completeness: "complete",
};

describe("VoiceWorkbenchPage", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    api.hasPermission.mockReturnValue(true);
    api.listVoiceProfiles.mockResolvedValue({
      profiles: [detail.profile],
    });
    api.getVoiceCapabilities.mockResolvedValue(capabilities);
    api.getVoiceProfile.mockResolvedValue(detail);
    api.listVoiceTrainingJobs.mockResolvedValue({ training_jobs: [failedJob] });
    api.listVoiceArtifacts.mockResolvedValue({ artifacts: [artifact] });
    api.listVoiceAudit.mockResolvedValue({ events: [] });
    api.getVoiceTrainingLog.mockResolvedValue({
      training_job_id: failedJob.training_job_id,
      status: failedJob.status,
      progress: failedJob.progress,
      executor: failedJob.executor,
      error_code: failedJob.error_code,
      error: failedJob.error,
      summary: "voxcpm2 · failed · 0% · VOICE_TRAINING_EXECUTOR_UNAVAILABLE",
      updated_at: failedJob.updated_at,
      events: [],
    });
    api.createVoiceVersion.mockResolvedValue({
      ...detail.versions[0],
      voice_model_version_id: "vv-new",
      version: 2,
    });
    api.createVoiceTrainingJob.mockResolvedValue(failedJob);
  });

  it("loads a profile and creates a zero-shot version from the server schema", async () => {
    render(<VoiceWorkbenchPage />);

    fireEvent.click(await screen.findByText("产品旁白"));
    await waitFor(() => expect(api.getVoiceProfile).toHaveBeenCalledWith(profileID));
    fireEvent.click(screen.getByText("路径与参数"));
    expect(await screen.findByText(/框架与服务端参数/)).toBeTruthy();

    fireEvent.click(screen.getByText("创建零样本版本"));
    expect(await screen.findByText("请先核对参数摘要并勾选确认")).toBeTruthy();

    fireEvent.click(screen.getByLabelText(/我已核对素材授权/));
    fireEvent.click(screen.getByText("创建零样本版本"));
    await waitFor(() => expect(api.createVoiceVersion).toHaveBeenCalledTimes(1));
    expect(api.createVoiceVersion).toHaveBeenCalledWith(
      profileID,
      expect.objectContaining({
        engine: "voxcpm2",
        mode: "zero_shot",
        status: "ready",
        metadata: expect.objectContaining({
          parameters: expect.objectContaining({ speed: 1, output_format: "wav" }),
        }),
      }),
    );
  });

  it("shows the real executor error code in the task center", async () => {
    render(<VoiceWorkbenchPage />);
    fireEvent.click(await screen.findByText("产品旁白"));
    fireEvent.click(screen.getByRole("button", { name: "训练任务" }));

    expect(await screen.findByText("VOICE_TRAINING_EXECUTOR_UNAVAILABLE")).toBeTruthy();
    expect(await screen.findByText("training dispatcher is unavailable")).toBeTruthy();
  });

  it("shows artifact provenance without a local path", async () => {
    render(<VoiceWorkbenchPage />);
    fireEvent.click(await screen.findByText("产品旁白"));
    fireEvent.click(screen.getByRole("button", { name: "训练产物" }));

    expect(await screen.findByText("voice.zip")).toBeTruthy();
    expect(screen.getAllByText(/SHA-256/).length).toBeGreaterThan(0);
    expect(screen.queryByText(/[A-Z]:\\/)).toBeNull();
  });

  it("does not expose management data without voice:manage", async () => {
    api.hasPermission.mockReturnValue(false);
    render(<VoiceWorkbenchPage />);
    expect(await screen.findByText("无管理权限")).toBeTruthy();
    expect(api.listVoiceProfiles).not.toHaveBeenCalled();
  });

  it("shows only the authorized preview surface to speech users", async () => {
    api.hasPermission.mockImplementation(
      (permission: string) => permission === "speech:use",
    );
    api.listAuthorizedVoices.mockResolvedValue({
      voices: [
        {
          voice_profile_id: profileID,
          voice_model_version_id: versionID,
          version: 1,
          name: "产品旁白",
          engine: "voxcpm2",
          product_id: "code_learning",
          account_id: "account-1",
          persona_id: "persona-1",
          project_id: "project-1",
          published_at: "2026-12-06T10:10:00Z",
        },
      ],
    });
    render(<VoiceWorkbenchPage />);
    fireEvent.click(await screen.findByText("查询授权声音"));
    expect(await screen.findByText("产品旁白")).toBeTruthy();
    expect(api.listAuthorizedVoices).toHaveBeenCalledWith({
      account_id: undefined,
      persona_id: undefined,
      product_id: "code_learning",
      project_id: undefined,
    });
    expect(api.listVoiceProfiles).not.toHaveBeenCalled();
  });
});
