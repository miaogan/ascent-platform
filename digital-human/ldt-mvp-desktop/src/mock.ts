// Mock 数据层：访客演示模式（对齐 RBAC guest 档位）
// 定位：后端未连接时，只展示「访客能看的公开内容」——不是全功能模拟。
// guest 可见（GET 公开脱敏）：health / 人格卡(脱敏) / 团队计数 / 讨论组列表 /
//   情绪列表 / 唱歌队列状态 / 投票公告
// guest 不可见（user+/admin）：记忆 / 亲密榜 / 任何写操作 / 音色工厂 / IP 工厂 /
//   流水线 / 飞升 / 人格编辑 —— 这些在 mock 模式下返回 null 或抛 GuestOnlyError，
//   由页面层显示「访客模式：此功能需后端在线 + 登录」占位。
// 所有数据保存在内存中，刷新页面后重置；全部原创，无 IP 关联。

import type {
  HealthResponse, PersonaData, PersonaListResponse, AscendedPersonaListResponse,
  TeamListResponse, GroupListResponse,
  SingStatus, Emotion,
} from './api'

// ============ Mock 状态 ============

let mockMode = false

// 访客可见的健康检查（脱敏：不暴露 memory_backend / 资源路径细节）
let mockHealth: HealthResponse = {
  ok: true,
  version: '0.1.0-demo',
  uptime_s: 0,
  cortex: true,
  memory_path: ':demo:',
  memory: {},  // 访客看不到记忆统计细节
  reasoner: 'llm',
  tts: { will_speak: true, engine: 'demo', loaded: true, reason: '访客演示模式' },
  drive: { rate_hz: 50, source: 'synthetic', viseme: true, a2d: true },
  llm_chain: ['demo-llm'],
}

// 访客可见的人格列表（只 id，不含六段——对齐 GET /persona/list 脱敏）
let mockPersonas: string[] = ['alpha', 'beta', 'gamma']

// 访客可见的人格卡（脱敏：只有 name + 一句描述——对齐 GET /persona 的 public_card）
const MOCK_PUBLIC_CARDS: Record<string, { name: string; description: string }> = {
  alpha: { name: 'Alpha', description: '沉静温和的数字存在，喜欢探讨本质问题。' },
  beta: { name: 'Beta', description: '直来直去的行动派，讨厌虚的。' },
  gamma: { name: 'Gamma', description: '从数据角度看世界的观察者。' },
}

// 访客可见的团队（只计数——对齐 GET /team/list 脱敏 {team_id: count}）
let mockTeams: Record<string, number> = {
  team_alpha: 3,
  team_beta: 2,
}

// 访客可见的讨论组（只 id + 名称，不含成员明细——对齐 GET /group/list 脱敏）
let mockGroups: Record<string, { name: string }> = {
  general: { name: '综合讨论' },
  tech: { name: '技术茶话会' },
}

// 访客可见的唱歌队列状态（对齐 GET /sing/status 公开）
let mockSing: SingStatus = {
  queue: [
    { user: '访客A', song: '示例歌曲一', ts: Date.now() - 300000 },
    { user: '访客B', song: '示例歌曲二', ts: Date.now() - 120000 },
  ],
  current: { user: '访客C', song: '示例歌曲三' },
}

// 访客可见的情绪标签列表（对齐 GET /drive/emotions 公开）
let mockEmotions: Emotion[] = [
  { name: 'neutral', intensity: 1.0 }, { name: 'happy', intensity: 0.8 },
  { name: 'sad', intensity: 0.6 }, { name: 'angry', intensity: 0.9 },
  { name: 'excited', intensity: 0.85 }, { name: 'tired', intensity: 0.4 },
]

// 访客可见的内在状态演示卡（脱敏：demo 数值，全部原创，无 IP 关联；
// 对齐 GET /autonomy/state——真实端点是 user+，mock 层给一帧静态演示）
const MOCK_AUTONOMY_STATE = {
  persona_id: 'demo',
  state: {
    energy: 0.72, mood: 0.61, social: 0.42,
    last_drift_ts: Date.now() - 60_000, last_interaction_ts: 0,
    last_proactive_ts: 0, proactive_hour_counts: {}, last_reflect_ts: 0,
  },
  can_speak: false, speak_reason: 'social_low',
  can_reflect: true, reflect_reason: 'ok',
  kill_switch: false,
  limits: { min_interval_s: 1800, max_per_hour: 3, speak_threshold: 0.7 },
}

// ============ Mock 控制 ============

export function enableMock() { mockMode = true }
export function disableMock() { mockMode = false }
export function isMockMode() { return mockMode }

/** guest 不可见的功能在 mock 模式下抛这个错，页面层捕获后显示占位提示。 */
export class GuestOnlyError extends Error {
  constructor(feature: string) {
    super(`访客演示模式不展示「${feature}」——此功能需后端在线 + 登录账号`)
    this.name = 'GuestOnlyError'
  }
}

// ============ Mock 实现（仅 guest 可见的公开端点） ============

export const mockHealthFn = (): Promise<HealthResponse> => Promise.resolve({ ...mockHealth })

/** 访客看人格卡：脱敏版——raw 是空对象（admin 才能看六段原文），只回 public_card。 */
export const mockGetPersona = (): Promise<any> => {
  const card = MOCK_PUBLIC_CARDS[mockPersonas[0]] || MOCK_PUBLIC_CARDS.alpha
  return Promise.resolve({
    valid: true,
    raw: {  // guest 看不到内容——空对象占位，类型对齐 PersonaData 但全为空
      identity: { name: card.name, self_description: '', origin: '' },
      voice: { base_tone: '', sentence_length: '', verbal_tics: [], forbidden_phrases: [] },
      values: [],
      boundaries: { refuse_when_asked_if_ai: '', sensitive_topics: [] },
    },
    public_card: { ...card },
    // 注意：故意不回 prompt_private / prompt_public —— 那是 admin 才能看的
  })
}

/** 访客看人格列表：只 id + name（脱敏）。 */
export const mockListPersonas = (): Promise<PersonaListResponse> => Promise.resolve({
  personas: [...mockPersonas],
  active: mockPersonas[0],
})

/** 离线演示：假定 mockPersonas 里前两个是「已飞升」的，供 2D 页随机抽人。 */
/** 飞升仪式（mock）：本地演示只回 ok，不写任何状态。 */
export const mockAscendApply = (payload: { persona_id?: string }) =>
  Promise.resolve({
    ok: true,
    applied: ['milestone'],
    persona_id: payload.persona_id || mockPersonas[0] || 'mock',
    ascended: true,
    already_ascended: false,
    note: '（mock）飞升完成',
  })

export const mockListAscendedPersonas = (): Promise<AscendedPersonaListResponse> =>
  Promise.resolve({
    // 前两个假定已配外观（演示「档案配色」），其余让前端走派生兜底
    personas: mockPersonas.slice(0, 2).map((p, i) => ({
      persona_id: p, name: p,
      appearance: i === 0 ? { hair: '#7a5aa8', eye: '#4f86d6', cloth: '#8fd3f4' } : null,
    })),
    count: Math.min(2, mockPersonas.length),
    active: mockPersonas[0],
  })

/** 访客看团队：{team_id: 成员数}（对齐后端 guest 脱敏，不含成员明细）。 */
export const mockListTeams = (): Promise<TeamListResponse> =>
  Promise.resolve({ teams: { ...mockTeams } })

/** 访客看讨论组：{group_id: 成员数}（对齐后端 guest 脱敏，不含名称与成员明细）。 */
export const mockListGroups = (): Promise<GroupListResponse> => Promise.resolve({
  groups: Object.fromEntries(
    Object.entries(mockGroups).map(([k]) => [k, 2])
  ),
  count: Object.keys(mockGroups).length,
})

/** 访客看唱歌队列状态（公开）。 */
export const mockSingStatus = (): Promise<SingStatus> => Promise.resolve({ ...mockSing })

/** 访客看情绪标签列表（公开）。 */
export const mockDriveEmotions = (): Promise<{ emotions: Emotion[] }> => Promise.resolve({ emotions: [...mockEmotions] })

/** 访客看内在状态演示卡（脱敏静态帧；对齐 GET /autonomy/state 形状）。 */
export const mockAutonomyState = (_persona_id?: string): Promise<any> =>
  Promise.resolve({
    ...MOCK_AUTONOMY_STATE,
    state: { ...MOCK_AUTONOMY_STATE.state },
    limits: { ...MOCK_AUTONOMY_STATE.limits },
  })

/** 心跳状态是 admin 功能：访客演示模式不可见。 */
export const mockAutonomyHeartbeat = (): Promise<any> =>
  Promise.reject(new GuestOnlyError('自主心跳'))

// ============ 以下功能 guest 不可见，mock 模式下抛 GuestOnlyError ============
// 页面层应捕获后显示占位提示，而不是假装能用。
// 签名统一为 (...args: any[]) 兼容调用方传参（参数被忽略，统一抛错）。

export const mockChat = (..._args: any[]) => Promise.reject(new GuestOnlyError('对话'))
export const mockSavePersona = (..._args: any[]) => Promise.reject(new GuestOnlyError('人格编辑'))
export const mockActivatePersona = (..._args: any[]) => Promise.reject(new GuestOnlyError('切换人格'))
export const mockCreateTeam = (..._args: any[]) => Promise.reject(new GuestOnlyError('团队管理'))
export const mockAssignTeam = (..._args: any[]) => Promise.reject(new GuestOnlyError('团队管理'))
export const mockCreateGroup = (..._args: any[]) => Promise.reject(new GuestOnlyError('讨论组管理'))
export const mockJoinGroup = (..._args: any[]) => Promise.reject(new GuestOnlyError('讨论组管理'))
export const mockLeaveGroup = (..._args: any[]) => Promise.reject(new GuestOnlyError('讨论组管理'))
export const mockDeleteGroup = (..._args: any[]) => Promise.reject(new GuestOnlyError('讨论组管理'))
export const mockGroupChat = (..._args: any[]) => Promise.reject(new GuestOnlyError('多人格对话'))
export const mockMemoryStats = (..._args: any[]) => Promise.reject(new GuestOnlyError('记忆'))
export const mockMemoryRecall = (..._args: any[]) => Promise.reject(new GuestOnlyError('记忆'))
export const mockWriteFact = (..._args: any[]) => Promise.reject(new GuestOnlyError('记忆写入'))
export const mockWriteNarrative = (..._args: any[]) => Promise.reject(new GuestOnlyError('记忆写入'))
export const mockRoomFans = (..._args: any[]) => Promise.reject(new GuestOnlyError('亲密榜'))
export const mockRoomAnnounce = (..._args: any[]) => Promise.reject(new GuestOnlyError('发公告'))
export const mockPipelineStatus = (..._args: any[]) => Promise.reject(new GuestOnlyError('流水线'))
export const mockPipelineRun = (..._args: any[]) => Promise.reject(new GuestOnlyError('流水线'))
export const mockSingRequest = (..._args: any[]) => Promise.reject(new GuestOnlyError('点歌'))
export const mockSingClear = (..._args: any[]) => Promise.reject(new GuestOnlyError('清队列'))
export const mockSetEmotion = (..._args: any[]) => Promise.reject(new GuestOnlyError('情绪演绎'))
export const mockTtsSpeak = (..._args: any[]) => Promise.reject(new GuestOnlyError('TTS 合成'))

// 上台人格：离线演示里也是可切的，否则控制台那组按钮点一个错一个，
// 根本没法验证 UI。状态只存内存，刷新即回到"跟随全局"。
let mockRoomPersona = ''
export const mockGetRoomPersona = () =>
  Promise.resolve({
    persona_id: mockRoomPersona,
    effective: mockRoomPersona || mockPersonas[0],
    active: mockPersonas[0],
  })
export const mockSetRoomPersona = (persona_id: string) => {
  mockRoomPersona = persona_id
  return Promise.resolve({
    ok: true,
    persona_id: mockRoomPersona,
    effective: mockRoomPersona || mockPersonas[0],
    active: mockPersonas[0],
  })
}
