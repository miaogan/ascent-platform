// 大肥鱼聊天室（React 版）· 直播间
// 移植自 demo/room.html：鲸鱼娘 Live2D 舞台 + /ws/drive 口型 + /ws/room 弹幕
// 投票浮卡 + 翻牌横幅 + 字幕浮层 + 房管面板（身份/黑名单/投票/慢速/自动规则）+ 亲密榜

import { useEffect, useRef, useState, useCallback } from 'react'
import { loadLive2D } from '../live2d'
import AiLabel from '../components/AiLabel'
import { stageModelConfig } from './roomStageConfig'
import {
  driveEmotions, getRoomPersona, listAscendedPersonas, roomSay,
  setRoomPersona, singRequest, ttsSpeak, ttsStop, authHeaders,
} from '../api'

const clamp = (x: number, a: number, b: number) => (x < a ? a : x > b ? b : x)
const clamp01 = (x: any) => clamp(Number(x) || 0, 0, 1)

interface RoomMsg { id: number; kind: 'me' | 'user' | 'reply' | 'picked' | 'sys'; nickname?: string; title?: string; text: string }
interface Fan { user_id: string; nickname: string; danmaku_count: number; picked_count: number; weight: number; title?: string; intimacy: number }
interface VoteState { vote_id?: string; question: string; options: string[]; counts?: number[]; total?: number; voters?: number; open: boolean; remaining_s?: number; leader?: string }

function titleClass(t?: string) { return t === '总督' ? 'var(--err)' : t === '提督' ? 'var(--warn)' : t === '舰长' ? 'var(--accent)' : 'var(--fg-2)' }

// 舞台模型与情绪表现表来自配置，不再写死某个模型。详见 roomStageConfig.ts：
// 受限角色素材不进公开树，模型由部署方通过 VITE_ROOM_MODEL_URL 提供。
const STAGE = stageModelConfig()

export default function RoomPage() {
  const stageRef = useRef<HTMLDivElement>(null)
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const feedRef = useRef<HTMLDivElement>(null)

  const [driveOn, setDriveOn] = useState(false)
  const [driveLabel, setDriveLabel] = useState('驱动未连')
  const [roomOn, setRoomOn] = useState(false)
  const [roomLabel, setRoomLabel] = useState('房间未连')
  const [online, setOnline] = useState(0)
  const [myNick, setMyNick] = useState(localStorage.getItem('room_nick') || '')
  const [myTitle, setMyTitle] = useState('')
  const [myWeight, setMyWeight] = useState(0)
  const [paceBadge, setPaceBadge] = useState('节拍 —')
  const [announce, setAnnounce] = useState('')
  const [messages, setMessages] = useState<RoomMsg[]>([])
  const [nick, setNick] = useState(localStorage.getItem('room_nick') || '')
  // 重连回调（setTimeout/onopen）拿的是首次渲染的闭包，直接读 nick 会把旧昵称
  // 带回来。用 ref 保存最新值，断线重连/改名后进房才用得到当前昵称。
  const nickRef = useRef(nick)
  useEffect(() => { nickRef.current = nick }, [nick])
  const [dmBox, setDmBox] = useState('')
  const [fans, setFans] = useState<Fan[]>([])
  const [vote, setVote] = useState<VoteState | null>(null)
  const [myChoice, setMyChoice] = useState(-1)
  const [voteCd, setVoteCd] = useState('')
  const [pickedBanner, setPickedBanner] = useState<{ who: string; what: string } | null>(null)
  const [subtitle, setSubtitle] = useState('')
  // 「和主播说话」：观众文本进，主播语音回。与弹幕不同——这句一定会被点名回应。
  const [hostBox, setHostBox] = useState('')
  const [hostBusy, setHostBusy] = useState(false)
  const [modelOk, setModelOk] = useState(false)
  const [modelErr, setModelErr] = useState('')
  const [tab, setTab] = useState<'fans' | 'stage' | 'admin'>('fans')

  // ---- 直播间控制台（主播操控：谁在播 / 什么表情 / 说什么 / 唱什么）----
  // 这些能力原先散在「情绪」「语音」「点歌」三个独立页签里。Electron 单窗口
  // 一次只显示一页，切过去聊天室就没了（WS 断开），等于"直播中没法操控"。
  // 收进聊天室侧栏后才真正是"在聊天室生效"。
  // 直播间主播固定为大肥鱼（鲸鱼娘），跟随全局激活人格，不允许在这里换人
  const [emotions, setEmotions] = useState<string[]>([])
  // 空串 = 不强制情绪，让后端按台词自动判断语气。默认自动，
  // 否则「开口」会一直带着 neutral 合成，听起来全程一个调。
  const [curExpr, setCurExpr] = useState('')
  const [exprK, setExprK] = useState(0.85)            // 情绪强度
  const [sayBox, setSayBox] = useState('')
  const [songTitle, setSongTitle] = useState('')
  const [songLyrics, setSongLyrics] = useState('')
  const [stageMsg, setStageMsg] = useState<{ text: string; err: boolean }>({ text: '', err: false })
  const [stageBusy, setStageBusy] = useState(false)
  // 上台人格（谁在播）：persona_id 空串 = 跟随全局；effective 是实际生效的那个。
  // 名单取「已飞升池」，与 2D 页换人是同一批，不让用户凭空猜 id。
  const [roomPersona, setRoomPersonaState] = useState<{
    persona_id: string; effective: string; active: string
  }>({ persona_id: '', effective: '', active: '' })
  const [ascended, setAscended] = useState<Array<{ persona_id: string; name: string }>>([])
  // WS 回调是 useCallback，拿不到最新的 ascended；用 ref 转发（同 nickRef 的思路）。
  const ascendedRef = useRef(ascended)
  useEffect(() => { ascendedRef.current = ascended }, [ascended])

  // 房管面板
  const [admUid, setAdmUid] = useState('')
  const [admGuard, setAdmGuard] = useState('')
  const [admMedal, setAdmMedal] = useState('')
  const [admFollow, setAdmFollow] = useState('')
  const [admWord, setAdmWord] = useState('')
  const [banList, setBanList] = useState('')
  const [voteQ2, setVoteQ2] = useState('')
  const [voteOpts2, setVoteOpts2] = useState('')
  const [voteDur, setVoteDur] = useState(60)
  const [slowSec, setSlowSec] = useState(0)
  const [admMsg, setAdmMsg] = useState<{ text: string; err: boolean }>({ text: '', err: false })
  const [welcomeEnabled, setWelcomeEnabled] = useState(false)
  const [ruleKw, setRuleKw] = useState('')
  const [ruleReply, setRuleReply] = useState('')
  const [ruleList, setRuleList] = useState('当前规则：—')

  const rt = useRef<any>({
    dws: null, rws: null, model: null, app: null, visemes: {}, mouthOpen: 0,
    myId: null as string | null, replyIntervalMs: 8000, lastReplyAt: 0,
    API_BASE: '', joined: false, audioCtx: null, blink: { v: 0 },
    // 正在播的音源：打断/抢播时要能把它停掉（否则新的一句叠着上一句播）
    audioSrc: null as any,
    // 当前情绪标签（后端 drive/say 帧里的 expr）与已落到模型上的表情，用于去重。
    expr: 'neutral', exprApplied: null as string | null, mouthActive: false,
    // 当前情绪的参数回落目标（模型不含 exp3 表情时靠它合成表情），以及是否已落到模型上。
    pose: {} as Record<string, number>, poseApplied: false,
    // 正在播的那句话 id（后端 /room/say 生成、say 帧带回），用于对齐字幕与打断。
    utterance: '' as string,
    // 表情幅度 0~1：乘在 Live2D expression 的插值上（0=几乎看不出，1=完整表情）。
    exprK: 0.85,
    voteState: null as VoteState | null, voteCdTimer: 0 as any,
    bannerTimer: 0 as any, subTimer: 0 as any,
    destroyed: false, msgId: 1,
    // 世代守卫：StrictMode(dev) 会「挂载→清理→再挂载」，而 ref 跨这两次挂载是同一份。
    // 用自增世代号代替一次性布尔，才能既让第二次挂载正常启动，
    // 又让第一次挂载残留的异步（重连定时器 / Live2D 加载）被正确判死。
    gen: 0, dead: (() => false) as () => boolean,
  })

  const pushMsg = useCallback((kind: RoomMsg['kind'], user: { nickname: string; title?: string } | null, text: string) => {
    const r = rt.current
    setMessages(m => [...m.slice(-200), { id: r.msgId++, kind, nickname: user?.nickname, title: user?.title, text }])
  }, [])

  useEffect(() => { feedRef.current?.scrollTo({ top: feedRef.current.scrollHeight, behavior: 'smooth' }) }, [messages])

  const pickApi = useCallback(async (): Promise<string> => {
    const candidates = [location.origin + '/api', 'http://127.0.0.1:8766', 'http://127.0.0.1:8000']
    for (const b of candidates) {
      try { const r = await fetch(b + '/health', { cache: 'no-store' }); if (r.ok) return b } catch { /* next */ }
    }
    return candidates[0]
  }, [])

  const wsBaseFor = (base: string) => base.endsWith('/api') ? location.origin.replace(/^http/, 'ws') : base.replace(/^http/, 'ws')

  // ---- 音频播放 ----
  const ensureAudio = () => {
    const r = rt.current
    // 已 close 的 AudioContext 仍是 truthy：不判 state 就会一直复用一个死掉的
    // 上下文（StrictMode 二次挂载 / 页面切走再回来），表现为之后所有音频都静音。
    if (!r.audioCtx || r.audioCtx.state === 'closed') {
      r.audioCtx = new (window.AudioContext || (window as any).webkitAudioContext)()
    }
    const ctx: AudioContext = r.audioCtx
    // 浏览器自动播放策略：不是用户手势里创建的 AudioContext 会处于 suspended，
    // 这里补一次 resume() 兜底，否则第一次「开口」只有嘴动没有声。
    if (ctx.state === 'suspended') ctx.resume().catch(() => { /* ignore */ })
    return ctx
  }
  // 收声：停掉当前音源并立刻闭嘴。抢播（新的一句）和后端 stop 帧都走这里。
  const stopAudio = () => {
    const r = rt.current
    try { r.audioSrc?.stop() } catch { /* 已经停了 */ }
    r.audioSrc = null
    // 不等下一帧 drive 再闭嘴：在途帧里可能还带着「说话中」的口型
    r.visemes = {}
    r.mouthOpen = 0
  }
  const playAudio = (b64: string) => {
    try {
      stopAudio()               // barge-in：新的一句直接打断上一句
      // 固定住本次解码用的 ctx：解码是异步的，期间若 ref 上的 ctx 被替换，
      // 回调里再取 r.audioCtx 就会把 buffer 挂到另一个（可能已关闭的）上下文。
      const ctx = ensureAudio()
      const r = rt.current
      const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0))
      ctx.decodeAudioData(bytes.buffer.slice(0), (buf: AudioBuffer) => {
        try {
          const src = ctx.createBufferSource(); src.buffer = buf
          const g = ctx.createGain(); g.gain.value = 0.9
          src.connect(g); g.connect(ctx.destination); src.start()
          r.audioSrc = src
          src.onended = () => { if (r.audioSrc === src) r.audioSrc = null }
        } catch { /* 上下文在播放前被销毁 */ }
      }, () => { /* 解码失败（上下文已关闭 / 数据损坏）：静默，别抛未捕获异常 */ })
    } catch { /* ignore */ }
  }

  // ---- 情绪 → Live2D 表情 ----
  // 后端每帧 drive 都带 expr，纯变脸和开口回复都走这里；只在标签变化时切，
  // 避免每 20ms 重启动一次表情淡入。
  //
  // 两条路径按模型能力选：模型自带该标签的 exp3 表情就用表情（保留作者的完整设计）；
  // 没有就用参数回落合成一个近似表情。很多公开模型不含 exp3，只有参数。
  const applyExpr = useCallback((raw?: string) => {
    const r = rt.current
    const e = (raw || 'neutral').trim() || 'neutral'
    r.expr = e
    const model: any = r.model
    if (!model || r.exprApplied === e) return
    r.exprApplied = e
    const em = model?.internalModel?.motionManager?.expressionManager
    const spec = STAGE.emotions[e] || STAGE.emotions.neutral || {}
    const pose = spec.pose
    try {
      if (spec.exp3 && em) {
        model.expression(spec.exp3)
      } else if (em) {
        em.resetExpression()
      }
    } catch { /* 模型没有这个表情就保持原样 */ }
    // 参数回落：无论有没有 exp3 都写一遍，exp3 存在时它只是不生效的兜底，
    // 不存在时它就是表情本身。neutral 的 pose 是空对象，等于全部归零回默认脸。
    r.pose = pose ? { ...pose } : {}
    r.poseApplied = false
  }, [])

  // ---- 驱动通道 ----
  const handleDrive = useCallback((m: any) => {
    const r = rt.current
    if (m.type === 'drive') {
      // 后端只在为非空时才带 visemes。用「有没有键」判断，别拿对象真值判断：
      // 万一对方下发了 {}，会既挡住 mouthOpen 的更新、又让嘴一直不动。
      r.visemes = (m.visemes && typeof m.visemes === 'object') ? m.visemes : {}
      if (!Object.keys(r.visemes).length) r.mouthOpen = m.mouth || 0
      // 眨眼：后端 Blinker 的 0~1 闭合量；本地随机眨眼也保留，取较大值即可。
      if (m.blink !== undefined && m.blink !== null) r.blink.v = Math.max(r.blink.v, clamp01(m.blink))
      if (m.expr) applyExpr(m.expr)
    } else if (m.type === 'say' && m.audio_b64) {
      if (m.expr) applyExpr(m.expr)   // 开口瞬间同步换脸，和音频同一拍
      if (m.utterance_id) r.utterance = m.utterance_id
      playAudio(m.audio_b64)
    } else if (m.type === 'stop') {
      // 房管/观众点了「停」：立刻收声 + 闭嘴，并让本地口型归零
      stopAudio()
    }
  }, [applyExpr])

  const connectDrive = useCallback(() => {
    const r = rt.current
    if (r.dead()) return
    let sock: WebSocket
    try { sock = new WebSocket(wsBaseFor(r.API_BASE) + '/ws/drive') } catch { setTimeout(connectDrive, 2000); return }
    r.dws = sock
    sock.onopen = () => { setDriveOn(true); setDriveLabel('驱动在线') }
    sock.onmessage = (ev) => { try { handleDrive(JSON.parse(ev.data)) } catch { /* ignore */ } }
    sock.onclose = () => {
      if (r.dws === sock) {
        setDriveOn(false); setDriveLabel('驱动断开')
        // 断线时把口型状态清零：最后一帧若是「说话中」，不清就会一直张嘴/闭眼。
        r.visemes = {}; r.mouthOpen = 0; r.blink.v = 0
        if (!r.dead()) setTimeout(connectDrive, 2000)
      }
    }
    sock.onerror = () => {}
  }, [handleDrive])

  // ---- 房间通道 ----
  const setVoteState = useCallback((v: VoteState | null) => {
    const r = rt.current
    if (!v) { r.voteState = null; setMyChoice(-1); setVote(null); return }
    const isNew = !r.voteState || r.voteState.vote_id !== v.vote_id
    if (isNew) setMyChoice(-1)
    r.voteState = v
    setVote(v)
  }, [])

  const showPickedBanner = useCallback((user: any, text: string) => {
    const r = rt.current
    setPickedBanner({ who: `⭐ 翻牌 ${user?.nickname || ''}${user?.title ? ' · ' + user.title : ''}`, what: text })
    clearTimeout(r.bannerTimer)
    r.bannerTimer = setTimeout(() => setPickedBanner(null), 5000)
  }, [])

  const showSubtitle = useCallback((text: string, dur?: number) => {
    const r = rt.current
    setSubtitle(text)
    clearTimeout(r.subTimer)
    r.subTimer = setTimeout(() => setSubtitle(''), Math.max(3000, Math.min(dur || 4000, 12000)))
  }, [])

  const handleRoom = useCallback((m: any) => {
    const r = rt.current
    switch (m.type) {
      case 'welcome':
        r.myId = m.user_id; r.joined = true
        r.replyIntervalMs = m.reply_interval_ms || 8000
        setMyNick(m.nickname); localStorage.setItem('room_nick', m.nickname)
        setMyTitle(m.title || ''); setMyWeight(m.weight)
        setPaceBadge(`节拍 ${Math.round(r.replyIntervalMs / 1000)}s`)
        setAnnounce(m.announce || '')
        setVoteState(m.vote || null)
        pushMsg('sys', null, `你以「${m.nickname}」进房了（${m.title}），在线 ${m.online} 人`)
        break
      case 'online': setOnline(m.count); break
      case 'persona':
        // 主播换人：后端切换时广播，全场同步（切的人自己也以此为准）
        setRoomPersonaState(prev => ({
          persona_id: m.persona_id || '',
          effective: m.effective || '',
          active: m.active || prev.active,
        }))
        pushMsg('sys', null, `🎭 上台人格：${m.effective || '—'}`)
        break
      case 'announce': setAnnounce(m.text || ''); break
      case 'notice':
        if (m.kind === 'welcome') pushMsg('sys', null, '👋 ' + m.text)
        else if (m.kind === 'checkin') pushMsg('sys', null, '📅 ' + m.text)
        else if (m.kind === 'song') pushMsg('sys', null, '🎵 ' + m.text)
        else pushMsg('sys', null, m.text)
        break
      case 'vote_start':
        setVoteState(m)
        pushMsg('sys', null, `🗳 投票开始：${m.question}（弹幕打 1~${m.options.length} 或点左下卡片投）`)
        break
      case 'vote_update': setVoteState(m); break
      case 'vote_end':
        setVoteState(m)
        pushMsg('sys', null, `🗳 投票结束：「${m.question}」${m.leader ? ` → ${m.leader} 胜出（${m.total} 票）` : '（无人投票）'}`)
        break
      case 'autoreply': {
        if (m.expr) applyExpr(m.expr)
        const who = ascendedRef.current.find(p => p.persona_id === m.persona_id)?.name
          || m.persona_id || '鲸鱼娘'
        pushMsg('reply', { nickname: who, title: '' }, m.text)
        showSubtitle(m.text, m.duration_ms)
        break
      }
      case 'danmaku': {
        const isMe = m.user && m.user.user_id === r.myId
        pushMsg(isMe ? 'me' : 'user', m.user, m.text)
        if (isMe && m.title_after && m.title_after !== m.user.title) setMyTitle(m.title_after)
        break
      }
      case 'picked':
        pushMsg('picked', m.user, '⭐ 主播翻牌：' + m.text)
        showPickedBanner(m.user, m.text)
        break
      case 'reply': {
        r.lastReplyAt = Date.now()
        if (m.expr) applyExpr(m.expr)     // 驱动断线时也能靠房间消息变脸
        const who = ascendedRef.current.find(p => p.persona_id === m.persona_id)?.name
          || m.persona_id || '鲸鱼娘'
        pushMsg('reply', { nickname: who, title: '' }, m.text)
        showSubtitle(m.text, m.duration_ms)
        break
      }
      case 'autonomy_beat':
        // 心跳自主行动（后端 autonomy.enabled + 有信息量的拍才推）：
        // proactive=她自己想说话（当主播回复展示）；reflect=她在沉淀自己（系统提示）
        if (m.kind === 'proactive' && m.text) {
          pushMsg('reply', { nickname: '鲸鱼娘', title: '自主' }, m.text)
          showSubtitle(m.text)
        } else if (m.kind === 'reflect' && m.note) {
          pushMsg('sys', null, `🌙 ${m.persona_id || '她'} 刚刚自省了一会儿`)
        }
        break
      case 'error':
        if (m.slow_mode) pushMsg('sys', null, `🐌 慢速模式：${Math.ceil((m.retry_after_ms || 0) / 1000)}s 后才能再发言`)
        else pushMsg('sys', null, '⚠ ' + (m.detail || '出错了'))
        break
    }
  }, [pushMsg, setVoteState, showPickedBanner, showSubtitle, applyExpr])

  const connectRoom = useCallback(() => {
    const r = rt.current
    if (r.dead()) return
    let sock: WebSocket
    try { sock = new WebSocket(wsBaseFor(r.API_BASE) + '/ws/room') } catch { setTimeout(connectRoom, 2500); return }
    r.rws = sock
    sock.onopen = () => { setRoomOn(true); setRoomLabel('房间在线'); rSend({ type: 'join', nickname: nickRef.current.trim() }) }
    sock.onmessage = (ev) => { try { handleRoom(JSON.parse(ev.data)) } catch { /* ignore */ } }
    sock.onclose = () => { if (r.rws === sock) { r.joined = false; setRoomOn(false); setRoomLabel('房间断开'); if (!r.dead()) setTimeout(connectRoom, 2500) } }
    sock.onerror = () => {}
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [handleRoom])

  const rSend = useCallback((o: any) => {
    const w = rt.current.rws
    if (w && w.readyState === WebSocket.OPEN) w.send(JSON.stringify(o))
  }, [])

  // ---- 数据加载 ----
  const loadFans = useCallback(async () => {
    try {
      // 带 X-Session-Token：裸 fetch 无令牌会被后端判成 local/admin（2026-11-16 审查 P0）
      const res = await fetch((rt.current.API_BASE || '/api') + '/room/fans?limit=20', { cache: 'no-store', headers: authHeaders() })
      const b = await res.json()
      setFans(b.fans || [])
    } catch { /* ignore */ }
  }, [])

  const loadAnnounce = useCallback(async () => {
    try {
      const res = await fetch((rt.current.API_BASE || '/api') + '/room/announce', { cache: 'no-store', headers: authHeaders() })
      if (res.ok) { const d = await res.json(); setAnnounce(d.text || '') }
    } catch { /* ignore */ }
  }, [])

  const loadRules = useCallback(async () => {
    try {
      const res = await fetch((rt.current.API_BASE || '/api') + '/room/autorule', { cache: 'no-store', headers: authHeaders() })
      if (!res.ok) {
        // 403 = 无权限：明说原因，别让「当前规则：—」看起来像没配置（2026-11-16 审查）
        if (res.status === 403) setRuleList('自动规则需房管权限查看')
        return
      }
      const b = await res.json()
      setWelcomeEnabled(!!b.welcome_enabled)
      setRuleList('当前规则：' + (b.rules.length ? b.rules.map((x: any) => `${x.keyword}→${x.reply}`).join('；') : '（无）'))
    } catch { /* ignore */ }
  }, [])

  // ---- 启动：API + 双 WS + Live2D ----
  useEffect(() => {
    const r = rt.current
    // 本次挂载领一个世代号；任何早于它的异步回来时都能判定自己已过期。
    const myGen = (r.gen += 1)
    r.destroyed = false
    r.dead = () => r.destroyed || r.gen !== myGen
    let resizeObs: ResizeObserver | null = null
    // 定时器挂在 ref 上而不是 effect 局部变量：StrictMode 下第一次挂载的
    // cleanup 早于它的 boot 赋值，用局部变量会让那一批定时器永远没人清。
    r.timers = r.timers || []
    const every = (fn: () => void, ms: number) => {
      const id = setInterval(fn, ms); r.timers.push(id); return id
    }

    const boot = async () => {
      r.API_BASE = await pickApi()
      // pickApi 是异步的（最多三轮 fetch）：这期间可能已被卸载/换代。
      // 不在这里判死，陈旧世代会继续注册定时器——同一批 interval 会跑两份。
      if (r.dead()) return
      connectDrive(); connectRoom(); loadFans(); loadAnnounce()
      every(loadFans, 30000)
      every(() => {
        if (!r.replyIntervalMs) return
        const el = r.replyIntervalMs - (Date.now() - r.lastReplyAt)
        setPaceBadge(el > 0 ? `下条翻牌 ~${Math.ceil(el / 1000)}s` : '节拍就绪')
      }, 1000)
      every(() => { if (Math.random() < 0.04) r.blink.v = 1 }, 300)

      // Live2D 舞台
      //
      // 模型来源由配置决定，不再写死。未配置时直接跳过整段舞台初始化：
      // 既不请求任何模型路径，也不会因为「去加载一个不存在的文件」而报出
      // 误导性的「模型加载失败」。弹幕、聊天、控制台等其余功能照常。
      if (!STAGE.url) {
        setModelErr('未配置舞台模型（VITE_ROOM_MODEL_URL）')
        return
      }
      try {
        const PIXI = await loadLive2D()
        if (r.dead()) return
        const app = new PIXI.Application({
          view: canvasRef.current!,
          backgroundAlpha: 0, antialias: true, autoStart: true,
          width: Math.max(1, stageRef.current!.clientWidth),
          height: Math.max(1, stageRef.current!.clientHeight),
        })
        r.app = app
        const model = await PIXI.live2d.Live2DModel.from(STAGE.url, { autoInteract: false })
        if (r.dead()) { model.destroy(); return }
        r.model = model
        setModelOk(true)
        // 模型加载前收到的 expr 可能已经变了：加载完立刻补一次当前表情。
        applyExpr(r.expr)
        const st = stageRef.current!
        // 量一次模型的「固有内容框」当作缩放基准，之后 fit 只改 scale/position。
        //
        // ⚠️ 不能用 model.width / model.height：那是 PIXI Container 的 width，
        //    等于 内容框 × **当前 scale**。拿它反推缩放会形成自反馈——
        //    ResizeObserver 每触发一次，scale 就在 min(w/W,h/H)*0.92 与 1
        //    之间来回跳，最终停在 1：4068px 的鲸鱼娘糊满 864px 的舞台，
        //    画面里只剩一张脸（"素材比例不对"这个现象就是这么来的）。
        //    internalModel.width/height 由 moc3 的 canvasinfo + layout 算出，
        //    加载后固定不变，才是正确的基准。
        model.scale.set(1)
        model.anchor.set(0.5, 0.5)
        const BASE_W = Math.max(1, model.internalModel?.width || model.width || 1)
        const BASE_H = Math.max(1, model.internalModel?.height || model.height || 1)
        const fit = () => {
          const w = st.clientWidth, h = st.clientHeight
          if (w <= 0 || h <= 0) return
          app.renderer.resize(w, h)
          // contain 式等比缩放，四周留 8% 呼吸边
          const scale = Math.min(w / BASE_W, h / BASE_H) * 0.92
          model.scale.set(scale)
          // anchor=0.5 时 pivot 正好是固有框中心，所以位置直接给舞台中心
          model.x = w / 2
          model.y = h / 2
        }
        fit()
        if (window.ResizeObserver) { resizeObs = new ResizeObserver(fit); resizeObs.observe(st) }
        app.stage.addChild(model)
        model.on('beforeModelUpdate', () => {
          const cm = model.internalModel.coreModel
          // 情绪强度 → 表情幅度。pixi 的 expression 动效对象自带 setWeight()：
          // 它乘在「默认脸 → 表情目标值」的插值上（Add / Multiply / Overwrite 三种
          // blend 都吃这个权重），所以不用逐项改 exp3 参数就能让强度真的生效。
          // 每帧对齐一次，异步加载完成的新表达式下一帧也能接上。
          const em2: any = model.internalModel?.motionManager?.expressionManager
          const cur = em2?.currentExpression
          if (cur?.setWeight) cur.setWeight(clamp01(r.exprK))
          const v = r.visemes
          const speaking = Object.keys(v).length > 0 || r.mouthOpen > 0.01
          // 只在真的在动嘴时覆盖嘴部参数：闲着的时候让 exp3 表情（例如问号嘴、
          // 悲伤嘴角）自己控制，否则每帧写 0 会把表情按平。
          if (speaking) {
            const open = clamp01((v.aa || 0) * 1.0 + (v.oh || 0) * 0.9 + (v.ou || 0) * 0.7 + (v.ee || 0) * 0.5 + (v.ih || 0) * 0.4)
            // 嘴形要能双向：ee/ih 拉宽（正），ou/oh 收圆（负）。此前用 clamp01 把负值
            // 全削成 0，圆唇口型永远出不来。
            const wide = clamp((v.ee || 0) + (v.ih || 0) * 0.6 - (v.ou || 0) * 0.8 - (v.oh || 0) * 0.5, -1, 1)
            cm.setParameterValueById('ParamMouthOpenY', Object.keys(v).length ? open : clamp01(r.mouthOpen))
            cm.setParameterValueById('ParamMouthForm', wide)
            r.mouthActive = true
          } else if (r.mouthActive) {
            // 说完最后一帧把嘴收回闭合：参数是持久的，不写 0 会停在半张嘴。
            cm.setParameterValueById('ParamMouthOpenY', 0)
            cm.setParameterValueById('ParamMouthForm', 0)
            r.mouthActive = false
          }
          // 眨眼同理：只有确实在闭眼时才覆盖 ParamEyeOpen，
          // 否则「闭眼类」表情（开心兴奋/晕晕）会被每帧的 1 强行撑开。
          r.blink.v = Math.max(0, r.blink.v - 0.12)
          const blinking = r.blink.v > 0.001
          if (blinking) {
            cm.setParameterValueById('ParamEyeLOpen', 1 - r.blink.v)
            cm.setParameterValueById('ParamEyeROpen', 1 - r.blink.v)
          }
          // 参数回落表情：模型不含该情绪的 exp3 表情时，靠这里合成一个近似表情。
          // 只在情绪切换后的第一帧写（参数是持久的，写一次即可），避免和上面
          // 的口型/眨眼每帧抢同一个参数。
          if (!r.poseApplied) {
            r.poseApplied = true
            const p = r.pose
            const set = (id: string, val: number | undefined) => {
              if (val !== undefined) cm.setParameterValueById(id, val)
            }
            set('ParamBrowLY', p.browY); set('ParamBrowRY', p.browY)
            set('ParamBrowLAngle', p.browAngle); set('ParamBrowRAngle', p.browAngle)
            set('ParamCheek', p.cheek)
            // 眼睛和嘴要避开正在生效的口型/眨眼，否则会把它们按平。
            if (!blinking) {
              set('ParamEyeLOpen', p.eyeOpen); set('ParamEyeROpen', p.eyeOpen)
            }
            if (!speaking && !r.mouthActive) set('ParamMouthForm', p.mouthForm)
          }
        })
      } catch (e: any) {
        setModelErr('模型加载失败：' + (e.message || e))
      }
    }
    boot()

    // 投票倒计时
    every(() => {
      const r2 = rt.current
      if (!r2.voteState) { setVoteCd(''); return }
      if (r2.voteState.open && (r2.voteState.remaining_s || 0) > 0) {
        r2.voteState.remaining_s = (r2.voteState.remaining_s || 0) - 1
        setVoteCd(`${r2.voteState.remaining_s}s`)
      } else setVoteCd('')
    }, 1000)

    return () => {
      r.destroyed = true
      r.timers.forEach((id: any) => clearInterval(id)); r.timers = []
      clearTimeout(r.bannerTimer); clearTimeout(r.subTimer)
      if (resizeObs) resizeObs.disconnect()
      try { r.dws?.close(); r.rws?.close() } catch { /* ignore */ }
      r.dws = null; r.rws = null
      try { r.model?.destroy() } catch { /* ignore */ }
      r.model = null
      // removeView=false：StrictMode 的二次挂载复用的是 React 树里同一个 canvas
      // 节点。传 true 会把它从 DOM 摘掉，而 React 并不知道，重挂后就一片空白。
      try { r.app?.destroy(false) } catch { /* ignore */ }
      r.app = null
      try { r.audioCtx?.close() } catch { /* ignore */ }
      r.audioCtx = null
      // 新建模后这些是「已落到旧模型上」的状态，不重置会让新模型跳过当前表情；
      // 口型/眨眼残留则会让重挂后先张一次嘴或先闭一次眼。
      r.exprApplied = null; r.mouthActive = false
      r.visemes = {}; r.mouthOpen = 0; r.blink.v = 0
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // ---- 控制台初始化：情绪清单 ----
  useEffect(() => {
    let dead = false
    ;(async () => {
      try {
        const e: any = await driveEmotions()
        if (!dead) setEmotions((e.emotions || []).map((x: any) => String(typeof x === 'string' ? x : x.name)))
      } catch { /* ignore */ }
    })()
    return () => { dead = true }
  }, [])

  const sendDanmaku = (e: React.FormEvent) => {
    e.preventDefault()
    const text = dmBox.trim(), r = rt.current
    if (nick.trim() !== myNick && r.joined) { setMyNick(nick.trim()); localStorage.setItem('room_nick', nick.trim()); rSend({ type: 'join', nickname: nick.trim() }) }
    if (!text) return
    rSend({ type: 'danmaku', text }); setDmBox('')
  }

  const castVote = (i: number) => { setMyChoice(i); rSend({ type: 'vote', choice: i }) }

  // ============ 直播间控制台 ============
  const stageNote = (text: string, err = false) => {
    setStageMsg({ text, err })
    setTimeout(() => setStageMsg({ text: '', err: false }), 3200)
  }

  // 上台人格：进控制台时现读房间状态和飞升池。不缓存——后端可能在别处被改过，
  // 而且换人是直播间最怕"看起来切了其实没切"的操作，宁可每次多两个请求。
  const loadStage = async () => {
    try {
      const [rp, pool] = await Promise.all([getRoomPersona(), listAscendedPersonas()])
      setRoomPersonaState(rp)
      setAscended(pool.personas.map(p => ({
        persona_id: p.persona_id, name: p.name || p.persona_id,
      })))
    } catch (e: any) {
      stageNote('✗ 读取上台人格失败：' + (e?.message || e), true)
    }
  }

  // 切换只改这个房间，不动全局激活人格；后端会广播 persona 帧给全场。
  // 空串 = 跟随全局，UI 上单独一个按钮，不要让用户靠"清空输入框"猜语义。
  const changeStagePersona = async (pid: string) => {
    if (stageBusy) return
    setStageBusy(true)
    try {
      const r = await setRoomPersona(pid)
      setRoomPersonaState(prev => ({
        ...prev, persona_id: r.persona_id ?? pid, effective: r.effective ?? pid,
      }))
      const label = pid ? (ascended.find(p => p.persona_id === pid)?.name || pid) : '全局激活人格'
      stageNote(`✓ 上台人格：${label}`)
    } catch (e: any) {
      // guest/user+ 权限差异由后端把关；这里如实回显，不假装成功
      stageNote('✗ 切换失败：' + (e?.message || e), true)
    } finally { setStageBusy(false) }
  }

  const randomStagePersona = () => {
    if (!ascended.length) { stageNote('飞升池是空的，先去飞升页造一个', true); return }
    const pick = ascended[Math.floor(Math.random() * ascended.length)]
    changeStagePersona(pick.persona_id)
  }

  // 纯变脸（不说话）：走 /ws/drive 的 expr 帧，改的是单例 hub 的表情，
  // 舞台上这只鲸鱼娘下一帧就变；强度也一起发（后端 2026-10-26 起支持）。
  const setExpr = (emo: string) => {
    setCurExpr(emo)
    applyExpr(emo)   // 本地立刻变脸，不等下一帧驱动（驱动没连也能看见）
    rt.current.exprK = exprK   // 幅度沿用当前滑杆值，新表情第一帧就是对的
    try {
      rt.current.dws?.send(JSON.stringify({ type: 'expr', expr: emo, intensity: exprK }))
    } catch { /* 驱动没连就算了 */ }
  }
  const changeExprK = (k: number) => {
    setExprK(k)
    rt.current.exprK = k       // 驱动帧里实时按这个权重渲染，不用重设表情
    try {
      rt.current.dws?.send(JSON.stringify({ type: 'expr', expr: curExpr, intensity: k }))
    } catch { /* ignore */ }
  }

  // 开口：走 /tts/speak（broadcast 让数字人当场开口+对口型）。
  // 带上台人格，音色才跟控制台里选的人一致；"跟随全局"时传 undefined。
  const doSay = async (e: React.FormEvent) => {
    e.preventDefault()
    const t = sayBox.trim()
    if (!t) return
    setStageBusy(true)
    try {
      const r: any = await ttsSpeak(t, roomPersona.persona_id || undefined,
        { expr: curExpr || undefined, intensity: exprK, broadcast: true })
      stageNote(r?.has_audio === false
        ? `已广播开口（无音频，引擎静音）· ${Math.round((r.duration_ms || 0) / 100) / 10}s`
        : `✓ 已开口 · ${Math.round((r.duration_ms || 0) / 100) / 10}s`)
      setSayBox('')
    } catch (err: any) {
      stageNote('✗ ' + (err?.message || err), true)
    } finally { setStageBusy(false) }
  }

  // 和主播说话：文本进 → /room/say → 文字立刻上屏，音频随后由 /ws/drive 的 say 帧送达。
  // utterance_id 把这次回复的文字 / 音频 / 情绪 / 口型串成同一句；「打断」复用 doStopSpeak。
  const sendToHost = async (e: React.FormEvent) => {
    e.preventDefault()
    const t = hostBox.trim()
    if (!t || hostBusy) return
    setHostBusy(true)
    pushMsg('me', { nickname: myNick || nick || '我', title: myTitle }, t)
    setHostBox('')
    try {
      const r = await roomSay(t)
      // 气泡名字按上台人格查飞升池——WS 的 reply 帧已这么做，HTTP 同步返回
      // 这条原来写死"鲸鱼娘"，换人格后会穿帮。
      const who = ascended.find(p => p.persona_id === (r.persona_id || roomPersona.effective))?.name
        || r.persona_id || roomPersona.effective || '鲸鱼娘'
      pushMsg('reply', { nickname: who }, r.reply)
      showSubtitle(r.reply, r.reply.length * 260)
      stageNote(`✓ 主播已回应 · ${Math.round(r.elapsed_ms)}ms · ${r.utterance_id}`)
    } catch (err: any) {
      pushMsg('sys', null, '⚠ ' + (err?.message || err))
    } finally { setHostBusy(false) }
  }

  // 停止说话：后端清待播队列 + 停口型并广播 stop；本地也立刻收声
  const doStopSpeak = async () => {
    stopAudio()
    try {
      const r: any = await ttsStop()
      stageNote(`✓ 已停止说话${r?.cleared ? `（丢弃 ${r.cleared} 条待播）` : ''}`)
    } catch (err: any) {
      stageNote('✗ ' + (err?.message || err), true)
    }
  }

  const doSing = async () => {
    if (!songTitle.trim()) { stageNote('先填歌名', true); return }
    if (!songLyrics.trim()) { stageNote('歌词至少要一行', true); return }
    try {
      await singRequest(songTitle.trim(), songLyrics.trim())
      stageNote(`✓ 已点歌：${songTitle.trim()}（入队待接管）`)
      setSongTitle(''); setSongLyrics('')
    } catch (e: any) { stageNote('✗ ' + (e?.message || e), true) }
  }

  // 房管写操作的统一出口：必须查 res.ok。
  // 踩过的坑：toggleWelcome / ruleDel 原来是裸 fetch，403/500 照样显示"✓ 已成功"，
  // 刷新后回退——比"点了没反应"更伤信任，它给的是错误的正反馈。
  // 这里用 rt.current.API_BASE 而不是 api.ts 的 http()：后端地址是运行时可配的
  // （Electron 壳里可能改端口），http() 用的是编译期 config.baseURL。
  const postApi = async (path: string, payload: any) => {
    const res = await fetch((rt.current.API_BASE || '/api') + path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...authHeaders() },
      body: JSON.stringify(payload),
    })
    const b = await res.json().catch(() => ({}))
    if (!res.ok) throw new Error(b?.error?.message || b?.detail || `HTTP ${res.status}`)
    return b
  }
  const admin = (payload: any) => postApi('/room/admin', payload)
  const admSet = async () => {
    if (!admUid.trim()) { setAdmMsg({ text: '先填用户 ID', err: true }); return }
    const payload: any = { action: 'set_status', user_id: admUid }
    if (admGuard !== '') payload.guard = Number(admGuard)
    if (admMedal.trim() !== '') payload.medal_level = Number(admMedal)
    if (admFollow !== '') payload.followed = admFollow === '1'
    try { const b = await admin(payload); setAdmMsg({ text: `✓ ${b.user_id} → ${b.title}（权重 ${b.weight}）`, err: false }); loadFans() }
    catch (e: any) { setAdmMsg({ text: '✗ ' + e.message, err: true }) }
  }
  const admBan = async () => {
    if (!admWord.trim()) { setAdmMsg({ text: '先填拉黑词', err: true }); return }
    try { const b = await admin({ action: 'ban_word', word: admWord }); setAdmMsg({ text: '✓ 已加入黑名单', err: false }); setBanList('当前黑名单：' + b.blacklist.join('、')); setAdmWord('') }
    catch (e: any) { setAdmMsg({ text: '✗ ' + e.message, err: true }) }
  }
  const voteStart = async () => {
    const q = voteQ2.trim()
    const opts = voteOpts2.split(/[,，\n]/).map(s => s.trim()).filter(Boolean)
    if (!q) { setAdmMsg({ text: '先填投票问题', err: true }); return }
    if (opts.length < 2) { setAdmMsg({ text: '至少 2 个选项', err: true }); return }
    try {
      await postApi('/room/vote', { question: q, options: opts, duration_s: voteDur })
      setAdmMsg({ text: `✓ 投票已发起：${q}`, err: false })
    } catch (e: any) { setAdmMsg({ text: '✗ ' + e.message, err: true }) }
  }
  const applySlow = async () => {
    try { const b = await admin({ action: 'set_slow', slow_s: Math.max(0, slowSec) }); setAdmMsg({ text: slowSec === 0 ? '✓ 已关闭慢速' : `✓ 慢速开启：${b.slow_s}s/人`, err: false }) }
    catch (e: any) { setAdmMsg({ text: '✗ ' + e.message, err: true }) }
  }
  const toggleWelcome = async (on: boolean) => {
    try {
      await postApi('/room/autorule', { welcome_enabled: on })
      setWelcomeEnabled(on)
      setAdmMsg({ text: on ? '✓ 已开启自动欢迎' : '✓ 已关闭自动欢迎', err: false })
    } catch (e: any) { setAdmMsg({ text: '✗ ' + e.message, err: true }) }
  }
  const ruleAdd = async () => {
    if (!ruleKw.trim() || !ruleReply.trim()) { setAdmMsg({ text: '关键词和回复都要填', err: true }); return }
    try {
      await postApi('/room/autorule', { action: 'add', keyword: ruleKw, reply: ruleReply })
      setAdmMsg({ text: '✓ 规则已加', err: false }); setRuleKw(''); setRuleReply(''); loadRules()
    } catch (e: any) { setAdmMsg({ text: '✗ ' + e.message, err: true }) }
  }
  const ruleDel = async () => {
    if (!ruleKw.trim()) { setAdmMsg({ text: '填要删的关键词', err: true }); return }
    try {
      await postApi('/room/autorule', { action: 'del', keyword: ruleKw })
      setAdmMsg({ text: '✓ 已删除', err: false }); setRuleKw(''); loadRules()
    } catch (e: any) { setAdmMsg({ text: '✗ ' + e.message, err: true }) }
  }
  const setAnnounceApi = async () => {
    const t = window.prompt('设置直播公告（留空=清除）：', announce)
    if (t === null) return
    try {
      await postApi('/room/announce', { text: t })
      setAdmMsg({ text: t ? '✓ 公告已更新' : '✓ 公告已清除', err: false })
    } catch (e: any) { setAdmMsg({ text: '✗ ' + e.message, err: true }) }
  }

  const total = vote?.total || 0

  return (
    <div style={{ display: 'flex', flexDirection: 'column', height: '100%', position: 'relative' }}>
      <div className="page-header" style={{ flexWrap: 'wrap', gap: 10 }}>
        <h2>大肥鱼聊天室 <small style={{ color: 'var(--fg-2)', fontWeight: 400 }}>鲸鱼娘直播间</small></h2>
        <span><span style={{ display: 'inline-block', width: 10, height: 10, borderRadius: '50%', background: driveOn ? 'var(--ok)' : '#555', marginRight: 6 }} />{driveLabel}</span>
        <span><span style={{ display: 'inline-block', width: 10, height: 10, borderRadius: '50%', background: roomOn ? 'var(--ok)' : '#555', marginRight: 6 }} />{roomLabel}</span>
        <span className="badge">在线 {online}</span>
        <span className="badge">{paceBadge}</span>
      </div>

      {announce && (
        <div style={{ background: 'rgba(90,167,255,.12)', border: '1px solid var(--accent)', borderRadius: 8, padding: '6px 12px', marginBottom: 8, fontSize: 13, display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <span>📢 {announce}</span>
          <button className="btn" style={{ padding: '2px 8px', fontSize: 12 }} onClick={setAnnounceApi}>改</button>
        </div>
      )}

      <div style={{ flex: 1, minHeight: 0, display: 'grid', gridTemplateColumns: '1fr 340px', gap: 16 }}>
        {/* 左：Live2D 舞台 + 弹幕 feed + 输入 */}
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8, minHeight: 0 }}>
          <div ref={stageRef} style={{ flex: 1, position: 'relative', borderRadius: 12, overflow: 'hidden', background: 'linear-gradient(180deg,#0d1020,#131834 70%)', border: '1px solid var(--border)', minHeight: 200 }}>
            <canvas ref={canvasRef} style={{ position: 'absolute', inset: 0, width: '100%', height: '100%' }} />
            {/* 合规：AI 生成内容必须常驻显式标识（见 libs/compliance.py） */}
            <AiLabel />
            {!modelOk && !modelErr && (
              <div style={{ position: 'absolute', inset: 0, display: 'flex', alignItems: 'center', justifyContent: 'center', color: 'var(--fg-2)' }}>正在加载舞台模型…</div>
            )}
            {modelErr && <div style={{ position: 'absolute', inset: 0, display: 'flex', alignItems: 'center', justifyContent: 'center', color: 'var(--err)' }}>{modelErr}</div>}
            {/* 字幕浮层 */}
            {subtitle && (
              <div style={{ position: 'absolute', bottom: 16, left: '50%', transform: 'translateX(-50%)', maxWidth: '80%', background: 'rgba(10,12,26,.85)', border: '1px solid var(--accent)', borderRadius: 8, padding: '8px 16px', fontSize: 15, color: '#fff', textAlign: 'center' }}>{subtitle}</div>
            )}
            {/* 翻牌横幅 */}
            {pickedBanner && (
              <div style={{ position: 'absolute', top: 16, left: '50%', transform: 'translateX(-50%)', background: 'rgba(255,180,84,.15)', border: '1px solid var(--warn)', borderRadius: 8, padding: '8px 16px', fontSize: 13, maxWidth: '80%' }}>
                <div style={{ color: 'var(--warn)', fontWeight: 600 }}>{pickedBanner.who}</div>
                <div>{pickedBanner.what}</div>
              </div>
            )}
            {/* 投票浮卡 */}
            {vote && (
              <div style={{ position: 'absolute', bottom: 16, left: 16, width: 260, background: 'rgba(10,12,26,.9)', border: '1px solid var(--accent)', borderRadius: 10, padding: 12, fontSize: 13 }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 8 }}>
                  <b>🗳 {vote.question}</b>
                  <span className={`badge ${vote.open ? 'ok' : ''}`}>{vote.open ? '投票中' : '已结束'} {voteCd}</span>
                </div>
                {vote.options.map((opt, i) => {
                  const cnt = (vote.counts && vote.counts[i]) || 0
                  const pc = total ? Math.round(cnt / total * 100) : 0
                  return (
                    <button key={i} onClick={() => vote.open && castVote(i)} disabled={!vote.open}
                      style={{ position: 'relative', width: '100%', marginBottom: 4, padding: '6px 8px', textAlign: 'left', background: myChoice === i ? 'rgba(90,167,255,.25)' : 'rgba(255,255,255,.05)', border: '1px solid var(--border)', borderRadius: 6, color: 'inherit', cursor: vote.open ? 'pointer' : 'default', overflow: 'hidden' }}>
                      <span style={{ position: 'absolute', left: 0, top: 0, bottom: 0, width: pc + '%', background: 'rgba(90,167,255,.18)', transition: 'width .3s' }} />
                      <span style={{ position: 'relative', display: 'flex', justifyContent: 'space-between' }}>
                        <span>{i + 1}. {opt}</span><span style={{ color: 'var(--fg-2)' }}>{cnt}票 {pc}%</span>
                      </span>
                    </button>
                  )
                })}
                <div style={{ fontSize: 11, color: 'var(--fg-2)' }}>{total} 票 / {vote.voters || 0} 人{!vote.open && vote.leader ? ` · 结果：${vote.leader}` : ''}</div>
              </div>
            )}
          </div>
          {/* 弹幕 feed */}
          <div ref={feedRef} style={{ height: 180, overflowY: 'auto', border: '1px solid var(--border)', borderRadius: 12, padding: 12, background: 'var(--bg-2)', fontSize: 13 }}>
            {messages.map(m => (
              <div key={m.id} style={{ marginBottom: 4, color: m.kind === 'sys' ? 'var(--fg-2)' : m.kind === 'reply' ? 'var(--accent)' : m.kind === 'picked' ? 'var(--warn)' : 'inherit' }}>
                {m.kind !== 'sys' && <b style={{ marginRight: 6 }}>{m.title && <span style={{ color: titleClass(m.title), marginRight: 4, fontSize: 11 }}>[{m.title}]</span>}{m.nickname}:</b>}
                {m.text}
              </div>
            ))}
          </div>
          {/* 输入行 */}
          <form onSubmit={sendDanmaku} style={{ display: 'flex', gap: 8 }}>
            <input className="input" value={nick} onChange={e => setNick(e.target.value)} placeholder="昵称" style={{ width: 120 }} />
            <input className="input" value={dmBox} onChange={e => setDmBox(e.target.value)} placeholder="发条弹幕…" style={{ flex: 1 }} />
            <button className="btn primary" type="submit">发送</button>
          </form>
          {/* 和主播说话：与弹幕分流——这句一定被回应，且主播用语音回 */}
          <form onSubmit={sendToHost} style={{ display: 'flex', gap: 8, marginTop: 6 }}>
            <input className="input" value={hostBox} onChange={e => setHostBox(e.target.value)}
              placeholder="直接和主播说话（文本进，鲸鱼娘用语音回）…" style={{ flex: 1 }} />
            <button className="btn primary" type="submit" disabled={hostBusy}>
              {hostBusy ? '思考中…' : '说话'}
            </button>
            <button className="btn" type="button" onClick={doStopSpeak} title="打断当前语音">打断</button>
          </form>
          <div style={{ fontSize: 12, color: 'var(--fg-2)' }}>
            我是 <b>{myNick || '—'}</b>{myTitle && <> · <span style={{ color: titleClass(myTitle) }}>{myTitle}</span></>} · 权重 {myWeight}
          </div>
        </div>

        {/* 右：tabs（亲密榜 / 房管） */}
        <div style={{ display: 'flex', flexDirection: 'column', minHeight: 0 }}>
          <div style={{ display: 'flex', gap: 4, marginBottom: 8 }}>
            <button className={`btn ${tab === 'fans' ? 'primary' : ''}`} style={{ flex: 1 }} onClick={() => { setTab('fans'); loadFans() }}>亲密榜</button>
            <button className={`btn ${tab === 'stage' ? 'primary' : ''}`} style={{ flex: 1 }} onClick={() => { setTab('stage'); loadStage() }}>控制台</button>
            <button className={`btn ${tab === 'admin' ? 'primary' : ''}`} style={{ flex: 1 }} onClick={() => { setTab('admin'); loadRules() }}>房管</button>
          </div>
          {tab === 'stage' && (
            <div style={{ flex: 1, overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: 10 }}>
              <div className="card">
                <h3>上台人格（谁在播）</h3>
                <div style={{ fontSize: 12, color: 'var(--fg-2)' }}>
                  当前：<b>{roomPersona.effective || '—'}</b>
                  {!roomPersona.persona_id && ' · 跟随全局激活人格'}
                  <br />切换只影响本房间，翻牌回复的措辞和音色都跟着换。
                </div>
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4, marginTop: 6 }}>
                  <button className={`btn ${!roomPersona.persona_id ? 'primary' : ''}`}
                    style={{ padding: '3px 8px', fontSize: 12 }}
                    disabled={stageBusy} onClick={() => changeStagePersona('')}>跟随全局</button>
                  {ascended.map(p => (
                    <button key={p.persona_id}
                      className={`btn ${roomPersona.persona_id === p.persona_id ? 'primary' : ''}`}
                      title={p.persona_id} style={{ padding: '3px 8px', fontSize: 12 }}
                      disabled={stageBusy} onClick={() => changeStagePersona(p.persona_id)}>{p.name}</button>
                  ))}
                  <button className="btn" style={{ padding: '3px 8px', fontSize: 12 }}
                    disabled={stageBusy} onClick={randomStagePersona}>🎲 随机</button>
                </div>
                {!ascended.length && (
                  <div style={{ fontSize: 11, color: 'var(--fg-2)', marginTop: 4 }}>
                    飞升池为空——去「飞升」页造一个，或直接选「跟随全局」。
                  </div>
                )}
              </div>

              <div className="card">
                <h3>情绪（当场变脸）</h3>
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                  {(emotions.length ? emotions : ['neutral']).map(e => (
                    <button key={e} className={`btn ${curExpr === e ? 'primary' : ''}`}
                      style={{ padding: '3px 8px', fontSize: 12 }} onClick={() => setExpr(e)}>{e}</button>
                  ))}
                </div>
                <label style={{ display: 'block', fontSize: 12, color: 'var(--fg-2)', marginTop: 6 }}>
                  强度 {exprK.toFixed(2)}
                  <input type="range" min={0} max={1} step={0.05} value={exprK}
                    onChange={e => changeExprK(Number(e.target.value))} style={{ width: '100%' }} />
                </label>
                <div style={{ fontSize: 11, color: 'var(--fg-2)' }}>
                  只变表情不变台词；要它带语气说话用下面「开口」。
                </div>
              </div>

              <div className="card">
                <h3>开口（主播原声）</h3>
                <form onSubmit={doSay}>
                  <textarea className="textarea" rows={2} placeholder="输入要它当场说的话…"
                    value={sayBox} onChange={e => setSayBox(e.target.value)} />
                  <button className="btn primary" style={{ width: '100%', marginTop: 4 }} disabled={stageBusy}>
                    {stageBusy ? '合成中…' : `🔊 说（${curExpr || '自动'}）`}
                  </button>
                </form>
                <button className="btn" style={{ width: '100%', marginTop: 4 }} onClick={doStopSpeak}>
                  ■ 停止说话
                </button>
                <div style={{ fontSize: 11, color: 'var(--fg-2)', marginTop: 4 }}>
                  广播到 /ws/drive：舞台上这只当场开口 + 对口型。不选情绪时按台词自动判断语气。
                </div>
              </div>

              <div className="card">
                <h3>点歌</h3>
                <input className="input" placeholder="歌名" value={songTitle}
                  onChange={e => setSongTitle(e.target.value)} style={{ width: '100%', marginBottom: 4 }} />
                <textarea className="textarea" rows={2} placeholder="歌词（按行/句号切）"
                  value={songLyrics} onChange={e => setSongLyrics(e.target.value)} />
                <button className="btn" style={{ width: '100%', marginTop: 4 }} onClick={doSing}>🎵 点歌</button>
                <div style={{ fontSize: 11, color: 'var(--fg-2)', marginTop: 4 }}>
                  入队后由本机唱歌链路接管播放。
                </div>
              </div>

              {stageMsg.text && (
                <div style={{ fontSize: 12, color: stageMsg.err ? 'var(--err)' : 'var(--ok)' }}>{stageMsg.text}</div>
              )}
            </div>
          )}
          {tab === 'fans' ? (
            <div className="card" style={{ flex: 1, overflowY: 'auto' }}>
              <h3>亲密榜 TOP20<button className="btn" style={{ float: 'right', padding: '2px 8px', fontSize: 11 }} onClick={loadFans}>刷新</button></h3>
              {fans.map((f, i) => (
                <div key={f.user_id} style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '6px 0', borderBottom: '1px dashed var(--border)', fontSize: 13 }}>
                  <div style={{ width: 22, height: 22, borderRadius: '50%', background: i < 3 ? 'var(--warn)' : 'var(--bg-2)', display: 'grid', placeItems: 'center', fontSize: 11, fontWeight: 600 }}>{i + 1}</div>
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <div>{f.nickname}</div>
                    <div style={{ fontSize: 11, color: 'var(--fg-2)' }}>弹幕 {f.danmaku_count} · 被翻牌 {f.picked_count} · 权重 {f.weight}</div>
                  </div>
                  {f.title && <span style={{ fontSize: 11, color: titleClass(f.title) }}>{f.title}</span>}
                  <span style={{ color: 'var(--accent)', fontWeight: 600 }}>{f.intimacy}</span>
                </div>
              ))}
              {fans.length === 0 && <div style={{ color: 'var(--fg-2)', fontSize: 12, padding: 8 }}>还没有观众上榜</div>}
            </div>
          ) : tab === 'admin' ? (
            <div style={{ flex: 1, overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: 10 }}>
              <div className="card">
                <h3>设身份</h3>
                <input className="input" placeholder="用户 ID" value={admUid} onChange={e => setAdmUid(e.target.value)} style={{ width: '100%', marginBottom: 4 }} />
                <div style={{ display: 'flex', gap: 4 }}>
                  <select className="select" value={admGuard} onChange={e => setAdmGuard(e.target.value)} style={{ flex: 1 }}>
                    <option value="">不改大航海</option><option value="1">总督</option><option value="2">提督</option><option value="3">舰长</option><option value="0">无</option>
                  </select>
                  <input className="input" placeholder="粉丝牌等级" value={admMedal} onChange={e => setAdmMedal(e.target.value)} style={{ width: 80 }} />
                  <select className="select" value={admFollow} onChange={e => setAdmFollow(e.target.value)} style={{ width: 80 }}>
                    <option value="">不改关注</option><option value="1">已关注</option><option value="0">未关注</option>
                  </select>
                </div>
                <button className="btn primary" style={{ width: '100%', marginTop: 4 }} onClick={admSet}>应用身份</button>
              </div>
              <div className="card">
                <h3>拉黑词</h3>
                <div style={{ display: 'flex', gap: 4 }}>
                  <input className="input" placeholder="要屏蔽的词" value={admWord} onChange={e => setAdmWord(e.target.value)} style={{ flex: 1 }} />
                  <button className="btn" onClick={admBan}>拉黑</button>
                </div>
                <div style={{ fontSize: 11, color: 'var(--fg-2)', marginTop: 4 }}>{banList || '当前黑名单：—'}</div>
              </div>
              <div className="card">
                <h3>自动规则</h3>
                <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12, cursor: 'pointer' }}>
                  <input type="checkbox" checked={welcomeEnabled} onChange={e => toggleWelcome(e.target.checked)} /> 新人进房自动欢迎
                </label>
                <input className="input" placeholder="关键词" value={ruleKw} onChange={e => setRuleKw(e.target.value)} style={{ width: '100%', marginTop: 4 }} />
                <input className="input" placeholder="回复（{nick} = 观众昵称）" value={ruleReply} onChange={e => setRuleReply(e.target.value)} style={{ width: '100%', marginTop: 4 }} />
                <div style={{ display: 'flex', gap: 4, marginTop: 4 }}>
                  <button className="btn primary" style={{ flex: 1 }} onClick={ruleAdd}>加规则</button>
                  <button className="btn" style={{ flex: 1 }} onClick={ruleDel}>删该词</button>
                </div>
                <div style={{ fontSize: 11, color: 'var(--fg-2)', marginTop: 4 }}>{ruleList}</div>
              </div>
              <div className="card">
                <h3>发起投票</h3>
                <input className="input" placeholder="问题" value={voteQ2} onChange={e => setVoteQ2(e.target.value)} style={{ width: '100%', marginBottom: 4 }} />
                <input className="input" placeholder="选项（逗号/换行分隔，2~6 个）" value={voteOpts2} onChange={e => setVoteOpts2(e.target.value)} style={{ width: '100%', marginBottom: 4 }} />
                <div style={{ display: 'flex', gap: 4 }}>
                  <input className="input" type="number" value={voteDur} min={5} max={600} onChange={e => setVoteDur(Number(e.target.value))} style={{ width: 80 }} />
                  <button className="btn primary" style={{ flex: 1 }} onClick={voteStart}>发起投票</button>
                </div>
              </div>
              <div className="card">
                <h3>慢速模式（防刷屏）</h3>
                <div style={{ display: 'flex', gap: 4 }}>
                  <input className="input" type="number" value={slowSec} min={0} max={300} onChange={e => setSlowSec(Number(e.target.value))} style={{ width: 80 }} />
                  <button className="btn" style={{ flex: 1 }} onClick={applySlow}>应用慢速</button>
                </div>
                <div style={{ fontSize: 11, color: 'var(--fg-2)', marginTop: 4 }}>每用户最小发言间隔（秒，0=关闭）</div>
              </div>
              {admMsg.text && <div style={{ fontSize: 12, color: admMsg.err ? 'var(--err)' : 'var(--ok)', padding: 4 }}>{admMsg.text}</div>}
              <div style={{ fontSize: 11, color: 'var(--fg-2)', borderTop: '1px solid var(--border)', paddingTop: 8 }}>
                舞台模型：{STAGE.url ? STAGE.url : '未配置'} · 模型的许可与署名由部署方按所用素材自行标注
              </div>
            </div>
          ) : null}
        </div>
      </div>
    </div>
  )
}
