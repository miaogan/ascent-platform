import type {
  AiSettingsRequest,
  AiTestRequest,
  AiTestResult,
  AnswerRequest,
  ActivityDays,
  ApiErrorBody,
  CoachAdvice,
  CoachAdviceRequest,
  Course,
  ClearResult,
  CodeSubmissionList,
  EvalSummary,
  ExamAnswers,
  ExamCreateRequest,
  ExamResult,
  ExamRun,
  Health,
  HistoryList,
  InterviewCreateRequest,
  InterviewRun,
  InterviewSession,
  InterviewSessionSummary,
  InterviewTurn,
  JdMatchRequest,
  JdMatchResult,
  LearnProgress,
  LeapArchive,
  LeapDiagnosis,
  SandboxJudgeRequest,
  SandboxJudgeResult,
  SandboxRunRequest,
  SandboxRunResult,
  LoginRequest,
  Me,
  MirrorAskRequest,
  MirrorCard,
  MirrorCardList,
  MirrorSuggestions,
  MirrorSuggestionsRequest,
  PasswordChangeRequest,
  PlanState,
  PlanStatePayload,
  Profile,
  TokenUsageSummary,
  ProfileJobStarted,
  ProfileJobStatus,
  ProfilePatch,
  ProfileWithMerge,
  PolishFullRequest,
  PolishFullResponse,
  PolishRequest,
  PolishResponse,
  PolishSaveVersionResult,
  PracticeAnswerRequest,
  PracticeAnswerResult,
  PracticeCodeAnswerRequest,
  PracticeCodeAnswerResult,
  PracticeLanguageFilter,
  PracticePaper,
  PracticePaperRequest,
  PracticeStats,
  PracticeWrongBook,
  QuestionSearchRequest,
  QuestionSearchResponse,
  EvidenceSummary,
  CoachAgentRequest,
  CoachAgentRun,
  RagFeedbackRequest,
  RagFeedbackResult,
  RagFeedbackSummary,
  RagIngestItem,
  RagRebuildResult,
  RagSearchRequest,
  RagSearchResponse,
  RagStatus,
  RadarGenerateRequest,
  RadarJobAccepted,
  RadarJobItem,
  RadarJobList,
  RadarManualRequest,
  RadarRunRequest,
  RadarRunSummary,
  RadarTechItem,
  RadarTechList,
  RadarTrendList,
  RadarTranslateRequest,
  RadarTranslateResult,
  RadarWatchlistMutation,
  RadarWatchlistState,
  RadarWeekly,
  Report,
  ReportGenerateRequest,
  ResumeJobStarted,
  ResumeJobStatus,
  ResumeMeta,
  ResumeVersionDetail,
  ResumeVersionSummary,
  RunKind,
  TaifuClearResult,
  TaifuMemories,
  TaifuMemoryResult,
  TaifuFocus,
  TaifuReply,
  TaifuThread,
  TimelineEvent,
} from './types'
import { reportKeyRequired } from '../state/aiGate'
import { userFacingErrorMessage } from '../lib/errors'
import { SseError, streamSse } from '../lib/sse'

/** 练习统计查询参数（r11）：与题单同口径，但**不带 limit**（命中数不受题量截断）。 */
export type PracticeStatsParams = Pick<
  PracticePaperRequest,
  'language' | 'direction' | 'difficulty' | 'essentiality' | 'scope' | 'sub_direction'
>

/** 前端唯一 HTTP 出口：页面不得直接 fetch。 */
/** 后端基址：空串表示同源（开发期走 vite proxy）。流式端点要自己拼地址，所以这里导出。 */
export const API_BASE = (import.meta.env.VITE_API_BASE ?? '').replace(/\/$/, '')
const BASE = API_BASE

export class ApiError extends Error {
  readonly code: string
  readonly status: number
  readonly retryable: boolean

  constructor(code: string, message: string, status: number, retryable: boolean) {
    super(message)
    this.name = 'ApiError'
    this.code = code
    this.status = status
    this.retryable = retryable
  }
}

function isErrorBody(value: unknown): value is ApiErrorBody {
  if (typeof value !== 'object' || value === null) return false
  const body = (value as Record<string, unknown>).error
  return typeof body === 'object' && body !== null && typeof (body as Record<string, unknown>).code === 'string'
}

type UnauthorizedHandler = () => void

/** 登录态 store 注册的唯一钩子：任何请求拿到 401 即通知（会话过期/被停用后立刻回登录页）。 */
let unauthorizedHandler: UnauthorizedHandler | null = null

export function setUnauthorizedHandler(handler: UnauthorizedHandler | null): void {
  unauthorizedHandler = handler
}

type PasswordChangeRequiredHandler = () => void

/** 壳层注册的钩子：统一身份返回 `PASSWORD_CHANGE_REQUIRED` 时引导去改密页。 */
let passwordChangeRequiredHandler: PasswordChangeRequiredHandler | null = null

export function setPasswordChangeRequiredHandler(
  handler: PasswordChangeRequiredHandler | null,
): void {
  passwordChangeRequiredHandler = handler
}

async function rawRequest(path: string, init: RequestInit = {}): Promise<Response> {
  let response: Response
  try {
    response = await fetch(`${BASE}${path}`, init)
  } catch (error) {
    if ((error as { name?: string }).name === 'AbortError') {
      throw new ApiError('ABORTED', '已取消本次请求', 0, false)
    }
    throw new ApiError('NETWORK', '连接不到本地服务，请确认后端已在 8000 端口启动', 0, true)
  }

  if (!response.ok) {
    let body: unknown = null
    try {
      body = await response.json()
    } catch {
      body = null
    }
    // 401 先通知登录态再抛错：页面层不必各自判断「我是不是被踢下线了」。
    if (response.status === 401) unauthorizedHandler?.()
    if (isErrorBody(body)) {
      // AI 能力不足（403）由壳层统一给「去设置」入口，页面无需逐处实现。
      if (body.error.code === 'AI_KEY_REQUIRED') reportKeyRequired(body.error.message)
      // 首登强制改密（403）同理：壳层统一跳到设置页的改密表单，页面不必各自处理。
      if (body.error.code === 'PASSWORD_CHANGE_REQUIRED') passwordChangeRequiredHandler?.()
      throw new ApiError(
        body.error.code,
        userFacingErrorMessage(body.error.code, body.error.message),
        response.status,
        body.error.retryable,
      )
    }
    throw new ApiError('HTTP_ERROR', `服务返回异常（HTTP ${response.status}）`, response.status, true)
  }

  return response
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await rawRequest(path, init)
  return (await response.json()) as T
}

/** 204 无正文（登出 / 改密）：与 request 共用错误映射，成功时不解析 JSON。 */
async function requestEmpty(path: string, init: RequestInit = {}): Promise<void> {
  await rawRequest(path, init)
}

/** 非 JSON 响应（Markdown 导出）：与 request 共用错误映射，成功时返回原始文本。 */
async function requestText(path: string, init: RequestInit = {}): Promise<string> {
  const response = await rawRequest(path, init)
  return await response.text()
}

function jsonInit(method: string, body: unknown, signal?: AbortSignal): RequestInit {
  return {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    signal,
  }
}

/**
 * 查询串：只拼有值的键（中文筛选值如「后端」由 URLSearchParams 负责编码，页面不手拼）。
 * 数组按重复键展开（`language=python&language=java`），与服务端 `list[...]` 参数对齐。
 */
function queryString(params: Record<string, string | number | string[] | undefined>): string {
  const search = new URLSearchParams()
  Object.entries(params).forEach(([key, value]) => {
    if (Array.isArray(value)) {
      value.forEach((item) => search.append(key, item))
    } else if (value !== undefined) {
      search.set(key, String(value))
    }
  })
  return search.toString()
}

export const api = {
  health: (): Promise<Health> => request<Health>('/health'),

  /** r51 模型调用质量看板：只读聚合，零 AI、零 Key 回传。 */
  evalSummary: (days = 7, signal?: AbortSignal): Promise<EvalSummary> =>
    request<EvalSummary>(`/api/eval/summary?${queryString({ days })}`, { signal }),

  /** r156 token / TTFT 分位：只读聚合，分位与分母都在后端固定。 */
  evalTokenUsage: (days = 7, signal?: AbortSignal): Promise<TokenUsageSummary> =>
    request<TokenUsageSummary>(`/api/eval/token-usage?${queryString({ days })}`, { signal }),

  /** r51 题目全文检索：FTS5 优先，环境不支持时服务端降级并给中文 notice。 */
  searchQuestions: (payload: QuestionSearchRequest): Promise<QuestionSearchResponse> =>
    request<QuestionSearchResponse>('/api/search/questions', jsonInit('POST', payload)),

  /* ---------- r100 RAG 检索域（向量 / 混合检索 + 索引管理） ---------- */

  /** RAG 索引状态：embedder / 引擎形态 / chunk 计数（只读）。 */
  ragStatus: (signal?: AbortSignal): Promise<RagStatus> =>
    request<RagStatus>('/api/rag/status', { signal }),

  /** 重建题库向量索引（全量替换）：离线 HashingEmbedder 下即时完成。 */
  ragRebuild: (): Promise<RagRebuildResult> =>
    request<RagRebuildResult>('/api/rag/rebuild', { method: 'POST' }),

  /** 整份推送教程正文（小节 chunk 全量替换；必须全量，少推的旧节会被删除）。 */
  ragIngest: (items: RagIngestItem[]): Promise<RagRebuildResult> =>
    request<RagRebuildResult>('/api/rag/ingest', jsonInit('POST', { items })),

  /** RAG 三态检索：keyword / semantic / hybrid（服务端按闭集收敛越界值）。 */
  ragSearch: (payload: RagSearchRequest, signal?: AbortSignal): Promise<RagSearchResponse> =>
    request<RagSearchResponse>('/api/rag/search', jsonInit('POST', payload, signal)),

  /** r103 召回反馈：点赞 / 点踩（同查询同 chunk 只留最新一票，立即参与本人排序）。 */
  ragFeedback: (payload: RagFeedbackRequest): Promise<RagFeedbackResult> =>
    request<RagFeedbackResult>('/api/rag/feedback', jsonInit('POST', payload)),

  /** 反馈看板：总票数 + 被踩最多的 chunk（评测挖掘入口）。 */
  ragFeedbackSummary: (signal?: AbortSignal): Promise<RagFeedbackSummary> =>
    request<RagFeedbackSummary>('/api/rag/feedback/summary', { signal }),

  /** 工程证据中心摘要：行数事实 + 表数 + RAG 索引状态（零 AI、零评分）。 */
  evidenceSummary: (signal?: AbortSignal): Promise<EvidenceSummary> =>
    request<EvidenceSummary>('/api/evidence/summary', { signal }),

  /** r108 跃迁档案：岗位差距 + 工程证据 + 面试表达，服务端一次聚合（零 AI、零重算）。 */
  leapArchive: (signal?: AbortSignal): Promise<LeapArchive> =>
    request<LeapArchive>('/api/leap-archive', { signal }),

  /** epic/blend：把跃迁档案交给 NexusFlow 诊断工作流；未配置时返回 notice。 */
  leapDiagnose: (): Promise<LeapDiagnosis> =>
    request<LeapDiagnosis>('/api/leap-archive/diagnose', { method: 'POST' }),

  /** epic/blend：在 NexusFlow 沙箱运行一段代码（不评分）。 */
  sandboxExecute: (payload: SandboxRunRequest): Promise<SandboxRunResult> =>
    request<SandboxRunResult>('/api/sandbox/execute', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  /** epic/blend：按测试用例逐条判分，返回通过率与逐条结果。 */
  sandboxJudge: (payload: SandboxJudgeRequest): Promise<SandboxJudgeResult> =>
    request<SandboxJudgeResult>('/api/sandbox/judge', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  /** r110 岗位对位：JD → 证据清单 / 缺口 / 召对预设（零 AI，只做字面对照）。 */
  matchJd: (payload: JdMatchRequest, signal?: AbortSignal): Promise<JdMatchResult> =>
    request<JdMatchResult>('/api/jd-match', jsonInit('POST', payload, signal)),

  /* ---------- r125 镜试（反向面试）：评题与复盘，不进计分链路 ---------- */

  /** 依据简历推荐自查问题；quote 已过服务端原文闸门，`dropped_count` 是被剔除的编造条数。 */
  mirrorSuggestions: (
    payload: MirrorSuggestionsRequest,
    signal?: AbortSignal,
  ): Promise<MirrorSuggestions> =>
    request<MirrorSuggestions>('/api/mirror/suggestions', jsonInit('POST', payload, signal)),

  /** 一次自问复盘：参考答案 / 答题理由 / 题目水准 / 追问 + 简历证据 + 缺失信息，落库可恢复。 */
  mirrorAsk: (payload: MirrorAskRequest): Promise<MirrorCard> =>
    request<MirrorCard>('/api/mirror/ask', jsonInit('POST', payload)),

  /** 当前账号最近的复盘列表（刷新后恢复）。 */
  mirrorCards: (limit = 50, signal?: AbortSignal): Promise<MirrorCardList> =>
    request<MirrorCardList>(`/api/mirror/cards?${queryString({ limit })}`, { signal }),

  /** r129 删除一条复盘；不存在（或别人的）由服务端 404。 */
  deleteMirrorCard: (cardId: string): Promise<void> =>
    requestEmpty(`/api/mirror/cards/${encodeURIComponent(cardId)}`, { method: 'DELETE' }),

  /** r129 清空全部复盘，返回删除条数。 */
  clearMirrorCards: (): Promise<ClearResult> =>
    request<ClearResult>('/api/mirror/cards', { method: 'DELETE' }),

  /* ---------- r100 B4 教练 Agent 编排（讲席）：规划 → 工具 → 反思 → 结论 ---------- */

  /** 跑一次编排：服务端自己调度只读工具，返回完整审计轨迹（steps 逐节点）。 */
  coachAgentRun: (payload: CoachAgentRequest): Promise<CoachAgentRun> =>
    request<CoachAgentRun>('/api/coach/agent/run', jsonInit('POST', payload)),

  /** 编排历史（倒序，按账号隔离）；列表带轨迹但通常只用于选一条回放。 */
  coachAgentRuns: (limit = 20, signal?: AbortSignal): Promise<CoachAgentRun[]> =>
    request<CoachAgentRun[]>(`/api/coach/agent/runs?${queryString({ limit })}`, { signal }),

  /** 单次编排轨迹（审计回放）。 */
  coachAgentRunDetail: (runId: string, signal?: AbortSignal): Promise<CoachAgentRun> =>
    request<CoachAgentRun>(`/api/coach/agent/runs/${encodeURIComponent(runId)}`, { signal }),

  /** r65 AI 学习教练：材料由前端组装上传，服务端按 href 白名单校验引用后回建议。 */
  coachAdvice: (payload: CoachAdviceRequest, signal?: AbortSignal): Promise<CoachAdvice> =>
    request<CoachAdvice>('/api/coach/advice', jsonInit('POST', payload, signal)),

  /* ---------- r67 技术雷达（先锋 = 清单 / 国子监 = 生成任务） ---------- */

  /** 技术清单：最新评估 + 最新快照 + 当前账号在该技术上的任务 id；方向/结论均为多选服务端筛选。 */
  radarTechs: (
    params: {
      limit?: number
      page?: number
      direction?: string[]
      verdict?: string[]
      /** r146：只看当前账号的学习清单（后端 `watchlist=true`）。 */
      watchlist?: boolean
      signal?: AbortSignal
    } = {},
  ): Promise<RadarTechList> =>
    request<RadarTechList>(
      `/api/radar/techs?${queryString({
        limit: params.limit ?? 50,
        page: params.page ?? 1,
        direction: params.direction,
        verdict: params.verdict,
        watchlist: params.watchlist === true ? 'true' : undefined,
      })}`,
      { signal: params.signal },
    ),

  /** 立即跑一轮采集与评估；可指定方向或单个仓库（都不填即全源默认轮次）。 */
  radarRun: (payload?: RadarRunRequest): Promise<RadarRunSummary> =>
    request<RadarRunSummary>(
      '/api/radar/run',
      payload === undefined ? { method: 'POST' } : jsonInit('POST', payload),
    ),

  /** 最近一轮采集摘要（含每个源的可用性）。 */
  radarLatestRun: (signal?: AbortSignal): Promise<RadarRunSummary> =>
    request<RadarRunSummary>('/api/radar/runs/latest', { signal }),

  /** r146：star 快照序列（时间正序）——先锋卡片尾部的走势线数据；没快照的 slug 不在返回里。 */
  radarTrends: (slugs: string[], signal?: AbortSignal): Promise<RadarTrendList> =>
    request<RadarTrendList>(`/api/radar/trends?slugs=${encodeURIComponent(slugs.join(','))}`, {
      signal,
    }),

  /** r146：近 7 天速览（先锋周报卡）——滚动窗口，不是自然周。 */
  radarWeekly: (signal?: AbortSignal): Promise<RadarWeekly> =>
    request<RadarWeekly>('/api/radar/weekly', { signal }),

  /** r146：当前账号的学习清单（tech_slug 列表，收藏时间倒序）。 */
  radarWatchlist: (signal?: AbortSignal): Promise<RadarWatchlistState> =>
    request<RadarWatchlistState>('/api/radar/watchlist', { signal }),

  /** r146：加入学习清单（重复收藏幂等，`added=false` 表示原本就已收藏）。 */
  radarWatchlistAdd: (techSlug: string): Promise<RadarWatchlistMutation> =>
    request<RadarWatchlistMutation>(
      '/api/radar/watchlist/add',
      jsonInit('POST', { tech_slug: techSlug }),
    ),

  /** r146：移出学习清单（`removed=false` 表示原本就没收藏）。 */
  radarWatchlistRemove: (techSlug: string): Promise<RadarWatchlistMutation> =>
    request<RadarWatchlistMutation>(
      '/api/radar/watchlist/remove',
      jsonInit('POST', { tech_slug: techSlug }),
    ),

  /** 把清单里剩下的英文摘要翻成中文（可重复调用，已翻过的不会重复请求）。 */
  radarTranslate: (payload: RadarTranslateRequest = {}): Promise<RadarTranslateResult> =>
    request<RadarTranslateResult>('/api/radar/translate', jsonInit('POST', payload)),

  /** 手工录入一条技术线索：不联网，直接进清单。 */
  radarManual: (payload: RadarManualRequest): Promise<RadarTechItem> =>
    request<RadarTechItem>('/api/radar/manual', jsonInit('POST', payload)),

  /** 受理样例生成：立即返回 `job_id`，生成在服务端后台跑（`reused=true` 表示命中在途任务）。 */
  radarGenerate: (payload: RadarGenerateRequest): Promise<RadarJobAccepted> =>
    request<RadarJobAccepted>('/api/radar/generate', jsonInit('POST', payload)),

  /** 本账号的样例任务（含进度、章节草稿、题目样例），在途任务靠页面轮询刷新。 */
  radarJobs: (limit = 20, page = 1, signal?: AbortSignal): Promise<RadarJobList> =>
    request<RadarJobList>(`/api/radar/jobs?${queryString({ limit, page })}`, { signal }),

  /** 扩充入库：通过自检的题写进练习池，章节草稿留档（不并入官方教程）。 */
  radarAdopt: (jobId: string): Promise<RadarJobItem> =>
    request<RadarJobItem>(`/api/radar/jobs/${encodeURIComponent(jobId)}/adopt`, {
      method: 'POST',
    }),

  /** 废弃：整份草稿作废（与「扩充入库」互斥）。 */
  radarDiscard: (jobId: string): Promise<RadarJobItem> =>
    request<RadarJobItem>(`/api/radar/jobs/${encodeURIComponent(jobId)}/discard`, {
      method: 'POST',
    }),

  /* ---------- r23 登录态与个人设置 ---------- */

  /** 当前用户：未登录时后端回 401（由 setUnauthorizedHandler 统一处理）。 */
  me: (signal?: AbortSignal): Promise<Me> => request<Me>('/api/me', { signal }),

  /** 登录：成功后服务端种 HttpOnly 会话 Cookie，前端拿不到 token（也不该拿）。 */
  login: (payload: LoginRequest): Promise<Me> =>
    request<Me>('/api/auth/login', jsonInit('POST', payload)),

  logout: (): Promise<void> => requestEmpty('/api/auth/logout', { method: 'POST' }),

  /** 保存自带 Key：`api_key` 为空表示沿用已存密文，响应只回 `****后4位`。 */
  saveAiSettings: (payload: AiSettingsRequest): Promise<Me> =>
    request<Me>('/api/me/ai', jsonInit('PUT', payload)),

  /** 清除已保存的 Key（保留 Base URL / 模型）：此后高消耗场景不可用。 */
  clearAiSettings: (): Promise<Me> =>
    request<Me>('/api/me/ai', { method: 'DELETE' }),

  /** 测试连接：优先用本表单填写的 Key，留空则回落到已存密文。 */
  testAiSettings: (payload: AiTestRequest): Promise<AiTestResult> =>
    request<AiTestResult>('/api/me/ai/test', jsonInit('POST', payload)),

  changePassword: (payload: PasswordChangeRequest): Promise<void> =>
    requestEmpty('/api/me/password', jsonInit('PATCH', payload)),

  uploadResume: async (file: File, signal?: AbortSignal): Promise<ResumeMeta> => {
    const form = new FormData()
    form.append('file', file)
    return request<ResumeMeta>('/api/resumes', { method: 'POST', body: form, signal })
  },

  /** r41：手机拍照 / 相册入口（1–3 张，按顺序拼成一份简历，共用同一个 `resume_id`）。 */
  uploadResumeImages: async (files: File[], signal?: AbortSignal): Promise<ResumeMeta> => {
    const form = new FormData()
    files.forEach((file) => form.append('files', file))
    return request<ResumeMeta>('/api/resumes/images', { method: 'POST', body: form, signal })
  },

  /** r42：图片识别异步版 —— 只受理，立即返回 `job_id`，识别在服务端后台跑（弱网不丢任务）。 */
  uploadResumeImagesAsync: async (
    files: File[],
    signal?: AbortSignal,
  ): Promise<ResumeJobStarted> => {
    const form = new FormData()
    files.forEach((file) => form.append('files', file))
    return request<ResumeJobStarted>('/api/resumes/images/async', {
      method: 'POST',
      body: form,
      signal,
    })
  },

  /** r42：轮询图片识别任务状态；`completed` 时 `result` 是已入库简历的 `ResumeMeta`。 */
  getResumeJob: (jobId: string, signal?: AbortSignal): Promise<ResumeJobStatus> =>
    request<ResumeJobStatus>(`/api/resume-jobs/${encodeURIComponent(jobId)}`, { signal }),

  /** r42：最近一次图片识别任务（回上传页自动接上进度）；没有任务时 404。 */
  latestResumeJob: (signal?: AbortSignal): Promise<ResumeJobStatus> =>
    request<ResumeJobStatus>('/api/resume-jobs/latest', { signal }),

  /** 生成 / 增量合并画像（r3 行为变更：同一 profile_id 累积证据，返回带 `merge_summary`）。 */
  generateProfile: (resumeId: string, signal?: AbortSignal): Promise<ProfileWithMerge> =>
    request<ProfileWithMerge>(`/api/resumes/${encodeURIComponent(resumeId)}/profile`, {
      method: 'POST',
      signal,
    }),

  /** r30：同一条链路的异步版 —— 只受理，立即返回 `job_id`，真正的生成在服务端后台跑。 */
  generateProfileAsync: (resumeId: string): Promise<ProfileJobStarted> =>
    request<ProfileJobStarted>(`/api/resumes/${encodeURIComponent(resumeId)}/profile/async`, {
      method: 'POST',
    }),

  /** r30：轮询画像任务状态；`completed` 时 `result` 带一次性合并摘要。 */
  getProfileJob: (jobId: string, signal?: AbortSignal): Promise<ProfileJobStatus> =>
    request<ProfileJobStatus>(`/api/profile-jobs/${encodeURIComponent(jobId)}`, { signal }),

  /** r30：最近一次画像任务（回上传页自动接上进度）；没有任务时 404。 */
  latestProfileJob: (signal?: AbortSignal): Promise<ProfileJobStatus> =>
    request<ProfileJobStatus>('/api/profile-jobs/latest', { signal }),

  /** r60：简历版本列表（上传时间倒序），每条含该版本最近一次测评成绩，不含正文。 */
  listResumeVersions: (limit = 20, signal?: AbortSignal): Promise<ResumeVersionSummary[]> =>
    request<ResumeVersionSummary[]>(`/api/resumes?${queryString({ limit })}`, { signal }),

  /** r60：单份简历版本详情（展示元信息 + 画像）；未生成画像时 `profile` 为 `null`。 */
  getResumeVersion: (resumeId: string, signal?: AbortSignal): Promise<ResumeVersionDetail> =>
    request<ResumeVersionDetail>(`/api/resumes/${encodeURIComponent(resumeId)}`, { signal }),

  /** r129 删除一份简历版本（服务端级联清其画像 / 画像任务 / 简历时间线事件）。 */
  deleteResumeVersion: (resumeId: string): Promise<void> =>
    requestEmpty(`/api/resumes/${encodeURIComponent(resumeId)}`, { method: 'DELETE' }),

  /* ---------- r61 学习进度与计划打卡（整份状态读写，本地仅缓存） ---------- */

  /** 阅读进度：该账号还没同步过时返回空状态。 */
  learnProgress: (signal?: AbortSignal): Promise<LearnProgress> =>
    request<LearnProgress>('/api/learn/progress', { signal }),

  /** 保存阅读进度（整份覆盖），返回落库后的状态。signal 用于切账号时取消在途写入。 */
  saveLearnProgress: (payload: LearnProgress, signal?: AbortSignal): Promise<LearnProgress> =>
    request<LearnProgress>('/api/learn/progress', jsonInit('PUT', payload, signal)),

  /** 7 天计划打卡状态：`updated_at` 为空串表示这份报告还没同步过。 */
  planState: (reportId: string, signal?: AbortSignal): Promise<PlanState> =>
    request<PlanState>(`/api/plans/${encodeURIComponent(reportId)}`, { signal }),

  /** 保存计划打卡状态（整份覆盖）。 */
  savePlanState: (reportId: string, payload: PlanStatePayload): Promise<PlanState> =>
    request<PlanState>(`/api/plans/${encodeURIComponent(reportId)}`, jsonInit('PUT', payload)),

  /** 成长时间线（r3）：服务端已按 `occurred_at` 倒序 + 已算好 `comparison`。 */
  timeline: (limit = 20, signal?: AbortSignal): Promise<TimelineEvent[]> =>
    request<TimelineEvent[]>(`/api/timeline?limit=${encodeURIComponent(String(limit))}`, { signal }),

  /** 简历逐条润色建议（r3）：单入口 service 产出，页面零提示词。 */
  polishSuggestions: (resumeId: string, payload: PolishRequest): Promise<PolishResponse> =>
    request<PolishResponse>(
      `/api/resumes/${encodeURIComponent(resumeId)}/polish`,
      jsonInit('POST', payload),
    ),

  /** 一键成稿（r3）：`markdown` 是唯一成稿真源（导出/复制只取它）。 */
  polishFull: (resumeId: string, payload: PolishFullRequest): Promise<PolishFullResponse> =>
    request<PolishFullResponse>(
      `/api/resumes/${encodeURIComponent(resumeId)}/polish/full`,
      jsonInit('POST', payload),
    ),

  /** r131：把成稿存为简历新版本（落 documents；画像任务由调用方接着触发）。 */
  savePolishVersion: (resumeId: string, markdown: string): Promise<PolishSaveVersionResult> =>
    request<PolishSaveVersionResult>(
      `/api/resumes/${encodeURIComponent(resumeId)}/polish/save-version`,
      jsonInit('POST', { markdown }),
    ),

  latestProfile: (signal?: AbortSignal): Promise<Profile> =>
    request<Profile>('/api/profiles/latest', { signal }),

  patchProfile: (profileId: string, patch: ProfilePatch): Promise<Profile> =>
    request<Profile>(`/api/profiles/${encodeURIComponent(profileId)}`, jsonInit('PATCH', patch)),

  createInterview: (payload: InterviewCreateRequest): Promise<InterviewRun> =>
    request<InterviewRun>('/api/interviews', jsonInit('POST', payload)),

  /** 提交作答（同步端点）：契约与错误信封不变，是回合流的兜底路径。 */
  scoreAnswer: (runId: string, payload: AnswerRequest): Promise<InterviewTurn> =>
    request<InterviewTurn>(
      `/api/interviews/${encodeURIComponent(runId)}/answers`,
      jsonInit('POST', payload),
    ),

  /**
   * r102 回合流（POST + SSE）：等待期间通过 `onPhase` 拿到阶段文案。
   * 流打不开（旧后端 / 代理缓冲 / 网络）时抛 `STREAM_UNAVAILABLE`，调用方回落同步端点；
   * 业务失败走 `error` 事件，按原错误码抛出（与同步端点同一套语义）。
   */
  scoreAnswerStream: async (
    runId: string,
    payload: AnswerRequest,
    onPhase?: (message: string) => void,
    signal?: AbortSignal,
  ): Promise<InterviewTurn> => {
    const box: { turn: InterviewTurn | null; error: ApiError | null } = {
      turn: null,
      error: null,
    }
    try {
      await streamSse(
        API_BASE,
        `/api/interviews/${encodeURIComponent(runId)}/answers/stream`,
        jsonInit('POST', payload, signal),
        (frame) => {
          if (frame.event === 'phase') {
            try {
              const data = JSON.parse(frame.data) as { message?: string }
              if (data.message) onPhase?.(data.message)
            } catch {
              /* 坏帧忽略：阶段文案不是契约的一部分 */
            }
          } else if (frame.event === 'turn') {
            box.turn = JSON.parse(frame.data) as InterviewTurn
          } else if (frame.event === 'error') {
            const data = JSON.parse(frame.data) as {
              code: string
              message: string
              retryable: boolean
            }
            box.error = new ApiError(data.code, data.message, 400, data.retryable)
          }
        },
        signal,
      )
    } catch (error) {
      if (error instanceof SseError && box.error === null) {
        throw new ApiError('STREAM_UNAVAILABLE', error.message, error.status, error.retryable)
      }
      throw error
    }
    if (box.error !== null) throw box.error
    if (box.turn === null) {
      throw new ApiError('STREAM_UNAVAILABLE', '评分流意外结束，请重试', 0, true)
    }
    return box.turn
  },

  /** r62 历史面试列表：在途场次也列出，点进去可接着答或只读回放。 */
  listInterviews: (limit = 8, signal?: AbortSignal): Promise<InterviewSessionSummary[]> =>
    request<InterviewSessionSummary[]>(`/api/interviews?limit=${limit}`, { signal }),

  /** 会话回溯（r5）：刷新 / 重进 ?run_id= 时恢复整场对话与设定。 */
  getInterview: (runId: string, signal?: AbortSignal): Promise<InterviewSession> =>
    request<InterviewSession>(`/api/interviews/${encodeURIComponent(runId)}`, { signal }),

  /** 提前结束本场面试（不调用 AI）：返回结束态的会话镜像，未答题目不再计分。 */
  finishInterview: (runId: string): Promise<InterviewSession> =>
    request<InterviewSession>(
      `/api/interviews/${encodeURIComponent(runId)}/finish`,
      jsonInit('POST', {}),
    ),

  /** 跳过当前题目（r92，不调用 AI）：本题不计分，直接换下一道计划正题。 */
  skipInterview: (runId: string): Promise<InterviewSession> =>
    request<InterviewSession>(
      `/api/interviews/${encodeURIComponent(runId)}/skip`,
      jsonInit('POST', {}),
    ),

  createExam: (payload: ExamCreateRequest): Promise<ExamRun> =>
    request<ExamRun>('/api/exams', jsonInit('POST', payload)),

  submitExam: (runId: string, answers: ExamAnswers): Promise<ExamResult> =>
    request<ExamResult>(`/api/exams/${encodeURIComponent(runId)}/submit`, jsonInit('POST', answers)),

  generateReport: (payload: ReportGenerateRequest): Promise<Report> =>
    request<Report>('/api/reports/generate', jsonInit('POST', payload)),

  latestReport: (signal?: AbortSignal): Promise<Report> =>
    request<Report>('/api/reports/latest', { signal }),

  reportMarkdown: (reportId: string): Promise<string> =>
    requestText(`/api/reports/${encodeURIComponent(reportId)}/markdown`),

  /** 历史分页投影：`limit` 是每页条数、`page` 从 1 起、`kind` 是服务端类型多选。 */
  /** r138 活跃日：测评完成 + 演武作答 + 学堂阅读，服务端按当前时区折算去重。 */
  activityDays: (
    params: { tzOffset?: number; limit?: number } = {},
    signal?: AbortSignal,
  ): Promise<ActivityDays> =>
    request<ActivityDays>(
      `/api/activity/days?${queryString({
        tz_offset: params.tzOffset ?? new Date().getTimezoneOffset(),
        limit: params.limit ?? 400,
      })}`,
      { signal },
    ),

  history: (
    params: { limit?: number; page?: number; kind?: RunKind[] } = {},
  ): Promise<HistoryList> =>
    request<HistoryList>(
      `/api/history?${queryString({
        limit: params.limit ?? 10,
        page: params.page ?? 1,
        kind: params.kind,
      })}`,
    ),

  /** r129 删除一场测评记录（面试 / 笔试皆可），服务端级联清时间线与该场次作答事件。 */
  deleteHistoryItem: (runId: string): Promise<void> =>
    requestEmpty(`/api/history/${encodeURIComponent(runId)}`, { method: 'DELETE' }),

  listCourses: (): Promise<Course[]> => request<Course[]>('/api/courses'),

  /* ---------- r11 练习四端点（纯本地、零 AI；空结果是 200 + 空列表，不是错误） ---------- */

  /** 题单：`hit_count` 是全部筛选后的命中总数（不受 `limit` 截断），题单内**不含** answer。 */
  practicePaper: (body: PracticePaperRequest): Promise<PracticePaper> =>
    request<PracticePaper>('/api/practice/paper', jsonInit('POST', body)),

  /** 单题判分：服务端复用 `exam.grade_objective` 并写 `question_attempts`，前端不做任何判分。 */
  practiceAnswer: (body: PracticeAnswerRequest): Promise<PracticeAnswerResult> =>
    request<PracticeAnswerResult>('/api/practice/answer', jsonInit('POST', body)),

  /** 代码题判分：服务端在 NexusFlow 沙箱里逐用例运行，全部通过才算答对。 */
  practiceCodeAnswer: (
    body: PracticeCodeAnswerRequest,
  ): Promise<PracticeCodeAnswerResult> =>
    request<PracticeCodeAnswerResult>('/api/practice/code', jsonInit('POST', body)),

  /** 统计：`hit` 与题单 `hit_count` 同源同值。 */
  practiceStats: (params: PracticeStatsParams, signal?: AbortSignal): Promise<PracticeStats> =>
    request<PracticeStats>(`/api/practice/stats?${queryString(params)}`, { signal }),

  /** 代码提交历史：当前账号，按时间倒序分页。 */
  practiceCodeSubmissions: (
    options: { page?: number; limit?: number; questionId?: string; signal?: AbortSignal } = {},
  ): Promise<CodeSubmissionList> =>
    request<CodeSubmissionList>(
      `/api/practice/code-submissions?${queryString({
        page: options.page ?? 1,
        limit: options.limit ?? 20,
        question_id: options.questionId ?? '',
      })}`,
      { signal: options.signal },
    ),

  /** 错题本：服务端已按最近答错时间倒序，前端不二次排序。 */
  practiceWrongBook: (
    language: PracticeLanguageFilter[],
    options: { page?: number; limit?: number; signal?: AbortSignal } = {},
  ): Promise<PracticeWrongBook> =>
    request<PracticeWrongBook>(
      `/api/practice/wrong-book?${queryString({
        language,
        page: options.page ?? 1,
        limit: options.limit ?? 20,
      })}`,
      { signal: options.signal },
    ),

  /** r129 把一题移出错题本（服务端只记移出标记，不动作答事件与统计口径）。 */
  dismissWrongQuestion: (questionId: string): Promise<void> =>
    requestEmpty(`/api/practice/wrong-book/${encodeURIComponent(questionId)}`, {
      method: 'DELETE',
    }),

  /** r129 清空错题本（逐题记移出标记；之后再答错会重新进错题本）。 */
  clearWrongBook: (): Promise<ClearResult> =>
    request<ClearResult>('/api/practice/wrong-book', { method: 'DELETE' }),

  /* ---------- r77 太傅（只读站内档案；收起面板时不发起任何请求） ---------- */

  /** 打开面板时读回历史：服务端按账号隔离，时间升序。 */
  taifuThread: (limit = 20, signal?: AbortSignal): Promise<TaifuThread> =>
    request<TaifuThread>(`/api/taifu/thread?limit=${limit}`, { signal }),

  /** 问一句：服务端自己读档案再生成回答；`page` 只用于消解「这里 / 这条」的指代。 */
  taifuChat: (question: string, page = '', focus: TaifuFocus | null = null): Promise<TaifuReply> =>
    request<TaifuReply>('/api/taifu/chat', jsonInit('POST', { question, page, focus })),

  /** 清空对话（只删对话记录，不动画像 / 报告 / 测评 / 练习数据与长期记忆）。 */
  taifuClear: (): Promise<TaifuClearResult> =>
    request<TaifuClearResult>('/api/taifu/thread', { method: 'DELETE' }),

  /* ---------- r81 长期记忆（跨对话；用户可查看、可逐条忘掉） ---------- */

  /** 查看太傅记住了什么：记忆必须可审计，用户才能决定要不要忘掉。 */
  taifuMemories: (signal?: AbortSignal): Promise<TaifuMemories> =>
    request<TaifuMemories>('/api/taifu/memories', { signal }),

  /** 忘掉一条（幂等：删不存在的 id 返回 0，不报错）。 */
  taifuForgetMemory: (id: string): Promise<TaifuMemoryResult> =>
    request<TaifuMemoryResult>(`/api/taifu/memories/${encodeURIComponent(id)}`, {
      method: 'DELETE',
    }),

  /** 忘掉全部长期记忆（对话与业务数据都不动）。 */
  taifuForgetAllMemories: (): Promise<TaifuMemoryResult> =>
    request<TaifuMemoryResult>('/api/taifu/memories', { method: 'DELETE' }),
}
