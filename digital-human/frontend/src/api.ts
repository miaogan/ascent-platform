// API 封装：统一封装所有后端端点，支持 Vite proxy 和直连
// 开发环境走 Vite proxy (/api)，生产环境可配置直连
// Mock 模式：后端未连接时自动切换本地模拟数据

import * as mock from './mock'

export interface ApiConfig {
  baseURL: string
  mockEnabled: boolean
}

let config: ApiConfig = {
  baseURL: '/api',
  mockEnabled: false,
}

export function setMockMode(enabled: boolean) {
  config.mockEnabled = enabled
  if (enabled) mock.enableMock()
  else mock.disableMock()
}

export function isMockMode() {
  return config.mockEnabled
}

/** 取当前会话令牌（游客为空串 = 后端按 local/admin 处理）。 */
export function getToken(): string {
  try {
    return sessionStorage.getItem('ldt_token') || ''
  } catch {
    return ''
  }
}

/** 写入当前会话令牌；随后应 reload 让各页面拿新身份重新拉数据。 */
export function setToken(token: string) {
  try {
    if (token) sessionStorage.setItem('ldt_token', token)
    else sessionStorage.removeItem('ldt_token')
  } catch { /* 隐私模式下忽略 */ }
}

/** 统一鉴权头：带当前会话令牌（无令牌时不带该头）。
 *
 * 供「多基址探测」页面（RoomPage / Vtuber2DPage 等绕过 http() 直连 fetch 的场景）
 * 手动拼进 fetch 的 headers。所有裸 fetch 都必须带它——否则后端把
 * 「无令牌 + 回环来源」判成 local/admin，访客身份切换形同虚设，
 * 且写操作会归到 local 账户而不是当前账号（2026-11-16 审查 P0）。
 */
export function authHeaders(extra?: Record<string, string>): Record<string, string> {
  const token = getToken()
  return {
    ...(extra || {}),
    ...(token ? { 'X-Session-Token': token } : {}),
  }
}

export async function apiRequest<T>(path: string, options?: RequestInit): Promise<T> {
  if (config.mockEnabled) {
    // Mock 模式下不应该走到这里——所有导出函数都直接调 mock
    throw new Error('Mock mode: direct http call not allowed')
  }
  // 统一带上身份头：后端靠 X-Session-Token 判 account_id + role，
  // 缺了它所有请求都会落回 local/admin（多账号记忆隔离形同虚设）。
  // 注意顺序：令牌放在调用点 headers 之后，避免被局部 headers 覆盖掉
  // （原来 `...options` 展开在 headers 之后，局部 headers 会顶掉默认值）。
  const token = getToken()
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    ...(options?.headers as Record<string, string> | undefined),
    ...(token ? { 'X-Session-Token': token } : {}),
  }
  const res = await fetch(config.baseURL + path, { ...options, headers })
  if (!res.ok) {
    const body = await res.json().catch(() => ({}))
    const structured = body?.error
    const message =
      (structured && typeof structured.message === 'string' && structured.message)
      || (typeof body?.detail === 'string' && body.detail)
      || `HTTP ${res.status}`
    const code =
      (structured && typeof structured.code === 'string' && structured.code)
      || (typeof body?.code === 'string' && body.code)
      || ''
    throw new ApiError(res.status, message, body, code)
  }
  if (res.status === 204) return undefined as T
  return res.json() as Promise<T>
}

const http = apiRequest

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
    public body?: any,
    public code = '',
  ) {
    super(message)
    this.name = 'ApiError'
  }
}

export function isCapabilityUnavailable(e: unknown): boolean {
  return e instanceof ApiError
    && e.status === 503
    && (e.code === 'CAPABILITY_UNAVAILABLE' || /当前不可用|temporarily unavailable|NexusFlow/i.test(e.message))
}

// ============ 训练取消（纯契约层：URL + 响应映射 + 中文文案，零 fetch） ============
// 本段只产出「端点语义 + 文案」，不发起请求：该页的数据走「多基址探测 + X-Session-Token」
// 通道，而 http() 固定走 config.baseURL(/api)，把取消也封进 http() 会造成运行时端口下
// 「列表能连、取消必失败」的通道错配。传输单点留在 VoiceModelPage。
// 文案只在这里产出（唯一产地），页面不得另写 if 链，避免两处宿主文案漂移。

/** POST /voice/model/{id}/train/cancel 的 2xx 响应体（供调用点对照，不做运行时校验）。 */
export interface CancelTrainResult {
  ok: boolean
  cancelled: boolean
  job_id?: string
  note?: string
}

export type CancelOutcome =
  | { kind: 'cancelled'; job_id?: string; note?: string }
  | { kind: 'no-active-job'; note?: string }
  | { kind: 'forbidden'; message: string }
  | { kind: 'endpoint-missing'; status: number; message: string }
  | { kind: 'failed'; status: number; message: string }

/** 取消端点路径（不含基址）：调用方用自己的传输层拼基址与身份头。 */
export function cancelTrainUrl(modelId: string): string {
  return `/voice/model/${encodeURIComponent(modelId)}/train/cancel`
}

function asRecord(body: unknown): Record<string, unknown> | null {
  if (!body || typeof body !== 'object' || Array.isArray(body)) return null
  return body as Record<string, unknown>
}

function optString(v: unknown): string | undefined {
  return typeof v === 'string' && v ? v : undefined
}

function bodyDetail(body: unknown, fallback: string): string {
  const detail = asRecord(body)?.detail
  return typeof detail === 'string' && detail ? detail : fallback
}

/**
 * 响应 → CancelOutcome。判定顺序是唯一真值来源：
 * 403 → forbidden；404/405 → endpoint-missing；其他非 2xx → failed；
 * 2xx 且 cancelled===true → cancelled；2xx 且 cancelled===false → no-active-job；
 * 2xx 但无法识别 → failed（绝不猜成功）。
 */
export function mapCancelResponse(status: number, body: unknown): CancelOutcome {
  if (status === 403) {
    return { kind: 'forbidden', message: bodyDetail(body, '只能取消自己的模型训练') }
  }
  if (status === 404 || status === 405) {
    return { kind: 'endpoint-missing', status, message: bodyDetail(body, `HTTP ${status}`) }
  }
  if (status < 200 || status >= 300) {
    return { kind: 'failed', status, message: bodyDetail(body, `HTTP ${status}`) }
  }
  const rec = asRecord(body)
  if (rec?.cancelled === true) {
    return { kind: 'cancelled', job_id: optString(rec.job_id), note: optString(rec.note) }
  }
  if (rec?.cancelled === false) {
    return { kind: 'no-active-job', note: optString(rec.note) }
  }
  return { kind: 'failed', status, message: '取消接口返回无法识别的响应' }
}

/** CancelOutcome → 中文提示（成功文案由页面产出 `✓ 训练已取消`）。 */
export function cancelOutcomeText(o: CancelOutcome): string {
  switch (o.kind) {
    case 'cancelled':
      return '✓ 训练已取消'
    case 'no-active-job':
      return '当前没有进行中的训练任务（已刷新真实状态）'
    case 'forbidden':
      return '无权限取消该模型的训练（不属于你）'
    case 'endpoint-missing':
      return `取消接口不可用（HTTP ${o.status}）：后端可能未部署该端点`
    case 'failed':
      return `取消失败：${o.message}`
  }
}

/** toast 语气三态：ok = 成功；info = 中性事实（不是失败也不是成功）；err = 失败。 */
export type ToastTone = 'ok' | 'info' | 'err'

/** ok / info 的停留时长（沿用 r1 AC-6：成功 3.2s 不变）。 */
export const CANCEL_OK_TOAST_MS = 3200

/** 错误类与降级提示的停留时长（须 ≥3.2s，给长 detail 留足阅读时间）。 */
export const CANCEL_ERR_TOAST_MS = 5000

/**
 * CancelOutcome → toast 语气（唯一映射，页面不得另写 if 链）：
 * cancelled → ok；no-active-job → info（「本来就没在跑」是中性事实，不是失败）；
 * forbidden / endpoint-missing / failed → err。
 */
export function cancelOutcomeTone(o: CancelOutcome): ToastTone {
  switch (o.kind) {
    case 'cancelled':
      return 'ok'
    case 'no-active-job':
      return 'info'
    default:
      return 'err'
  }
}

/** CancelOutcome → toast 停留毫秒数：err 延长，ok / info 保持 3.2s。 */
export function cancelToastMs(o: CancelOutcome): number {
  return cancelOutcomeTone(o) === 'err' ? CANCEL_ERR_TOAST_MS : CANCEL_OK_TOAST_MS
}

/**
 * 取消已成功、但重读没能确认状态落地的降级文案（逐字固定）。
 * 不许改成「稍后自动刷新」：用户此刻需要的是「再点一次」，不是等待承诺。
 */
export function cancelDegradedText(): string {
  return '已取消，但状态未刷新，请重试'
}

/** 网络异常 / JSON 解析失败 → 中文文案（前缀固定，便于契约静态判定）。 */
export function cancelNetworkText(e: unknown): string {
  const raw = e && typeof e === 'object' ? (e as { message?: unknown }).message : undefined
  const detail =
    typeof raw === 'string' && raw
      ? raw
      : e === undefined || e === null
        ? ''
        : String(e)
  return `请求失败：${detail || '未知错误'}`
}

/** 取消确认文案：点明「哪次训练、跑到哪、后果是什么」。 */
export function cancelConfirmText(modelName: string, pct: number, step: string): string {
  return `确认取消「${modelName}」的训练？\n\n当前进度 ${pct}%（${step}），取消后已跑部分不可恢复。`
}

// ============ 健康检查 ============

export interface HealthResponse {
  ok: boolean
  version: string
  uptime_s: number
  cortex: boolean
  memory_path: string
  memory_backend?: string  // MemoryStore (SQLite) | MemoryStorePG (PostgreSQL)
  memory: Record<string, any>
  reasoner?: string
  nexusflow?: {
    enabled: boolean
    configured: boolean
    base_url?: string
    tenant_id?: string
    auth_mode?: string
    reachable: boolean
    authenticated: boolean
    ready: boolean
    last_failure?: string
  }
  tts?: { will_speak: boolean; engine?: string; loaded?: boolean; fallback?: boolean; reason?: string }
  // 运行摘要：把关键结论从 memory.by_* 统计桶里提出来，状态页优先显示。
  // summary.config.stale=true 表示配置文件比加载时刻新——改了没重启。
  summary?: {
    tts: { engine?: string; speaks: boolean; fallback: boolean; why?: string }
    asr: { ready: boolean; why: string; device?: string; model?: string }
    memory: { backend: string; path: string }
    nexusflow?: HealthResponse['nexusflow']
    config: { source: string; loaded_at: number; stale: boolean }
    degraded: string[]
  }
  drive?: { rate_hz?: number; source?: string; viseme?: boolean; a2d?: boolean }
  llm_chain?: string[]
  autonomy?: { enabled: boolean; running: boolean; beat_count: number; interval_s: number; jitter_ratio?: number; speak?: boolean }
}

export const health = () =>
  config.mockEnabled ? mock.mockHealthFn() : http<HealthResponse>('/health')

// ============ 聊天 ============

export interface ChatRequest {
  user_input: string
  session_id?: string
  goal?: string
  persona_id?: string   // 现场选人：指定用哪份人格对话；缺省=后端全局激活
}

export interface ChatResponse {
  reply: string
  status: string
  tool_outputs: Array<{ tool: string; status: string; output: any }>
  elapsed_ms: number
  trace_id: string
  memory_snippet?: string
}

export const chat = (payload: ChatRequest) =>
  config.mockEnabled
    ? mock.mockChat(payload)
    : http<ChatResponse>('/chat', { method: 'POST', body: JSON.stringify(payload) })

// ============ 人格 ============

export interface PersonaData {
  identity: { name: string; self_description: string; origin: string }
  voice: { base_tone: string; sentence_length: string; verbal_tics: string[]; forbidden_phrases: string[] }
  values: string[]
  boundaries: { refuse_when_asked_if_ai: string; sensitive_topics: string[] }
}

export interface PersonaResponse {
  valid: boolean
  /** 六段原文：仅 admin 拿得到。guest/user 后端回 {}，调用方必须判空
   *  （2026-11-16 审查：DemoPage 曾因假定必有 raw 在非 admin 身份下崩）。 */
  raw: Partial<PersonaData>
  /** 非 admin 时的脱敏公开卡片（name / description 等）。 */
  public_card?: { name?: string; description?: string; [k: string]: unknown }
  /** 校验失败的问题清单（保存人格 400 时一次列全）。 */
  errors?: unknown
  prompt_private?: string
  prompt_public?: string
}

export const getPersona = () =>
  config.mockEnabled ? mock.mockGetPersona() : http<PersonaResponse>('/persona')

/** 按 persona_id 读指定人格（admin 才拿得到六段原文；向导续填用）。 */
export const getPersonaById = (persona_id: string) =>
  config.mockEnabled
    ? mock.mockGetPersona()
    : http<PersonaResponse>(`/persona?persona_id=${encodeURIComponent(persona_id)}`)

export const savePersona = (
  data: PersonaData,
  opts?: { persona_id?: string; appearance?: Record<string, string> },
) =>
  config.mockEnabled
    ? mock.mockSavePersona(data)
    : http<PersonaResponse>('/persona', {
        method: 'POST',
        body: JSON.stringify({
          ...data,
          ...(opts?.persona_id ? { persona_id: opts.persona_id } : {}),
          ...(opts?.appearance ? { appearance: opts.appearance } : {}),
        }),
      })

export interface PersonaListResponse {
  // admin：id 字符串数组；guest 脱敏：{persona_id, name} 对象数组
  personas: Array<string | { persona_id: string; name: string }>
  active: string
}

export const listPersonas = () =>
  config.mockEnabled ? mock.mockListPersonas() : http<PersonaListResponse>('/persona/list')

/** 「已飞升」人格列表。2D 虚拟主播页据此随机抽一个上台。 */
/** 2D 形象外观：四个基色（明暗面由前端现算）+ 可选立绘。全缺 = null。 */
export interface PersonaAppearance {
  skin?: string
  hair?: string
  eye?: string
  cloth?: string
  /** 立绘路径：上传的走 /persona/<id>/art，也可手填 /models/personas/<persona-id>.jpg */
  art?: string
  /** 立绘缩放倍数（1 = 刚好 cover 画布） */
  art_scale?: string
  /** 立绘水平位移（-1~1，按画布宽比例） */
  art_x?: string
  /** 立绘垂直位移（-1~1，按画布高比例） */
  art_y?: string
  /** 翻转："x" / "y" / "xy" */
  art_flip?: string
  /** 留白处填充色（#rgb / #rrggbb）；空 = 用 2D 页渐变背景 */
  art_bg?: string
}

/** 立绘 URL：上传的 /persona/<id>/art 要拼 API 前缀；/models/... 是前端静态资源。 */
export function personaArtUrl(art?: string): string {
  if (!art) return ''
  if (/^(?:https?:)?\/\//.test(art) || art.startsWith('data:') || art.startsWith('blob:')) return art
  if (art.startsWith('/persona/')) return config.baseURL.replace(/\/$/, '') + art
  return art
}

/** 上传立绘：直接把 File 当请求体（后端按 magic bytes 校验，不用 multipart）。 */
export async function uploadPersonaArt(
  persona_id: string,
  file: File,
): Promise<{ ok: boolean; art: string; bytes: number; content_type: string }> {
  if (config.mockEnabled) throw new Error('Mock 模式不支持上传立绘')
  const token = getToken()
  const res = await fetch(`${config.baseURL}/persona/${encodeURIComponent(persona_id)}/art`, {
    method: 'POST',
    headers: {
      'Content-Type': file.type || 'application/octet-stream',
      ...(token ? { 'X-Session-Token': token } : {}),
    },
    body: file,
  })
  if (!res.ok) {
    const body = await res.json().catch(() => ({}))
    throw new ApiError(res.status, body.detail || `HTTP ${res.status}`, body)
  }
  return res.json()
}

/** 删除某人格已上传的立绘（admin）。 */
export const deletePersonaArt = (persona_id: string) =>
  config.mockEnabled
    ? Promise.reject(new Error('Mock 模式不支持删除立绘'))
    : http(`/persona/${encodeURIComponent(persona_id)}/art`, { method: 'DELETE' })

// ============ 人格创建向导（N1：人设 → 形象 → 声音） ============
// 人设复用 POST /persona；这里只补「LLM 起草 / 候选图 / 完成度」。

export interface PersonaProfileDraft {
  openness?: number
  self_disclosure?: string
  may_ask_personal?: boolean
  allow_topics?: string[]
  deny_topics?: string[]
}

export interface PersonaWizardDraft {
  identity: { name: string; self_description: string; origin: string }
  voice: {
    base_tone: string
    sentence_length: string
    verbal_tics: string[]
    forbidden_phrases: string[]
    examples: string[]
  }
  values: string[]
  boundaries: { refuse_when_asked_if_ai: string; sensitive_topics: string[] }
  profile_private: PersonaProfileDraft
  profile_public: PersonaProfileDraft
}

export interface PersonaWizardDraftResponse {
  ok: boolean
  /** llm = 模型起草；template = 模板兜底 */
  source: 'llm' | 'template'
  draft: PersonaWizardDraft
  note: string
}

/** 保存向导第①步的六段（persona_id 指定写哪份档案；不存在则新建）。 */
export const saveWizardPersona = (payload: PersonaWizardDraft & { persona_id: string }) =>
  config.mockEnabled
    ? Promise.reject(new Error('Mock 模式不支持创建人格'))
    : http<PersonaResponse>('/persona', { method: 'POST', body: JSON.stringify(payload) })

export const draftPersona = (payload: { name: string; tagline?: string; style?: string }) =>
  config.mockEnabled
    ? Promise.reject(new Error('Mock 模式不支持 LLM 补全'))
    : http<PersonaWizardDraftResponse>('/persona/wizard/draft', {
        method: 'POST',
        body: JSON.stringify(payload),
      })

export interface ArtCandidate {
  candidate_id: string
  /** 后端相对路径 /persona/<pid>/art/candidates/<cid>，用 personaArtUrl() 拼前缀 */
  preview_url: string
  content_type: string
  bytes: number
  title: string
  source: string
  source_url: string
  license: string
  commercial_ok: boolean
  ai_generated: boolean
  origin: string
  created_ms: number
}

export interface ArtSearchResponse {
  ok: boolean
  query: string
  provider: string
  candidates: ArtCandidate[]
  skipped: Array<{ title: string; reason: string }>
  reason: string
}

export interface ArtGenerateResponse {
  ok: boolean
  provider: string
  candidates: ArtCandidate[]
  reason: string
}

export interface ArtCheckItem { name: string; ok: boolean; detail?: string; fix?: string }

export interface ArtCheckResult {
  /** null = 检查器不可用（未检查），不能当成通过 */
  ok: boolean | null
  score: number | null
  width?: number
  height?: number
  items: ArtCheckItem[]
  reason?: string
}

export interface ArtSelectResponse {
  ok: boolean
  art: string
  selected: ArtCandidate
  check: ArtCheckResult
}

export interface ArtCandidatesResponse {
  items: ArtCandidate[]
  selected: Record<string, unknown>
  count: number
}

/** 网络检索原型图（只回可商用/明确授权的素材；服务没配时返回空候选 + reason）。 */
export const searchPersonaArt = (persona_id: string, query: string, limit = 6) =>
  config.mockEnabled
    ? Promise.reject(new Error('Mock 模式不支持网络检索'))
    : http<ArtSearchResponse>(`/persona/${encodeURIComponent(persona_id)}/art/search`, {
        method: 'POST',
        body: JSON.stringify({ query, limit }),
      })

/** AI 生图（真实服务不可用时后端退到本地占位图，仍然返回 ok=true）。 */
export const generatePersonaArt = (
  persona_id: string,
  payload: { prompt: string; size?: string; n?: number },
) =>
  config.mockEnabled
    ? Promise.reject(new Error('Mock 模式不支持 AI 生图'))
    : http<ArtGenerateResponse>(`/persona/${encodeURIComponent(persona_id)}/art/generate`, {
        method: 'POST',
        body: JSON.stringify(payload),
      })

export const listPersonaArtCandidates = (persona_id: string) =>
  config.mockEnabled
    ? Promise.resolve({ items: [], selected: {}, count: 0 } as ArtCandidatesResponse)
    : http<ArtCandidatesResponse>(`/persona/${encodeURIComponent(persona_id)}/art/candidates`)

/** 选定候选图 → 落成正式立绘并跑 prepare_portrait 检查。 */
export const selectPersonaArt = (persona_id: string, candidate_id: string) =>
  config.mockEnabled
    ? Promise.reject(new Error('Mock 模式不支持选定立绘'))
    : http<ArtSelectResponse>(`/persona/${encodeURIComponent(persona_id)}/art/select`, {
        method: 'POST',
        body: JSON.stringify({ candidate_id }),
      })

/** 对已上传的立绘补跑一次检查（上传路径不走 select）。 */
export const checkPersonaArt = (persona_id: string) =>
  config.mockEnabled
    ? Promise.reject(new Error('Mock 模式不支持立绘检查'))
    : http<{ ok: boolean; check: ArtCheckResult }>(
        `/persona/${encodeURIComponent(persona_id)}/art/check`,
        { method: 'POST' },
      )

export interface PersonaProgressItem {
  key: string
  title: string
  required: boolean
  ok: boolean
  detail: string
  hint: string
}

export interface PersonaProgress {
  persona_id: string
  exists: boolean
  items: PersonaProgressItem[]
  missing: string[]
  ready_to_chat: boolean
  card: {
    persona_id: string
    name: string
    tagline: string
    art: string
    art_meta: Record<string, unknown>
    has_voice: boolean
    voice_ref_ms: number
  }
  voice?: {
    has_ref: boolean
    ref_ms: number
    models: Array<{ model_id: string; name: string; state: string }>
    training_now: number
    queue_position: number
  }
}

/** 向导完成度（公开只读）：还缺什么、能不能开聊。 */
export const personaProgress = (persona_id: string) =>
  config.mockEnabled
    ? Promise.resolve({
        persona_id, exists: false, items: [], missing: ['persona'],
        ready_to_chat: false, card: {},
      } as unknown as PersonaProgress)
    : http<PersonaProgress>(`/persona/${encodeURIComponent(persona_id)}/progress`)

// ============ 人格参考音（TTS 音色素材） ============
// 后端约定 data/voices/<namespace>/<pid>/prompt.wav(+prompt.txt)。上传后立刻生效：
// 下一次合成会把引擎参考音热切到它，不用重启、不用重载模型。

export interface VoiceRefInfo {
  persona_id: string
  has_wav: boolean
  has_transcript: boolean
  duration_ms: number
  bytes: number
  /** 逐字稿原文（admin 可见，用于编辑弹窗回填） */
  transcript?: string
}

export interface VoiceRefListResponse {
  items: VoiceRefInfo[]
  /** 缺参考音的人格 id —— 它们会静默用全局音色说话 */
  missing: string[]
  count: number
}

/** 参考音的试听/下载 URL（公开，可直接塞给 <audio>/<a>）。 */
export const voiceRefUrl = (persona_id: string) =>
  `${config.baseURL}/persona/${encodeURIComponent(persona_id)}/voice-ref`

export const listVoiceRefs = () =>
  config.mockEnabled
    ? Promise.resolve({ items: [], missing: [], count: 0 } as VoiceRefListResponse)
    : http<VoiceRefListResponse>('/voice-ref/list')

/** 上传参考音：直接把 WAV File 当请求体（后端按 RIFF 头校验，不用 multipart）。 */
export async function uploadVoiceRef(
  persona_id: string,
  file: File,
): Promise<{ ok: boolean; wav: string; duration_ms: number; bytes: number; has_transcript: boolean }> {
  if (config.mockEnabled) throw new Error('Mock 模式不支持上传参考音')
  const token = getToken()
  const res = await fetch(voiceRefUrl(persona_id), {
    method: 'POST',
    headers: {
      'Content-Type': file.type || 'audio/wav',
      ...(token ? { 'X-Session-Token': token } : {}),
    },
    body: file,
  })
  if (!res.ok) {
    const body = await res.json().catch(() => ({}))
    throw new ApiError(res.status, body.detail || `HTTP ${res.status}`, body)
  }
  return res.json()
}

/** 写/清逐字稿：空串 = 删除（该人格改走跨语种克隆）。 */
export const setVoiceRefTranscript = (persona_id: string, text: string) =>
  config.mockEnabled
    ? Promise.resolve({ ok: true, has_transcript: !!text.trim(), chars: text.trim().length })
    : http(`/persona/${encodeURIComponent(persona_id)}/voice-ref/transcript`, {
        method: 'PUT',
        body: JSON.stringify({ text }),
      })

export const deleteVoiceRef = (persona_id: string) =>
  config.mockEnabled
    ? Promise.reject(new Error('Mock 模式不支持删除参考音'))
    : http(`/persona/${encodeURIComponent(persona_id)}/voice-ref`, { method: 'DELETE' })

/** 打断当前说话：清后端待播队列 + 停口型，并让各端停掉正在播的音频。 */
export const ttsStop = () =>
  config.mockEnabled
    ? Promise.resolve({ ok: true, cleared: 0 })
    : http('/tts/stop', { method: 'POST' })

export interface AscendedPersonaListResponse {
  personas: Array<{ persona_id: string; name: string; appearance: PersonaAppearance | null }>
  count: number
  active: string
}

export const listAscendedPersonas = () =>
  config.mockEnabled
    ? mock.mockListAscendedPersonas()
    : http<AscendedPersonaListResponse>('/persona/ascended')

// 飞升仪式：给已保存的人格盖「已飞升」里程碑（幂等，重复点不会写重复事实）。
// 向导完成页的「完成飞升」走这里——六段在保存人设时已落盘，这里只补里程碑，
// 之后管理台会显示「已飞升」徽标、2D 页随机上台也能抽到它。
export interface AscendApplyRequest {
  persona_id?: string
  mark_ascended?: boolean
  narrative?: string
  facts?: Array<{ subject: string; predicate: string; obj: string; confidence?: number; shareable?: boolean }>
  persona?: {
    identity: Record<string, unknown>
    voice: Record<string, unknown>
    values: unknown[]
    boundaries: Record<string, unknown>
    profile_private?: Record<string, unknown>
    profile_public?: Record<string, unknown>
  }
}

export interface AscendApplyResponse {
  ok: boolean
  applied: string[]
  persona_id: string
  ascended?: boolean
  already_ascended?: boolean
  note?: string
}

export interface AscendQuizResult {
  skipped: boolean
  dominant_emotion?: string
  communication_style?: string
  suggestion: { traits?: string; base_tone?: string; self_description_seed?: string }
  note?: string
}

/** 问卷式起步：几段自由回答 → 人格倾向与交流习惯建议（填进向导草稿用）。 */
export const ascendQuiz = (answers: string[]) =>
  config.mockEnabled
    ? Promise.resolve<AscendQuizResult>({ skipped: true, suggestion: {} })
    : http<AscendQuizResult>('/ascend/quiz', {
        method: 'POST', body: JSON.stringify({ answers }),
      })

/** 取消飞升（下台）：从可上台池移出，保留记忆与音色；正在直播会被撤下。 */
export const ascendUnmark = (persona_id: string) =>
  config.mockEnabled
    ? Promise.reject(new mock.GuestOnlyError('取消飞升'))
    : http<{ ok: boolean; persona_id: string; removed_markers: number;
             kicked_from_room: boolean; note: string }>(
        '/ascend/unmark', { method: 'POST', body: JSON.stringify({ persona_id }) })

export const ascendApply = (payload: AscendApplyRequest) =>
  config.mockEnabled
    ? mock.mockAscendApply(payload)
    : http<AscendApplyResponse>('/ascend/apply', { method: 'POST', body: JSON.stringify(payload) })

export const activatePersona = (persona_id: string) =>
  config.mockEnabled
    ? mock.mockActivatePersona(persona_id)
    : http('/persona/activate', { method: 'POST', body: JSON.stringify({ persona_id }) })

export const deletePersona = (persona_id: string) =>
  config.mockEnabled
    ? mock.mockActivatePersona(persona_id)  // 复用抛错（删除也是 admin）
    : http(`/persona/${encodeURIComponent(persona_id)}`, { method: 'DELETE' })

// ============ 认证 ============

export const whoami = () =>
  config.mockEnabled
    ? Promise.resolve({ account_id: 'guest', role: 'guest', authenticated: false, has_token: false, token_valid: false })
    : http<{ account_id: string; role: string; authenticated: boolean; has_token: boolean; token_valid: boolean }>('/auth/whoami')

// ============ 团队 ============

export interface TeamListResponse {
  // admin：{tid: 成员 id 数组}；guest/user 脱敏：{tid: 成员数}
  teams: Record<string, string[] | number>
}

export const listTeams = () =>
  config.mockEnabled ? mock.mockListTeams() : http<TeamListResponse>('/team/list')

export const createTeam = (team_id: string) =>
  config.mockEnabled
    ? mock.mockCreateTeam(team_id)
    : http('/team/create', { method: 'POST', body: JSON.stringify({ team_id }) })

export const assignTeam = (team_id: string, persona_id: string) =>
  config.mockEnabled
    ? mock.mockAssignTeam(team_id, persona_id)
    : http('/team/assign', { method: 'POST', body: JSON.stringify({ team_id, persona_id }) })

// ============ 讨论组 ============

export interface Group {
  name: string
  members: string[]
  created_ms: number
}

export interface GroupListResponse {
  // admin：{gid: Group}；guest/user 脱敏：{gid: 成员数}
  groups: Record<string, Group | number>
  count: number
}

export const listGroups = () =>
  config.mockEnabled ? mock.mockListGroups() : http<GroupListResponse>('/group/list')

export const createGroup = (group_id: string, name?: string, members?: string[]) =>
  config.mockEnabled
    ? mock.mockCreateGroup(group_id, name, members)
    : http('/group/create', { method: 'POST', body: JSON.stringify({ group_id, name, members }) })

export const joinGroup = (group_id: string, persona_id: string) =>
  config.mockEnabled
    ? mock.mockJoinGroup(group_id, persona_id)
    : http('/group/join', { method: 'POST', body: JSON.stringify({ group_id, persona_id }) })

export const leaveGroup = (group_id: string, persona_id: string) =>
  config.mockEnabled
    ? mock.mockLeaveGroup(group_id, persona_id)
    : http('/group/leave', { method: 'POST', body: JSON.stringify({ group_id, persona_id }) })

export const deleteGroup = (group_id: string) =>
  config.mockEnabled
    ? mock.mockDeleteGroup(group_id)
    : http('/group/delete', { method: 'POST', body: JSON.stringify({ group_id }) })

export interface GroupChatRequest {
  group_id: string
  text: string
  n?: number
  persona_id?: string
  smart?: boolean
  /** user=人格↔用户；topic=围绕主题；free=人格↔人格自由讨论 */
  mode?: 'user' | 'topic' | 'free'
  topic?: string
  /** topic/free 跑几轮（后端夹在 1~5） */
  rounds?: number
  session_id?: string
}

export interface GroupChatReply {
  persona_id: string
  ok: boolean
  reply?: string
  error?: string
  elapsed_ms?: number
  is_chain?: boolean
  round?: number
  subtopic?: string
  turn?: number
}

export interface GroupSummary {
  topic: string
  participants: string[]
  support: string[]
  oppose: string[]
  neutral: string[]
  consensus: string[]
  divergence: string[]
  open_questions: string[]
  text: string
}

export interface GroupChatResponse {
  ok: boolean
  group_id: string
  responders: string[]
  replies: GroupChatReply[]
  n: number
  smart: boolean
  chain_reply?: GroupChatReply | null
  mode?: 'user' | 'topic' | 'free'
  session_id?: string
  topic?: string
  rounds?: number
  subtopics?: string[]
  turns?: GroupChatReply[]
  summary?: GroupSummary
}

export const groupChat = (payload: GroupChatRequest) =>
  config.mockEnabled
    ? mock.mockGroupChat(payload)
    : http<GroupChatResponse>('/group/chat', { method: 'POST', body: JSON.stringify(payload) })

// ============ 讨论组回放（v1.2.0 · N2） ============

export interface GroupTurn {
  turn: number
  round: number
  persona_id: string
  role: 'user' | 'assistant'
  text: string
  subtopic?: string | null
  ts: number
}

export interface GroupSession {
  session_id: string
  topic: string | null
  mode: 'user' | 'topic' | 'free'
  rounds: number
  subtopics: string[]
  created_ms: number
  updated_ms: number
  turns: GroupTurn[]
  summary: GroupSummary | null
}

export interface GroupHistoryResponse {
  ok?: boolean
  group_id: string
  sessions: GroupSession[]
  count: number
}

export const groupHistory = (group_id: string, session_id?: string, limit = 10) =>
  config.mockEnabled
    ? Promise.resolve({ group_id, sessions: [], count: 0 } as GroupHistoryResponse)
    : http<GroupHistoryResponse>(
        `/group/history?group_id=${encodeURIComponent(group_id)}`
        + (session_id ? `&session_id=${encodeURIComponent(session_id)}` : '')
        + `&limit=${limit}`,
      )

// ============ 记忆 ============

export interface MemoryStats {
  episodic: number
  semantic: number
  archived: number
  rejected_writes: number
}

// 手动删一条记忆：删了就不再参与检索/列表（"不记得"），但后端 memory_audit
// 留 delete 痕迹。此前只有存储层 delete()、没有出口——记忆只能看不能删。
export const deleteMemory = (table: 'episodic' | 'semantic', rowId: number | string) =>
  config.mockEnabled
    ? Promise.resolve({ ok: true, table, row_id: rowId, deleted: true })
    : http<{ ok: boolean; table: string; row_id: number; deleted: boolean }>(
        `/memory/${table}/${rowId}`, { method: 'DELETE' })

export const memoryStats = () =>
  config.mockEnabled ? mock.mockMemoryStats() : http<MemoryStats>('/memory/stats')

export const memoryRecall = (query: string, top_k = 5) =>
  config.mockEnabled
    ? mock.mockMemoryRecall(query)
    : http<{ text: string; truncated: boolean; elapsed_ms: number }>(
        `/memory/recall?query=${encodeURIComponent(query)}&top_k=${top_k}`
      )

// 召回明细：同一次检索的逐条版本（为什么召回到它、多少分、多久以前）。
// 只读，不改记忆；页面用它解释召回，而不是只显示一段拼好的文本。
export interface RecallDetailItem {
  kind: string
  row_id: number
  ts: number
  age_days: number
  text: string
  score: number
  salience: number
  confidence: number
  reasons: string[]
  why: string
}

export interface RecallDetail {
  query: string
  elapsed_ms: number
  truncated: boolean
  scope: { persona_id: string | null; team_id: string | null }
  counts: { episodic: number; semantic: number; total: number }
  summary: string[]
  items: RecallDetailItem[]
  relational: Record<string, unknown>
}

export const memoryRecallDetail = (query: string, top_k = 5) =>
  config.mockEnabled
    ? Promise.resolve<RecallDetail>({
        query, elapsed_ms: 0, truncated: false,
        scope: { persona_id: null, team_id: null },
        counts: { episodic: 0, semantic: 0, total: 0 }, summary: [],
        items: [], relational: {},
      })
    : http<RecallDetail>(
        `/memory/recall/detail?query=${encodeURIComponent(query)}&top_k=${top_k}`
      )

// persona_id：多人格地基。不传则后端归 _default；飞升页编辑某人格时必须传，
// 否则「核心记忆/自我叙事」会错归到默认人格名下。
export const writeFact = (
  subject: string, predicate: string, obj: string,
  confidence = 0.9, shareable = false, persona_id?: string,
) =>
  config.mockEnabled
    ? mock.mockWriteFact(subject, predicate, obj)
    : http('/memory/fact', {
        method: 'POST',
        body: JSON.stringify({ subject, predicate, obj, confidence, shareable, persona_id }),
      })

export const writeNarrative = (text: string, persona_id?: string) =>
  config.mockEnabled
    ? mock.mockWriteNarrative(text)
    : http('/memory/narrative', { method: 'POST', body: JSON.stringify({ text, persona_id }) })

// ============ 聊天室 ============

/** 亲密榜条目。字段与后端 `GET /room/fans` 真实响应对齐
 *  （main.py:2108：nickname/title/intimacy/danmaku_count/picked_count/weight）。 */
export interface Fan {
  user_id: string
  nickname: string
  title: string
  intimacy: number
  danmaku_count: number
  picked_count: number
  weight: number
}

export const roomFans = (limit = 20) =>
  config.mockEnabled ? mock.mockRoomFans(limit) : http<{ fans: Fan[] }>(`/room/fans?limit=${limit}`)

export const roomAnnounce = (text: string) =>
  config.mockEnabled
    ? mock.mockRoomAnnounce(text)
    : http('/room/announce', { method: 'POST', body: JSON.stringify({ text }) })

// ============ 流水线 ============

export interface PipelineItem {
  key: string
  title: string
  ready: boolean
  kind: string
  note: string
  missing?: string[]
}

export interface PipelineStep {
  key: string
  title: string
  note: string
  running: boolean
}

export interface PipelineStatus {
  items?: PipelineItem[]
  ready: number
  total?: number
  blocking: number
  manual_blocking?: number
  steps: PipelineStep[]
}

export const pipelineStatus = () =>
  config.mockEnabled ? mock.mockPipelineStatus() : http<PipelineStatus>('/pipeline/status')

export const pipelineRun = (step: string) =>
  config.mockEnabled
    ? mock.mockPipelineRun(step)
    : http('/pipeline/run', { method: 'POST', body: JSON.stringify({ step }) })

export interface PipelineLog {
  step: string
  running: boolean
  log: string[]
  done: boolean
  returncode: number | null
  title?: string
  note?: string
}

/** 轮询某步骤的输出日志（admin）。跑完读走最终态后后端会清理，允许重跑。 */
export const pipelineLog = (step: string, tail = 200) =>
  http<PipelineLog>(`/pipeline/log?step=${encodeURIComponent(step)}&tail=${tail}`)

// ============ 快照 / 回退（三备份容灾） ============
// 昨天=锚点快照（只读），今天=活动副本。回退是整份（人格+记忆），不做细粒度。

export interface SnapshotMeta {
  snapshot_id: string
  persona_id: string
  created_at: number
  git_commit?: string
  note?: string
  rows?: { episodic: number; semantic: number }
}

export const listSnapshots = (persona_id?: string) =>
  http<{ snapshots: SnapshotMeta[]; count: number }>(
    '/persona/snapshots' + (persona_id ? `?persona_id=${encodeURIComponent(persona_id)}` : '')
  )

/** 手动打锚点（admin）。建议在改人格 / 升 prompt / 开自主循环前打一发。 */
export const createSnapshot = (persona_id: string, note = '') =>
  http<{ ok: boolean; snapshot: SnapshotMeta }>('/persona/snapshots', {
    method: 'POST', body: JSON.stringify({ persona_id, note }),
  })

/** 完整回退到指定快照（admin）：人格+记忆整份退回。 */
export const rollbackSnapshot = (snapshot_id: string) =>
  http<{ ok: boolean; snapshot_id?: string; persona_id?: string; memory_restored?: any }>(
    '/persona/rollback', { method: 'POST', body: JSON.stringify({ snapshot_id }) }
  )

// ============ IP 项目集（一台 IP 的全部角色 → 校验 → 灌库） ============
// 状态机：draft → building → ready → applied，archived 可硬删。
// 角色状态机：empty → drafted → validated → seeded。
// RBAC：user 只能看自己的；灌库（apply）仅 admin；guest 一律 403。

export interface IpProject {
  project_id: string
  account_id: string
  name: string
  slug: string
  description: string
  state: 'draft' | 'building' | 'ready' | 'applied' | 'archived'
  team_name: string
  shared_facts: any[]
  applied_at: string | null
  applied_by: string | null
  apply_count: number
  created_at: string | null
  updated_at: string | null
}

/** 角色就绪度：内在（人格）/ 声音 / 外貌 三维度，全 ✓ 才是完整数字人。 */
export interface IpReadiness {
  persona: boolean
  voice: boolean
  appearance: boolean
  full_digital_human: boolean
  capabilities: string[]
  label: string
}

export interface IpCharacter {
  char_id: string
  project_id: string
  persona_id: string
  name: string
  role_desc: string
  state: 'empty' | 'drafted' | 'validated' | 'seeded'
  identity: Record<string, any>
  voice: Record<string, any>
  values: string[]
  boundaries: Record<string, any>
  profile_private: Record<string, any>
  profile_public: Record<string, any>
  facts: any[]
  validation: { ok?: boolean; errors?: string[]; warnings?: string[]; checked_at?: number } | null
  voice_model_id: string | null
  portrait_path: string | null
  readiness: IpReadiness
  created_at: string | null
  updated_at: string | null
}

export interface IpDraftPayload {
  identity: Record<string, any>
  voice: Record<string, any>
  values: string[]
  boundaries: Record<string, any>
  profile_private?: Record<string, any>
  profile_public?: Record<string, any>
  facts?: Array<Record<string, any>>
}

export const createIpProject = (payload: { name: string; slug: string; description?: string; team_name?: string }) =>
  http<{ ok: boolean; project: IpProject }>('/ip/project', {
    method: 'POST', body: JSON.stringify(payload),
  })

export const listIpProjects = (state?: string) =>
  http<{ ok: boolean; projects: IpProject[]; role: string; account_id: string }>(
    '/ip/project/list' + (state ? `?state=${encodeURIComponent(state)}` : '')
  )

export const getIpProject = (project_id: string) =>
  http<{ ok: boolean; project: IpProject; characters: IpCharacter[] }>(
    `/ip/project/${encodeURIComponent(project_id)}`
  )

export const addIpCharacter = (project_id: string, payload: { persona_id: string; name: string; role_desc?: string }) =>
  http<{ ok: boolean; character: IpCharacter; project_state: string }>(
    `/ip/project/${encodeURIComponent(project_id)}/character`,
    { method: 'POST', body: JSON.stringify(payload) }
  )

export const saveIpDraft = (char_id: string, payload: IpDraftPayload) =>
  http<{ ok: boolean; character: IpCharacter }>(
    `/ip/character/${encodeURIComponent(char_id)}/draft`,
    { method: 'POST', body: JSON.stringify(payload) }
  )

/** 关联音色模型（传 null = 解除）。只有 ready/published 的模型可关联。 */
export const linkIpVoice = (char_id: string, voice_model_id: string | null) =>
  http<{ ok: boolean; character: IpCharacter }>(
    `/ip/character/${encodeURIComponent(char_id)}/link_voice`,
    { method: 'POST', body: JSON.stringify({ voice_model_id }) }
  )

/** 关联 Live2D 立绘（传 null = 解除）。 */
export const linkIpAppearance = (char_id: string, portrait_path: string | null) =>
  http<{ ok: boolean; character: IpCharacter }>(
    `/ip/character/${encodeURIComponent(char_id)}/link_appearance`,
    { method: 'POST', body: JSON.stringify({ portrait_path }) }
  )

export const validateIpProject = (project_id: string) =>
  http<{
    ok: boolean; project_id: string; project_state: string
    results: Array<{ char_id: string; persona_id: string; name: string; ok: boolean; errors?: string[]; warnings?: string[] }>
  }>(`/ip/project/${encodeURIComponent(project_id)}/validate`, { method: 'POST' })

/** 一键灌库（admin）：写全局人格 + 事实 + 团队经历，并挂团队。 */
export const applyIpProject = (project_id: string) =>
  http<Record<string, any>>(`/ip/project/${encodeURIComponent(project_id)}/apply`, { method: 'POST' })

export const archiveIpProject = (project_id: string) =>
  http<{ ok: boolean; project: IpProject }>(
    `/ip/project/${encodeURIComponent(project_id)}/archive`, { method: 'POST' }
  )

export const deleteIpProject = (project_id: string) =>
  http<{ ok: boolean; project_id: string; deleted: boolean }>(
    `/ip/project/${encodeURIComponent(project_id)}`, { method: 'DELETE' }
  )

export interface IpAuditRow {
  ts: string
  char_id: string | null
  action: string
  actor: string
  old_state: string | null
  new_state: string | null
  detail: any
}

export const ipProjectAudit = (project_id: string, limit = 50) =>
  http<{ ok: boolean; project_id: string; audit: IpAuditRow[] }>(
    `/ip/project/${encodeURIComponent(project_id)}/audit?limit=${limit}`
  )

/** 音色模型下拉用：只取 id/名字/状态（详情页另有自己的接口）。 */
export interface VoiceModelBrief {
  model_id: string
  name: string
  state: string
  base_engine?: string
  persona_id?: string | null
}

export const voiceModelList = () =>
  http<{ models: VoiceModelBrief[] }>('/voice/model/list')

// ============ 急停 + 明天沙箱（三备份容灾 · 批 3/4） ============
// 急停 = 人格只读降级（与内容红线两闸正交）；沙箱 = 明天档修改提案管线：
// 提案 → 审核器预审 → 人工终审（promote 晋级前自动打锚点）。
// RBAC：读草案/读提案 user+；拉闸/复位/提案/终审/沙箱对话 admin。
// 访客演示模式（mock）下本页整体不可用，故这里不做 mock 兜底。

export interface KillSwitchState {
  tripped: boolean
  reason: string
  ts: number
  auto_threshold: number | null
  recent_hits: number
}

export interface KillSwitchResponse {
  ok: boolean
  kill_switch: KillSwitchState
  redline_stats: Record<string, number>
  note: string
}

/** 查急停状态（admin）。 */
export const killSwitchStatus = () =>
  http<KillSwitchResponse>('/system/kill-switch', {
    method: 'POST', body: JSON.stringify({ action: 'status' }),
  })

/** 拉闸（admin）：所有自主人格压回只读档，拒绝自主写。 */
export const killSwitchTrip = (reason = '') =>
  http<KillSwitchResponse>('/system/kill-switch', {
    method: 'POST', body: JSON.stringify({ action: 'trip', reason }),
  })

/** 复位（admin，确认处理完毕后手动恢复；重启也会自动复位）。 */
export const killSwitchReset = () =>
  http<KillSwitchResponse>('/system/kill-switch', {
    method: 'POST', body: JSON.stringify({ action: 'reset' }),
  })

export interface SandboxReviewer {
  reviewer_id: string
  installed: boolean
  builtin_yaml: string
}

export const sandboxReviewer = () => http<SandboxReviewer>('/system/sandbox/reviewer')

/** 灌审核器人格（admin，幂等：已存在不覆盖）。 */
export const sandboxReviewerInstall = () =>
  http<{ ok: boolean; reviewer_id: string; created: boolean; note: string }>(
    '/system/sandbox/reviewer/install', { method: 'POST' },
  )

export interface SandboxReview {
  verdict?: string                 // approve | reject | needs_human
  reasons?: string[]
  risks?: string[]
  reviewed_at?: number
  reviewer?: string
}

export interface SandboxProposal {
  proposal_id: string
  persona_id: string
  reason: string
  proposer: string
  created_at: number
  status: string                   // pre_review | approved | needs_human | rejected | applied | discarded
  diff: string
  identity_name?: string
  auto_review?: SandboxReview | null
  human_review?: { action: string; approver: string; note: string; at: number } | null
}

export interface SandboxProposalDetail extends SandboxProposal {
  old_yaml: string
  new_yaml: string
}

export interface SandboxDraftResponse {
  persona_id: string
  has_draft: boolean
  draft_yaml: string | null
  /** 今天档六段全文；仅 admin 返回，user 为 null。 */
  today_yaml?: string | null
  proposals: SandboxProposal[]
}

export const sandboxDraft = (persona_id: string) =>
  http<SandboxDraftResponse>(`/system/sandbox/draft?persona_id=${encodeURIComponent(persona_id)}`)

export const sandboxProposals = (persona_id?: string, status?: string) => {
  const q = new URLSearchParams()
  if (persona_id) q.set('persona_id', persona_id)
  if (status) q.set('status', status)
  const qs = q.toString()
  return http<{ proposals: SandboxProposal[]; count: number }>(
    `/system/sandbox/proposals${qs ? `?${qs}` : ''}`,
  )
}

/** 读单个提案全文（含 old/new yaml、diff、审核记录）。 */
export const sandboxProposal = (proposal_id: string, persona_id: string) =>
  http<SandboxProposalDetail>(
    `/system/sandbox/proposals/${encodeURIComponent(proposal_id)}?persona_id=${encodeURIComponent(persona_id)}`,
  )

/** 提交明天档修改提案（admin）：服务端校验 → 更新草案 → diff → 自动预审。 */
export const sandboxPropose = (payload: {
  persona_id: string
  new_yaml: string
  reason?: string
  auto_review?: boolean
}) =>
  http<{ ok: boolean; proposal: SandboxProposalDetail; auto_review: SandboxReview | null }>(
    '/system/sandbox/propose', { method: 'POST', body: JSON.stringify(payload) },
  )

/** 人工终审（admin）：promote 晋级进今天档 / reject / discard。 */
export const sandboxDecide = (payload: {
  proposal_id: string
  persona_id: string
  action: 'promote' | 'reject' | 'discard'
  note?: string
}) =>
  http<{ ok: boolean; proposal: SandboxProposal; snapshot: SnapshotMeta | null }>(
    '/system/sandbox/decide', { method: 'POST', body: JSON.stringify(payload) },
  )

/** 沙箱对话（admin）：与明天档人格隔离对谈；无云端配置后端报 503。 */
export const sandboxChat = (persona_id: string, text: string) =>
  http<{ ok: boolean; persona_id: string; reply: string; used_draft: boolean; memory_used: boolean }>(
    '/system/sandbox/chat', { method: 'POST', body: JSON.stringify({ persona_id, text }) },
  )

// ============ 唱歌 ============

export interface SingStatus {
  queue: Array<{ user: string; song: string; ts: number }>
  current?: { user: string; song: string }
}

export const singStatus = () =>
  config.mockEnabled ? mock.mockSingStatus() : http<SingStatus>('/sing/status')

// ⚠️ 后端契约是 {title, lyrics}（见 services/api/main.py 的 SingRequestBody），
//    此前这里写成 {user, song} 属于漂移——没人调用所以没暴露。点歌搬进聊天室时修正。
export const singRequest = (title: string, lyrics: string) =>
  config.mockEnabled
    ? mock.mockSingRequest(title, lyrics)
    : http('/sing/request', { method: 'POST', body: JSON.stringify({ title, lyrics }) })

export const singClear = () =>
  config.mockEnabled ? mock.mockSingClear() : http('/sing/clear', { method: 'POST' })

// ============ 情绪 ============

export interface Emotion {
  name: string
  intensity: number
}

export const driveEmotions = () =>
  config.mockEnabled ? mock.mockDriveEmotions() : http<{ emotions: Emotion[] }>('/drive/emotions')

/** 情绪驾驶舱：让数字人带指定情绪说一句话。对齐后端 DriveEmotionRequest：
 *  text 必填（要说的话）、expr 必填（8 情绪标签之一）、intensity 缺省 0.85。
 *  旧签名 (emotion, intensity) 与后端字段对不上，调用必 422（2026-11-16 审查）。 */
export const setEmotion = (text: string, expr: string, intensity = 0.85) =>
  config.mockEnabled
    ? mock.mockSetEmotion(text, expr, intensity)
    : http('/drive/emotion', { method: 'POST', body: JSON.stringify({ text, expr, intensity }) })

// ============ TTS ============

export interface TtsSpeakOptions {
  expr?: string            // 强制情绪（不给则后端按文本自动分析）
  intensity?: number       // 0~1
  broadcast?: boolean      // true = 同时广播到 /ws/drive，数字人当场开口+对口型
}

export const ttsSpeak = (text: string, persona_id?: string, opts?: TtsSpeakOptions) =>
  config.mockEnabled
    ? mock.mockTtsSpeak(text)
    : http('/tts/speak', {
        method: 'POST',
        body: JSON.stringify({ text, persona_id, ...(opts || {}) }),
      })

// ============ 和主播说话（文本进 · 主播语音回） ============

export interface RoomSayResponse {
  ok: boolean
  utterance_id: string   // 串起这次回复的文字 / 音频 / 情绪 / 口型
  reply: string
  status: string
  elapsed_ms: number
  persona_id: string
  session_id: string
}

export const roomSay = (text: string, session_id?: string) =>
  config.mockEnabled
    ? Promise.resolve({
        ok: true, utterance_id: 'mock-say', reply: `（mock）我听到你说：${text}`,
        status: 'ok', elapsed_ms: 10, persona_id: 'da_feiyu',
        session_id: session_id || 'room:local',
      } as RoomSayResponse)
    : http<RoomSayResponse>('/room/say', {
        method: 'POST',
        body: JSON.stringify({ text, session_id }),
      })

// ============ 直播间上台人格（谁在播） ============

export interface RoomPersonaResponse {
  persona_id: string   // 上台人格；空串 = 跟随全局激活人格
  effective: string    // 实际生效的那个（翻牌回复按它生成措辞与音色）
  active: string       // 全局激活人格
}

export const getRoomPersona = () =>
  config.mockEnabled
    ? mock.mockGetRoomPersona()
    : http<RoomPersonaResponse>('/room/persona')

/** 切换直播间上台人格。传空串 = 恢复跟随全局激活人格。 */
export const setRoomPersona = (persona_id: string) =>
  config.mockEnabled
    ? mock.mockSetRoomPersona(persona_id)
    : http<RoomPersonaResponse>('/room/persona', { method: 'POST', body: JSON.stringify({ persona_id }) })

// ============ 自主循环（三备份容灾 · 批 5 + 心跳） ============

export interface InnerStateData {
  energy: number
  mood: number
  social: number
  last_drift_ts: number
  last_interaction_ts: number
  last_proactive_ts: number
  proactive_hour_counts: Record<string, number>
  last_reflect_ts: number
}

export interface AutonomyStateResponse {
  persona_id: string
  state: InnerStateData
  can_speak: boolean
  speak_reason: string
  can_reflect: boolean
  reflect_reason: string
  kill_switch: boolean
  limits: { min_interval_s: number; max_per_hour: number; speak_threshold: number }
}

/** 内在状态（user+）：漂移推进后的只读视图 + 开口/反思判定。 */
export const autonomyState = (persona_id?: string) =>
  config.mockEnabled
    ? mock.mockAutonomyState(persona_id)
    : http<AutonomyStateResponse>(
        `/autonomy/state${persona_id ? `?persona_id=${encodeURIComponent(persona_id)}` : ''}`
      )

export interface AutonomyHeartbeatStatus {
  ok: boolean
  enabled: boolean
  running: boolean
  interval_s: number
  jitter_ratio: number
  beat_count: number
  last_beat_ts: number
  last_error: string
  speak: boolean
}

/** 心跳状态（admin）。 */
export const autonomyHeartbeat = () =>
  config.mockEnabled
    ? mock.mockAutonomyHeartbeat()
    : http<AutonomyHeartbeatStatus>('/autonomy/heartbeat')

/** 心跳启停（admin，运行期切换；返回快照含 running/beat_count）。 */
export const autonomyHeartbeatStart = () =>
  config.mockEnabled
    ? Promise.reject(new mock.GuestOnlyError('心跳启动'))
    : http<AutonomyHeartbeatStatus>('/autonomy/heartbeat/start', { method: 'POST' })

export const autonomyHeartbeatStop = () =>
  config.mockEnabled
    ? Promise.reject(new mock.GuestOnlyError('心跳停止'))
    : http<AutonomyHeartbeatStatus>('/autonomy/heartbeat/stop', { method: 'POST' })

export interface AutonomyTickResponse {
  ok: boolean
  persona_id: string
  state: InnerStateData
  reflected: boolean
  reflect_note: string
  proactive: string | null
  proactive_reason: string
  notes: string[]
}

/** 手动一拍自主循环（admin）。 */
export const autonomyTick = (persona_id?: string, speak = false) =>
  config.mockEnabled
    ? Promise.reject(new mock.GuestOnlyError('手动节拍'))
    : http<AutonomyTickResponse>('/autonomy/tick', {
        method: 'POST',
        body: JSON.stringify({ persona_id: persona_id ?? null, speak }),
      })

// ============ 自迭代提案（明天档）============
// 提案由 CLI 生成（scripts/propose_code_change.py），这里只负责「看见 + 裁决」。
// 关键语义：ready 是唯一可合入的状态；预审否决（review_rejected）不能从这里
// 救回来——要推翻预审得重新提案，否则预审就成了装饰。

export interface ProposalSummary {
  proposal_id: string
  persona_id: string
  stance: string
  task: string
  status: string
  files: string[]
  added: number
  removed: number
  gate_ok: boolean
  intent_change: boolean
  intent_files: string[]
  tests_green: boolean
  tests_summary: string
  review_verdict: string
  risk_count: number
  created_ts: number
}

export interface ProposalReview {
  verdict?: string
  reasons?: string[]
  risks?: string[]
  reviewer?: string
}

export interface ProposalDetail extends ProposalSummary {
  worktree: string
  diff: string
  gate_reasons: string[]
  risks: string[]
  review: ProposalReview
  tests?: { green: boolean; summary: string; tail: string }
  can_apply: boolean
  can_discard: boolean
  worktree_alive: boolean
}

export interface ProposalListResponse {
  ok: boolean
  items: ProposalSummary[]
  total: number
}

export const getProposalList = (persona_id = '', status = '') => {
  if (config.mockEnabled) return Promise.resolve<ProposalListResponse>({ ok: true, items: [], total: 0 })
  const q = new URLSearchParams()
  if (persona_id) q.set('persona_id', persona_id)
  if (status) q.set('status', status)
  const qs = q.toString()
  return http<ProposalListResponse>(`/proposal/list${qs ? `?${qs}` : ''}`)
}

export const getProposal = (proposal_id: string) =>
  config.mockEnabled
    ? Promise.reject(new mock.GuestOnlyError('查看提案'))
    : http<ProposalDetail & { ok: boolean }>(`/proposal/${encodeURIComponent(proposal_id)}`)

export const applyProposal = (proposal_id: string) =>
  config.mockEnabled
    ? Promise.reject(new mock.GuestOnlyError('合入提案'))
    : http<{ ok: boolean; detail: string; status: string }>(
        `/proposal/${encodeURIComponent(proposal_id)}/apply`, { method: 'POST' })

export const discardProposal = (proposal_id: string) =>
  config.mockEnabled
    ? Promise.reject(new mock.GuestOnlyError('丢弃提案'))
    : http<{ ok: boolean; status: string }>(
        `/proposal/${encodeURIComponent(proposal_id)}/discard`, { method: 'POST' })

export interface ProposalCreateBody {
  persona_id: string
  task: string
  files: string[]
  tests?: string[] | null
  patch?: boolean
}

export interface ProposalJob {
  ok: boolean
  job_id: string
  status: 'queued' | 'running' | 'done' | 'failed'
  proposal_id: string
  error: string
  elapsed_s?: number
}

/** 发起提案：立刻返回 job_id，生成在后台跑（十几到几十秒）。 */
export const createProposal = (body: ProposalCreateBody) =>
  config.mockEnabled
    ? Promise.reject(new mock.GuestOnlyError('发起提案'))
    : http<{ ok: boolean; job_id: string; status: string; note: string }>(
        '/proposal/create', { method: 'POST', body: JSON.stringify(body) })

export const getProposalJob = (job_id: string) =>
  config.mockEnabled
    ? Promise.reject(new mock.GuestOnlyError('查提案进度'))
    : http<ProposalJob>(`/proposal/job/${encodeURIComponent(job_id)}`)

/** 回滚一次已合入的改动：只动这笔提案碰过的文件，不碰别的未提交改动。 */
export const rollbackProposal = (proposal_id: string) =>
  config.mockEnabled
    ? Promise.reject(new mock.GuestOnlyError('回滚提案'))
    : http<{ ok: boolean; detail: string; status: string; snap_id: string }>(
        `/proposal/${encodeURIComponent(proposal_id)}/rollback`, { method: 'POST' })

/** 「今天」：当前基线 + 待办概况。只读聚合，不跑测试、不改状态。 */
export interface TodayState {
  ok: boolean
  code: { branch: string; head: string; dirty_files: number; staged_files: number }
  proposals: { ready: number; applied_uncommitted: number }
  snapshots: { count: number; latest_ts: number }
  tests: { ts: number; passed: number; failed: number; skipped: number;
           collected: number; age_h: number; stale: boolean } | null
  runtime: { uptime_s: number; autonomy_enabled: boolean }
}

export const getProposalToday = () =>
  config.mockEnabled
    ? Promise.resolve<TodayState>({
        ok: true,
        code: { branch: '-', head: '-', dirty_files: 0, staged_files: 0 },
        proposals: { ready: 0, applied_uncommitted: 0 },
        snapshots: { count: 0, latest_ts: 0 },
        tests: null,
        runtime: { uptime_s: 0, autonomy_enabled: false },
      })
    : http<TodayState>('/proposal/today/state')

export interface SnapshotItem {
  snap_id: string
  ts: number
  proposal_id: string
  persona_id: string
  files: string[]
  head: string
  note: string
}

/** 「昨天」：每次合入前自动打的文件快照（可退回的落点）。 */
export const getProposalSnapshots = (limit = 30) =>
  config.mockEnabled
    ? Promise.resolve<{ ok: boolean; items: SnapshotItem[]; total: number }>(
        { ok: true, items: [], total: 0 })
    : http<{ ok: boolean; items: SnapshotItem[]; total: number }>(
        `/proposal/snapshot/list?limit=${limit}`)

// ============ WebSocket ============
// 页面的 WS 各自建立（RoomPage / Vtuber2DPage 按业务需要自建连接与重连），
// 这里不再提供通用封装——曾有的 wsURL/openWS 无人调用，是死代码（2026-10-30 删除）。
