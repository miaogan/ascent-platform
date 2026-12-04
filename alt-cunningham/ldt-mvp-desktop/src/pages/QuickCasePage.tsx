import { useEffect, useMemo, useRef, useState } from 'react'
import {
  PUBLIC_QUICK_CASE,
  buildReply,
  playCompletionTone,
  preferredVoice,
  type Mood,
} from '../quickCase'

interface ChatLine {
  id: number
  who: 'visitor' | 'chengxian'
  text: string
}

type SpeechState = 'idle' | 'preparing' | 'speaking' | 'done' | 'unavailable'

const PROMPTS = [
  '你是谁？',
  '纸潮档案站在哪里？',
  '为什么来源很重要？',
  '这个声音是真人吗？',
]

const MOOD_LABEL: Record<Mood, string> = {
  neutral: '平静',
  warm: '温和',
  curious: '好奇',
  focused: '专注',
}

function Avatar({
  mood,
  mouth,
  blink,
}: {
  mood: Mood
  mouth: number
  blink: boolean
}) {
  const palette = PUBLIC_QUICK_CASE.avatar.palette
  const browY = mood === 'focused' ? 133 : mood === 'curious' ? 127 : 130
  const browTilt = mood === 'curious' ? -4 : mood === 'focused' ? 5 : 1
  const eyeHeight = blink ? 1.5 : mood === 'warm' ? 8 : 10
  const mouthHeight = 2 + mouth * 17

  return (
    <svg
      className="quick-avatar"
      viewBox="0 0 360 460"
      role="img"
      aria-label="原创虚拟角色澄弦"
    >
      <defs>
        <linearGradient id="coat" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor={palette.coat} />
          <stop offset="1" stopColor={palette.coat_shadow} />
        </linearGradient>
        <radialGradient id="lamp" cx="50%" cy="50%" r="50%">
          <stop offset="0" stopColor={palette.accent} stopOpacity="0.45" />
          <stop offset="1" stopColor={palette.accent} stopOpacity="0" />
        </radialGradient>
      </defs>

      <circle cx="68" cy="78" r="86" fill="url(#lamp)" />
      <path
        d="M62 460c3-90 40-143 118-143s115 53 118 143H62z"
        fill="url(#coat)"
        stroke={palette.coat_shadow}
        strokeWidth="3"
      />
      <path d="M162 310h36l18 64-36 28-36-28 18-64z" fill={palette.skin} />
      <path d="M119 174c0-66 27-108 61-108 42 0 69 42 69 110v52c0 55-30 95-69 95s-61-41-61-95v-54z" fill={palette.skin} />
      <path
        d="M112 181c-9-78 31-127 76-127 44 0 78 37 72 118-10-20-19-38-35-48-12 26-43 40-109 45l-4 12z"
        fill={palette.hair}
      />
      <path d="M120 169c27-4 53-16 68-38 11 17 28 28 56 35l-2-31c-17-19-38-30-64-30-25 0-47 13-58 36v28z" fill={palette.hair_light} />
      <rect x="246" y="119" width="18" height="42" rx="8" fill={palette.accent} transform="rotate(13 255 140)" />

      <path
        d={`M148 ${browY}c9-4 19-4 28 0`}
        fill="none"
        stroke={palette.hair}
        strokeWidth="4"
        strokeLinecap="round"
        transform={`rotate(${browTilt} 162 ${browY})`}
      />
      <path
        d={`M205 ${browY}c9-4 19-4 28 0`}
        fill="none"
        stroke={palette.hair}
        strokeWidth="4"
        strokeLinecap="round"
        transform={`rotate(${-browTilt} 219 ${browY})`}
      />
      <ellipse cx="164" cy="165" rx="13" ry={eyeHeight} fill={palette.eye} />
      <ellipse cx="221" cy="165" rx="13" ry={eyeHeight} fill={palette.eye} />
      {!blink && (
        <>
          <circle cx="168" cy="162" r="3.2" fill="#fff" opacity="0.9" />
          <circle cx="225" cy="162" r="3.2" fill="#fff" opacity="0.9" />
        </>
      )}
      <path d="M192 180c-2 9-3 17 2 22" fill="none" stroke="#c69e8a" strokeWidth="2" strokeLinecap="round" />
      <ellipse
        cx="192"
        cy="225"
        rx={mood === 'warm' ? 25 : 20}
        ry={mouthHeight / 2}
        fill={mouth > 0.08 ? '#823f4b' : 'none'}
        stroke="#9a5260"
        strokeWidth="3"
      />
      {mouth > 0.08 && (
        <ellipse cx="192" cy={225 + mouthHeight * 0.2} rx="11" ry={mouthHeight * 0.16} fill="#ef9c9c" />
      )}
      <path d="M168 292l24 18 24-18" fill="none" stroke={palette.accent} strokeWidth="4" strokeLinecap="round" />
      <rect x="166" y="350" width="52" height="42" rx="8" fill="#f4e6cb" stroke={palette.accent} strokeWidth="2" />
      <path d="M177 362h30M177 371h22M177 380h26" stroke="#9b7659" strokeWidth="2" strokeLinecap="round" />
      <circle cx="264" cy="126" r={mood === 'curious' ? 5 : 3} fill={palette.accent} opacity="0.9" />
    </svg>
  )
}

export default function QuickCasePage() {
  const caseData = PUBLIC_QUICK_CASE
  const [input, setInput] = useState('')
  const [lines, setLines] = useState<ChatLine[]>([
    { id: 1, who: 'chengxian', text: caseData.persona.opening_line },
  ])
  const [mood, setMood] = useState<Mood>('neutral')
  const [speechState, setSpeechState] = useState<SpeechState>('idle')
  const [speechError, setSpeechError] = useState('')
  const [mouth, setMouth] = useState(0)
  const [blink, setBlink] = useState(false)
  const nextId = useRef(2)

  const speaking = speechState === 'preparing' || speechState === 'speaking'
  const stageText = useMemo(() => {
    if (speechState === 'preparing') return '准备浏览器合成语音'
    if (speechState === 'speaking') return '合成语音播放中 · 口型同步'
    if (speechState === 'done') return '文本、语音与表情链路完成'
    if (speechState === 'unavailable') return '语音运行时不可用，文本链路保留'
    return '等待输入 · 绿色素材就绪'
  }, [speechState])

  useEffect(() => {
    const timer = window.setInterval(() => {
      setBlink(true)
      window.setTimeout(() => setBlink(false), 120)
    }, 3900 + Math.round(Math.random() * 1600))
    return () => window.clearInterval(timer)
  }, [])

  useEffect(() => {
    if (!speaking) {
      setMouth(0)
      return
    }
    const timer = window.setInterval(() => {
      setMouth(0.12 + Math.random() * 0.88)
    }, 82)
    return () => window.clearInterval(timer)
  }, [speaking])

  useEffect(() => () => window.speechSynthesis?.cancel(), [])

  const speak = (text: string) => {
    if (!('speechSynthesis' in window) || !('SpeechSynthesisUtterance' in window)) {
      setSpeechState('unavailable')
      setSpeechError('当前浏览器没有 SpeechSynthesis。页面仍保留文本与程序化表情，不会用静音冒充合成语音成功。')
      return
    }

    window.speechSynthesis.cancel()
    const utterance = new SpeechSynthesisUtterance(text)
    utterance.lang = caseData.voice.language
    utterance.rate = caseData.voice.rate
    utterance.pitch = caseData.voice.pitch
    const selected = preferredVoice(window.speechSynthesis.getVoices())
    if (selected) utterance.voice = selected
    utterance.onstart = () => {
      setSpeechState('speaking')
      setSpeechError('')
    }
    utterance.onboundary = () => setMouth(0.2 + Math.random() * 0.8)
    utterance.onend = () => {
      setSpeechState('done')
      playCompletionTone()
    }
    utterance.onerror = event => {
      setSpeechState('unavailable')
      setSpeechError(`浏览器语音合成失败：${event.error || 'unknown'}。文本与表情仍可用。`)
    }
    setSpeechState('preparing')
    window.speechSynthesis.speak(utterance)
  }

  const send = (raw: string) => {
    const text = raw.trim()
    if (!text) return
    const reply = buildReply(text)
    setInput('')
    setMood(reply.mood)
    setLines(previous => [
      ...previous,
      { id: nextId.current++, who: 'visitor', text },
      { id: nextId.current++, who: 'chengxian', text: reply.text },
    ])
    speak(reply.text)
  }

  return (
    <div className="quick-case-page">
      <div className="page-header quick-case-header">
        <div>
          <div className="quick-eyebrow">PUBLIC QUICK CASE · GREEN ASSETS ONLY</div>
          <h2>{caseData.persona.display_name}</h2>
          <div className="sub">{caseData.persona.role}</div>
        </div>
        <span className="badge ok" style={{ marginLeft: 'auto' }}>可公开素材</span>
      </div>

      <div className="quick-case-body">
        <section className="quick-stage" aria-label="数字人快速案例舞台">
          <div className="quick-window" aria-hidden="true">
            <span />
            <span />
            <span />
          </div>
          <div className="quick-tide" aria-hidden="true" />
          <div className="quick-paper quick-paper-a" aria-hidden="true" />
          <div className="quick-paper quick-paper-b" aria-hidden="true" />
          <div className="quick-avatar-wrap">
            <Avatar mood={mood} mouth={mouth} blink={blink} />
          </div>
          <div className="quick-ai-label">AI 生成 · 原创虚拟形象</div>
          <div className="quick-stage-caption">
            <span>{caseData.scene.title}</span>
            <span>{MOOD_LABEL[mood]}</span>
            <span>{mouth > 0.05 ? '口型开' : '口型静'}</span>
          </div>
        </section>

        <section className="quick-console">
          <div className="quick-path" aria-label="最小案例链路">
            {['角色加载', '原创人格', '文本对话', '合成语音', '口型/表情', '页面输出'].map((step, index) => (
              <span key={step} className={index === 5 ? 'complete' : ''}>
                <b>{index + 1}</b>{step}
              </span>
            ))}
          </div>

          <div className="quick-conversation" role="log" aria-live="polite">
            {lines.map(line => (
              <div key={line.id} className={`quick-line ${line.who}`}>
                <span>{line.who === 'chengxian' ? caseData.persona.display_name : '访客'}</span>
                <p>{line.text}</p>
              </div>
            ))}
          </div>

          <div className="quick-prompts">
            {PROMPTS.map(prompt => (
              <button key={prompt} className="btn" onClick={() => send(prompt)}>{prompt}</button>
            ))}
          </div>

          <form
            className="quick-input-row"
            onSubmit={event => {
              event.preventDefault()
              send(input)
            }}
          >
            <label htmlFor="quick-case-input" className="sr-only">对澄弦说一句话</label>
            <input
              id="quick-case-input"
              className="input"
              value={input}
              onChange={event => setInput(event.target.value)}
              placeholder="输入一句话，例如：你为什么保存来源？"
              autoComplete="off"
            />
            <button className="btn primary" type="submit">发送并朗读</button>
          </form>

          <div className={`quick-runtime-state ${speechState === 'unavailable' ? 'is-error' : ''}`}>
            <span className={`quick-state-dot ${speaking ? 'is-live' : ''}`} />
            <div>
              <b>{stageText}</b>
              <p>
                {caseData.voice.distribution}。语音身份：{caseData.voice.voice_identity_claim}。
              </p>
              {speechError && <p className="quick-error">{speechError}</p>}
            </div>
          </div>

          <div className="quick-provenance">
            <div>
              <span>人格</span>
              <code>chengxian-public-archive-001</code>
            </div>
            <div>
              <span>形象</span>
              <code>chengxian-procedural-avatar-v1</code>
            </div>
            <div>
              <span>场景 / 音效</span>
              <code>paper-tide-archive-room · archive-lamp-chime</code>
            </div>
          </div>
        </section>
      </div>
    </div>
  )
}
