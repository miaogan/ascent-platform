import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type ChangeEvent,
  type DragEvent,
} from "react";
import {
  archiveVoiceProfile,
  cancelVoiceTrainingJob,
  createVoiceGrant,
  createVoiceProfile,
  createVoiceTrainingJob,
  createVoiceVersion,
  fetchVoiceAssetBlob,
  getVoiceCapabilities,
  getVoiceProfile,
  getVoiceTrainingLog,
  hasPermission,
  listAuthorizedVoices,
  listVoiceArtifacts,
  listVoiceAudit,
  listVoiceProfiles,
  listVoiceTrainingJobs,
  previewVoice,
  publishVoiceVersion,
  restoreVoiceProfile,
  revokeVoiceGrant,
  rollbackVoiceVersion,
  updateVoiceAuthorization,
  uploadVoiceAsset,
} from "../../api/client";
import type {
  AuthorizedVoice,
  VoiceArtifact,
  VoiceAsset,
  VoiceAuditEvent,
  VoiceCapabilityResponse,
  VoiceModelVersion,
  VoiceProfile,
  VoiceProfileDetail,
  VoiceTrainingJob,
  VoiceTrainingLog,
} from "../../types";
import {
  Button,
  Card,
  EmptyState,
  PageHeader,
  ProgressBar,
  Spinner,
  Tag,
  formatBytes,
} from "../../components/ui";
import { Toast } from "../../components/ui/Toast";
import VoiceParameterForm, {
  defaultVoiceParameters,
  validateVoiceParameters,
} from "./VoiceParameterForm";
import {
  artifactIntegrityLabel,
  formatDuration,
  isActiveTrainingStatus,
  jobTimeline,
  probeAudioDuration,
  sha256Blob,
  validateVoiceFile,
  versionDiff,
  voiceErrorMessage,
} from "./utils";

type Tab = "material" | "configure" | "tasks" | "artifacts" | "release";
type FlowPath = "zero_shot" | "training";

type ScopeState = {
  account_id: string;
  persona_id: string;
  project_id: string;
  product_id: string;
};

const EMPTY_SCOPE: ScopeState = {
  account_id: "",
  persona_id: "",
  project_id: "",
  product_id: "code_learning",
};

const TAB_LABELS: Array<{ key: Tab; label: string }> = [
  { key: "material", label: "素材与授权" },
  { key: "configure", label: "路径与参数" },
  { key: "tasks", label: "训练任务" },
  { key: "artifacts", label: "训练产物" },
  { key: "release", label: "发布与归档" },
];

function errText(error: unknown): string {
  return voiceErrorMessage(error);
}

function dateText(value?: string | null): string {
  return value ? new Date(value).toLocaleString() : "-";
}

function stateTone(state: string): string {
  switch (state) {
    case "active":
    case "published":
    case "succeeded":
      return "border-emerald-500/20 bg-emerald-500/10 text-emerald-300";
    case "queued":
    case "ready":
      return "border-sky-500/20 bg-sky-500/10 text-sky-300";
    case "running":
      return "border-amber-500/20 bg-amber-500/10 text-amber-300";
    case "failed":
    case "revoked":
      return "border-rose-500/20 bg-rose-500/10 text-rose-300";
    default:
      return "border-white/10 bg-white/5 text-slate-400";
  }
}

function ScopeInput({
  label,
  value,
  placeholder,
  onChange,
}: {
  label: string;
  value: string;
  placeholder: string;
  onChange: (value: string) => void;
}) {
  return (
    <label className="min-w-0 text-[9px] uppercase tracking-wider text-slate-500">
      {label}
      <input
        value={value}
        onChange={(event) => onChange(event.target.value)}
        placeholder={placeholder}
        className="mt-1 w-full rounded-lg border border-white/10 bg-ink-950 px-2.5 py-1.5 text-[11px] normal-case tracking-normal text-slate-200 outline-none focus:border-accent/40"
      />
    </label>
  );
}

function JobStatus({
  job,
  onOpen,
}: {
  job: VoiceTrainingJob;
  onOpen: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onOpen}
      className="w-full rounded-lg border border-white/5 bg-white/[0.02] p-3 text-left transition hover:border-white/15"
    >
      <div className="flex flex-wrap items-center gap-2">
        <span className={`rounded-full border px-2 py-0.5 text-[9px] ${stateTone(job.status)}`}>
          {job.status}
        </span>
        <span className="text-xs font-medium text-slate-200">{job.engine}</span>
        <Tag>{job.executor}</Tag>
        {job.error_code && <Tag>{job.error_code}</Tag>}
        <span className="ml-auto text-[10px] text-slate-500">{dateText(job.created_at)}</span>
      </div>
      <div className="mt-2">
        <ProgressBar value={job.progress} />
      </div>
      <div className="mt-1.5 flex justify-between text-[10px] text-slate-500">
        <span>{job.progress}%</span>
        <span className="font-mono">{job.training_job_id}</span>
      </div>
      {job.error && <p className="mt-1 line-clamp-2 text-[10px] text-rose-300">{job.error}</p>}
    </button>
  );
}

function ArtifactCard({
  artifact,
  checkedSHA,
  checking,
  onCheck,
  onDownload,
  onPreview,
}: {
  artifact: VoiceArtifact;
  checkedSHA?: string;
  checking?: boolean;
  onCheck: () => void;
  onDownload: () => void;
  onPreview?: () => void;
}) {
  return (
    <article className="rounded-xl border border-white/5 bg-white/[0.02] p-3">
      <div className="flex flex-wrap items-start gap-2">
        <div className="min-w-0 flex-1">
          <p className="truncate text-xs font-medium text-slate-200">{artifact.file_name || artifact.asset_id}</p>
          <p className="mt-1 break-all font-mono text-[9px] text-slate-600">{artifact.asset_id}</p>
        </div>
        <span
          className={`rounded-full border px-2 py-0.5 text-[9px] ${
            artifact.completeness === "complete"
              ? "border-emerald-500/20 bg-emerald-500/10 text-emerald-300"
              : "border-amber-500/20 bg-amber-500/10 text-amber-300"
          }`}
        >
          {artifact.completeness}
        </span>
      </div>
      <div className="mt-2 grid gap-1 text-[10px] text-slate-500 sm:grid-cols-2">
        <span>版本：{artifact.version ? `v${artifact.version}` : "训练中产物"}</span>
        <span>框架：{artifact.engine || "-"}</span>
        <span>大小：{formatBytes(artifact.size_bytes)}</span>
        <span>产生：{dateText(artifact.created_at)}</span>
        <span className="break-all sm:col-span-2">SHA-256：{artifact.sha256 || "-"}</span>
        {artifact.training_job_id && (
          <span className="break-all sm:col-span-2">训练任务：{artifact.training_job_id}</span>
        )}
      </div>
      <p className="mt-2 text-[10px] leading-relaxed text-slate-500">
        {artifactIntegrityLabel(artifact)}
      </p>
      {checkedSHA && (
        <p
          className={`mt-2 rounded-lg border p-2 text-[10px] ${
            checkedSHA === artifact.sha256
              ? "border-emerald-500/20 bg-emerald-500/5 text-emerald-300"
              : "border-rose-500/20 bg-rose-500/5 text-rose-300"
          }`}
        >
          {checkedSHA === artifact.sha256 ? "SHA-256 核对通过" : "SHA-256 不匹配，请停止使用该产物"}
        </p>
      )}
      <div className="mt-3 flex flex-wrap gap-2">
        <Button
          variant="ghost"
          className="px-2.5 py-1 text-[10px]"
          disabled={artifact.completeness === "missing"}
          onClick={onDownload}
        >
          受控下载
        </Button>
        <Button
          variant="ghost"
          className="px-2.5 py-1 text-[10px]"
          disabled={checking || artifact.completeness === "missing" || !artifact.sha256}
          onClick={onCheck}
        >
          {checking ? "核对中…" : "完整性核对"}
        </Button>
        {onPreview && (
          <Button variant="ghost" className="px-2.5 py-1 text-[10px]" onClick={onPreview}>
            用已发布版本试听
          </Button>
        )}
      </div>
    </article>
  );
}

function AuthorizedVoiceAccess() {
  const [scope, setScope] = useState<ScopeState>({
    account_id: "",
    persona_id: "",
    project_id: "",
    product_id: "code_learning",
  });
  const [voices, setVoices] = useState<AuthorizedVoice[]>([]);
  const [selected, setSelected] = useState<AuthorizedVoice | null>(null);
  const [text, setText] = useState("这是一段授权音色试听。");
  const [audioURL, setAudioURL] = useState("");
  const audioRef = useRef<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(
    () => () => {
      if (audioRef.current) URL.revokeObjectURL(audioRef.current);
    },
    [],
  );

  const load = async () => {
    if (!scope.product_id.trim()) {
      setError("产品 ID 不能为空");
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const response = await listAuthorizedVoices({
        product_id: scope.product_id.trim(),
        account_id: scope.account_id.trim() || undefined,
        persona_id: scope.persona_id.trim() || undefined,
        project_id: scope.project_id.trim() || undefined,
      });
      setVoices(response.voices ?? []);
      setSelected((current) =>
        response.voices?.some(
          (voice) =>
            voice.voice_profile_id === current?.voice_profile_id &&
            voice.voice_model_version_id === current?.voice_model_version_id,
        )
          ? current
          : response.voices?.[0] ?? null,
      );
    } catch (cause) {
      setError(errText(cause));
    } finally {
      setLoading(false);
    }
  };

  const preview = async () => {
    if (!selected || !text.trim()) return;
    setLoading(true);
    setError(null);
    try {
      const response = await previewVoice({
        text: text.trim(),
        voice_profile_id: selected.voice_profile_id,
        voice_model_version_id: selected.voice_model_version_id,
        product_id: selected.product_id,
        account_id: scope.account_id.trim() || selected.account_id,
        persona_id: scope.persona_id.trim() || selected.persona_id,
        project_id: scope.project_id.trim() || selected.project_id,
        format: "wav",
        speed: 1,
      });
      const blob = await fetchVoiceAssetBlob(response.asset_id);
      if (audioRef.current) URL.revokeObjectURL(audioRef.current);
      const url = URL.createObjectURL(blob);
      audioRef.current = url;
      setAudioURL(url);
    } catch (cause) {
      setError(errText(cause));
    } finally {
      setLoading(false);
    }
  };

  return (
    <div>
      <PageHeader
        title="授权音色试听"
        description="普通用户只能读取与当前产品、账户、人格或项目范围匹配的已发布声音"
      />
      <div className="mb-4 grid gap-2 lg:grid-cols-4">
        <ScopeInput
          label="账户作用域"
          value={scope.account_id}
          placeholder="account_id"
          onChange={(account_id) => setScope((current) => ({ ...current, account_id }))}
        />
        <ScopeInput
          label="人格作用域"
          value={scope.persona_id}
          placeholder="persona_id"
          onChange={(persona_id) => setScope((current) => ({ ...current, persona_id }))}
        />
        <ScopeInput
          label="项目作用域"
          value={scope.project_id}
          placeholder="project_id"
          onChange={(project_id) => setScope((current) => ({ ...current, project_id }))}
        />
        <ScopeInput
          label="产品 ID"
          value={scope.product_id}
          placeholder="code_learning"
          onChange={(product_id) => setScope((current) => ({ ...current, product_id }))}
        />
      </div>
      {error && (
        <div className="mb-3 rounded-lg border border-rose-500/20 bg-rose-500/5 p-3 text-xs text-rose-200">
          {error}
        </div>
      )}
      <div className="mb-3">
        <Button onClick={() => void load()} disabled={loading}>
          {loading ? <Spinner /> : "查询授权声音"}
        </Button>
      </div>
      <div className="grid gap-4 lg:grid-cols-[320px,1fr]">
        <Card title={`可用声音 · ${voices.length}`}>
          {voices.length === 0 ? (
            <EmptyState title="暂无授权声音" hint="授权状态、作用域、发布版本或产品 grant 不满足时不会回退默认音色。" />
          ) : (
            <div className="space-y-2">
              {voices.map((voice) => (
                <button
                  key={`${voice.voice_profile_id}:${voice.voice_model_version_id}`}
                  type="button"
                  onClick={() => setSelected(voice)}
                  className={`w-full rounded-lg border p-3 text-left ${
                    selected?.voice_profile_id === voice.voice_profile_id &&
                    selected?.voice_model_version_id === voice.voice_model_version_id
                      ? "border-accent/40 bg-accent/5"
                      : "border-white/5 bg-white/[0.02]"
                  }`}
                >
                  <p className="text-xs font-medium text-slate-200">{voice.name}</p>
                  <p className="mt-1 text-[10px] text-slate-500">
                    v{voice.version} · {voice.engine} · {voice.product_id}
                  </p>
                </button>
              ))}
            </div>
          )}
        </Card>
        <Card title="授权试听">
          {!selected ? (
            <EmptyState title="先查询并选择一个授权声音" />
          ) : (
            <div>
              <div className="mb-3 grid gap-1 text-[10px] text-slate-500 sm:grid-cols-2">
                <span>Profile：{selected.voice_profile_id}</span>
                <span>版本：v{selected.version}</span>
                <span>产品：{selected.product_id}</span>
                <span>发布：{dateText(selected.published_at)}</span>
              </div>
              <textarea
                value={text}
                onChange={(event) => setText(event.target.value)}
                rows={2}
                className="w-full rounded-lg border border-white/10 bg-ink-950 px-3 py-2 text-xs text-slate-200 outline-none focus:border-accent/40"
              />
              <Button className="mt-2" onClick={() => void preview()} disabled={loading || !text.trim()}>
                {loading ? "生成中…" : "试听"}
              </Button>
              {audioURL && <audio controls src={audioURL} className="mt-3 h-8 max-w-full" />}
            </div>
          )}
        </Card>
      </div>
    </div>
  );
}

export default function VoiceWorkbenchPage() {
  const canManage = hasPermission("voice:manage");
  const canPreview = hasPermission("speech:use");
  const selectionSeq = useRef(0);
  const scopeEpoch = useRef(0);
  const selectedRef = useRef<string | null>(null);
  const uploadAbort = useRef<AbortController | null>(null);
  const previewURLRef = useRef<string | null>(null);

  const [tab, setTab] = useState<Tab>("material");
  const [scope, setScope] = useState<ScopeState>(EMPTY_SCOPE);
  const [profiles, setProfiles] = useState<VoiceProfile[]>([]);
  const [capabilities, setCapabilities] = useState<VoiceCapabilityResponse | null>(null);
  const [selectedID, setSelectedID] = useState<string | null>(null);
  const [detail, setDetail] = useState<VoiceProfileDetail | null>(null);
  const [jobs, setJobs] = useState<VoiceTrainingJob[]>([]);
  const [artifacts, setArtifacts] = useState<VoiceArtifact[]>([]);
  const [audit, setAudit] = useState<VoiceAuditEvent[]>([]);
  const [loading, setLoading] = useState(true);
  const [workspaceLoading, setWorkspaceLoading] = useState(false);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [noticeSeq, setNoticeSeq] = useState(0);

  const [profileName, setProfileName] = useState("");
  const [profileDescription, setProfileDescription] = useState("");
  const [referenceFile, setReferenceFile] = useState<File | null>(null);
  const [referenceDuration, setReferenceDuration] = useState(0);
  const [referenceAsset, setReferenceAsset] = useState<VoiceAsset | null>(null);
  const [datasetFiles, setDatasetFiles] = useState<File[]>([]);
  const [datasetAssets, setDatasetAssets] = useState<VoiceAsset[]>([]);
  const [transcript, setTranscript] = useState("");
  const [language, setLanguage] = useState("zh-CN");
  const [referenceSource, setReferenceSource] = useState("");
  const [authorizationStatus, setAuthorizationStatus] = useState("verified");
  const [authorizationSource, setAuthorizationSource] = useState("");
  const [authorizationExpires, setAuthorizationExpires] = useState("");
  const [uploadLabel, setUploadLabel] = useState("");
  const [uploadPercent, setUploadPercent] = useState(0);

  const [advanced, setAdvanced] = useState(false);
  const [flowPath, setFlowPath] = useState<FlowPath>("zero_shot");
  const [engine, setEngine] = useState("voxcpm2");
  const [parameters, setParameters] = useState<Record<string, unknown>>({});
  const [executor, setExecutor] = useState("local_gpu");
  const [confirmed, setConfirmed] = useState(false);
  const [lastVersion, setLastVersion] = useState<VoiceModelVersion | null>(null);

  const [selectedJob, setSelectedJob] = useState<VoiceTrainingJob | null>(null);
  const [trainingLog, setTrainingLog] = useState<VoiceTrainingLog | null>(null);
  const [checkingArtifact, setCheckingArtifact] = useState("");
  const [checkedSHA, setCheckedSHA] = useState<Record<string, string>>({});
  const [compareLeft, setCompareLeft] = useState("");
  const [compareRight, setCompareRight] = useState("");
  const [previewText, setPreviewText] = useState("这是一段使用可信共享声线生成的试听。");
  const [previewURL, setPreviewURL] = useState("");
  const [grantProduct, setGrantProduct] = useState("code_learning");
  const [grantPermissions, setGrantPermissions] = useState<string[]>(["preview", "inference"]);
  const [archiveReason, setArchiveReason] = useState("");

  const flash = (message: string) => {
    setNotice(message);
    setNoticeSeq((value) => value + 1);
  };

  const loadCatalog = useCallback(async () => {
    if (!canManage) {
      setLoading(false);
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const [profileResponse, capabilityResponse] = await Promise.all([
        listVoiceProfiles(),
        getVoiceCapabilities(),
      ]);
      setProfiles(profileResponse.profiles ?? []);
      setCapabilities(capabilityResponse);
    } catch (cause) {
      setError(errText(cause));
    } finally {
      setLoading(false);
    }
  }, [canManage]);

  const loadWorkspace = useCallback(async (profileID: string) => {
    const seq = ++selectionSeq.current;
    setWorkspaceLoading(true);
    setError(null);
    try {
      const [profileDetail, jobResponse, artifactResponse, auditResponse] = await Promise.all([
        getVoiceProfile(profileID),
        listVoiceTrainingJobs(profileID).catch(() => ({ training_jobs: [] })),
        listVoiceArtifacts(profileID).catch(() => ({ artifacts: [] })),
        listVoiceAudit(profileID).catch(() => ({ events: [] })),
      ]);
      if (seq !== selectionSeq.current || selectedRef.current !== profileID) return;
      setDetail(profileDetail);
      setJobs(jobResponse.training_jobs ?? []);
      setArtifacts(artifactResponse.artifacts ?? []);
      setAudit(auditResponse.events ?? []);
    } catch (cause) {
      if (seq === selectionSeq.current) setError(errText(cause));
    } finally {
      if (seq === selectionSeq.current) setWorkspaceLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadCatalog();
  }, [loadCatalog]);

  useEffect(() => {
    selectedRef.current = selectedID;
    selectionSeq.current += 1;
    setDetail(null);
    setJobs([]);
    setArtifacts([]);
    setAudit([]);
    setSelectedJob(null);
    setTrainingLog(null);
    setLastVersion(null);
    setCompareLeft("");
    setCompareRight("");
    setPreviewURL((current) => {
      if (current) URL.revokeObjectURL(current);
      return "";
    });
    if (selectedID) void loadWorkspace(selectedID);
  }, [selectedID, loadWorkspace]);

  useEffect(() => {
    if (!selectedID || !jobs.some((job) => isActiveTrainingStatus(job.status))) return;
    const timer = window.setInterval(() => {
      void loadWorkspace(selectedID);
    }, 5000);
    return () => window.clearInterval(timer);
  }, [selectedID, jobs, loadWorkspace]);

  useEffect(() => {
    if (!detail) return;
    setScope((current) => ({
      ...current,
      account_id: detail.profile.account_id ?? "",
      persona_id: detail.profile.persona_id ?? "",
      project_id: detail.profile.project_id ?? "",
      product_id: current.product_id || "code_learning",
    }));
    setAuthorizationStatus(detail.profile.authorization.status);
    setAuthorizationSource(detail.profile.authorization.source);
    setAuthorizationExpires(
      detail.profile.authorization.expires_at
        ? detail.profile.authorization.expires_at.slice(0, 10)
        : "",
    );
  }, [detail?.profile.voice_profile_id]);

  useEffect(
    () => () => {
      uploadAbort.current?.abort();
      if (previewURLRef.current) URL.revokeObjectURL(previewURLRef.current);
    },
    [],
  );

  const engines = capabilities?.engines ?? [];
  const visibleEngines = advanced ? engines : engines.filter((item) => item.primary);
  const selectedEngine =
    visibleEngines.find((item) => item.engine === engine) ??
    engines.find((item) => item.engine === engine) ??
    engines.find((item) => item.primary) ??
    null;
  const modeKey = flowPath === "zero_shot" ? "zero_shot" : "trained";
  const modeCapability = selectedEngine?.modes?.[modeKey] ?? null;
  const parameterSchema = modeCapability?.parameters ?? null;
  const parameterSchemaKey = parameterSchema ? JSON.stringify(parameterSchema) : "";

  useEffect(() => {
    if (!parameterSchema) {
      setParameters({});
      return;
    }
    setParameters(defaultVoiceParameters(parameterSchema));
    setConfirmed(false);
    setLastVersion(null);
  }, [selectedEngine?.engine, flowPath, parameterSchemaKey]);

  const invalidateConfirmation = () => {
    setConfirmed(false);
    setLastVersion(null);
    setPreviewURL((current) => {
      if (current) URL.revokeObjectURL(current);
      previewURLRef.current = null;
      return "";
    });
  };

  const updateScope = (key: keyof ScopeState, value: string) => {
    scopeEpoch.current += 1;
    setScope((current) => ({ ...current, [key]: value }));
    invalidateConfirmation();
  };

  const selectReference = async (file: File | null) => {
    setError(null);
    setReferenceAsset(null);
    setReferenceDuration(0);
    invalidateConfirmation();
    if (!file) {
      setReferenceFile(null);
      return;
    }
    const validation = validateVoiceFile(file);
    if (validation) {
      setError(validation);
      return;
    }
    try {
      const duration = await probeAudioDuration(file);
      if (duration < 0.5 || duration > 30) {
        setError("参考音时长必须在 0.5 到 30 秒之间");
        return;
      }
      setReferenceFile(file);
      setReferenceDuration(duration);
    } catch (cause) {
      setError(errText(cause));
    }
  };

  const addDatasetFiles = (files: FileList | File[]) => {
    const next: File[] = [];
    for (const file of Array.from(files)) {
      const validation = validateVoiceFile(file);
      if (validation) {
        setError(`${file.name}：${validation}`);
        continue;
      }
      next.push(file);
    }
    setDatasetFiles((current) => [...current, ...next].slice(0, 20));
    invalidateConfirmation();
  };

  const cancelUpload = () => {
    uploadAbort.current?.abort();
    uploadAbort.current = null;
    setBusy("");
    setUploadLabel("");
    setUploadPercent(0);
    setError("上传已取消，可修正后重试");
  };

  const uploadMaterials = async () => {
    if (!profileName.trim() || !referenceFile || !referenceSource.trim() || !authorizationSource.trim()) {
      setError("名称、参考音、素材来源和授权声明来源为必填项");
      return;
    }
    const controller = new AbortController();
    uploadAbort.current = controller;
    setBusy("upload");
    setError(null);
    setUploadPercent(0);
    try {
      let uploadedReference = referenceAsset;
      if (!uploadedReference) {
        setUploadLabel("上传主参考音");
        const response = await uploadVoiceAsset(
          referenceFile,
          controller.signal,
          setUploadPercent,
        );
        uploadedReference = response.asset;
        setReferenceAsset(response.asset);
      }
      const uploadedDataset = [...datasetAssets];
      for (let index = uploadedDataset.length; index < datasetFiles.length; index += 1) {
        if (controller.signal.aborted) throw new DOMException("aborted", "AbortError");
        setUploadLabel(`上传数据集 ${index + 1}/${datasetFiles.length}`);
        const response = await uploadVoiceAsset(
          datasetFiles[index],
          controller.signal,
          setUploadPercent,
        );
        uploadedDataset.push(response.asset);
        setDatasetAssets([...uploadedDataset]);
      }
      setUploadLabel("创建共享声线 Profile");
      const profile = await createVoiceProfile({
        name: profileName.trim(),
        description: profileDescription.trim(),
        account_id: scope.account_id.trim() || undefined,
        persona_id: scope.persona_id.trim() || undefined,
        project_id: scope.project_id.trim() || undefined,
        reference_asset_id: uploadedReference.asset_id,
        reference_source: referenceSource.trim(),
        authorization: {
          status: authorizationStatus,
          source: authorizationSource.trim(),
          expires_at: authorizationExpires
            ? new Date(`${authorizationExpires}T23:59:59`).toISOString()
            : undefined,
        },
      });
      setProfiles((current) => [profile, ...current.filter((item) => item.voice_profile_id !== profile.voice_profile_id)]);
      setSelectedID(profile.voice_profile_id);
      setProfileName("");
      setProfileDescription("");
      setReferenceFile(null);
      setReferenceAsset(null);
      setReferenceDuration(0);
      setDatasetFiles([]);
      setDatasetAssets([]);
      setTranscript("");
      setReferenceSource("");
      setAuthorizationSource("");
      setAuthorizationExpires("");
      flash("素材已上传并创建稳定声线 Profile");
    } catch (cause) {
      if (!(cause instanceof DOMException && cause.name === "AbortError")) {
        setError(errText(cause));
      }
    } finally {
      uploadAbort.current = null;
      setBusy("");
      setUploadLabel("");
      setUploadPercent(0);
    }
  };

  const saveAuthorization = async () => {
    if (!detail || !authorizationSource.trim()) {
      setError("授权声明来源不能为空");
      return;
    }
    setBusy("authorization");
    setError(null);
    try {
      const profile = await updateVoiceAuthorization(detail.profile.voice_profile_id, {
        status: authorizationStatus,
        source: authorizationSource.trim(),
        expires_at: authorizationExpires
          ? new Date(`${authorizationExpires}T23:59:59`).toISOString()
          : undefined,
      });
      setDetail((current) => (current ? { ...current, profile } : current));
      setProfiles((current) =>
        current.map((item) => (item.voice_profile_id === profile.voice_profile_id ? profile : item)),
      );
      invalidateConfirmation();
      flash("授权状态已更新并写入审计");
    } catch (cause) {
      setError(errText(cause));
    } finally {
      setBusy("");
    }
  };

  const submitConfiguration = async () => {
    if (!detail || !selectedEngine || !modeCapability) {
      setError("服务端能力清单尚未加载");
      return;
    }
    if (!modeCapability.available) {
      setError(`${selectedEngine.label} 当前不可用：${modeCapability.reason || "能力未就绪"}`);
      return;
    }
    if (!parameterSchema) return;
    const validation = validateVoiceParameters(parameterSchema, parameters);
    if (validation) {
      setError(validation);
      return;
    }
    if (!confirmed) {
      setError("请先核对参数摘要并勾选确认");
      return;
    }
    setBusy("configure");
    setError(null);
    try {
      if (flowPath === "zero_shot") {
        const version = await createVoiceVersion(detail.profile.voice_profile_id, {
          engine: selectedEngine.engine,
          mode: "zero_shot",
          status: "ready",
          metadata: {
            parameters,
            transcript: transcript.trim(),
            language: language.trim(),
            reference_asset_id: detail.profile.reference_asset_id,
          },
        });
        setLastVersion(version);
        await loadWorkspace(detail.profile.voice_profile_id);
        flash("零样本版本已创建，请人工确认后发布");
      } else {
        const job = await createVoiceTrainingJob(detail.profile.voice_profile_id, {
          engine: selectedEngine.engine,
          executor: executor.trim(),
          config: {
            ...parameters,
            reference_asset_id: detail.profile.reference_asset_id,
            dataset_asset_ids: datasetAssets.map((asset) => asset.asset_id),
            transcript: transcript.trim(),
            language: language.trim(),
          },
        });
        setSelectedJob(job);
        await loadWorkspace(detail.profile.voice_profile_id);
        flash("训练任务已提交；执行器缺失会在任务中心显示真实阻塞");
      }
    } catch (cause) {
      setError(errText(cause));
      if (flowPath === "training") {
        setTab("tasks");
        await loadWorkspace(detail.profile.voice_profile_id);
      }
    } finally {
      setBusy("");
    }
  };

  const openJob = async (job: VoiceTrainingJob) => {
    setSelectedJob(job);
    setTrainingLog(null);
    try {
      setTrainingLog(await getVoiceTrainingLog(job.training_job_id));
    } catch (cause) {
      setError(errText(cause));
    }
  };

  const cancelJob = async (job: VoiceTrainingJob) => {
    if (!window.confirm(`确认取消训练任务 ${job.training_job_id}？未知执行结果不会被自动重提。`)) {
      return;
    }
    setBusy(`cancel:${job.training_job_id}`);
    setError(null);
    try {
      await cancelVoiceTrainingJob(job.training_job_id);
      if (selectedID) await loadWorkspace(selectedID);
      flash("取消请求已提交，状态以执行器回报为准");
    } catch (cause) {
      setError(errText(cause));
    } finally {
      setBusy("");
    }
  };

  const retryJob = async (job: VoiceTrainingJob) => {
    if (job.status !== "failed" || !detail) return;
    if (!window.confirm("重试会创建新的训练任务，不会覆盖原任务。确认继续？")) return;
    setBusy(`retry:${job.training_job_id}`);
    setError(null);
    try {
      await createVoiceTrainingJob(detail.profile.voice_profile_id, {
        engine: job.engine,
        executor: job.executor,
        config: job.config ?? {},
      });
      await loadWorkspace(detail.profile.voice_profile_id);
      flash("已创建重试任务；原失败记录保持不变");
    } catch (cause) {
      setError(errText(cause));
    } finally {
      setBusy("");
    }
  };

  const createVersionFromJob = async (job: VoiceTrainingJob) => {
    if (!detail || job.status !== "succeeded") return;
    const artifactID = String(job.metrics?.artifact_asset_id || "").trim();
    if (!artifactID) {
      setError("任务成功但没有稳定 artifact_asset_id，不能生成模型版本");
      return;
    }
    setBusy(`version:${job.training_job_id}`);
    setError(null);
    try {
      const version = await createVoiceVersion(detail.profile.voice_profile_id, {
        engine: job.engine,
        mode: "trained",
        artifact_asset_id: artifactID,
        training_job_id: job.training_job_id,
        status: "ready",
        quality: job.metrics,
        metadata: { config: job.config ?? {} },
      });
      setLastVersion(version);
      setTab("release");
      await loadWorkspace(detail.profile.voice_profile_id);
      flash("训练产物已生成不可变模型版本，等待人工发布");
    } catch (cause) {
      setError(errText(cause));
    } finally {
      setBusy("");
    }
  };

  const downloadArtifact = async (artifact: VoiceArtifact) => {
    setError(null);
    try {
      const blob = await fetchVoiceAssetBlob(artifact.asset_id);
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = artifact.file_name || `${artifact.asset_id}.bin`;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (cause) {
      setError(errText(cause));
    }
  };

  const checkArtifact = async (artifact: VoiceArtifact) => {
    setCheckingArtifact(artifact.asset_id);
    setError(null);
    try {
      const blob = await fetchVoiceAssetBlob(artifact.asset_id);
      const digest = await sha256Blob(blob);
      setCheckedSHA((current) => ({ ...current, [artifact.asset_id]: digest }));
    } catch (cause) {
      setError(errText(cause));
    } finally {
      setCheckingArtifact("");
    }
  };

  const synthesizePreview = async (artifact?: VoiceArtifact) => {
    if (!detail || !previewText.trim()) {
      setError("请输入试听文本");
      return;
    }
    const published = (detail.versions ?? []).find(
      (version) =>
        version.status === "published" &&
        (!artifact || version.artifact_asset_id === artifact.asset_id),
    );
    if (!published) {
      setError("没有与当前产物关联的已发布版本，不能试听");
      return;
    }
    if (!scope.product_id.trim()) {
      setError("试听需要产品 ID，用于产品授权与审计");
      return;
    }
    setBusy("preview");
    setError(null);
    const requestScopeEpoch = scopeEpoch.current;
    const requestProfileID = detail.profile.voice_profile_id;
    try {
      const result = await previewVoice({
        text: previewText.trim(),
        voice_profile_id: detail.profile.voice_profile_id,
        voice_model_version_id: published.voice_model_version_id,
        product_id: scope.product_id.trim(),
        account_id: scope.account_id.trim() || detail.profile.account_id,
        persona_id: scope.persona_id.trim() || detail.profile.persona_id,
        project_id: scope.project_id.trim() || detail.profile.project_id,
        format: "wav",
        speed: Number(parameters.speed) || 1,
      });
      const blob = await fetchVoiceAssetBlob(result.asset_id);
      if (
        requestScopeEpoch !== scopeEpoch.current ||
        selectedRef.current !== requestProfileID
      ) {
        return;
      }
      if (previewURLRef.current) URL.revokeObjectURL(previewURLRef.current);
      const url = URL.createObjectURL(blob);
      previewURLRef.current = url;
      setPreviewURL(url);
      flash("试听音频已生成；请求已写入授权与审计链");
    } catch (cause) {
      if (requestScopeEpoch === scopeEpoch.current) setError(errText(cause));
    } finally {
      setBusy((current) => (current === "preview" ? "" : current));
    }
  };

  const publish = async (version: VoiceModelVersion) => {
    if (!detail) return;
    if (
      !window.confirm(
        `确认发布 v${version.version}？发布不可覆盖历史，旧发布版本会转为 retired。`,
      )
    ) {
      return;
    }
    setBusy(`publish:${version.voice_model_version_id}`);
    setError(null);
    try {
      await publishVoiceVersion(detail.profile.voice_profile_id, version.voice_model_version_id);
      await loadWorkspace(detail.profile.voice_profile_id);
      flash(`v${version.version} 已发布并写入审计`);
    } catch (cause) {
      setError(errText(cause));
    } finally {
      setBusy("");
    }
  };

  const rollback = async (version: VoiceModelVersion) => {
    if (!detail) return;
    if (!window.confirm(`以 v${version.version} 为基准追加一个新版本并发布？历史版本不会被覆盖。`)) {
      return;
    }
    setBusy(`rollback:${version.voice_model_version_id}`);
    setError(null);
    try {
      const next = await rollbackVoiceVersion(
        detail.profile.voice_profile_id,
        version.voice_model_version_id,
        "operator append-only rollback",
      );
      await loadWorkspace(detail.profile.voice_profile_id);
      flash(`已追加回滚版本 v${next.version}`);
    } catch (cause) {
      setError(errText(cause));
    } finally {
      setBusy("");
    }
  };

  const addGrant = async () => {
    if (!detail || !grantProduct.trim() || grantPermissions.length === 0) {
      setError("产品 ID 和至少一项权限不能为空");
      return;
    }
    setBusy("grant");
    setError(null);
    try {
      await createVoiceGrant(detail.profile.voice_profile_id, {
        product_id: grantProduct.trim(),
        account_id: scope.account_id.trim() || detail.profile.account_id,
        persona_id: scope.persona_id.trim() || detail.profile.persona_id,
        project_id: scope.project_id.trim() || detail.profile.project_id,
        permissions: grantPermissions,
      });
      await loadWorkspace(detail.profile.voice_profile_id);
      flash("产品授权已创建");
    } catch (cause) {
      setError(errText(cause));
    } finally {
      setBusy("");
    }
  };

  const revokeGrant = async (grantID: string) => {
    if (!detail) return;
    if (!window.confirm("撤销 grant 后对应产品的新推理会立即被拒绝。确认撤销？")) return;
    setBusy(`grant:${grantID}`);
    setError(null);
    try {
      await revokeVoiceGrant(detail.profile.voice_profile_id, grantID);
      await loadWorkspace(detail.profile.voice_profile_id);
      flash("产品 grant 已撤销并写入审计");
    } catch (cause) {
      setError(errText(cause));
    } finally {
      setBusy("");
    }
  };

  const archive = async () => {
    if (!detail) return;
    if (!window.confirm("归档会停止该声线的新推理，但保留 Profile、版本、产物、授权与审计。确认归档？")) {
      return;
    }
    setBusy("archive");
    setError(null);
    try {
      const response = await archiveVoiceProfile(
        detail.profile.voice_profile_id,
        archiveReason.trim() || "operator archive",
      );
      setArchiveReason("");
      await loadWorkspace(detail.profile.voice_profile_id);
      flash(`归档记录 ${response.archive.archive_id} 已写入`);
    } catch (cause) {
      setError(errText(cause));
    } finally {
      setBusy("");
    }
  };

  const restore = async () => {
    if (!detail) return;
    if (!window.confirm("恢复 Profile 后会重新校验授权与产品 grant；确认恢复？")) return;
    setBusy("restore");
    setError(null);
    try {
      await restoreVoiceProfile(detail.profile.voice_profile_id);
      await loadWorkspace(detail.profile.voice_profile_id);
      flash("Profile 已恢复，推理仍要求有效授权与产品 grant");
    } catch (cause) {
      setError(errText(cause));
    } finally {
      setBusy("");
    }
  };

  if (!canManage && canPreview) {
    return <AuthorizedVoiceAccess />;
  }

  if (!canManage) {
    return (
      <div>
        <PageHeader
          title="语音训练与产物"
          description="统一管理参考音、模型版本、训练任务、产物与产品授权"
        />
        <Card>
          <EmptyState
            title="无管理权限"
            hint="语音工作台需要 voice:manage。普通用户只能通过已授权产品消费已发布的声音，不能查看其他租户的管理元数据。"
          />
        </Card>
      </div>
    );
  }

  const leftVersion = detail?.versions?.find((item) => item.voice_model_version_id === compareLeft);
  const rightVersion = detail?.versions?.find((item) => item.voice_model_version_id === compareRight);
  const diff = leftVersion && rightVersion ? versionDiff(leftVersion, rightVersion) : [];
  const activeJobs = jobs.filter((job) => isActiveTrainingStatus(job.status)).length;

  return (
    <div>
      <PageHeader
        title="语音训练与产物"
        description="从稳定素材资产到零样本/训练、版本、产品授权与归档；页面只使用服务端能力 schema 和 VOICE_* 契约"
        actions={
          <Button
            variant="ghost"
            onClick={() => {
              void loadCatalog();
              if (selectedID) void loadWorkspace(selectedID);
            }}
            disabled={loading}
          >
            刷新
          </Button>
        }
      />

      {error && (
        <div role="alert" className="mb-3 rounded-lg border border-rose-500/20 bg-rose-500/5 p-3 text-xs text-rose-200">
          {error}
        </div>
      )}
      {notice && (
        <Toast
          message={notice}
          seq={noticeSeq}
          durationMs={3200}
          onClose={() => setNotice(null)}
        />
      )}

      <div className="mb-4 grid gap-2 lg:grid-cols-4">
        <ScopeInput
          label="账户作用域"
          value={scope.account_id}
          placeholder="account_id"
          onChange={(value) => updateScope("account_id", value)}
        />
        <ScopeInput
          label="人格作用域"
          value={scope.persona_id}
          placeholder="persona_id"
          onChange={(value) => updateScope("persona_id", value)}
        />
        <ScopeInput
          label="项目作用域"
          value={scope.project_id}
          placeholder="project_id"
          onChange={(value) => updateScope("project_id", value)}
        />
        <ScopeInput
          label="产品 ID"
          value={scope.product_id}
          placeholder="code_learning"
          onChange={(value) => updateScope("product_id", value)}
        />
      </div>

      {loading ? (
        <Card>
          <div className="flex items-center gap-2 text-xs text-slate-500">
            <Spinner /> 正在读取语音目录与能力清单
          </div>
        </Card>
      ) : (
        <div className="grid gap-4 xl:grid-cols-[280px,minmax(0,1fr)]">
          <Card title={`声线 Profile · ${profiles.length}`} className="self-start">
            <div className="space-y-2">
              {profiles.length === 0 ? (
                <EmptyState title="还没有可管理声线" hint="先在右侧上传一份已授权的参考音。" />
              ) : (
                profiles.map((profile) => {
                  const selected = selectedID === profile.voice_profile_id;
                  return (
                    <button
                      key={profile.voice_profile_id}
                      type="button"
                      onClick={() => setSelectedID(profile.voice_profile_id)}
                      className={`w-full rounded-xl border p-3 text-left transition ${
                        selected
                          ? "border-accent/40 bg-accent/5"
                          : "border-white/5 bg-white/[0.02] hover:border-white/15"
                      }`}
                    >
                      <div className="flex items-center gap-2">
                        <span className="min-w-0 flex-1 truncate text-xs font-medium text-slate-200">
                          {profile.name}
                        </span>
                        <span className={`rounded-full border px-1.5 py-0.5 text-[9px] ${stateTone(profile.state)}`}>
                          {profile.state}
                        </span>
                      </div>
                      <p className="mt-1 truncate text-[10px] text-slate-500">
                        {profile.account_id || "tenant"} · {profile.persona_id || "persona-free"}
                      </p>
                      <p className="mt-1 truncate font-mono text-[9px] text-slate-600">
                        {profile.voice_profile_id}
                      </p>
                    </button>
                  );
                })
              )}
            </div>
          </Card>

          <div className="min-w-0">
            <div className="mb-3 flex flex-wrap items-center gap-1">
              {TAB_LABELS.map((item) => (
                <button
                  key={item.key}
                  type="button"
                  onClick={() => setTab(item.key)}
                  className={`rounded-lg px-3 py-1.5 text-xs transition ${
                    tab === item.key
                      ? "bg-accent/15 text-accent"
                      : "text-slate-400 hover:bg-white/5 hover:text-slate-200"
                  }`}
                >
                  {item.label}
                  {item.key === "tasks" && activeJobs > 0 ? ` · ${activeJobs}` : ""}
                </button>
              ))}
              {workspaceLoading && <Spinner className="ml-2 h-3 w-3" />}
            </div>

            {tab === "material" && (
              <div className="space-y-4">
                <Card title="上传素材并创建 Profile">
                  <div className="grid gap-4 lg:grid-cols-2">
                    <label className="text-[10px] text-slate-500">
                      Profile 名称
                      <input
                        value={profileName}
                        onChange={(event) => setProfileName(event.target.value)}
                        placeholder="例如：产品旁白 · 女声"
                        className="mt-1 w-full rounded-lg border border-white/10 bg-ink-950 px-3 py-2 text-xs text-slate-200 outline-none focus:border-accent/40"
                      />
                    </label>
                    <label className="text-[10px] text-slate-500">
                      描述
                      <input
                        value={profileDescription}
                        onChange={(event) => setProfileDescription(event.target.value)}
                        placeholder="用途、音色特点"
                        className="mt-1 w-full rounded-lg border border-white/10 bg-ink-950 px-3 py-2 text-xs text-slate-200 outline-none focus:border-accent/40"
                      />
                    </label>
                  </div>

                  <div
                    onDragOver={(event) => event.preventDefault()}
                    onDrop={(event: DragEvent<HTMLDivElement>) => {
                      event.preventDefault();
                      void selectReference(event.dataTransfer.files?.[0] ?? null);
                    }}
                    className="mt-4 rounded-xl border border-dashed border-white/15 bg-black/10 p-5 text-center"
                  >
                    <p className="text-xs text-slate-300">
                      {referenceFile ? referenceFile.name : "拖拽主参考音到这里，或选择文件"}
                    </p>
                    <p className="mt-1 text-[10px] text-slate-500">
                      WAV / MP3 / M4A / OGG / FLAC / WebM · 最大 50 MiB · 0.5–30 秒
                    </p>
                    {referenceDuration > 0 && (
                      <p className="mt-1 text-[10px] text-emerald-300">
                        已读取时长 {referenceDuration.toFixed(2)} 秒
                      </p>
                    )}
                    <label className="mt-3 inline-flex cursor-pointer rounded-lg border border-white/10 px-3 py-1.5 text-[11px] text-slate-200 hover:border-accent/40">
                      选择主参考音
                      <input
                        type="file"
                        accept=".wav,.mp3,.m4a,.ogg,.flac,.webm,audio/*"
                        className="sr-only"
                        onChange={(event: ChangeEvent<HTMLInputElement>) => {
                          void selectReference(event.target.files?.[0] ?? null);
                          event.currentTarget.value = "";
                        }}
                      />
                    </label>
                  </div>

                  {referenceAsset && (
                    <div className="mt-3 rounded-lg border border-emerald-500/20 bg-emerald-500/5 p-3 text-[10px] text-emerald-200">
                      稳定资产：<span className="break-all font-mono">{referenceAsset.asset_id}</span>
                      <br />SHA-256：<span className="break-all font-mono">{referenceAsset.sha256}</span>
                      <br />元数据：{formatBytes(referenceAsset.size_bytes)} · {formatDuration(referenceDuration * 1000)}
                    </div>
                  )}

                  <div className="mt-4 grid gap-3 sm:grid-cols-2">
                    <label className="text-[10px] text-slate-500">
                      逐字稿
                      <textarea
                        value={transcript}
                        onChange={(event) => {
                          setTranscript(event.target.value);
                          invalidateConfirmation();
                        }}
                        rows={2}
                        placeholder="与参考音逐字对应"
                        className="mt-1 w-full rounded-lg border border-white/10 bg-ink-950 px-3 py-2 text-xs text-slate-200 outline-none focus:border-accent/40"
                      />
                    </label>
                    <label className="text-[10px] text-slate-500">
                      语言
                      <input
                        value={language}
                        onChange={(event) => setLanguage(event.target.value)}
                        className="mt-1 w-full rounded-lg border border-white/10 bg-ink-950 px-3 py-2 text-xs text-slate-200 outline-none focus:border-accent/40"
                      />
                    </label>
                    <label className="text-[10px] text-slate-500">
                      素材来源
                      <input
                        value={referenceSource}
                        onChange={(event) => setReferenceSource(event.target.value)}
                        placeholder="录制批次、合同或内部编号"
                        className="mt-1 w-full rounded-lg border border-white/10 bg-ink-950 px-3 py-2 text-xs text-slate-200 outline-none focus:border-accent/40"
                      />
                    </label>
                    <label className="text-[10px] text-slate-500">
                      授权状态
                      <select
                        value={authorizationStatus}
                        onChange={(event) => setAuthorizationStatus(event.target.value)}
                        className="mt-1 w-full rounded-lg border border-white/10 bg-ink-950 px-3 py-2 text-xs text-slate-200 outline-none focus:border-accent/40"
                      >
                        <option value="verified">已核验 verified</option>
                        <option value="documented">已记录 documented</option>
                        <option value="revoked">已撤销 revoked</option>
                      </select>
                    </label>
                    <label className="text-[10px] text-slate-500">
                      授权声明来源
                      <input
                        value={authorizationSource}
                        onChange={(event) => setAuthorizationSource(event.target.value)}
                        placeholder="授权书编号 / 发布声明"
                        className="mt-1 w-full rounded-lg border border-white/10 bg-ink-950 px-3 py-2 text-xs text-slate-200 outline-none focus:border-accent/40"
                      />
                    </label>
                    <label className="text-[10px] text-slate-500">
                      授权到期日
                      <input
                        type="date"
                        value={authorizationExpires}
                        onChange={(event) => setAuthorizationExpires(event.target.value)}
                        className="mt-1 w-full rounded-lg border border-white/10 bg-ink-950 px-3 py-2 text-xs text-slate-200 outline-none focus:border-accent/40"
                      />
                    </label>
                  </div>

                  <div className="mt-4 rounded-lg border border-white/5 p-3">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-[10px] text-slate-500">可选训练样本清单</span>
                      <label className="cursor-pointer rounded border border-white/10 px-2 py-1 text-[10px] text-slate-300">
                        添加文件
                        <input
                          type="file"
                          multiple
                          accept=".wav,.mp3,.m4a,.ogg,.flac,.webm,audio/*"
                          className="sr-only"
                          onChange={(event) => {
                            if (event.target.files) addDatasetFiles(event.target.files);
                            event.currentTarget.value = "";
                          }}
                        />
                      </label>
                      {datasetFiles.length > 0 && (
                        <button
                          type="button"
                          className="text-[10px] text-rose-300"
                          onClick={() => {
                            setDatasetFiles([]);
                            setDatasetAssets([]);
                          }}
                        >
                          清空
                        </button>
                      )}
                    </div>
                    {datasetFiles.length === 0 ? (
                      <p className="mt-2 text-[10px] text-slate-600">
                        零样本克隆可只用主参考音；训练任务可附带最多 20 个同说话人样本。
                      </p>
                    ) : (
                      <ul className="mt-2 space-y-1 text-[10px] text-slate-400">
                        {datasetFiles.map((file, index) => (
                          <li key={`${file.name}:${file.size}`} className="flex gap-2">
                            <span className="min-w-0 flex-1 truncate">{index + 1}. {file.name}</span>
                            <span>{formatBytes(file.size)}</span>
                            <span>{datasetAssets[index]?.asset_id ? "已上传" : "待上传"}</span>
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>

                  {busy === "upload" && (
                    <div className="mt-3 rounded-lg border border-white/5 bg-white/[0.02] p-3">
                      <div className="mb-1 flex items-center gap-2 text-[10px] text-slate-400">
                        <Spinner className="h-3 w-3" /> {uploadLabel || "处理中"} · {uploadPercent}%
                      </div>
                      <ProgressBar value={uploadPercent} />
                    </div>
                  )}

                  <div className="mt-4 flex flex-wrap gap-2">
                    <Button onClick={() => void uploadMaterials()} disabled={busy === "upload"}>
                      {referenceAsset ? "重试创建 Profile" : "上传并创建 Profile"}
                    </Button>
                    {busy === "upload" && (
                      <Button variant="danger" onClick={cancelUpload}>
                        取消上传
                      </Button>
                    )}
                  </div>
                </Card>

                {detail && (
                  <>
                    <Card title="已选 Profile 的稳定素材">
                      <div className="grid gap-2 text-[10px] text-slate-400 sm:grid-cols-2">
                        <span>Profile：{detail.profile.voice_profile_id}</span>
                        <span>状态：{detail.profile.state}</span>
                        <span className="break-all">参考音资产：{detail.profile.reference_asset_id}</span>
                        <span>时长：{formatDuration(detail.profile.reference_duration_ms ?? 0)}</span>
                        <span>类型：{detail.profile.reference_content_type}</span>
                        <span>来源：{detail.profile.reference_source}</span>
                        <span className="break-all sm:col-span-2">
                          SHA-256：{detail.profile.reference_sha256}
                        </span>
                      </div>
                    </Card>
                    <Card title="授权声明与撤销">
                      <div className="grid gap-3 sm:grid-cols-3">
                        <label className="text-[10px] text-slate-500">
                          状态
                          <select
                            value={authorizationStatus}
                            onChange={(event) => setAuthorizationStatus(event.target.value)}
                            className="mt-1 w-full rounded-lg border border-white/10 bg-ink-950 px-3 py-2 text-xs text-slate-200 outline-none focus:border-accent/40"
                          >
                            <option value="verified">已核验</option>
                            <option value="documented">已记录</option>
                            <option value="revoked">撤销</option>
                          </select>
                        </label>
                        <label className="text-[10px] text-slate-500">
                          声明来源
                          <input
                            value={authorizationSource}
                            onChange={(event) => setAuthorizationSource(event.target.value)}
                            className="mt-1 w-full rounded-lg border border-white/10 bg-ink-950 px-3 py-2 text-xs text-slate-200 outline-none focus:border-accent/40"
                          />
                        </label>
                        <label className="text-[10px] text-slate-500">
                          到期日
                          <input
                            type="date"
                            value={authorizationExpires}
                            onChange={(event) => setAuthorizationExpires(event.target.value)}
                            className="mt-1 w-full rounded-lg border border-white/10 bg-ink-950 px-3 py-2 text-xs text-slate-200 outline-none focus:border-accent/40"
                          />
                        </label>
                      </div>
                      <p className="mt-2 text-[10px] text-slate-500">
                        当前：{detail.profile.authorization.status} · {detail.profile.authorization.source}
                        {detail.profile.authorization.expires_at
                          ? ` · 到期 ${dateText(detail.profile.authorization.expires_at)}`
                          : ""}
                      </p>
                      <Button
                        variant="ghost"
                        className="mt-3"
                        disabled={busy === "authorization"}
                        onClick={() => void saveAuthorization()}
                      >
                        更新授权
                      </Button>
                    </Card>
                  </>
                )}
              </div>
            )}

            {tab === "configure" && (
              <div className="space-y-4">
                {!detail ? (
                  <Card>
                    <EmptyState title="先选择一个 Profile" hint="配置会绑定稳定 Profile、参考音与作用域。" />
                  </Card>
                ) : (
                  <>
                    <Card title="选择主流程">
                      <div className="grid gap-3 md:grid-cols-2">
                        <button
                          type="button"
                          onClick={() => {
                            setFlowPath("zero_shot");
                            invalidateConfirmation();
                          }}
                          className={`rounded-xl border p-4 text-left ${
                            flowPath === "zero_shot"
                              ? "border-accent/40 bg-accent/5"
                              : "border-white/5 bg-white/[0.02]"
                          }`}
                        >
                          <p className="text-sm font-medium text-slate-200">零样本声线克隆</p>
                          <p className="mt-1 text-[10px] leading-relaxed text-slate-500">
                            直接使用稳定参考音创建可试听版本，不创建训练任务。
                          </p>
                        </button>
                        <button
                          type="button"
                          onClick={() => {
                            setFlowPath("training");
                            invalidateConfirmation();
                          }}
                          className={`rounded-xl border p-4 text-left ${
                            flowPath === "training"
                              ? "border-accent/40 bg-accent/5"
                              : "border-white/5 bg-white/[0.02]"
                          }`}
                        >
                          <p className="text-sm font-medium text-slate-200">训练任务</p>
                          <p className="mt-1 text-[10px] leading-relaxed text-slate-500">
                            创建排队/运行任务，成功产物再生成不可变版本。
                          </p>
                        </button>
                      </div>
                    </Card>

                    <Card
                      title="框架与服务端参数"
                      action={
                        <label className="flex items-center gap-1.5 text-[10px] text-slate-400">
                          <input
                            type="checkbox"
                            checked={advanced}
                            onChange={(event) => {
                              setAdvanced(event.target.checked);
                              invalidateConfirmation();
                            }}
                            className="accent-[color:var(--accent)]"
                          />
                          高级 / 兼容模式
                        </label>
                      }
                    >
                      <div className="grid gap-3 sm:grid-cols-2">
                        {visibleEngines.map((item) => {
                          const mode = item.modes?.[modeKey];
                          return (
                            <button
                              key={item.engine}
                              type="button"
                              onClick={() => {
                                setEngine(item.engine);
                                invalidateConfirmation();
                              }}
                              className={`rounded-xl border p-3 text-left ${
                                selectedEngine?.engine === item.engine
                                  ? "border-accent/40 bg-accent/5"
                                  : "border-white/5 bg-white/[0.02]"
                              }`}
                            >
                              <div className="flex flex-wrap items-center gap-2">
                                <span className="text-xs font-medium text-slate-200">{item.label}</span>
                                {item.primary && <Tag>默认</Tag>}
                                {item.advanced && <Tag>兼容</Tag>}
                                <span
                                  className={`ml-auto rounded-full border px-1.5 py-0.5 text-[9px] ${
                                    mode?.available
                                      ? "border-emerald-500/20 bg-emerald-500/10 text-emerald-300"
                                      : "border-amber-500/20 bg-amber-500/10 text-amber-300"
                                  }`}
                                >
                                  {mode?.available ? "可用" : "不可用"}
                                </span>
                              </div>
                              <p className="mt-1 text-[10px] text-slate-500">
                                {item.device || "设备未报告"}
                              </p>
                              {!mode?.available && mode?.reason && (
                                <p className="mt-1 text-[10px] text-amber-300">{mode.reason}</p>
                              )}
                            </button>
                          );
                        })}
                      </div>

                      {modeCapability && parameterSchema && (
                        <div className="mt-4 border-t border-white/5 pt-4">
                          <VoiceParameterForm
                            schema={parameterSchema}
                            values={parameters}
                            onChange={(next) => {
                              setParameters(next);
                              invalidateConfirmation();
                            }}
                          />
                        </div>
                      )}
                      {flowPath === "training" && (
                        <label className="mt-4 block text-[10px] text-slate-500">
                          执行器
                          <input
                            value={executor}
                            onChange={(event) => {
                              setExecutor(event.target.value);
                              invalidateConfirmation();
                            }}
                            placeholder="local_gpu"
                            className="mt-1 w-full rounded-lg border border-white/10 bg-ink-950 px-3 py-2 text-xs text-slate-200 outline-none focus:border-accent/40"
                          />
                        </label>
                      )}
                    </Card>

                    <Card title="确认提交">
                      <p className="text-[10px] text-slate-500">
                        Profile、作用域、框架、参数或素材变化都会使旧确认失效。
                      </p>
                      <pre className="mt-2 max-h-56 overflow-auto rounded-lg bg-ink-950 p-3 text-[10px] text-slate-400">
{JSON.stringify(
  {
    profile_id: detail.profile.voice_profile_id,
    path: flowPath,
    engine: selectedEngine?.engine,
    mode: modeKey,
    scope,
    reference_asset_id: detail.profile.reference_asset_id,
    dataset_asset_ids: datasetAssets.map((asset) => asset.asset_id),
    parameters,
    executor: flowPath === "training" ? executor : undefined,
  },
  null,
  2,
)}
                      </pre>
                      <label className="mt-3 flex items-start gap-2 text-[10px] text-slate-400">
                        <input
                          type="checkbox"
                          checked={confirmed}
                          onChange={(event) => setConfirmed(event.target.checked)}
                          className="mt-0.5 accent-[color:var(--accent)]"
                        />
                        我已核对素材授权、作用域、框架、参数与路径，提交后会创建新的版本或训练任务。
                      </label>
                      <div className="mt-3 flex flex-wrap gap-2">
                        <Button
                          disabled={busy === "configure" || !modeCapability?.available}
                          onClick={() => void submitConfiguration()}
                        >
                          {flowPath === "zero_shot" ? "创建零样本版本" : "创建训练任务"}
                        </Button>
                        {lastVersion && (
                          <Tag>已创建 v{lastVersion.version} · {lastVersion.status}</Tag>
                        )}
                      </div>
                    </Card>
                  </>
                )}
              </div>
            )}

            {tab === "tasks" && (
              <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr),380px]">
                <Card title={`任务中心 · ${jobs.length}`}>
                  {!detail ? (
                    <EmptyState title="先选择一个 Profile" />
                  ) : jobs.length === 0 ? (
                    <EmptyState title="暂无训练任务" hint="零样本路径不会创建训练任务。" />
                  ) : (
                    <div className="space-y-2">
                      {jobs.map((job) => (
                        <JobStatus key={job.training_job_id} job={job} onOpen={() => void openJob(job)} />
                      ))}
                    </div>
                  )}
                </Card>
                <Card title="真实状态与时间线">
                  {!selectedJob ? (
                    <EmptyState title="选择一个任务" hint="查看日志摘要、错误码、执行器、资源和可恢复动作。" />
                  ) : (
                    <div className="space-y-3 text-[10px] text-slate-400">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className={`rounded-full border px-2 py-0.5 ${stateTone(selectedJob.status)}`}>
                          {selectedJob.status}
                        </span>
                        <Tag>{selectedJob.executor}</Tag>
                        <Tag>{selectedJob.engine}</Tag>
                      </div>
                      <p className="break-all font-mono text-slate-600">{selectedJob.training_job_id}</p>
                      {selectedJob.error_code && (
                        <div className="rounded-lg border border-rose-500/20 bg-rose-500/5 p-2 text-rose-300">
                          <p className="font-mono">{selectedJob.error_code}</p>
                          {selectedJob.error && <p className="mt-1">{selectedJob.error}</p>}
                        </div>
                      )}
                      <div>
                        {jobTimeline(selectedJob).map((step) => (
                          <div key={step.label} className="flex gap-2 border-l border-white/10 pb-2 pl-3 last:pb-0">
                            <span className="-ml-[17px] mt-1 h-2 w-2 rounded-full bg-accent" />
                            <span className="min-w-0 flex-1">{step.label}</span>
                            <span className="text-slate-600">{dateText(step.at)}</span>
                          </div>
                        ))}
                      </div>
                      <details open>
                        <summary className="cursor-pointer text-slate-300">日志摘要</summary>
                        <pre className="mt-2 max-h-48 overflow-auto rounded-lg bg-ink-950 p-2 text-[9px]">
{trainingLog?.summary || `${selectedJob.status} · ${selectedJob.progress}%`}
{trainingLog?.events?.length
  ? `\n${trainingLog.events.map((event) => `${dateText(event.created_at)}  ${event.action}  ${event.decision}`).join("\n")}`
  : ""}
                        </pre>
                      </details>
                      <details>
                        <summary className="cursor-pointer text-slate-300">配置与资源</summary>
                        <pre className="mt-2 max-h-48 overflow-auto rounded-lg bg-ink-950 p-2 text-[9px]">
{JSON.stringify(
  {
    config: selectedJob.config,
    metrics: selectedJob.metrics,
    executor: selectedJob.executor,
    started_at: selectedJob.started_at,
    finished_at: selectedJob.finished_at,
  },
  null,
  2,
)}
                        </pre>
                      </details>
                      <div className="flex flex-wrap gap-2">
                        {isActiveTrainingStatus(selectedJob.status) && (
                          <Button
                            variant="danger"
                            className="px-2.5 py-1 text-[10px]"
                            disabled={busy === `cancel:${selectedJob.training_job_id}`}
                            onClick={() => void cancelJob(selectedJob)}
                          >
                            取消任务
                          </Button>
                        )}
                        {selectedJob.status === "failed" && (
                          <Button
                            variant="ghost"
                            className="px-2.5 py-1 text-[10px]"
                            disabled={busy === `retry:${selectedJob.training_job_id}`}
                            onClick={() => void retryJob(selectedJob)}
                          >
                            安全重试
                          </Button>
                        )}
                        {selectedJob.status === "succeeded" && (
                          <Button
                            className="px-2.5 py-1 text-[10px]"
                            disabled={busy === `version:${selectedJob.training_job_id}`}
                            onClick={() => void createVersionFromJob(selectedJob)}
                          >
                            从产物生成版本
                          </Button>
                        )}
                      </div>
                    </div>
                  )}
                </Card>
              </div>
            )}

            {tab === "artifacts" && (
              <div className="space-y-4">
                <Card title={`产物列表 · ${artifacts.length}`}>
                  {!detail ? (
                    <EmptyState title="先选择一个 Profile" />
                  ) : artifacts.length === 0 ? (
                    <EmptyState title="暂无模型产物" hint="零样本版本不生成模型文件；训练成功后产物会记录稳定 asset_id。" />
                  ) : (
                    <div className="grid gap-3 lg:grid-cols-2">
                      {artifacts.map((artifact) => {
                        const hasVersion = detail.versions.some(
                          (version) =>
                            version.status === "published" &&
                            version.artifact_asset_id === artifact.asset_id,
                        );
                        return (
                          <ArtifactCard
                            key={artifact.asset_id}
                            artifact={artifact}
                            checkedSHA={checkedSHA[artifact.asset_id]}
                            checking={checkingArtifact === artifact.asset_id}
                            onDownload={() => void downloadArtifact(artifact)}
                            onCheck={() => void checkArtifact(artifact)}
                            onPreview={hasVersion ? () => void synthesizePreview(artifact) : undefined}
                          />
                        );
                      })}
                    </div>
                  )}
                </Card>
                <Card title="试听与证据">
                  <textarea
                    value={previewText}
                    onChange={(event) => setPreviewText(event.target.value)}
                    rows={2}
                    className="w-full rounded-lg border border-white/10 bg-ink-950 px-3 py-2 text-xs text-slate-200 outline-none focus:border-accent/40"
                  />
                  <div className="mt-2 flex flex-wrap gap-2">
                    <Button
                      variant="ghost"
                      disabled={busy === "preview" || !detail}
                      onClick={() => void synthesizePreview()}
                    >
                      {busy === "preview" ? "生成中…" : "用当前发布版本试听"}
                    </Button>
                    {previewURL && <audio controls src={previewURL} className="h-8 max-w-full" />}
                  </div>
                  <p className="mt-2 text-[10px] text-slate-500">
                    试听请求使用当前产品 ID、Profile、版本和作用域，并按 preview grant 校验；不会回退默认音色。
                  </p>
                </Card>
              </div>
            )}

            {tab === "release" && (
              <div className="space-y-4">
                {!detail ? (
                  <Card>
                    <EmptyState title="先选择一个 Profile" />
                  </Card>
                ) : (
                  <>
                    <Card title={`版本 · ${detail.versions.length}`}>
                      {detail.versions.length === 0 ? (
                        <EmptyState title="暂无模型版本" hint="先在参数配置中创建零样本版本或训练产物版本。" />
                      ) : (
                        <div className="space-y-2">
                          {detail.versions.map((version) => (
                            <div key={version.voice_model_version_id} className="rounded-xl border border-white/5 bg-white/[0.02] p-3">
                              <div className="flex flex-wrap items-center gap-2">
                                <span className="text-xs font-medium text-slate-200">v{version.version}</span>
                                <span className={`rounded-full border px-2 py-0.5 text-[9px] ${stateTone(version.status)}`}>
                                  {version.status}
                                </span>
                                <Tag>{version.engine}</Tag>
                                <Tag>{version.mode}</Tag>
                                <span className="ml-auto text-[10px] text-slate-500">{dateText(version.created_at)}</span>
                              </div>
                              <div className="mt-2 grid gap-1 text-[10px] text-slate-500 sm:grid-cols-2">
                                <span className="break-all">版本 ID：{version.voice_model_version_id}</span>
                                <span className="break-all">产物：{version.artifact_asset_id || "参考音直接推理"}</span>
                                <span className="break-all">训练：{version.training_job_id || "-"}</span>
                                <span>发布：{dateText(version.published_at)}</span>
                              </div>
                              <details className="mt-2">
                                <summary className="cursor-pointer text-[10px] text-slate-500">质量与元数据</summary>
                                <pre className="mt-1 max-h-40 overflow-auto rounded bg-ink-950 p-2 text-[9px] text-slate-400">
{JSON.stringify({ quality: version.quality, metadata: version.metadata }, null, 2)}
                                </pre>
                              </details>
                              <div className="mt-2 flex flex-wrap gap-2">
                                {version.status === "ready" && (
                                  <Button
                                    className="px-2.5 py-1 text-[10px]"
                                    disabled={busy === `publish:${version.voice_model_version_id}`}
                                    onClick={() => void publish(version)}
                                  >
                                    人工确认并发布
                                  </Button>
                                )}
                                {(version.status === "published" || version.status === "retired") && (
                                  <Button
                                    variant="ghost"
                                    className="px-2.5 py-1 text-[10px]"
                                    disabled={busy === `rollback:${version.voice_model_version_id}`}
                                    onClick={() => void rollback(version)}
                                  >
                                    追加回滚
                                  </Button>
                                )}
                              </div>
                            </div>
                          ))}
                        </div>
                      )}
                    </Card>

                    {detail.versions.length >= 2 && (
                      <Card title="版本对比">
                        <div className="grid gap-2 sm:grid-cols-2">
                          <select
                            value={compareLeft}
                            onChange={(event) => setCompareLeft(event.target.value)}
                            className="rounded-lg border border-white/10 bg-ink-950 px-3 py-2 text-xs text-slate-200"
                          >
                            <option value="">左侧版本</option>
                            {detail.versions.map((version) => (
                              <option key={version.voice_model_version_id} value={version.voice_model_version_id}>
                                v{version.version} · {version.status} · {version.engine}
                              </option>
                            ))}
                          </select>
                          <select
                            value={compareRight}
                            onChange={(event) => setCompareRight(event.target.value)}
                            className="rounded-lg border border-white/10 bg-ink-950 px-3 py-2 text-xs text-slate-200"
                          >
                            <option value="">右侧版本</option>
                            {detail.versions.map((version) => (
                              <option key={version.voice_model_version_id} value={version.voice_model_version_id}>
                                v{version.version} · {version.status} · {version.engine}
                              </option>
                            ))}
                          </select>
                        </div>
                        {leftVersion && rightVersion && (
                          <div className="mt-3 overflow-x-auto">
                            <table className="w-full text-left text-[10px]">
                              <thead className="text-slate-500">
                                <tr>
                                  <th className="py-1 pr-3">字段</th>
                                  <th className="py-1 pr-3">左侧</th>
                                  <th className="py-1">右侧</th>
                                </tr>
                              </thead>
                              <tbody>
                                {diff.map((row) => (
                                  <tr key={row.field} className="border-t border-white/5 text-slate-400">
                                    <td className="py-1.5 pr-3 font-medium">{row.field}</td>
                                    <td className="max-w-64 break-all py-1.5 pr-3">{row.left}</td>
                                    <td className="max-w-64 break-all py-1.5">{row.right}</td>
                                  </tr>
                                ))}
                              </tbody>
                            </table>
                            {diff.length === 0 && <p className="mt-2 text-[10px] text-slate-500">两个版本的可见字段一致。</p>}
                          </div>
                        )}
                      </Card>
                    )}

                    <Card title={`产品 Grant · ${detail.grants.length}`}>
                      <div className="grid gap-2 lg:grid-cols-[1fr,2fr,auto]">
                        <input
                          value={grantProduct}
                          onChange={(event) => setGrantProduct(event.target.value)}
                          placeholder="product_id"
                          className="rounded-lg border border-white/10 bg-ink-950 px-3 py-2 text-xs text-slate-200 outline-none focus:border-accent/40"
                        />
                        <div className="flex flex-wrap items-center gap-3 text-[10px] text-slate-400">
                          {["preview", "inference", "train"].map((permission) => (
                            <label key={permission} className="flex items-center gap-1">
                              <input
                                type="checkbox"
                                checked={grantPermissions.includes(permission)}
                                onChange={(event) =>
                                  setGrantPermissions((current) =>
                                    event.target.checked
                                      ? [...new Set([...current, permission])]
                                      : current.filter((item) => item !== permission),
                                  )
                                }
                                className="accent-[color:var(--accent)]"
                              />
                              {permission}
                            </label>
                          ))}
                        </div>
                        <Button variant="ghost" disabled={busy === "grant"} onClick={() => void addGrant()}>
                          添加授权
                        </Button>
                      </div>
                      <div className="mt-3 space-y-1.5">
                        {detail.grants.length === 0 ? (
                          <p className="text-[10px] text-slate-500">尚无产品 grant，推理会明确返回 VOICE_PRODUCT_FORBIDDEN。</p>
                        ) : (
                          detail.grants.map((grant) => (
                            <div key={grant.grant_id} className="rounded-lg border border-white/5 bg-white/[0.02] px-3 py-2 text-[10px] text-slate-400">
                              <div className="flex flex-wrap items-center gap-2">
                                <span className="text-slate-200">{grant.product_id}</span>
                                <Tag>{grant.permissions.join(" + ")}</Tag>
                                {grant.scope.persona_id && <Tag>persona {grant.scope.persona_id}</Tag>}
                                <span className="ml-auto text-slate-600">{dateText(grant.created_at)}</span>
                                <button
                                  type="button"
                                  disabled={busy === `grant:${grant.grant_id}`}
                                  onClick={() => void revokeGrant(grant.grant_id)}
                                  className="text-rose-300 hover:underline disabled:opacity-40"
                                >
                                  撤销
                                </button>
                              </div>
                            </div>
                          ))
                        )}
                      </div>
                    </Card>

                    <Card title="归档与恢复">
                      <div className="rounded-lg border border-white/5 bg-white/[0.02] p-3 text-[10px] leading-relaxed text-slate-500">
                        归档会保留参考音、授权、版本、产物、grant、训练任务和审计关系；默认不删除任何资产。
                        恢复后仍重新执行授权、作用域、版本发布与 grant 校验。
                      </div>
                      {detail.profile.state === "active" ? (
                        <div className="mt-3 flex flex-wrap gap-2">
                          <input
                            value={archiveReason}
                            onChange={(event) => setArchiveReason(event.target.value)}
                            placeholder="归档原因"
                            className="min-w-0 flex-1 rounded-lg border border-white/10 bg-ink-950 px-3 py-2 text-xs text-slate-200 outline-none focus:border-accent/40"
                          />
                          <Button variant="danger" disabled={busy === "archive"} onClick={() => void archive()}>
                            归档 Profile
                          </Button>
                        </div>
                      ) : (
                        <Button className="mt-3" disabled={busy === "restore"} onClick={() => void restore()}>
                          恢复 Profile
                        </Button>
                      )}
                    </Card>

                    <Card title={`审计 · ${audit.length}`}>
                      {audit.length === 0 ? (
                        <p className="text-[10px] text-slate-500">暂无审计事件。</p>
                      ) : (
                        <ol className="space-y-1.5">
                          {audit.map((event) => (
                            <li key={event.audit_id} className="rounded-lg border border-white/5 px-3 py-2 text-[10px]">
                              <div className="flex flex-wrap items-center gap-2">
                                <span className="text-slate-300">{event.action}</span>
                                <span className={`rounded px-1.5 py-0.5 ${event.decision === "allow" ? "bg-emerald-500/10 text-emerald-300" : "bg-rose-500/10 text-rose-300"}`}>
                                  {event.decision}
                                </span>
                                {event.product_id && <Tag>{event.product_id}</Tag>}
                                {event.error_code && <Tag>{event.error_code}</Tag>}
                                <span className="ml-auto text-slate-600">{dateText(event.created_at)}</span>
                              </div>
                              {event.metadata && Object.keys(event.metadata).length > 0 && (
                                <details className="mt-1">
                                  <summary className="cursor-pointer text-slate-600">元数据</summary>
                                  <pre className="mt-1 max-h-40 overflow-auto rounded bg-ink-950 p-2 text-[9px] text-slate-500">
{JSON.stringify(event.metadata, null, 2)}
                                  </pre>
                                </details>
                              )}
                            </li>
                          ))}
                        </ol>
                      )}
                    </Card>
                  </>
                )}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
