// 2D 虚拟主播（React 版）· 程序化 Canvas 形象
// 移植自 demo/vtuber2d.html：零依赖程序化绘制 + /ws/drive 驱动 + a2d 参数层 + viseme 口型
// 形象绘制函数与 demo 完全一致（PAL/drawBackground/drawBody/drawAvatar 等）

import { useEffect, useRef, useState, useCallback } from 'react'
import PersonaPicker, { usePersonaSelection } from '../components/PersonaPicker'
import AiLabel from '../components/AiLabel'
import { listAscendedPersonas, ttsStop, authHeaders } from '../api'
import {
  Live2DStage,
  type Live2DStageHandle,
} from '../avatar/live2d/Live2DStage'
import {
  avatarMediaUrl,
  resolveAvatarMediaBinding,
  type AvatarMediaRecord,
  type VoiceModelBinding,
} from '../avatar/live2d/avatarMedia'
import { RequestFrameGate } from '../avatar/live2d/frameGate'
import {
  live2DConfiguredEnabled,
  selectedLive2DModel,
} from '../avatar/live2d/manifest'
import type {
  Live2DMetrics,
  Live2DStatus,
} from '../avatar/live2d/types'

const clamp01 = (x: any) => { x = Number(x); return x < 0 ? 0 : x > 1 ? 1 : (Number.isFinite(x) ? x : 0) }
const clamp = (x: number, a: number, b: number) => (x < a ? a : x > b ? b : x)
const lerp = (a: number, b: number, t: number) => a + (b - a) * t

const EMOTIONS = ['neutral', 'positive', 'excited', 'curious', 'negative', 'tired', 'hesitant', 'angry']
const EMO_CN: Record<string, string> = {
  neutral: '平静', positive: '开心', excited: '兴奋', curious: '好奇',
  negative: '低落', tired: '疲惫', hesitant: '犹豫', angry: '生气',
}

// 与 libs/vtuber2d.py::_EXPRESSION_TABLE 镜像（只写偏离中性的键）
const DEMO_NEUTRAL: Record<string, number> = {
  brow_raise: 0, brow_furrow: 0, eye_open: 1, eye_wide: 0, pupil: 0.5,
  mouth_curve: 0.15, mouth_open: 0, blush: 0, sweat: 0, head_tilt: 0,
  head_nod: 0, breath: 0.35,
}
const DEMO_EXPR: Record<string, Partial<Record<keyof typeof DEMO_NEUTRAL, number>>> = {
  neutral: {},
  positive: { mouth_curve: 0.75, eye_open: 0.95, pupil: 0.62, blush: 0.28, breath: 0.40 },
  excited: { brow_raise: 0.85, eye_wide: 0.75, eye_open: 1.05, pupil: 0.80, mouth_curve: 0.55, mouth_open: 0.55, blush: 0.50, breath: 0.55 },
  curious: { brow_raise: 0.60, head_tilt: 0.45, eye_wide: 0.20, mouth_open: 0.15, pupil: 0.60 },
  negative: { brow_raise: 0.10, brow_furrow: 0.35, mouth_curve: 0, eye_open: 0.80, pupil: 0.42 },
  tired: { brow_raise: 0.05, eye_open: 0.55, pupil: 0.40, mouth_curve: 0.10, breath: 0.22, head_tilt: 0.20 },
  hesitant: { brow_furrow: 0.55, mouth_curve: 0.05, eye_open: 0.85, sweat: 0.35, head_tilt: 0.30 },
  angry: { brow_furrow: 0.95, eye_wide: 0.50, eye_open: 1.05, mouth_curve: 0, mouth_open: 0.45, pupil: 0.35, blush: 0.15 },
}
function demoExprParams(emotion: string, intensity?: number) {
  const k = intensity === undefined ? 1 : intensity
  const out = Object.assign({}, DEMO_NEUTRAL)
  const d = DEMO_EXPR[emotion] || {}
  for (const key in d) (out as any)[key] = DEMO_NEUTRAL[key] + ((d as any)[key] - DEMO_NEUTRAL[key]) * k
  return out
}

// 中文音节 → viseme 权重（仅供 demo 模式）
const DEMO_VIS: Record<string, Record<string, number>> = {
  ni: { ih: 0.9, ee: 0.25 }, hao: { aa: 0.75, ou: 0.23 }, jin: { ih: 0.88, ee: 0.25 },
  tian: { aa: 0.6, ih: 0.19 }, zhen: { ee: 0.72, aa: 0.11 }, kai: { aa: 0.71 },
  xin: { ih: 0.88 }, wo: { oh: 0.85, ou: 0.55 }, de: { ee: 0.85 },
  ke: { aa: 0.6 }, yi: { ih: 0.9 }, ge: { ee: 0.8 }, shi: { ih: 0.6, ee: 0.3 },
  jiu: { ih: 0.6, ou: 0.3 }, bu: { oh: 0.8 }, tai: { aa: 0.75 }, bang: { aa: 0.65 },
  le: { ee: 0.8 }, zen: { ee: 0.72 }, me: { ee: 0.85 }, hui: { ih: 0.6 },
  qing: { ih: 0.85 }, xiu: { ih: 0.6, ou: 0.2 }, xi: { ih: 0.9 },
  xia: { aa: 0.9 }, ai: { aa: 0.9 }, you: { oh: 0.8 }, dian: { ih: 0.8, aa: 0.2 },
  nan: { aa: 0.65 }, guo: { oh: 0.8 }, ne: { ee: 0.85 }, zai: { aa: 0.7 },
  bie: { ee: 0.8 }, zhe: { ee: 0.8 }, yang: { aa: 0.7 }, shuo: { oh: 0.75, ou: 0.3 },
  ba: { aa: 0.75 },
}

// ---- 调色板：按人格解析（2D 形象的「外观」）--------------------------------
// 画法本身是程序化的（demo 移植），唯一能体现「这是哪个人格」的就是配色。
// 两条来源，优先级从高到低：
//   ① persona 档案的 appearance 段（skin/hair/eye/cloth，后端 /persona/ascended 下发）
//   ② 按 persona_id 稳定派生（djb2 哈希 → 色相）——没配置外观时也能换人换色，
//      且同一个 id 每次算出来都一样，不会刷新一次变一次脸。
// 只存基色，明暗面现算：改一个发色，高光和阴影跟着走。
const BASE_SKIN = '#ffe2d1'      // 肤色不参与派生——不然会画出彩虹色的人

// ---- 立绘（官方原图）：public/models/personas/<persona_id>.{png,jpg,webp} ----
// 有立绘就整幅画立绘，没有才退回下面的程序化色块人形。
// 用「文件名约定」而不是档案字段：官方原图属于第三方 IP，不入库（见 .gitignore），
// 换机器把图按同名放回去即可，不用改 PG 也不用改 persona.yaml。
const ART_DIR = '/models/personas/'
const ART_EXTS = ['png', 'jpg', 'webp']

/** 后端上传的立绘（/persona/<id>/art）要拼 API 前缀；/models/... 是前端静态资源。 */
function artSrc(url: string, base: string): string {
  if (!url) return ''
  if (/^(?:https?:)?\/\//.test(url) || url.startsWith('data:') || url.startsWith('blob:')) return url
  if (url.startsWith('/persona/')) return base.replace(/\/$/, '') + url
  return url
}

function loadArtUrl(url: string): Promise<HTMLImageElement | null> {
  return new Promise(resolve => {
    const img = new Image()
    img.onload = () => resolve(img)
    img.onerror = () => resolve(null)
    img.src = url
  })
}

function probeArt(pid: string): Promise<HTMLImageElement | null> {
  return new Promise(resolve => {
    const tryAt = (i: number) => {
      if (i >= ART_EXTS.length) { resolve(null); return }
      const img = new Image()
      img.onload = () => resolve(img)
      img.onerror = () => tryAt(i + 1)
      img.src = `${ART_DIR}${pid}.${ART_EXTS[i]}`
    }
    tryAt(0)
  })
}

function hashStr(s: string): number {
  let h = 5381
  for (let i = 0; i < s.length; i++) h = ((h << 5) + h + s.charCodeAt(i)) | 0
  return Math.abs(h)
}

function hexToRgb(hex: string): [number, number, number] {
  let h = (hex || '').trim().replace('#', '')
  if (h.length === 3) h = h[0] + h[0] + h[1] + h[1] + h[2] + h[2]
  const n = parseInt(h || '000000', 16)
  if (!Number.isFinite(n)) return [0, 0, 0]
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255]
}

function rgbToHsl(r: number, g: number, b: number): [number, number, number] {
  r /= 255; g /= 255; b /= 255
  const mx = Math.max(r, g, b), mn = Math.min(r, g, b), d = mx - mn
  let hh = 0
  if (d !== 0) {
    if (mx === r) hh = ((g - b) / d) % 6
    else if (mx === g) hh = (b - r) / d + 2
    else hh = (r - g) / d + 4
    hh *= 60; if (hh < 0) hh += 360
  }
  const l = (mx + mn) / 2
  const s = d === 0 ? 0 : d / (1 - Math.abs(2 * l - 1))
  return [hh, s * 100, l * 100]
}

function hslToHex(h: number, s: number, l: number): string {
  h = ((h % 360) + 360) % 360; s = clamp(s, 0, 100) / 100; l = clamp(l, 0, 100) / 100
  const c = (1 - Math.abs(2 * l - 1)) * s
  const x = c * (1 - Math.abs(((h / 60) % 2) - 1))
  const m = l - c / 2
  let r = 0, g = 0, b = 0
  if (h < 60) { r = c; g = x } else if (h < 120) { r = x; g = c }
  else if (h < 180) { g = c; b = x } else if (h < 240) { g = x; b = c }
  else if (h < 300) { r = x; b = c } else { r = c; b = x }
  const to = (v: number) => Math.round((v + m) * 255).toString(16).padStart(2, '0')
  return '#' + to(r) + to(g) + to(b)
}

/** 在基色上按 HSL 偏移出高光/阴影。 */
function shift(hex: string, dl: number, ds = 0): string {
  const [r, g, b] = hexToRgb(hex)
  const [h, s, l] = rgbToHsl(r, g, b)
  return hslToHex(h, s + ds, l + dl)
}

const NEUTRAL_PAL = {
  pupil: '#241f38', white: '#fffdfe', lash: '#3a2f52',
  mouth: '#c2506a', mouthDark: '#9b3a52', blush: '#ff9fb0', tear: '#a8d8ff',
}

function buildPalette(pid: string, app?: Record<string, string> | null): Record<string, string> {
  const hue = hashStr(pid || 'default') % 360
  const skin = app?.skin || BASE_SKIN
  const hair = app?.hair || hslToHex(hue, 42, 52)
  const eye = app?.eye || hslToHex((hue + 195) % 360, 58, 56)
  const cloth = app?.cloth || hslToHex((hue + 130) % 360, 62, 72)
  return {
    bg1: hslToHex(hue, 70, 94), bg2: hslToHex((hue + 50) % 360, 62, 93),
    skin, skinShade: shift(skin, -10), skinLine: shift(skin, -18),
    hair, hairLit: shift(hair, 14), hairShade: shift(hair, -14),
    cloth, clothShade: shift(cloth, -12),
    eye, eyeLit: shift(eye, 18),
    ...NEUTRAL_PAL,
  }
}

const DEMO_SCRIPT = [
  { emotion: 'neutral', text: '你好呀，我是你的数字分身。' },
  { emotion: 'excited', text: '哇，这个真的太棒了！' },
  { emotion: 'curious', text: '咦，那是怎么回事？' },
  { emotion: 'positive', text: '今天心情很好，谢谢你。' },
  { emotion: 'hesitant', text: '嗯……这个我不太确定。' },
  { emotion: 'tired', text: '我有点困了，想休息一下。' },
  { emotion: 'negative', text: '唉，有点难过呢。' },
  { emotion: 'angry', text: '不要再这样说啦！' },
]

export default function Vtuber2DPage() {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const live2dRef = useRef<Live2DStageHandle>(null)
  const live2dModel = useRef(selectedLive2DModel()).current
  const [linked, setLinked] = useState(false)
  const [linkLabel, setLinkLabel] = useState('未连接')
  const [rateBadge, setRateBadge] = useState('— Hz')
  const [srcBadge, setSrcBadge] = useState<{ text: string; cls: string }>({ text: '口型：—', cls: 'badge' })
  const [exprBadge, setExprBadge] = useState('表情：—')
  const [chatBox, setChatBox] = useState('')
  const [personaId, setPersonaId] = usePersonaSelection()   // 现场选人：本轮对话用哪份人格
  // 已飞升人格池：进页面时随机抽一个上台（用户可从下拉框改，也可点「换一个」重抽）
  const [ascended, setAscended] = useState<string[]>([])
  // 人格 id → 外观基色（来自档案 appearance 段）。画的时候按当前人格取。
  const looks = useRef<Record<string, Record<string, string>>>({})
  const [hasLook, setHasLook] = useState(false)
  // 人格 id → 立绘（undefined=没查过，null=查过没有，Image=有）
  const arts = useRef<Record<string, HTMLImageElement | null>>({})
  const [artReady, setArtReady] = useState(false)
  const [speakBox, setSpeakBox] = useState('')
  const [micOn, setMicOn] = useState(false)
  const [cbSmooth, setCbSmooth] = useState(true)
  const [cbDebug, setCbDebug] = useState(false)
  const [cbMirror, setCbMirror] = useState(true)
  const [log, setLog] = useState<Array<{ id: number; text: string }>>([])
  const [kv, setKv] = useState<Array<[string, string]>>([])
  const [curEmo, setCurEmo] = useState('neutral')
  const [live2dOn, setLive2dOn] = useState(() => {
    const requested = new URLSearchParams(location.search).get('avatar')
    if (requested === 'placeholder') return false
    if (requested === 'live2d') return true
    const stored = localStorage.getItem('ldt_live2d_avatar')
    return stored === null ? live2DConfiguredEnabled() : stored === 'on'
  })
  const [live2dStatus, setLive2dStatus] = useState<Live2DStatus>({
    phase: 'idle',
    modelId: live2dModel.id,
  })
  const [renderMetrics, setRenderMetrics] = useState<Live2DMetrics | null>(null)
  const [mediaRecord, setMediaRecord] = useState<AvatarMediaRecord | null>(null)
  const [mediaBusy, setMediaBusy] = useState(false)

  const rt = useRef<any>({
    ws: null, API_BASE: '', mic: null, rateHz: 50, reconnecting: false,
    // 说话音频（/ws/drive 的 say 帧）：与直播间共用一套 barge-in 逻辑，
    // 新的一句直接掐掉上一句，后端 stop 帧也能立刻收声。
    audioCtx: null as any, audioSrc: null as any,
    T: { mouth: 0, blink: 0, energy: 0, expr: 'neutral', source: 'idle', visemes: null as any, a2d: null as any },
    S: {
      mouth: 0, blink: 0, energy: 0, brow_raise: 0, brow_furrow: 0, eye_open: 1, eye_wide: 0,
      pupil: 0.5, mouth_curve: 0.15, blush: 0, sweat: 0, head_tilt: 0, head_nod: 0,
      mouth_open: 0, mouth_width: 0.5, mouth_round: 0, breath: 0, gaze_x: 0, gaze_y: 0,
      sway: 0, emotion: 'neutral', speaking: false,
    },
    lastFrameT: null as number | null,
    W: 0, H: 0, DPR: 1,
    demoIdx: 0, demoT0: 0, demoDur: 0,
    // 当前形象的调色板。绘制函数每帧读 rt.current.PAL，换人格时只改这一处，
    // 不用重建 canvas / 不用重跑动画循环。
    PAL: buildPalette(''),
    pid: '',          // 当前人格 id（绘制循环据此决定画立绘还是画色块）
    frameGate: new RequestFrameGate(),
    staleFrames: 0,
    mediaAbort: null as AbortController | null,
    mediaGeneration: 0,
    logSequence: 0,
  })

  const pushLog = useCallback((msg: string) => {
    const id = ++rt.current.logSequence
    setLog(l => [
      { id, text: new Date().toLocaleTimeString() + '  ' + msg },
      ...l,
    ].slice(0, 40))
  }, [])

  const pickApi = useCallback(async (): Promise<string> => {
    const candidates = [location.origin + '/api', 'http://127.0.0.1:8766', 'http://127.0.0.1:8000']
    for (const b of candidates) {
      try { const r = await fetch(b + '/health', { cache: 'no-store' }); if (r.ok) return b } catch { /* next */ }
    }
    return candidates[0]
  }, [])

  const wsUrlFor = (base: string) => base.endsWith('/api')
    ? location.origin.replace(/^http/, 'ws') + '/ws/drive'
    : base.replace(/^http/, 'ws') + '/ws/drive'

  const wsSend = useCallback((o: any) => {
    const w = rt.current.ws
    if (w && w.readyState === WebSocket.OPEN) w.send(JSON.stringify(o))
  }, [])

  // ---- 音频播放（与直播间 RoomPage 同一套：抢播 + 可打断）----
  const ensureAudio = () => {
    const r = rt.current
    // 已 close 的 AudioContext 仍是 truthy：不判 state 会复用一个死掉的上下文
    if (!r.audioCtx || r.audioCtx.state === 'closed') {
      r.audioCtx = new (window.AudioContext || (window as any).webkitAudioContext)()
    }
    const ctx: AudioContext = r.audioCtx
    // 自动播放策略：非用户手势里创建的 ctx 处于 suspended，补一次 resume 兜底
    if (ctx.state === 'suspended') ctx.resume().catch(() => { /* ignore */ })
    return ctx
  }

  const stopAudio = useCallback(() => {
    const r = rt.current
    try { r.audioSrc?.stop() } catch { /* 已经停了 */ }
    r.audioSrc = null
    // 不等下一帧 drive：在途帧可能还带着「说话中」的口型，本地先闭嘴
    r.T.visemes = null
    r.T.mouth = 0
    r.S.mouth = 0
    r.S.mouth_open = 0
  }, [])

  const playAudio = useCallback((b64: string) => {
    try {
      stopAudio()               // barge-in：新的一句打断上一句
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
      }, () => { /* 解码失败：静默，别抛未捕获异常 */ })
    } catch { /* ignore */ }
  }, [stopAudio])

  const handleDrive = useCallback((m: any) => {
    const r = rt.current
    live2dRef.current?.handleMessage(m)
    if (m.type === 'hello') {
      r.rateHz = m.rate_hz || 50
      setRateBadge(r.rateHz + ' Hz' + (m.viseme ? ' · viseme 开' : ''))
      pushLog(`握手：${r.rateHz}Hz${m.viseme ? ' · viseme 开' : ''}${m.a2d ? ' · 2D 参数开' : ''}`)
      return
    }
    if (m.type === 'started') {
      const requestId = String(m.request_id || m.media_id || m.utterance_id || '')
      if (requestId) r.frameGate.start(requestId)
      if (m.request_id || m.media_id) {
        setMediaRecord(current => ({
          media_id: String(m.media_id || m.request_id),
          request_id: requestId,
          duration_ms: Number(m.duration_ms || 0),
          preview_url: current?.preview_url || '',
          frames_url: current?.frames_url || '',
          audio_url: current?.audio_url || '',
          source_asset_ids: current?.source_asset_ids || [],
        }))
      }
      setRateBadge(r.rateHz + ' Hz · 本句 ' + Math.round(m.duration_ms || 0) + ' ms')
      return
    }
    if (m.type === 'drive') {
      const accepted = r.frameGate.accept(m)
      if (!accepted.accepted) {
        r.staleFrames += 1
        return
      }
      r.T.mouth = clamp01(m.mouth); r.T.blink = clamp01(m.blink)
      r.T.energy = clamp01(m.energy); r.T.expr = m.expr || 'neutral'
      r.T.source = m.source || 'idle'
      r.T.visemes = (m.visemes && Object.keys(m.visemes).length) ? m.visemes : null
      r.T.a2d = m.a2d || null
      if (r.T.source === 'audio' || r.T.source === 'tts') setSrcBadge({ text: '口型：真实 VoxCPM2 音频', cls: 'badge ok' })
      else if (r.T.source === 'synthetic') setSrcBadge({ text: '口型：合成兜底（非真实）', cls: 'badge warn' })
      else setSrcBadge({ text: '口型：静默', cls: 'badge' })
      setExprBadge('表情：' + (r.T.expr || 'neutral'))
      setCurEmo(r.T.expr)
      return
    }
    if (m.type === 'say' && m.audio_b64) {
      const sayRequestId = String(m.request_id || m.media_id || '')
      if (r.frameGate.requestId && sayRequestId && sayRequestId !== r.frameGate.requestId) {
        r.staleFrames += 1
        return
      }
      // 开口瞬间同步换脸，和音频同一拍（与直播间一致）
      if (m.expr) { r.T.expr = m.expr; setCurEmo(m.expr); setExprBadge('表情：' + m.expr) }
      playAudio(m.audio_b64)
      pushLog(`播放语音（${Math.round(m.duration_ms || 0)} ms${m.expr ? ' · ' + m.expr : ''}）`)
      return
    }
    if (m.type === 'stop') {
      // 房管/管理员点了「停」：立刻收声 + 闭嘴
      r.frameGate.finish(String(m.request_id || ''))
      stopAudio()
      pushLog('收到 stop：已停止说话')
      return
    }
    if (m.type === 'error') pushLog('服务端报错：' + m.detail)
  }, [pushLog, playAudio, stopAudio])

  const connectDrive = useCallback(async () => {
    const r = rt.current
    if (r.reconnecting) return
    r.reconnecting = true
    setLinked(false); setLinkLabel('连接中…')
    const base = r.API_BASE || (await pickApi())
    r.API_BASE = base
    let sock: WebSocket
    try { sock = new WebSocket(wsUrlFor(base)) } catch { r.reconnecting = false; scheduleReconnect(); return }
    r.ws = sock
    sock.onopen = () => { r.reconnecting = false; setLinked(true); setLinkLabel('驱动通道在线'); pushLog('已连接 ' + wsUrlFor(base)) }
    sock.onmessage = (ev) => { try { handleDrive(JSON.parse(ev.data)) } catch { /* ignore */ } }
    sock.onclose = () => { if (r.ws === sock) { setLinked(false); setLinkLabel('断开'); scheduleReconnect() } }
    sock.onerror = () => {}
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [handleDrive, pickApi, pushLog])

  const scheduleReconnect = useCallback(() => {
    const r = rt.current
    if (r.reconnecting) return
    r.reconnecting = true; setLinkLabel('重连中…')
    setTimeout(() => { r.reconnecting = false; connectDrive() }, 1500)
  }, [connectDrive])

  // ---- 主循环：渲染 + 补间 ----
  useEffect(() => {
    const canvas = canvasRef.current!
    const ctx = canvas.getContext('2d')!
    const r = rt.current
    let raf = 0

    const resize = () => {
      r.DPR = Math.min(2, window.devicePixelRatio || 1)
      const rect = canvas.getBoundingClientRect()
      r.W = Math.max(320, rect.width); r.H = Math.max(320, rect.height)
      canvas.width = Math.round(r.W * r.DPR); canvas.height = Math.round(r.H * r.DPR)
      ctx.setTransform(r.DPR, 0, 0, r.DPR, 0, 0)
    }
    resize()
    window.addEventListener('resize', resize)

    const smooth = (dt: number) => {
      const on = cbSmooth
      const blend = (tau: number) => (on ? 1 - Math.exp(-dt / tau) : 1)
      const kFast = blend(0.05), kMid = blend(0.10), kSlow = blend(0.30)
      const S = r.S, T = r.T
      S.mouth = lerp(S.mouth, T.mouth, kFast)
      S.blink = lerp(S.blink, T.blink, kFast)
      S.energy = lerp(S.energy, T.energy, kMid)
      const a = T.a2d || {}
      const d = (key: string, def: number, k: number) => { (S as any)[key] = lerp((S as any)[key], a[key] !== undefined ? a[key] : def, k) }
      d('brow_raise', 0, kMid); d('brow_furrow', 0, kMid)
      d('eye_open', 1, kFast); d('eye_wide', 0, kFast); d('pupil', 0.5, kSlow)
      d('mouth_curve', 0.15, kFast); d('blush', 0, kSlow); d('sweat', 0, kSlow)
      d('head_tilt', 0, kSlow); d('head_nod', 0, kMid)
      d('mouth_open', 0, kFast); d('mouth_width', 0.5, kFast); d('mouth_round', 0, kFast)
      d('breath', 0, kSlow); d('gaze_x', 0, kSlow); d('gaze_y', 0, kSlow); d('sway', 0, kSlow)
      if (!T.a2d) {
        const ex = T.expr
        S.mouth_curve = lerp(S.mouth_curve, ex === 'positive' || ex === 'excited' ? 0.7 : ex === 'negative' ? 0 : 0.15, kMid)
        S.eye_open = lerp(S.eye_open, ex === 'tired' ? 0.55 : 1, kFast)
        S.mouth_open = lerp(S.mouth_open, T.mouth, kFast)
      }
      S.emotion = T.expr; S.speaking = T.source !== 'idle'
    }

    // ---- 绘制（与 demo/vtuber2d.html 完全一致的程序化形象）----
    const drawBackground = () => {
      const { W, H } = r
      const g = ctx.createLinearGradient(0, 0, 0, H)
      g.addColorStop(0, rt.current.PAL.bg1); g.addColorStop(1, rt.current.PAL.bg2)
      ctx.fillStyle = g; ctx.fillRect(0, 0, W, H)
      const rr = Math.min(W, H) * 0.42
      const rg = ctx.createRadialGradient(W * 0.5, H * 0.38, rr * 0.2, W * 0.5, H * 0.38, rr)
      rg.addColorStop(0, 'rgba(255,255,255,.55)'); rg.addColorStop(1, 'rgba(255,255,255,0)')
      ctx.fillStyle = rg; ctx.fillRect(0, 0, W, H)
      ctx.save(); ctx.globalAlpha = 0.10; ctx.fillStyle = '#5b4a7a'
      ctx.beginPath(); ctx.ellipse(W * 0.5, H * 0.955, Math.min(W, H) * 0.30, Math.min(W, H) * 0.035, 0, 0, Math.PI * 2); ctx.fill()
      ctx.restore()
    }

    const drawPortrait = (img: HTMLImageElement) => {
      // 官方立绘：默认 cover 铺满画布，再用档案里的显示参数做缩放/位移/翻转。
      // 静态原图不该有骨架动画，但呼吸值给一点极轻的缩放/位移，避免「像贴了一张图」。
      const { W, H } = r
      drawBackground()
      const look = looks.current[r.pid] || {}
      const num = (v: unknown, def: number) => {
        const n = Number(v)
        return Number.isFinite(n) && (v as string) !== '' ? n : def
      }
      const scale = clamp(num(look.art_scale, 1), 0.2, 5)
      const ox = clamp(num(look.art_x, 0), -1, 1)
      const oy = clamp(num(look.art_y, 0), -1, 1)
      const flip = String(look.art_flip || '')
      const bg = String(look.art_bg || '')
      if (bg) { ctx.fillStyle = bg; ctx.fillRect(0, 0, W, H) }   // 缩小后露出的留白底色
      const iw = img.naturalWidth || 1, ih = img.naturalHeight || 1
      const zoom = 1.015 + (r.S.breath - 0.5) * 0.01
      const k = Math.max(W / iw, H / ih) * scale * zoom
      const dw = iw * k, dh = ih * k
      ctx.save()
      ctx.translate(W / 2 + ox * W * 0.5,
                    H / 2 + oy * H * 0.5 + (r.S.breath - 0.5) * 6)
      ctx.scale(flip.includes('x') ? -1 : 1, flip.includes('y') ? -1 : 1)
      ctx.drawImage(img, -dw / 2, -dh / 2, dw, dh)
      ctx.restore()
    }

    const drawBody = (cx: number, baseY: number, s: number, breath: number) => {
      const bw = 250 * s, bh = 210 * s
      const lift = (breath - 0.5) * 13 * s
      ctx.save(); ctx.translate(cx, baseY + lift)
      ctx.fillStyle = rt.current.PAL.skinShade
      ctx.beginPath(); ctx.moveTo(-34 * s, -bh * 0.30); ctx.lineTo(34 * s, -bh * 0.30)
      ctx.lineTo(42 * s, 46 * s); ctx.lineTo(-42 * s, 46 * s); ctx.closePath(); ctx.fill()
      ctx.fillStyle = 'rgba(190,130,110,.30)'
      ctx.beginPath(); ctx.ellipse(0, -bh * 0.26, 46 * s, 14 * s, 0, 0, Math.PI * 2); ctx.fill()
      ctx.fillStyle = rt.current.PAL.cloth
      ctx.beginPath(); ctx.moveTo(-bw / 2, 56 * s)
      ctx.quadraticCurveTo(-bw / 2 - 10 * s, -bh * 0.40, 0, -bh * 0.36)
      ctx.quadraticCurveTo(bw / 2 + 10 * s, -bh * 0.40, bw / 2, 56 * s)
      ctx.closePath(); ctx.fill()
      ctx.strokeStyle = rt.current.PAL.clothShade; ctx.lineWidth = 2.4
      for (const dx of [-0.22, 0.22]) {
        ctx.beginPath(); ctx.moveTo(dx * bw, -bh * 0.10)
        ctx.quadraticCurveTo(dx * bw * 1.1, bh * 0.18, dx * bw * 0.82, bh * 0.48); ctx.stroke()
      }
      ctx.fillStyle = '#ffffff'
      ctx.beginPath(); ctx.moveTo(-46 * s, -bh * 0.28); ctx.quadraticCurveTo(0, -bh * 0.08, 46 * s, -bh * 0.28)
      ctx.quadraticCurveTo(0, -bh * 0.16, -46 * s, -bh * 0.28); ctx.closePath(); ctx.fill()
      ctx.fillStyle = '#ff8fb0'
      ctx.beginPath(); ctx.moveTo(0, -bh * 0.13); ctx.lineTo(-28 * s, -bh * 0.26); ctx.lineTo(-28 * s, -bh * 0.02); ctx.closePath(); ctx.fill()
      ctx.beginPath(); ctx.moveTo(0, -bh * 0.13); ctx.lineTo(28 * s, -bh * 0.26); ctx.lineTo(28 * s, -bh * 0.02); ctx.closePath(); ctx.fill()
      ctx.fillStyle = '#ff6f96'
      ctx.beginPath(); ctx.arc(0, -bh * 0.13, 8.5 * s, 0, Math.PI * 2); ctx.fill()
      ctx.restore()
    }

    const facePath = (cx: number, cy: number, w: number, h: number) => {
      ctx.beginPath()
      ctx.moveTo(cx, cy - h * 0.5)
      ctx.bezierCurveTo(cx + w * 0.46, cy - h * 0.52, cx + w * 0.5, cy - h * 0.10, cx + w * 0.40, cy + h * 0.16)
      ctx.bezierCurveTo(cx + w * 0.30, cy + h * 0.46, cx + w * 0.12, cy + h * 0.58, cx, cy + h * 0.58)
      ctx.bezierCurveTo(cx - w * 0.12, cy + h * 0.58, cx - w * 0.30, cy + h * 0.46, cx - w * 0.40, cy + h * 0.16)
      ctx.bezierCurveTo(cx - w * 0.5, cy - h * 0.10, cx - w * 0.46, cy - h * 0.52, cx, cy - h * 0.5)
      ctx.closePath()
    }

    const drawEye = (cx: number, cy: number, w: number, h: number, p: any, side: number) => {
      const openness = clamp01(p.open * (1 - p.blink))
      const hh = Math.max(1.2, h * (0.18 + 0.82 * openness))
      const ww = w * (1 + p.wide * 0.16)
      ctx.save()
      ctx.fillStyle = rt.current.PAL.white
      ctx.beginPath()
      ctx.moveTo(cx - ww / 2, cy)
      ctx.bezierCurveTo(cx - ww * 0.34, cy - hh, cx + ww * 0.34, cy - hh, cx + ww / 2, cy)
      ctx.bezierCurveTo(cx + ww * 0.30, cy + hh * 0.92, cx - ww * 0.30, cy + hh * 0.92, cx - ww / 2, cy)
      ctx.closePath(); ctx.fill()
      if (openness > 0.06) {
        ctx.save(); ctx.clip()
        const ir = Math.min(ww, hh * 2.1) * (0.46 + p.pupil * 0.16)
        const ix = cx + p.gaze_x * ww * 0.16
        const iy = cy + p.gaze_y * hh * 0.20
        const g = ctx.createRadialGradient(ix - ir * 0.3, iy - ir * 0.3, ir * 0.1, ix, iy, ir)
        g.addColorStop(0, rt.current.PAL.eyeLit); g.addColorStop(0.55, rt.current.PAL.eye); g.addColorStop(1, '#2f5f9e')
        ctx.fillStyle = g
        ctx.beginPath(); ctx.arc(ix, iy, ir, 0, Math.PI * 2); ctx.fill()
        ctx.fillStyle = rt.current.PAL.pupil
        ctx.beginPath(); ctx.ellipse(ix, iy, ir * 0.48, ir * 0.56, 0, 0, Math.PI * 2); ctx.fill()
        ctx.fillStyle = 'rgba(255,255,255,.92)'
        ctx.beginPath(); ctx.arc(ix - ir * 0.34, iy - ir * 0.36, ir * 0.26, 0, Math.PI * 2); ctx.fill()
        ctx.beginPath(); ctx.arc(ix + ir * 0.28, iy + ir * 0.30, ir * 0.12, 0, Math.PI * 2); ctx.fill()
        ctx.fillStyle = 'rgba(58,47,82,.20)'
        ctx.beginPath(); ctx.ellipse(ix, cy - hh * 0.82, ww * 0.52, hh * 0.34, 0, 0, Math.PI * 2); ctx.fill()
        ctx.restore()
      }
      ctx.strokeStyle = rt.current.PAL.lash; ctx.lineWidth = Math.max(1.6, h * 0.17); ctx.lineCap = 'round'
      ctx.beginPath()
      ctx.moveTo(cx - ww / 2, cy + hh * 0.06)
      ctx.bezierCurveTo(cx - ww * 0.30, cy - hh * 1.06, cx + ww * 0.30, cy - hh * 1.06, cx + ww / 2, cy + hh * 0.06)
      ctx.stroke()
      ctx.beginPath()
      const tipX = cx + side * ww * 0.52, tipY = cy - hh * 0.34
      ctx.moveTo(cx + side * ww * 0.40, cy + hh * 0.02); ctx.lineTo(tipX, tipY); ctx.stroke()
      ctx.lineWidth = Math.max(1, h * 0.07)
      ctx.beginPath()
      ctx.moveTo(cx - ww * 0.40, cy + hh * 0.30)
      ctx.quadraticCurveTo(cx, cy + hh * 0.62, cx + ww * 0.40, cy + hh * 0.26)
      ctx.stroke()
      ctx.restore()
    }

    const drawBrow = (cx: number, cy: number, w: number, side: number, p: any) => {
      const lift = -p.brow_raise * 13
      const inner = -p.brow_furrow * 6 * side
      const pull = -p.brow_furrow * 9 * side
      ctx.save()
      ctx.strokeStyle = rt.current.PAL.hairShade; ctx.lineWidth = 7; ctx.lineCap = 'round'
      ctx.beginPath()
      ctx.moveTo(cx - side * w * 0.52 + pull, cy + lift + inner)
      ctx.quadraticCurveTo(cx - side * w * 0.18 + pull * 0.4, cy + lift - 6 + inner * 0.5, cx + side * w * 0.52 + pull * 0.2, cy + lift - 2)
      ctx.stroke()
      ctx.restore()
    }

    const drawMouth = (cx: number, cy: number, s: number, p: any) => {
      const open = clamp01(p.open)
      const curve = p.curve
      const cornerLift = curve * 9
      if (open < 0.04) {
        ctx.strokeStyle = rt.current.PAL.mouthDark; ctx.lineWidth = 2.6 * s; ctx.lineCap = 'round'
        ctx.beginPath()
        ctx.moveTo(cx - 20 * s, cy + cornerLift * 0.5)
        ctx.quadraticCurveTo(cx, cy + cornerLift, cx + 20 * s, cy + cornerLift * 0.5)
        ctx.stroke()
        return
      }
      const hw = (17 + p.width * 20) * s * (1 - p.round * 0.34)
      const hgt = open * 26 * s * (1 - p.round * 0.25)
      const lift = cornerLift * (1 - open * 0.5)
      ctx.save()
      ctx.fillStyle = rt.current.PAL.mouthDark
      ctx.beginPath()
      ctx.moveTo(cx - hw, cy + lift)
      ctx.bezierCurveTo(cx - hw * 0.45, cy - hgt * 0.18, cx + hw * 0.45, cy - hgt * 0.18, cx + hw, cy + lift)
      ctx.bezierCurveTo(cx + hw * 0.55, cy + hgt * 0.92, cx - hw * 0.55, cy + hgt * 0.92, cx - hw, cy + lift)
      ctx.closePath(); ctx.fill()
      if (open > 0.28) {
        ctx.fillStyle = '#e8778f'
        ctx.beginPath(); ctx.ellipse(cx, cy + hgt * 0.52, hw * 0.48, hgt * 0.34, 0, 0, Math.PI * 2); ctx.fill()
      }
      ctx.strokeStyle = rt.current.PAL.mouth; ctx.lineWidth = 2.2 * s; ctx.lineCap = 'round'
      ctx.beginPath()
      ctx.moveTo(cx - hw, cy + lift)
      ctx.quadraticCurveTo(cx, cy + lift - hgt * 0.28, cx + hw, cy + lift)
      ctx.stroke()
      ctx.restore()
    }

    const drawAvatar = (cx: number, cy: number, s: number) => {
      const S = r.S
      ctx.save()
      ctx.translate(cx, cy)
      ctx.rotate(S.head_tilt * 0.16 + (S.sway - 0.5) * 0.05)
      ctx.translate(0, -S.head_nod * 5 * s + (S.sway - 0.5) * 3 * s)
      if (cbMirror) ctx.scale(-1, 1) // 镜像（自拍视角）
      const hw = 122 * s, hh = 148 * s
      // 后发
      ctx.fillStyle = rt.current.PAL.hairShade
      ctx.beginPath()
      ctx.moveTo(-hw * 1.10, -hh * 0.26)
      ctx.quadraticCurveTo(-hw * 1.32, hh * 0.78, -hw * 0.76, hh * 1.18)
      ctx.quadraticCurveTo(0, hh * 1.36, hw * 0.76, hh * 1.18)
      ctx.quadraticCurveTo(hw * 1.32, hh * 0.78, hw * 1.10, -hh * 0.26)
      ctx.closePath(); ctx.fill()
      // 双马尾
      for (const side of [-1, 1]) {
        ctx.save()
        ctx.translate(side * hw * 0.98, -hh * 0.04)
        ctx.rotate(side * 0.24 + Math.sin(performance.now() / 900 + (side > 0 ? 1 : 0)) * 0.05)
        ctx.fillStyle = rt.current.PAL.hair
        ctx.beginPath(); ctx.moveTo(0, 0)
        ctx.quadraticCurveTo(side * 44, 44, side * 28, 140)
        ctx.quadraticCurveTo(side * 12, 182, side * 2, 162)
        ctx.quadraticCurveTo(side * -6, 104, -side * 14, 36)
        ctx.closePath(); ctx.fill()
        ctx.fillStyle = rt.current.PAL.hairLit
        ctx.beginPath(); ctx.moveTo(side * 2, 12)
        ctx.quadraticCurveTo(side * 24, 56, side * 15, 124)
        ctx.quadraticCurveTo(side * 8, 138, side * 4, 122)
        ctx.quadraticCurveTo(side * 11, 72, side * -4, 24)
        ctx.closePath(); ctx.fill()
        ctx.restore()
      }
      // 耳朵
      ctx.fillStyle = rt.current.PAL.skin
      for (const side of [-1, 1]) {
        ctx.beginPath(); ctx.ellipse(side * hw * 0.96, hh * 0.06, 15 * s, 24 * s, side * 0.16, 0, Math.PI * 2); ctx.fill()
      }
      // 脸
      facePath(0, 0, hw * 2, hh * 2)
      ctx.fillStyle = rt.current.PAL.skin; ctx.fill()
      ctx.save(); ctx.clip()
      const sg2 = ctx.createLinearGradient(-hw, 0, -hw * 0.55, 0)
      sg2.addColorStop(0, 'rgba(200,130,110,.22)'); sg2.addColorStop(1, 'rgba(200,130,110,0)')
      ctx.fillStyle = sg2; ctx.fillRect(-hw * 1.2, -hh, hw * 1.2, hh * 2.4)
      const sg3 = ctx.createLinearGradient(hw, 0, hw * 0.55, 0)
      sg3.addColorStop(0, 'rgba(200,130,110,.22)'); sg3.addColorStop(1, 'rgba(200,130,110,0)')
      ctx.fillStyle = sg3; ctx.fillRect(hw * 0.55, -hh, hw * 1.2, hh * 2.4)
      if (S.blush > 0.01) {
        for (const side of [-1, 1]) {
          const g = ctx.createRadialGradient(side * hw * 0.52, hh * 0.26, 2, side * hw * 0.52, hh * 0.26, 46 * s)
          g.addColorStop(0, 'rgba(255,140,160,' + (0.55 * S.blush).toFixed(3) + ')')
          g.addColorStop(1, 'rgba(255,140,160,0)')
          ctx.fillStyle = g
          ctx.beginPath(); ctx.ellipse(side * hw * 0.52, hh * 0.26, 46 * s, 28 * s, 0, 0, Math.PI * 2); ctx.fill()
        }
      }
      const sg = ctx.createLinearGradient(0, -hh, 0, -hh * 0.4)
      sg.addColorStop(0, 'rgba(120,90,150,.16)'); sg.addColorStop(1, 'rgba(120,90,150,0)')
      ctx.fillStyle = sg; ctx.fillRect(-hw * 1.2, -hh * 1.1, hw * 2.4, hh * 0.8)
      ctx.restore()
      ctx.strokeStyle = rt.current.PAL.skinLine; ctx.lineWidth = 1.4
      facePath(0, 0, hw * 2, hh * 2); ctx.stroke()
      // 眼
      const eyeY = hh * 0.10, eyeDX = hw * 0.44
      const p = { open: S.eye_open, wide: S.eye_wide, pupil: S.pupil, gaze_x: S.gaze_x, gaze_y: S.gaze_y, blink: S.blink }
      ctx.strokeStyle = 'rgba(150,110,130,.35)'; ctx.lineWidth = 2
      for (const side of [-1, 1]) {
        ctx.beginPath()
        ctx.moveTo(side * eyeDX - side * 30 * s, eyeY - 20 * s)
        ctx.quadraticCurveTo(side * eyeDX, eyeY - 32 * s, side * eyeDX + side * 30 * s, eyeY - 18 * s)
        ctx.stroke()
      }
      drawEye(-eyeDX, eyeY, 48 * s, 34 * s, p, -1)
      drawEye(eyeDX, eyeY, 48 * s, 34 * s, p, 1)
      // 眉
      drawBrow(-eyeDX, eyeY - 34 * s, 46 * s, -1, S)
      drawBrow(eyeDX, eyeY - 34 * s, 46 * s, 1, S)
      // 鼻
      ctx.strokeStyle = 'rgba(210,140,120,.85)'; ctx.lineWidth = 2; ctx.lineCap = 'round'
      ctx.beginPath(); ctx.moveTo(-3 * s, hh * 0.34); ctx.quadraticCurveTo(0, hh * 0.38, 4 * s, hh * 0.33); ctx.stroke()
      // 嘴
      drawMouth(0, hh * 0.56, s, { open: S.mouth_open, width: S.mouth_width, round: S.mouth_round, curve: S.mouth_curve })
      // 冷汗
      if (S.sweat > 0.02) {
        ctx.save(); ctx.globalAlpha = clamp01(S.sweat); ctx.fillStyle = rt.current.PAL.tear
        for (const side of [-1, 1]) {
          const dx = side * hw * 0.70, dy = -hh * 0.16
          ctx.beginPath()
          ctx.moveTo(dx, dy - 16)
          ctx.quadraticCurveTo(dx + 9, dy + 4, dx, dy + 12)
          ctx.quadraticCurveTo(dx - 9, dy + 4, dx, dy - 16)
          ctx.fill()
          ctx.fillStyle = 'rgba(255,255,255,.75)'
          ctx.beginPath(); ctx.arc(dx - 2.5, dy - 2, 2.4, 0, Math.PI * 2); ctx.fill()
          ctx.fillStyle = rt.current.PAL.tear
        }
        ctx.restore()
      }
      // 前发
      ctx.fillStyle = rt.current.PAL.hair
      ctx.beginPath()
      ctx.moveTo(-hw * 1.02, -hh * 0.12)
      ctx.quadraticCurveTo(-hw * 1.16, -hh * 1.02, 0, -hh * 1.06)
      ctx.quadraticCurveTo(hw * 1.16, -hh * 1.02, hw * 1.02, -hh * 0.12)
      ctx.quadraticCurveTo(hw * 0.80, -hh * 0.40, hw * 0.58, -hh * 0.22)
      ctx.quadraticCurveTo(hw * 0.40, -hh * 0.46, hw * 0.20, -hh * 0.24)
      ctx.quadraticCurveTo(0, -hh * 0.50, -hw * 0.20, -hh * 0.24)
      ctx.quadraticCurveTo(-hw * 0.40, -hh * 0.46, -hw * 0.58, -hh * 0.22)
      ctx.quadraticCurveTo(-hw * 0.80, -hh * 0.40, -hw * 1.02, -hh * 0.12)
      ctx.closePath(); ctx.fill()
      ctx.fillStyle = rt.current.PAL.hairLit
      ctx.beginPath()
      ctx.moveTo(-hw * 0.56, -hh * 0.88)
      ctx.quadraticCurveTo(-hw * 0.08, -hh * 1.00, hw * 0.30, -hh * 0.84)
      ctx.quadraticCurveTo(hw * 0.02, -hh * 0.74, -hw * 0.28, -hh * 0.64)
      ctx.quadraticCurveTo(-hw * 0.50, -hh * 0.68, -hw * 0.56, -hh * 0.88)
      ctx.closePath(); ctx.fill()
      for (const side of [-1, 1]) {
        ctx.fillStyle = rt.current.PAL.hair
        ctx.beginPath()
        ctx.moveTo(side * hw * 0.98, -hh * 0.36)
        ctx.quadraticCurveTo(side * hw * 1.16, hh * 0.02, side * hw * 1.04, hh * 0.52)
        ctx.quadraticCurveTo(side * hw * 0.94, hh * 0.30, side * hw * 0.90, -hh * 0.12)
        ctx.quadraticCurveTo(side * hw * 0.92, -hh * 0.30, side * hw * 0.98, -hh * 0.36)
        ctx.closePath(); ctx.fill()
        ctx.fillStyle = rt.current.PAL.hairLit
        ctx.beginPath()
        ctx.moveTo(side * hw * 0.96, -hh * 0.30)
        ctx.quadraticCurveTo(side * hw * 1.10, hh * 0.02, side * hw * 1.00, hh * 0.42)
        ctx.quadraticCurveTo(side * hw * 0.92, hh * 0.24, side * hw * 0.90, -hh * 0.14)
        ctx.closePath(); ctx.fill()
        ctx.fillStyle = rt.current.PAL.hair
      }
      ctx.fillStyle = '#ff8fb0'
      ctx.beginPath(); ctx.arc(hw * 0.76, -hh * 0.62, 11 * s, 0, Math.PI * 2); ctx.fill()
      ctx.fillStyle = '#fff'
      ctx.beginPath(); ctx.arc(hw * 0.76, -hh * 0.62, 4 * s, 0, Math.PI * 2); ctx.fill()
      ctx.restore()
    }

    const drawDebug = () => {
      const S = r.S, T = r.T
      ctx.save()
      ctx.font = '11px ui-monospace, Consolas, monospace'
      const lines = [
        'mouth_open ' + S.mouth_open.toFixed(2) + '  width ' + S.mouth_width.toFixed(2) + '  round ' + S.mouth_round.toFixed(2),
        'brow ↑' + S.brow_raise.toFixed(2) + '  furrow ' + S.brow_furrow.toFixed(2) + '  eye ' + S.eye_open.toFixed(2) + '  wide ' + S.eye_wide.toFixed(2),
        'blush ' + S.blush.toFixed(2) + '  sweat ' + S.sweat.toFixed(2) + '  tilt ' + S.head_tilt.toFixed(2) + '  nod ' + S.head_nod.toFixed(2),
        'breath ' + S.breath.toFixed(2) + '  gaze ' + S.gaze_x.toFixed(2) + ',' + S.gaze_y.toFixed(2) + '  sway ' + S.sway.toFixed(2),
        'emotion ' + S.emotion + '  speaking ' + S.speaking + '  source ' + T.source,
        T.visemes ? 'visemes ' + Object.entries(T.visemes).filter(([, v]) => (v as number) > 0.01).map(([k, v]) => k + ':' + (v as number).toFixed(2)).join(' ') : 'visemes —',
      ]
      const w = Math.max(...lines.map(l => ctx.measureText(l).width)) + 16
      ctx.fillStyle = 'rgba(20,16,32,.72)'
      ctx.fillRect(10, 10, w, lines.length * 15 + 10)
      ctx.fillStyle = '#d8f5e6'
      lines.forEach((l, i) => { ctx.fillText(l, 18, 26 + i * 15) })
      ctx.restore()
    }

    let kvTick = 0
    const updateKV = () => {
      const S = r.S, T = r.T, a = T.a2d || {}
      const rows: Array<[string, string]> = [
        ['情绪', S.emotion + (a.emotion_intensity !== undefined ? ' · 强度 ' + a.emotion_intensity.toFixed(2) : '')],
        ['说话中', S.speaking ? '是' : '否'],
        ['开口度', S.mouth_open.toFixed(2)],
        ['嘴宽 / 圆唇', S.mouth_width.toFixed(2) + ' / ' + S.mouth_round.toFixed(2)],
        ['眉眼 (抬/蹙)', S.brow_raise.toFixed(2) + ' / ' + S.brow_furrow.toFixed(2)],
        ['眼睛 (开/瞪)', S.eye_open.toFixed(2) + ' / ' + S.eye_wide.toFixed(2)],
        ['腮红 / 冷汗', S.blush.toFixed(2) + ' / ' + S.sweat.toFixed(2)],
        ['呼吸 / 摇晃', S.breath.toFixed(2) + ' / ' + S.sway.toFixed(2)],
        ['视线', S.gaze_x.toFixed(2) + ', ' + S.gaze_y.toFixed(2)],
      ]
      setKv(rows)
    }

    const loop = () => {
      raf = requestAnimationFrame(loop)
      const now = performance.now()
      const dt = r.lastFrameT === null ? 1 / 60 : Math.min(0.05, (now - r.lastFrameT) / 1000)
      r.lastFrameT = now
      smooth(dt)
      // 有立绘就整幅画立绘；没有才走程序化色块人形（原行为不变）
      const art = arts.current[r.pid]
      if (art) {
        drawPortrait(art)
      } else {
        drawBackground()
        const s = Math.min(r.W, r.H) / 560
        const baseY = r.H * 0.90
        drawBody(r.W * 0.5, baseY, s, r.S.breath)
        drawAvatar(r.W * 0.5, baseY - 300 * s, s)
      }
      if (cbDebug) drawDebug()
      if (++kvTick % 10 === 0) updateKV() // 10 帧刷一次 KV，别每帧 setState
    }
    loop()

    return () => { cancelAnimationFrame(raf); window.removeEventListener('resize', resize) }
  }, [cbSmooth, cbDebug, cbMirror])

  // ---- 启动时连接 ----
  useEffect(() => {
    connectDrive()
    return () => {
      try { rt.current.ws?.close() } catch { /* ignore */ }
      rt.current.mediaAbort?.abort()
      rt.current.mediaAbort = null
      rt.current.frameGate.reset()
      // 切走页面时把在播的语音掐掉并释放 AudioContext，避免后台继续出声
      stopAudio()
      try { rt.current.audioCtx?.close() } catch { /* ignore */ }
      rt.current.audioCtx = null
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // ---- 随机挑一个「已飞升」人格上台 ----
  // 飞升流水线完成时会写一条「我 / 状态 / 已飞升」里程碑事实，
  // /persona/ascended 反查这些事实得到人格池；池空则保留缺省（后端全局激活）。
  useEffect(() => {
    let dead = false
    ;(async () => {
      try {
        const d = await listAscendedPersonas()
        if (dead) return
        const pool = (d.personas || []).map((p: any) => String(p.persona_id || p))
        const lk: Record<string, Record<string, string>> = {}
        for (const p of (d.personas || [])) {
          if (p && p.appearance && typeof p.appearance === 'object') {
            lk[String(p.persona_id)] = p.appearance as Record<string, string>
          }
        }
        looks.current = lk
        setAscended(pool)
        if (pool.length) {
          const pick = pool[Math.floor(Math.random() * pool.length)]
          setPersonaId(pick)
          pushLog(`已飞升人格池 ${pool.length} 个，本轮随机上台：${pick}`
            + (lk[pick] ? '（档案已配外观）' : '（未配外观 → 按 id 派生配色）'))
        } else {
          pushLog('还没有已飞升的人格（先去「飞升」页塑造一个）')
        }
      } catch {
        if (!dead) pushLog('读取已飞升人格失败（后端离线？）')
      }
    })()
    return () => { dead = true }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // 换人格 → 重算调色板。外观跟着人格走，这是「飞升人格能在 2D 页用」的第三环
  //（前两环：/chat 带 persona_id、WS speak 带 persona_id 切参考音）。
  useEffect(() => {
    const app = looks.current[personaId] || null
    rt.current.PAL = buildPalette(personaId, app)
    rt.current.pid = personaId
    setHasLook(!!app)
    // 立绘懒加载：查过就记着（null 表示确实没有），没查过就按扩展名探一遍
    const cached = arts.current[personaId]
    setArtReady(!!cached)
    if (!personaId || cached !== undefined) return
    let dead = false
    // 档案 appearance.art 显式配了就优先用它；没配（或文件 404）再按 <id>.jpg 自动找
    const artPath = (looks.current[personaId] || {}).art
    const load = artPath
      ? loadArtUrl(artSrc(artPath, rt.current.API_BASE || '/api')).then(img => img || probeArt(personaId))
      : probeArt(personaId)
    load.then(img => {
      arts.current[personaId] = img
      if (dead) return
      setArtReady(!!img)
      pushLog(img ? `已加载 ${personaId} 的官方立绘` : `${personaId} 没有立绘 → 退回程序化配色`)
    })
    return () => { dead = true }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [personaId, ascended])

  const pickPersona = (id: string) => {
    setPersonaId(id)
    pushLog(`切换人格：${id || '缺省'}`
      + (looks.current[id] ? '（档案已配外观）' : '（未配外观 → 按 id 派生配色）'))
  }

  const reroll = () => {
    if (!ascended.length) return
    const pick = ascended[Math.floor(Math.random() * ascended.length)]
    setPersonaId(pick)
    pushLog(`换人：${pick}`
      + (looks.current[pick] ? '（档案已配外观）' : '（未配外观 → 按 id 派生配色）'))
  }

  const doChat = async (e: React.FormEvent) => {
    e.preventDefault()
    const text = chatBox.trim()
    if (!text) return
    try {
      // 带 X-Session-Token：裸 fetch 无令牌会把会话/记忆归到 local 账户，
      // 观众身份隔离失效（2026-11-16 审查 P0）
      const res = await fetch((rt.current.API_BASE || '/api') + '/chat', {
        method: 'POST', headers: { 'Content-Type': 'application/json', ...authHeaders() },
        body: JSON.stringify({ user_input: text, persona_id: personaId || undefined }),
      })
      if (!res.ok) throw new Error('HTTP ' + res.status)
      const d = await res.json()
      pushLog('它说：' + (d.reply || '（无回复）').slice(0, 40))
    } catch (err: any) {
      pushLog('后端不可达：' + (err?.message || err))
    } finally { setChatBox('') }
  }

  const doSpeak = async (e: React.FormEvent) => {
    e.preventDefault()
    const text = speakBox.trim()
    if (!text || mediaBusy) return
    setMediaBusy(true)
    const generation = rt.current.mediaGeneration + 1
    rt.current.mediaGeneration = generation
    rt.current.mediaAbort?.abort()
    const controller = new AbortController()
    rt.current.mediaAbort = controller
    const base = rt.current.API_BASE || await pickApi()
    rt.current.API_BASE = base
    try {
      const modelQuery = personaId ? `?persona_id=${encodeURIComponent(personaId)}` : ''
      const modelsResponse = await fetch(avatarMediaUrl(base, `/voice/model/list${modelQuery}`), {
        cache: 'no-store',
        headers: authHeaders(),
      })
      const modelsBody = await modelsResponse.json().catch(() => ({}))
      if (!modelsResponse.ok) {
        throw new Error(modelsBody?.detail || `读取音色模型失败（HTTP ${modelsResponse.status}）`)
      }
      const binding = resolveAvatarMediaBinding(
        (modelsBody.models || []) as VoiceModelBinding[],
        personaId || undefined,
      )
      if (!binding) {
        throw new Error('当前人格没有 ready/published 的共享 VoxCPM2 Profile、版本和参考音绑定')
      }
      const response = await fetch(avatarMediaUrl(base, '/avatar/media'), {
        method: 'POST',
        headers: authHeaders({ 'Content-Type': 'application/json' }),
        signal: controller.signal,
        body: JSON.stringify({
          text,
          expr: curEmo || undefined,
          persona_id: personaId || undefined,
          account_id: binding.account_id || undefined,
          project_id: binding.project_id || undefined,
          voice_profile_id: binding.voice_profile_id,
          voice_model_version_id: binding.voice_model_version_id,
          reference_asset_id: binding.reference_asset_id,
        }),
      })
      const body = await response.json().catch(() => ({}))
      if (generation !== rt.current.mediaGeneration) return
      if (!response.ok) {
        throw new Error(body?.detail || `真实 VoxCPM2 媒体生成失败（HTTP ${response.status}）`)
      }
      const record = body as AvatarMediaRecord
      setMediaRecord(record)
      setSpeakBox('')
      pushLog(
        `真实 VoxCPM2 已持久化 · ${Math.round(record.duration_ms)} ms · ${record.media_id}`
        + ` · ${binding.source_model_id}`,
      )
    } catch (error: any) {
      if (generation === rt.current.mediaGeneration && error?.name !== 'AbortError') {
        pushLog('Live2D 媒体合成失败：' + (error?.message || error))
      }
    } finally {
      if (generation === rt.current.mediaGeneration) {
        setMediaBusy(false)
        rt.current.mediaAbort = null
      }
    }
  }

  const doIdle = () => { stopMic(); wsSend({ type: 'speak', text: '' }) }

  // 停止说话：本地立刻收声（不等广播），同时通知后端清队列 + 广播 stop。
  const doStopSpeak = () => {
    rt.current.mediaGeneration += 1
    rt.current.mediaAbort?.abort()
    rt.current.mediaAbort = null
    setMediaBusy(false)
    stopAudio()
    ttsStop().catch(() => { /* 离线时只做本地收声 */ })
    pushLog('已停止说话')
  }

  const stopMic = () => {
    const r = rt.current
    if (!r.mic) return
    try {
      r.mic.stream.getTracks().forEach((t: any) => { t.stop() })
      r.mic.actx.close()
    } catch { /* ignore */ }
    r.mic = null
    setMicOn(false)
  }

  const toggleMic = async () => {
    const r = rt.current
    if (r.mic) { stopMic(); return }
    try {
      const actx = new (window.AudioContext || (window as any).webkitAudioContext)({ sampleRate: 48000 })
      const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } })
      await actx.resume()
      const src = actx.createMediaStreamSource(stream)
      const node = actx.createScriptProcessor(2048, 1, 1)
      const sink = actx.createGain(); sink.gain.value = 0
      node.onaudioprocess = (e: any) => {
        let buf = e.inputBuffer.getChannelData(0)
        if (actx.sampleRate !== 48000) {
          const ratio = 48000 / actx.sampleRate
          const out = new Float32Array(Math.round(buf.length * ratio))
          for (let i = 0; i < out.length; i++) {
            const pos = i / ratio, i0 = Math.floor(pos), i1 = Math.min(buf.length - 1, i0 + 1), f = pos - i0
            out[i] = buf[i0] * (1 - f) + buf[i1] * f
          }
          buf = out
        }
        const u8 = new Uint8Array(buf.buffer)
        let s = ''; const CH = 0x8000
        for (let i = 0; i < u8.length; i += CH) s += String.fromCharCode.apply(null, Array.from(u8.subarray(i, i + CH)) as any)
        wsSend({ type: 'audio', pcm_b64: btoa(s), sample_rate: 48000 })
      }
      src.connect(node); node.connect(sink)
      r.mic = { actx, stream, node, sink }
      setMicOn(true)
      pushLog('麦克风已开启 → 真音频驱动口型（source=audio）')
    } catch (e: any) {
      pushLog('麦克风打开失败：' + e.message)
    }
  }

  const setEmo = (emo: string) => {
    const r = rt.current
    wsSend({ type: 'expr', expr: emo })
    r.T.expr = emo
    if (r.T.a2d) r.T.a2d.emotion = emo
    setCurEmo(emo)
    pushLog('手动设定表情 → ' + EMO_CN[emo])
  }

  const live2dLabel = !live2dOn
    ? '回滚：占位诊断'
    : live2dStatus.phase === 'ready'
      ? 'Live2D 已就绪'
      : live2dStatus.phase === 'loading'
        ? 'Live2D 加载中'
        : `Live2D 降级${live2dStatus.code ? ` · ${live2dStatus.code}` : ''}`

  return (
    <div style={{ display: 'flex', flexDirection: 'column', height: '100%' }}>
      <div className="page-header" style={{ flexWrap: 'wrap', gap: 10 }}>
        <h2>2D 虚拟主播 <small style={{ color: 'var(--fg-2)', fontWeight: 400 }}>Live2D 技术验证 · Canvas 回滚</small></h2>
        <span data-testid="drive-link"><span style={{ display: 'inline-block', width: 10, height: 10, borderRadius: '50%', background: linked ? 'var(--ok)' : '#555', marginRight: 6 }} />{linkLabel}</span>
        <span className="badge">{rateBadge}</span>
        <span className={srcBadge.cls} data-testid="drive-source">{srcBadge.text}</span>
        <span className="badge">{exprBadge}</span>
        <span
          className={`badge ${live2dStatus.phase === 'ready' ? 'ok' : ''}`}
          data-testid="live2d-header-status"
          title={live2dStatus.detail || live2dModel.attribution}
        >
          {live2dLabel}
        </span>
        {mediaRecord && (
          <span className="badge ok" data-testid="avatar-media-badge" title={mediaRecord.media_id}>
            真实媒体：{mediaRecord.media_id.slice(0, 8)} · {Math.round(mediaRecord.duration_ms)}ms
          </span>
        )}
        <span className="badge" title="2D 形象：优先用档案 appearance.art 指定的立绘，其次自动找 public/models/personas/<人格id>.jpg；都没有才退回程序化配色形象">
          形象：{personaId || '缺省'}{artReady ? ' · 官方立绘' : hasLook ? ' · 档案配色' : ' · 派生配色'}
        </span>
      </div>
      <div style={{ flex: 1, minHeight: 0, display: 'flex', gap: 16 }}>
        <div
          style={{
            flex: 1,
            position: 'relative',
            borderRadius: 12,
            overflow: 'hidden',
            border: '1px solid var(--border)',
            minWidth: 0,
            background:
              'radial-gradient(circle at 50% 35%, rgba(133,200,255,.22), transparent 38%), linear-gradient(160deg, #13273b, #07111f)',
          }}
        >
          <canvas
            ref={canvasRef}
            aria-label="Canvas 占位回滚形象"
            style={{
              position: 'absolute',
              inset: 0,
              width: '100%',
              height: '100%',
              visibility: live2dStatus.phase === 'ready' ? 'hidden' : 'visible',
            }}
          />
          <Live2DStage
            ref={live2dRef}
            enabled={live2dOn}
            manifest={live2dModel}
            onStatus={setLive2dStatus}
            onMetrics={setRenderMetrics}
          />
          {/* 合规：AI 生成内容必须常驻显式标识（见 libs/compliance.py） */}
          <AiLabel />
        </div>
        <aside style={{ width: 320, flex: 'none', overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: 14 }}>
          <div className="card">
            <h3>和它说话</h3>
            <form onSubmit={doChat} style={{ display: 'flex', gap: 8 }}>
              <PersonaPicker value={personaId} onChange={pickPersona} style={{ width: 150 }} />
              <button
                className="btn"
                type="button"
                onClick={reroll}
                disabled={!ascended.length}
                title={ascended.length ? '从已飞升人格里再随机抽一个' : '没有已飞升的人格'}
                style={{ whiteSpace: 'nowrap' }}
              >
                🎲 换一个{ascended.length ? `（${ascended.length}）` : ''}
              </button>
              <input className="input" value={chatBox} onChange={e => setChatBox(e.target.value)} placeholder="说点什么，它会带表情回答…" style={{ flex: 1 }} />
              <button className="btn primary" type="submit">发送</button>
            </form>
            <div style={{ display: 'flex', gap: 8, marginTop: 8 }}>
              <button className="btn" type="button" onClick={toggleMic}>{micOn ? '⏹ 停止' : '🎙 用我的声音驱动'}</button>
              <button className="btn" type="button" onClick={doIdle}>待机</button>
            </div>
            <p style={{ margin: '8px 0 0', fontSize: 12, color: 'var(--fg-2)' }}>
              回复会经 /chat 生成，同时 /ws/drive 开始播 viseme 口型。
              没装 TTS 引擎时走合成兜底（source=synthetic），界面会如实标注。
            </p>
          </div>
          <div className="card">
            <h3>情绪（自动识别 + 手动试）</h3>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(4,1fr)', gap: 6 }}>
              {EMOTIONS.map(e => (
                <button key={e} type="button" className={`btn ${curEmo === e ? 'primary' : ''}`} style={{ padding: '6px 4px', fontSize: 12 }} onClick={() => setEmo(e)}>
                  {EMO_CN[e]}
                </button>
              ))}
            </div>
          </div>
          <div className="card">
            <h3>真实 VoxCPM2 媒体</h3>
            <form onSubmit={doSpeak} style={{ display: 'flex', gap: 8 }}>
              <input className="input" data-testid="avatar-media-input" value={speakBox} onChange={e => setSpeakBox(e.target.value)} placeholder="经共享 VoxCPM2 合成并持久化…" style={{ flex: 1 }} />
              <button className="btn primary" data-testid="avatar-media-submit" type="submit" disabled={mediaBusy}>
                {mediaBusy ? '合成中…' : '合成'}
              </button>
              <button className="btn" type="button" onClick={doStopSpeak} title="立刻停止当前这句（同时清后端待播队列）">■ 停</button>
            </form>
            <p style={{ margin: '8px 0 0', fontSize: 12, color: 'var(--fg-2)' }}>
              使用当前人格已发布的 Profile、模型版本和参考音，音频与 50 Hz 帧会绑定同一个 media ID 送达 Live2D。
            </p>
          </div>
          <div className="card">
            <h3>实时参数</h3>
            <dl style={{ display: 'grid', gridTemplateColumns: 'auto 1fr', gap: '3px 10px', fontSize: 12.5, margin: 0 }}>
              {kv.map(([k, v]) => (
                <div key={k} style={{ display: 'contents' }}>
                  <dt style={{ color: 'var(--fg-2)' }}>{k}</dt>
                  <dd style={{ margin: 0, fontVariantNumeric: 'tabular-nums' }}>{v}</dd>
                </div>
              ))}
              <div style={{ display: 'contents' }}>
                <dt style={{ color: 'var(--fg-2)' }}>渲染</dt>
                <dd style={{ margin: 0, fontVariantNumeric: 'tabular-nums' }}>
                  {renderMetrics
                    ? `${renderMetrics.renderFps.toFixed(1)} fps · ${renderMetrics.acceptedFrames} 帧 · 丢弃 ${renderMetrics.staleFrames}`
                    : '等待 Live2D'}
                </dd>
              </div>
            </dl>
          </div>
          <div className="card">
            <h3>表现选项</h3>
            <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12.5, color: 'var(--fg-2)', cursor: 'pointer' }}>
              <input
                type="checkbox"
                checked={live2dOn}
                onChange={e => {
                  setLive2dOn(e.target.checked)
                  localStorage.setItem('ldt_live2d_avatar', e.target.checked ? 'on' : 'off')
                }}
              /> Live2D 技术验证（关闭后显式回滚到 Canvas）
            </label>
            <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12.5, color: 'var(--fg-2)', cursor: 'pointer' }}>
              <input type="checkbox" checked={cbSmooth} onChange={e => setCbSmooth(e.target.checked)} /> 客户端补间（掉帧时防跳变）
            </label>
            <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12.5, color: 'var(--fg-2)', cursor: 'pointer' }}>
              <input type="checkbox" checked={cbDebug} onChange={e => setCbDebug(e.target.checked)} /> 显示骨架/参数调试层
            </label>
            <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12.5, color: 'var(--fg-2)', cursor: 'pointer' }}>
              <input type="checkbox" checked={cbMirror} onChange={e => setCbMirror(e.target.checked)} /> 镜像（自拍视角）
            </label>
          </div>
          <div className="card">
            <h3>日志</h3>
            <div style={{ fontSize: 12, color: 'var(--fg-2)', maxHeight: 130, overflowY: 'auto', borderTop: '1px dashed var(--border)', paddingTop: 8 }}>
              {log.map(item => <div key={item.id} style={{ padding: '1px 0' }}>{item.text}</div>)}
            </div>
          </div>
        </aside>
      </div>
    </div>
  )
}
