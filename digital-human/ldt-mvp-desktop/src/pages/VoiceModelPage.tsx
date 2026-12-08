// 音色模型工厂（精调流水线）
// 六步：新建 → 填写信息 → 上传素材 → 开始训练 → demo 试听 → 版本调整 → 完整版发布
// RBAC：admin 全量 / user 限自己的 / guest 只读已发布

import { useCallback, useEffect, useRef, useState } from 'react'
import { showToast } from '../components/Toast'
import {
  CANCEL_ERR_TOAST_MS, CANCEL_OK_TOAST_MS, cancelConfirmText, cancelDegradedText,
  cancelNetworkText, cancelOutcomeText, cancelOutcomeTone, cancelToastMs, cancelTrainUrl,
  isMockMode, mapCancelResponse,
  type CancelOutcome, type CancelTrainResult,
} from '../api'

interface VoiceModel {
  model_id: string
  account_id: string
  persona_id?: string | null
  name: string
  description: string
  state: 'draft' | 'training' | 'ready' | 'published' | 'archived'
  base_engine: string
  train_mode: 'quick' | 'full'
  ref_audio_path?: string
  ref_audio_duration_s?: number
  ref_text?: string
  extra_samples: Array<{ path: string; duration_s: number; text: string }>
  ckpt_path?: string
  train_meta: Record<string, any>
  demo_audio_path?: string
  demo_text: string
  published_at?: string
  published_by?: string
  created_at?: string
  updated_at?: string
}

interface TrainJob {
  job_id: string
  status: string
  progress: number
  current_step: string
  log_tail: string
  error?: string
  metrics: Record<string, any>
  created_at: string
  started_at?: string
  finished_at?: string
}

const STATE_META: Record<string, { label: string; color: string; bg: string }> = {
  draft: { label: '草稿', color: 'var(--dim)', bg: 'rgba(138,147,196,.1)' },
  training: { label: '训练中', color: 'var(--warn)', bg: 'rgba(255,180,84,.1)' },
  ready: { label: '可试听', color: 'var(--accent)', bg: 'rgba(90,167,255,.1)' },
  published: { label: '已发布', color: 'var(--ok)', bg: 'rgba(81,216,138,.1)' },
  archived: { label: '已归档', color: 'var(--dim)', bg: 'rgba(138,147,196,.05)' },
}

const ENGINE_LABELS: Record<string, string> = {
  rvc: 'RVC（本地训练，推荐）',
  cosyvoice2: 'CosyVoice2（零样本，本地）',
  soulx_singer: 'SoulX-Singer（仅推理，无训练代码）',
  gpt_sovits: 'GPT-SoVITS（精调，云端）',
}

const MODE_LABELS: Record<string, string> = {
  quick: '快速 demo（5~10min 素材）',
  full: '完整版（30min+ 素材）',
}

// 可取消的训练任务状态白名单（取后端 TRAIN_JOB_ACTIVE 的语义，是 AC-1 三元组的超集：
// 占位执行器的任务会长期停在 queued，漏掉它就没有取消入口）
const CANCELLABLE_STATUSES: readonly string[] = ['queued', 'preparing', 'training', 'evaluating']

export default function VoiceModelPage(props?: {
  embedded?: boolean
  initialPersonaFilter?: { persona_id: string; name: string } | null
}) {
  // embedded=true：作为飞升页「音色」tab 内嵌时，不重复渲染自己的 page-header
  const embedded = !!props?.embedded
  const initialPersonaFilter = props?.initialPersonaFilter || null
  const mock = isMockMode()  // 访客演示模式：guest 只读已发布列表+试听，无写操作
  const [models, setModels] = useState<VoiceModel[]>(mock ? [
    { model_id: 'demo-a', account_id: 'demo', name: '演示音色 · 澄', description: '清冷女声演示（访客演示模式样本）', state: 'published', base_engine: 'cosyvoice2', train_mode: 'quick', extra_samples: [], train_meta: {}, demo_text: '你好，我是澄，一个演示用的声音。', published_at: new Date().toISOString() },
    { model_id: 'demo-b', account_id: 'demo', name: '演示音色 · 砾', description: '厚亮男声演示（访客演示模式样本）', state: 'published', base_engine: 'cosyvoice2', train_mode: 'quick', extra_samples: [], train_meta: {}, demo_text: '你好，我是砾，访客演示模式的另一个样本。', published_at: new Date().toISOString() },
  ] : [])
  const [me, setMe] = useState<{ account: string; role: string } | null>(null)
  const [selId, setSelId] = useState<string | null>(null)
  const [sel, setSel] = useState<VoiceModel | null>(null)
  const [trainStatus, setTrainStatus] = useState<{ active_job: TrainJob | null; history: TrainJob[] } | null>(null)
  const [demoAudio, setDemoAudio] = useState<{ url: string; text: string } | null>(null)
  const [conn, setConn] = useState<boolean | null>(null)
  const [showNew, setShowNew] = useState(false)

  // 取消训练（AC-1~10）。入口显隐的唯一事实源是 trainStatus.active_job，不缓存布尔值（R6）
  const [cancelling, setCancelling] = useState(false)
  const [cancelStrip, setCancelStrip] = useState<{ modelId: string; progress: number } | null>(null)
  const cancellingRef = useRef(false)        // 同步锁：state 是异步的，连点/回车连发靠它拦住（AC-4）
  const cancelRoundRef = useRef(0)           // 轮次令牌：发起取消 / 切模型各自增一次，作废旧一轮重读（AC-3）
  const stripTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const selIdRef = useRef<string | null>(null)
  const trainCardRef = useRef<HTMLDivElement | null>(null)

  // 新建表单
  const [newName, setNewName] = useState('')
  const [newDesc, setNewDesc] = useState('')
  const [newEngine, setNewEngine] = useState('rvc')
  const [newMode, setNewMode] = useState<'quick' | 'full'>('quick')
  const [newPersona, setNewPersona] = useState('')
  // 已飞升人格（新建时下拉绑定；只列飞升人格，避免手填错 id）
  const [personaOptions, setPersonaOptions] = useState<Array<{ persona_id: string; name: string }>>([])
  // 人格筛选：从 IP 卡片「音色」徽标进入时只看该人格的模型
  const [personaFilter, setPersonaFilter] = useState<{ persona_id: string; name: string } | null>(
    initialPersonaFilter)

  // RVC 训练表单
  const [dsDir, setDsDir] = useState('')
  const [trainEpochs, setTrainEpochs] = useState(200)
  const [preflightOut, setPreflightOut] = useState('')

  // 上传表单
  const [upPath, setUpPath] = useState('')
  const [upDur, setUpDur] = useState(30)
  const [upText, setUpText] = useState('')

  const api = useCallback(async (path: string, opts?: RequestInit): Promise<Response> => {
    const candidates = [location.origin + '/api', 'http://127.0.0.1:8766', 'http://127.0.0.1:8000']
    const token = sessionStorage.getItem('ldt_token') || ''
    const headers = { ...(opts?.headers || {}), 'X-Session-Token': token }
    for (const b of candidates) {
      try {
        const r = await fetch(b + '/health', { cache: 'no-store' })
        if (r.ok) { setConn(true); return fetch(b + path, { ...opts, headers }) }
      } catch { /* next */ }
    }
    setConn(false)
    return fetch('/api' + path, { ...opts, headers })
  }, [])

  // 三态提示统一由 components/Toast 提供（showToast 已 import）

  const loadMe = useCallback(async () => {
    try {
      const r = await api('/auth/whoami'); const d = await r.json()
      if (r.ok) setMe({ account: d.account_id, role: d.role })
    } catch { /* ignore */ }
  }, [api])

  const loadList = useCallback(async () => {
    try {
      const q = personaFilter ? `?persona_id=${encodeURIComponent(personaFilter.persona_id)}` : ''
      const r = await api('/voice/model/list' + q); const d = await r.json()
      if (r.ok) setModels(d.models || [])
    } catch { /* ignore */ }
  }, [api, personaFilter])

  const loadDetail = useCallback(async (id: string) => {
    if (mock) { setSel(models.find(m => m.model_id === id) || null); return }
    try {
      const r = await api(`/voice/model/${id}`); const d = await r.json()
      if (r.ok) setSel(d.model)
      else showToast(d.detail || '加载失败', true)
    } catch (e: any) { showToast('请求失败：' + e?.message, true) }
  }, [api, mock, models])

  // 纯取数：只返回真实结果、不写 state。收尾重读必须直读返回值——读回 state 会拿到
  // 上一轮闭包值（React 异步），会把「已收尾」误判成「未刷新」（§6.3）
  const fetchModel = useCallback(async (id: string): Promise<VoiceModel | null> => {
    if (mock) return models.find(m => m.model_id === id) || null
    try {
      const r = await api(`/voice/model/${id}`); const d = await r.json()
      return r.ok ? (d.model as VoiceModel) : null
    } catch { return null }
  }, [api, mock, models])

  const fetchTrainStatus = useCallback(async (id: string)
    : Promise<{ active_job: TrainJob | null; history: TrainJob[] } | null> => {
    try {
      const r = await api(`/voice/model/${id}/train/status`); const d = await r.json()
      if (!r.ok) return null
      return { active_job: (d.active_job ?? null) as TrainJob | null, history: (d.history || []) as TrainJob[] }
    } catch { return null }
  }, [api])

  const loadTrainStatus = useCallback(async (id: string) => {
    const d = await fetchTrainStatus(id)
    if (d) setTrainStatus({ active_job: d.active_job, history: d.history })
  }, [fetchTrainStatus])

  useEffect(() => {
    if (mock) return  // 访客演示模式不打后端
    loadMe()
  }, [loadMe, mock])

  useEffect(() => {
    if (mock) return
    loadList()
  }, [loadList, mock])

  // 新建弹窗的人格下拉：只列已飞升人格
  useEffect(() => {
    if (mock) return
    ;(async () => {
      try {
        const r = await api('/persona/ascended'); const d = await r.json()
        if (r.ok) {
          setPersonaOptions((d.personas || []).map((p: any) => ({
            persona_id: p.persona_id, name: p.name })))
        }
      } catch { /* ignore */ }
    })()
  }, [api, mock])

  useEffect(() => {
    if (mock) { if (selId) loadDetail(selId); return }  // mock 下只从演示数据里选
    if (selId) { loadDetail(selId); loadTrainStatus(selId) }
    else { setSel(null); setTrainStatus(null) }
  }, [selId, loadDetail, loadTrainStatus, mock])

  // selId 镜像（收尾期间比对，丢弃过期的重读结果）+ 切模型即清空上一条「已取消」条
  // （防止 A 的提示挂到 B 卡上）
  useEffect(() => {
    selIdRef.current = selId
    setCancelStrip(null)
    cancelRoundRef.current++   // 令牌单一收口点：任何切换路径（点选/回填/A→B→A）都作废旧一轮
  }, [selId])

  // 卸载时清掉取消条定时器
  useEffect(() => () => {
    if (stripTimerRef.current) clearTimeout(stripTimerRef.current)
  }, [])

  // 训练中：5s 轮询进度
  useEffect(() => {
    if (!selId || !sel || sel.state !== 'training') return
    const h = setInterval(() => loadTrainStatus(selId), 5000)
    return () => clearInterval(h)
  }, [selId, sel?.state, loadTrainStatus])

  const createModel = async () => {
    if (!newName.trim()) { showToast('先填名称', true); return }
    try {
      const r = await api('/voice/model', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          name: newName.trim(), description: newDesc.trim(),
          base_engine: newEngine, train_mode: newMode,
          persona_id: newPersona.trim() || undefined,
        }),
      })
      const d = await r.json()
      if (!r.ok) { showToast(d.detail || '创建失败', true); return }
      showToast('✓ 已创建 ' + d.model.model_id)
      setShowNew(false); setNewName(''); setNewDesc(''); setNewPersona('')
      loadList(); setSelId(d.model.model_id)
    } catch (e: any) { showToast('请求失败：' + e?.message, true) }
  }

  const uploadRef = async () => {
    if (!selId || !upPath.trim() || !upText.trim()) { showToast('路径和转录必填', true); return }
    try {
      const r = await api(`/voice/model/${selId}/upload`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ref_audio_path: upPath.trim(), duration_s: upDur, ref_text: upText.trim() }),
      })
      const d = await r.json()
      if (!r.ok) { showToast(d.detail || '上传失败', true); return }
      showToast('✓ 素材已上传')
      setUpPath(''); setUpText('')
      loadDetail(selId)
    } catch (e: any) { showToast('请求失败：' + e?.message, true) }
  }

  const openNew = () => {
    if (personaFilter) {
      setNewPersona(personaFilter.persona_id)
      setNewName(`${personaFilter.name} 音色`)
      setDsDir(`data/voices/${personaFilter.persona_id}/rvc_dataset`)
    }
    setShowNew(true)
  }

  const startTrain = async (executor: string, extra: Record<string, any> = {}) => {
    if (!selId) return
    if (executor === 'rvc' && !dsDir.trim() && !extra.dry_run) { showToast('先填 RVC 数据集目录', true); return }
    const train_config = executor === 'rvc'
      ? { dataset_dir: dsDir.trim() || sel?.ref_audio_path || '', epochs: trainEpochs, ...extra }
      : { epochs: 50, lr: 1e-4, ...extra }
    try {
      const r = await api(`/voice/model/${selId}/train`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ executor, train_config }),
      })
      const d = await r.json()
      if (!r.ok) { showToast(d.detail || '训练失败', true); return }
      if (d.dry_run) {
        setPreflightOut(String(d.preflight?.output || d.preflight?.error || ''))
        const ok = !!d.ok
        showToast(ok ? '✓ 预检通过（未真正训练）' : '预检失败（看下方输出）', !ok)
        return
      }
      showToast('✓ 训练已启动 ' + d.job_id)
      loadDetail(selId); loadTrainStatus(selId)
    } catch (e: any) { showToast('请求失败：' + e?.message, true) }
  }

  const listenDemo = async () => {
    if (!selId) return
    if (mock) { showToast('访客演示模式不提供真实音频——后端在线并登录后可试听', true); return }
    try {
      const r = await api(`/voice/model/${selId}/demo`); const d = await r.json()
      if (!r.ok) { showToast(d.detail || '试听失败', true); return }
      setDemoAudio({ url: 'data:audio/wav;base64,' + d.audio_b64, text: d.demo_text })
    } catch (e: any) { showToast('请求失败：' + e?.message, true) }
  }

  const publish = async () => {
    if (!selId || !confirm('发布后 guest 也能看到并试听，确认？')) return
    try {
      const r = await api(`/voice/model/${selId}/publish`, { method: 'POST' })
      const d = await r.json()
      if (!r.ok) { showToast(d.detail || '发布失败', true); return }
      showToast('✓ 已发布')
      loadDetail(selId); loadList()
    } catch (e: any) { showToast('请求失败：' + e?.message, true) }
  }

  const archive = async () => {
    if (!selId || !confirm('归档后不再使用，确认？')) return
    try {
      const r = await api(`/voice/model/${selId}/archive`, { method: 'POST' })
      const d = await r.json()
      if (!r.ok) { showToast(d.detail || '归档失败', true); return }
      showToast('✓ 已归档')
      loadDetail(selId); loadList()
    } catch (e: any) { showToast('请求失败：' + e?.message, true) }
  }

  const isAdmin = !mock && me?.role === 'admin'
  const isGuest = mock || me?.role === 'guest'
  const isOwner = !mock && sel && me && sel.account_id === me.account

  // ---------- 取消训练（唯一实现；独立页与 AscendPage 音色 tab 共用同一份） ----------
  // 入口显隐：只认后端每次拉回的 active_job，不缓存布尔值；不满足就「不建节点」而非灰显
  const activeJob = trainStatus?.active_job ?? null
  const cancellable = !!activeJob && CANCELLABLE_STATUSES.includes(activeJob.status)
    && !isGuest && !!(isAdmin || isOwner)

  // 轮次令牌闸：轮次号与选中模型都必须仍是「本轮」。A→B→A 切回时 selId 比对会误判还活着，
  // 令牌才是真判据（AC-3）。
  const alive = (modelId: string, round: number): boolean =>
    round === cancelRoundRef.current && modelId === selIdRef.current

  // 有限次真读：后端 cancel 只置进程内标志、约 1s 才异步回写，首读必然还是 training。
  // 直读取数函数的返回值（不读回 state），累计 ≈1.5s + 往返 ≈1.9s（对齐 AC-5 的 2s）
  const refreshAfterCancel = async (modelId: string, aliveFn: () => boolean): Promise<boolean> => {
    const DELAYS = [0, 400, 500, 600]
    for (const wait of DELAYS) {
      if (wait) await new Promise((res) => setTimeout(res, wait))
      if (!aliveFn()) return false                    // ① 写 state 前过闸
      const st = await fetchTrainStatus(modelId)
      const model = await fetchModel(modelId)
      if (!aliveFn()) return false                    // ② 往返期间失效同样丢弃（不写 sel/trainStatus）
      if (model) setSel(model)                        // 真值：state 只由后端给（AC-10）
      if (st) setTrainStatus({ active_job: st.active_job, history: st.history })
      if (st && st.active_job === null) return true
    }
    return false
  }

  // 取消后的收尾重读：由 cancelTrain 的 finally 以 void 调用（④），脱离开火链——
  // 这就是 1.9s 期间按钮还灰着（D-1）的病根消除点。
  const settleAfterCancel = async (modelId: string, round: number, outcome: CancelOutcome): Promise<void> => {
    const gate = () => alive(modelId, round)
    const settled = await refreshAfterCancel(modelId, gate)
    if (!gate()) return                               // ③ 失效即整段丢弃：不写 state、不贴 toast、不抢焦点
    if (outcome.kind === 'cancelled') {
      if (settled) trainCardRef.current?.focus()       // 焦点不落 body
      else showToast(cancelDegradedText(), 'err', CANCEL_ERR_TOAST_MS)   // AC-10 如实降级
    }
  }

  // 一次点击 = 至多 1 次 POST（AC-3/4）
  const cancelTrain = async (): Promise<void> => {
    if (!selId || !sel || !activeJob) return
    if (mock || isGuest) return                      // AC-2 双保险（DOM 本就不建）
    if (!(isAdmin || isOwner)) return
    if (cancellingRef.current) return                // 第二道锁（第一道是 disabled）
    const pct = Math.round(activeJob.progress * 100)
    const step = activeJob.current_step || activeJob.status
    if (!window.confirm(cancelConfirmText(sel.name, pct, step))) return  // 取消确认：静默返回
    const modelId = selId
    const round = ++cancelRoundRef.current           // ① 新一轮开始即作废旧轮
    let outcome: CancelOutcome | null = null
    cancellingRef.current = true
    setCancelling(true)
    try {
      const r = await api(cancelTrainUrl(modelId), { method: 'POST' })   // 唯一 POST，走页面既有通道
      const body: CancelTrainResult | Record<string, unknown> = await r.json().catch(() => ({}))
      outcome = mapCancelResponse(r.status, body)                        // 判定唯一产地
      showToast(cancelOutcomeText(outcome), cancelOutcomeTone(outcome), cancelToastMs(outcome))  // ② 三态语气
      if (outcome.kind === 'cancelled' && alive(modelId, round)) {       // ④ 中性条只在仍属本轮时挂
        if (stripTimerRef.current) clearTimeout(stripTimerRef.current)
        setCancelStrip({ modelId, progress: pct })
        stripTimerRef.current = setTimeout(() => setCancelStrip(null), CANCEL_OK_TOAST_MS)
      }
    } catch (e: unknown) {
      outcome = { kind: 'failed', status: 0, message: cancelNetworkText(e) }
      showToast(cancelNetworkText(e), 'err', CANCEL_ERR_TOAST_MS)        // 网络失败：文案产地仍是 api.ts
    } finally {
      cancellingRef.current = false
      setCancelling(false)                                              // ③ 与 ② 同批次恢复可点（AC-1）
      if (outcome) void settleAfterCancel(modelId, round, outcome)       // ④ 脱离 await 链（禁 await）
    }
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', height: '100%' }}>
      {!embedded && (
        <div className="page-header">
          <h2>音色模型工厂</h2>
          <span className="sub">新建 → 上传 → 训练 → 试听 → 发布</span>
          <span className={`badge ${conn === false && !mock ? 'bad' : ''}`} style={{ marginLeft: 'auto' }}>
            {mock ? '访客演示' : conn === null ? '…' : conn ? `${me?.role || '?'} · ${me?.account || '?'}` : '后端未连'}
          </span>
        </div>
      )}

      {isGuest && (
        <div style={{
          margin: '12px 18px 0', padding: '10px 14px', borderRadius: 8,
          background: 'rgba(255,180,84,.08)', border: '1px solid rgba(255,180,84,.3)',
          fontSize: 12, color: 'var(--warn)',
        }}>
          {mock
            ? '访客演示模式：只展示已发布音色样本，不能试听/创建/训练。要完整功能请启动后端并注册。'
            : '访客模式：只能试听已发布的 demo。要创建/训练自己的模型，请注册用户。'}
        </div>
      )}

      <div style={{
        margin: '12px 18px 0', padding: '10px 14px', borderRadius: 8,
        background: 'rgba(90,167,255,.06)', border: '1px solid rgba(90,167,255,.25)',
        fontSize: 12, color: 'var(--accent)', lineHeight: 1.6,
      }}>
        兼容入口：新音色应统一在 NexusFlow 管理端「语音工作台」创建，使用稳定 Profile、
        版本、artifact、grant 和审计 ID。本页仅保留已有本地数据与回滚能力，不接收服务器本机路径；
        计划在 Ascent 1.0 / 2027-01-31 前由 Voice platform owner 完成迁移并下线。
      </div>

      <div style={{ flex: 1, display: 'grid', gridTemplateColumns: '320px 1fr', gap: 0, minHeight: 0 }}>
        {/* 左栏：模型列表 */}
        <div style={{ borderRight: '1px solid var(--line)', overflowY: 'auto', padding: 14 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12 }}>
            <h3 style={{ fontSize: 12, color: 'var(--dim)', letterSpacing: '.08em', margin: 0, fontWeight: 600 }}>
              模型列表（{models.length}）
            </h3>
            {!isGuest && (
              <button className="btn primary" style={{ fontSize: 12, padding: '5px 12px' }} onClick={openNew}>
                ＋ 新建
              </button>
            )}
          </div>
          {personaFilter && (
            <div style={{
              display: 'flex', alignItems: 'center', gap: 6, marginBottom: 10,
              fontSize: 11, color: 'var(--accent)',
            }}>
              只看人格：{personaFilter.name}
              <button className="btn" style={{ fontSize: 10, padding: '2px 8px' }}
                onClick={() => setPersonaFilter(null)}>清除</button>
            </div>
          )}
          {mock && (
            <div style={{ fontSize: 11, color: 'var(--dim)', padding: '6px 10px', marginBottom: 10, background: 'rgba(255,180,84,.06)', borderRadius: 6 }}>
              访客演示模式：只展示已发布音色，不加载真实数据
            </div>
          )}
          {models.length === 0 && (
            <div style={{ color: 'var(--dim)', fontSize: 12, textAlign: 'center', padding: 20 }}>
              {isGuest ? '还没有已发布的模型' : '还没有模型，点「新建」开始'}
            </div>
          )}
          {models.map((m) => (
            <div
              key={m.model_id}
              onClick={() => setSelId(m.model_id)}
              style={{
                padding: '10px 12px', borderRadius: 8, marginBottom: 6, cursor: 'pointer',
                background: selId === m.model_id ? 'rgba(90,167,255,.1)' : 'var(--panel)',
                border: `1px solid ${selId === m.model_id ? 'var(--accent)' : 'var(--line)'}`,
              }}
            >
              <div style={{ fontWeight: 600, fontSize: 13, marginBottom: 3 }}>{m.name}</div>
              <div style={{ fontSize: 11, color: 'var(--dim)', marginBottom: 4 }}>
                {m.model_id} · {m.base_engine}
              </div>
              <span style={{
                fontSize: 10, padding: '2px 8px', borderRadius: 99,
                color: STATE_META[m.state].color, background: STATE_META[m.state].bg,
              }}>{STATE_META[m.state].label}</span>
            </div>
          ))}
        </div>

        {/* 右栏：详情 */}
        <div style={{ overflowY: 'auto', padding: 18 }}>
          {!sel && (
            <div style={{ color: 'var(--dim)', textAlign: 'center', padding: 40 }}>
              ← 从左侧选一个模型，或点「新建」开始
            </div>
          )}

          {sel && (
            <>
              <div className="card" style={{ marginBottom: 14 }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 8 }}>
                  <h3 style={{ margin: 0, fontSize: 16 }}>{sel.name}</h3>
                  <span style={{
                    fontSize: 11, padding: '3px 10px', borderRadius: 99,
                    color: STATE_META[sel.state].color, background: STATE_META[sel.state].bg,
                  }}>{STATE_META[sel.state].label}</span>
                  {(isAdmin || isOwner) && sel.state !== 'archived' && (
                    <button className="btn" style={{ marginLeft: 'auto', fontSize: 11, padding: '4px 10px' }} onClick={archive}>
                      归档
                    </button>
                  )}
                  {isAdmin && sel.state === 'ready' && (
                    <button className="btn primary" style={{ fontSize: 11, padding: '4px 10px' }} onClick={publish}>
                      发布
                    </button>
                  )}
                </div>
                <div style={{ fontSize: 12, color: 'var(--dim)', marginBottom: 8 }}>
                  {sel.description || '（无描述）'}
                </div>
                <div style={{ fontSize: 11, color: 'var(--dim)', lineHeight: 1.6 }}>
                  引擎：{ENGINE_LABELS[sel.base_engine]} · 模式：{MODE_LABELS[sel.train_mode]}<br />
                  绑定人格：{sel.persona_id || '未绑定'}<br />
                  属主：{sel.account_id} · 更新：{sel.updated_at ? new Date(sel.updated_at).toLocaleString('zh-CN') : '—'}
                  {sel.published_at && <> · 发布：{new Date(sel.published_at).toLocaleString('zh-CN')}</>}
                </div>
              </div>

              {/* 素材 */}
              <div className="card" style={{ marginBottom: 14 }}>
                <h3>① 上传素材</h3>
                {sel.ref_audio_path ? (
                  <div style={{ fontSize: 12 }}>
                    <div style={{ color: 'var(--ok)', marginBottom: 4 }}>✓ 主参考音已上传（{sel.ref_audio_duration_s?.toFixed(1)}s）</div>
                    <div style={{ color: 'var(--dim)', marginBottom: 4 }}>{sel.ref_audio_path}</div>
                    <div style={{ fontSize: 11, color: 'var(--dim)', fontStyle: 'italic' }}>「{sel.ref_text}」</div>
                  </div>
                ) : (
                  <div style={{ color: 'var(--dim)', fontSize: 12 }}>还未上传素材</div>
                )}
                {!isGuest && (isAdmin || isOwner) && sel.state === 'draft' && (
                  <div style={{ marginTop: 10, paddingTop: 10, borderTop: '1px dashed var(--line)' }}>
                    <input className="input" placeholder="参考音文件路径（如 data/voice_models/xxx/ref.wav）" value={upPath} onChange={(e) => setUpPath(e.target.value)} style={{ marginBottom: 6 }} />
                    <div style={{ display: 'flex', gap: 6, marginBottom: 6 }}>
                      <input type="number" className="input" placeholder="时长（秒）" value={upDur} onChange={(e) => setUpDur(parseFloat(e.target.value) || 0)} style={{ width: 120 }} />
                      <input className="input" placeholder="逐字转录" value={upText} onChange={(e) => setUpText(e.target.value)} style={{ flex: 1 }} />
                    </div>
                    <button className="btn primary" onClick={uploadRef} style={{ fontSize: 12, padding: '6px 14px' }}>上传</button>
                  </div>
                )}
              </div>

              {/* 训练 */}
              <div className="card" ref={trainCardRef} tabIndex={-1} style={{ marginBottom: 14 }}>
                <h3>② 训练</h3>
                {activeJob && (
                  <div style={{
                    padding: '10px 12px', background: 'rgba(255,180,84,.08)', borderRadius: 6,
                    fontSize: 12, marginBottom: embedded ? 10 : 14,
                  }} aria-busy={cancelling}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                      <div style={{
                        color: 'var(--warn)', fontWeight: 600, flex: '1 1 auto', minWidth: 0,
                        overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap',
                      }}>
                        进行中：{activeJob.current_step || activeJob.status}
                      </div>
                      {cancellable && (
                        <button type="button" className="btn danger-soft" onClick={cancelTrain}
                          disabled={cancelling}
                          aria-label={`取消训练（当前 ${Math.round(activeJob.progress * 100)}%）`}>
                          {cancelling
                            ? <><span className="spin-sm" aria-hidden="true" />取消中…</>
                            : '取消训练'}
                        </button>
                      )}
                    </div>
                    <div style={{ height: 6, background: '#0d1126', borderRadius: 99, overflow: 'hidden', marginTop: 6, marginBottom: 4 }}>
                      <div style={{ height: '100%', width: `${(activeJob.progress * 100).toFixed(0)}%`, background: 'var(--warn)' }} />
                    </div>
                    <div style={{ fontSize: 11, color: 'var(--dim)' }}>{(activeJob.progress * 100).toFixed(0)}%</div>
                  </div>
                )}
                {cancelStrip && cancelStrip.modelId === selId && (
                  <div className="cancel-strip">✓ 已取消训练 · 原进度 {cancelStrip.progress}%</div>
                )}
                {!isGuest && (isAdmin || isOwner) && (sel.state === 'draft' || sel.state === 'ready') && (
                  sel.base_engine === 'rvc' ? (
                    <div style={{ marginTop: 4 }}>
                      <div style={{ fontSize: 11, color: 'var(--dim)', marginBottom: 6, lineHeight: 1.6 }}>
                        RVC 吃「音频目录」而不是单条参考音。目录下放同一说话人的
                        wav/mp3/flac（建议 ≥5 分钟干净人声）。训练在本机 GPU 上串行执行，
                        200 epoch 通常要数小时。
                      </div>
                      <input className="input" value={dsDir}
                        onChange={(e) => setDsDir(e.target.value)}
                        placeholder="数据集目录（如 data/voices/example/rvc_dataset）"
                        style={{ marginBottom: 6 }} />
                      <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
                        <input type="number" className="input" value={trainEpochs}
                          onChange={(e) => setTrainEpochs(parseInt(e.target.value) || 200)}
                          style={{ width: 100 }} title="epochs" />
                        <span style={{ fontSize: 11, color: 'var(--dim)' }}>epochs</span>
                        <button className="btn primary" onClick={() => startTrain('rvc')} style={{ fontSize: 12 }}>
                          开始 RVC 训练
                        </button>
                        <button className="btn" onClick={() => startTrain('rvc', { dry_run: true })} style={{ fontSize: 12 }}>
                          预检（不训练）
                        </button>
                      </div>
                      {preflightOut && (
                        <pre style={{
                          marginTop: 8, padding: 8, background: '#0d1126', borderRadius: 6,
                          fontSize: 10, maxHeight: 220, overflow: 'auto', whiteSpace: 'pre-wrap',
                        }}>{preflightOut}</pre>
                      )}
                    </div>
                  ) : (
                    sel.ref_audio_path && (
                      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                        <button className="btn primary" onClick={() => startTrain('placeholder')} style={{ fontSize: 12 }}>
                          开始训练（占位）
                        </button>
                        <button className="btn" onClick={() => startTrain('local_lora')} style={{ fontSize: 12 }}>
                          本地 LoRA（8GB）
                        </button>
                        <button className="btn" onClick={() => startTrain('cloud_gpu')} style={{ fontSize: 12 }}>
                          云端 GPU
                        </button>
                      </div>
                    )
                  )
                )}
                {trainStatus && trainStatus.history.length > 0 && (
                  <div style={{ marginTop: 10, fontSize: 11, color: 'var(--dim)' }}>
                    历史 {trainStatus.history.length} 次：
                    {trainStatus.history.slice(0, 3).map((j) => (
                      <div key={j.job_id} style={{ padding: '3px 0' }}>
                        {new Date(j.created_at).toLocaleString('zh-CN')} · {j.status}
                        {j.error && <span style={{ color: 'var(--bad)' }}> · {j.error}</span>}
                      </div>
                    ))}
                  </div>
                )}
              </div>

              {/* 试听 */}
              {sel.demo_audio_path && (
                <div className="card" style={{ marginBottom: 14 }}>
                  <h3>③ demo 试听</h3>
                  <div style={{ fontSize: 12, color: 'var(--dim)', marginBottom: 8 }}>「{sel.demo_text}」</div>
                  <button className="btn primary" onClick={listenDemo} style={{ marginBottom: 8 }}>🔊 试听</button>
                  {demoAudio && (
                    <audio controls src={demoAudio.url} style={{ width: '100%', marginTop: 6 }} />
                  )}
                </div>
              )}

              {/* 发布 */}
              {sel.state === 'published' && sel.published_by && (
                <div className="card" style={{ background: 'rgba(81,216,138,.05)', borderColor: 'rgba(81,216,138,.3)' }}>
                  <h3 style={{ color: 'var(--ok)' }}>④ 已发布</h3>
                  <div style={{ fontSize: 12, color: 'var(--dim)' }}>
                    由 {sel.published_by} 于 {sel.published_at ? new Date(sel.published_at).toLocaleString('zh-CN') : '—'} 发布。
                    现在 guest 也能看到并试听；TTS 引擎可加载此模型。
                  </div>
                </div>
              )}
            </>
          )}
        </div>
      </div>

      {/* 新建弹窗 */}
      {showNew && (
        <div style={{
          position: 'fixed', inset: 0, background: 'rgba(0,0,0,.6)', zIndex: 100,
          display: 'grid', placeItems: 'center',
        }} onClick={() => setShowNew(false)}>
          <div className="card" style={{ width: 480, maxWidth: '90%' }} onClick={(e) => e.stopPropagation()}>
            <h3>新建音色模型</h3>
            <div className="fld"><label>名称</label><input className="input" value={newName} onChange={(e) => setNewName(e.target.value)} placeholder="溟月本音" /></div>
            <div className="fld"><label>描述</label><textarea className="textarea" rows={2} value={newDesc} onChange={(e) => setNewDesc(e.target.value)} placeholder="用途/特点…" /></div>
            <div className="fld">
              <label>基座引擎</label>
              <select className="select" value={newEngine} onChange={(e) => setNewEngine(e.target.value)}>
                {Object.entries(ENGINE_LABELS).map(([k, v]) => (
                  <option key={k} value={k} disabled={k === 'soulx_singer'}>{v}</option>
                ))}
              </select>
              <div style={{ fontSize: 11, color: 'var(--dim)', marginTop: 4, lineHeight: 1.5 }}>
                SoulX-Singer 目前只有推理入口（third_party/SoulX-Singer 无训练代码），
                不能用来训练；要训练请选 RVC。
              </div>
            </div>
            <div className="fld">
              <label>绑定人格（可选，只列已飞升人格）</label>
              <select className="select" value={newPersona}
                onChange={(e) => setNewPersona(e.target.value)}>
                <option value="">不绑定</option>
                {newPersona && !personaOptions.some(p => p.persona_id === newPersona) && (
                  <option value={newPersona}>{newPersona}</option>
                )}
                {personaOptions.map(p => (
                  <option key={p.persona_id} value={p.persona_id}>
                    {p.name}（{p.persona_id}）
                  </option>
                ))}
              </select>
            </div>
            <div className="fld">
              <label>训练模式</label>
              <select className="select" value={newMode} onChange={(e) => setNewMode(e.target.value as any)}>
                {Object.entries(MODE_LABELS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
              </select>
            </div>
            <div style={{ display: 'flex', gap: 8, marginTop: 14 }}>
              <button className="btn primary" onClick={createModel} style={{ flex: 1 }}>创建</button>
              <button className="btn" onClick={() => setShowNew(false)}>取消</button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
