// 人格创建向导（N1）：一条三步流程把「人设 → 形象 → 声音」串起来。
// 设计要点：../../../../docs/digital-human-nexusflow-integration.md
//   ① 人设必填：名称 + 一句话定位 + 六段，可「用模板」或「让 LLM 帮我补全」；
//   ② 形象可选：网络检索原型 / AI 生图 / 本地上传，候选选定后统一过
//      prepare_portrait 检查（构图/嘴部/光照），不合格给可执行修改建议；
//   ③ 声音可选：快速（3~10s 共享参考音）或精调（去 NexusFlow 语音工作台）；
//   ④ 完成：人格卡预览 + 缺失项清单 + 直接开聊。
// 每一步都可用 /persona/{id}/progress 看到还缺什么，所以可以中断、回来续填。

import { useCallback, useEffect, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { showToast } from '../components/Toast'
import {
  listPersonas, getPersonaById, draftPersona, saveWizardPersona,
  uploadPersonaArt, searchPersonaArt, generatePersonaArt,
  listPersonaArtCandidates, selectPersonaArt, checkPersonaArt, personaProgress,
  uploadVoiceRef, setVoiceRefTranscript, listVoiceRefs, voiceRefUrl,
  ttsSpeak, activatePersona, setRoomPersona, personaArtUrl,
  ascendApply, listAscendedPersonas, ascendQuiz,
  whoami, isMockMode,
  type ArtCandidate, type ArtCheckResult, type PersonaProgress,
  type PersonaWizardDraft, type VoiceRefInfo, type AscendQuizResult,
} from '../api'

const STEPS = [
  { n: 1, title: '人设', sub: '必填' },
  { n: 2, title: '形象', sub: '可选' },
  { n: 3, title: '声音', sub: '可选' },
  { n: 4, title: '完成', sub: '人格卡' },
]

const ART_SIZES = [
  { v: 'portrait_4_3', label: '竖版 3:4（推荐）' },
  { v: 'portrait_16_9', label: '竖版 9:16' },
  { v: 'square_hd', label: '方形高清' },
  { v: 'landscape_4_3', label: '横版 4:3' },
]

const EMPTY_DRAFT: PersonaWizardDraft = {
  identity: { name: '', self_description: '', origin: '' },
  voice: { base_tone: '', sentence_length: '', verbal_tics: [], forbidden_phrases: [], examples: [] },
  values: [],
  boundaries: { refuse_when_asked_if_ai: '', sensitive_topics: [] },
  profile_private: { openness: 0.8, self_disclosure: 'high', may_ask_personal: true, allow_topics: [], deny_topics: [] },
  profile_public: { openness: 0.4, self_disclosure: 'low', may_ask_personal: false, allow_topics: [], deny_topics: [] },
}

const clone = (x: PersonaWizardDraft): PersonaWizardDraft => JSON.parse(JSON.stringify(x))
const errMsg = (e: unknown) => (e instanceof Error ? e.message : String(e))
const lines = (s: string) => s.split('\n').map(x => x.trim()).filter(Boolean)
const joinLines = (a?: string[]) => (a || []).join('\n')

function slugify(name: string) {
  return name.toLowerCase().replace(/[^a-z0-9_-]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 24)
}
function genPid(name: string) {
  return `${slugify(name) || 'persona'}-${Math.random().toString(36).slice(2, 6)}`
}

/** 把后端 raw / 模板草稿并进空模板，保证六段结构齐全。 */
function mergeDraft(base: PersonaWizardDraft, raw: Partial<PersonaWizardDraft> | undefined): PersonaWizardDraft {
  const out = clone(base)
  // 后端 raw 里 profiles 是 {private, public}，向导表单用 profile_private/public
  const r = (raw || {}) as Partial<PersonaWizardDraft> & {
    profiles?: { private?: PersonaWizardDraft['profile_private']; public?: PersonaWizardDraft['profile_public'] }
  }
  if (r.identity) out.identity = { ...out.identity, ...r.identity }
  if (r.voice) out.voice = { ...out.voice, ...r.voice }
  if (Array.isArray(r.values)) out.values = r.values
  if (r.boundaries) out.boundaries = { ...out.boundaries, ...r.boundaries }
  if (r.profile_private) out.profile_private = { ...out.profile_private, ...r.profile_private }
  if (r.profile_public) out.profile_public = { ...out.profile_public, ...r.profile_public }
  if (r.profiles?.private) out.profile_private = { ...out.profile_private, ...r.profiles.private }
  if (r.profiles?.public) out.profile_public = { ...out.profile_public, ...r.profiles.public }
  return out
}

/** 纯前端模板：不依赖网络，点一下就有一份能过校验的六段。 */
function localTemplate(name: string, tagline: string): PersonaWizardDraft {
  const pos = tagline.trim() || `我是${name || '未命名人格'}，一个还在被慢慢塑造的数字人格。`
  return {
    identity: { name: name || '未命名人格', self_description: pos, origin: `由用户在人格创建向导里塑造：${pos}` },
    voice: {
      base_tone: '温和、克制，语速偏慢',
      sentence_length: '短句为主，偶尔停顿',
      verbal_tics: ['嗯……让我想想'],
      forbidden_phrases: ['作为AI语言模型', '亲，给个好评吧', '很高兴为您服务', '我是一个人工智能助手'],
      examples: [],
    },
    values: ['真诚，不装懂', '对人有好奇，但不打探隐私', '不替别人下结论'],
    boundaries: {
      refuse_when_asked_if_ai: `我是${name || '这个人'}，一个 AI 数字人格，不是真人。`,
      sensitive_topics: ['他人隐私', '真实身份信息'],
    },
    profile_private: { openness: 0.8, self_disclosure: 'high', may_ask_personal: true, allow_topics: [], deny_topics: [] },
    profile_public: { openness: 0.4, self_disclosure: 'low', may_ask_personal: false, allow_topics: [], deny_topics: [] },
  }
}

function uniqueCandidates(incoming: ArtCandidate[], prev: ArtCandidate[]) {
  const seen = new Set(prev.map(c => c.candidate_id))
  return [...incoming.filter(c => !seen.has(c.candidate_id)), ...prev]
}

function Badges({ c }: { c: ArtCandidate }) {
  return (
    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4, marginTop: 6 }}>
      {c.ai_generated && <span className="tag" style={{ background: '#7a4a12', color: '#ffd9a0' }}>AI 生成</span>}
      <span className="tag">{c.source || '来源未知'}</span>
      <span className="tag">{c.license || '未标注授权'}</span>
      <span className="tag" style={{ color: c.commercial_ok ? '#9be7b0' : '#ffc9a3' }}>
        {c.commercial_ok ? '可商用' : '仅本地演示'}
      </span>
    </div>
  )
}

function CheckPanel({ check }: { check: ArtCheckResult }) {
  const tone = check.ok === true ? '#9be7b0' : check.ok === false ? '#ff9d9d' : '#c9c9c9'
  const label = check.ok === true ? '检查通过' : check.ok === false ? '检查未通过' : '未检查'
  return (
    <div className="card" style={{ padding: 12, marginTop: 10 }}>
      <div style={{ fontWeight: 600, color: tone }}>
        {label}{typeof check.score === 'number' ? `（评分 ${check.score.toFixed(2)}）` : ''}
      </div>
      {check.ok === null && check.reason && (
        <div style={{ fontSize: 12, opacity: 0.7, marginTop: 4 }}>{check.reason}</div>
      )}
      <div style={{ display: 'flex', flexDirection: 'column', gap: 6, marginTop: 8 }}>
        {check.items.map((it, i) => (
          <div key={`${it.name}-${i}`} style={{ fontSize: 12 }}>
            <span style={{ color: it.ok ? '#9be7b0' : '#ff9d9d', marginRight: 6 }}>{it.ok ? '✓' : '✗'}</span>
            <span style={{ fontWeight: 600 }}>{it.name}</span>
            {it.detail && <span style={{ opacity: 0.75 }}>：{it.detail}</span>}
            {!it.ok && it.fix && (
              <div style={{ marginLeft: 18, opacity: 0.85 }}>建议：{it.fix}</div>
            )}
          </div>
        ))}
      </div>
    </div>
  )
}

export default function PersonaWizardPage() {
  const navigate = useNavigate()
  const [params] = useSearchParams()
  const mock = isMockMode()

  const [isAdmin, setIsAdmin] = useState<boolean | null>(null)
  const [personas, setPersonas] = useState<Array<{ id: string; name: string }>>([])
  const [step, setStep] = useState(1)
  const [busy, setBusy] = useState('')

  const [pid, setPid] = useState('')
  const [pidTouched, setPidTouched] = useState(false)
  const [savedPid, setSavedPid] = useState('')
  const [draft, setDraft] = useState<PersonaWizardDraft>(clone(EMPTY_DRAFT))
  const [progress, setProgress] = useState<PersonaProgress | null>(null)
  // 飞升状态：null=未知，true=已写里程碑，false=还没飞升。完成页按它显示徽标/禁用按钮。
  const [ascended, setAscended] = useState<boolean | null>(null)
  // 问卷起步：给"不知道从哪开始"的人一个草稿起点（_analyze_answers 的入口）
  const [quizOpen, setQuizOpen] = useState(false)
  const [quizAnswers, setQuizAnswers] = useState<string[]>(['', '', ''])
  const [quizResult, setQuizResult] = useState<AscendQuizResult | null>(null)

  // 第②步：形象
  const [artTab, setArtTab] = useState<'search' | 'gen' | 'upload'>('search')
  const [query, setQuery] = useState('')
  const [prompt, setPrompt] = useState('')
  const [artSize, setArtSize] = useState('portrait_4_3')
  const [artN, setArtN] = useState(2)
  const [candidates, setCandidates] = useState<ArtCandidate[]>([])
  const [check, setCheck] = useState<ArtCheckResult | null>(null)
  const [artMeta, setArtMeta] = useState<Record<string, unknown>>({})

  // 第③步：声音
  const [voiceTab, setVoiceTab] = useState<'quick' | 'train'>('quick')
  const [voiceInfo, setVoiceInfo] = useState<VoiceRefInfo | null>(null)
  const [transcript, setTranscript] = useState('')
  const [voiceStamp, setVoiceStamp] = useState(Date.now())
  const [ttsText, setTtsText] = useState('')
  const [audioSrc, setAudioSrc] = useState('')

  const patch = (fn: (d: PersonaWizardDraft) => void) => {
    setDraft(prev => {
      const next = clone(prev)
      fn(next)
      return next
    })
  }

  const loadProgress = useCallback(async (id: string) => {
    try {
      const p = await personaProgress(id)
      setProgress(p)
      if (p.card?.art_meta) setArtMeta(p.card.art_meta)
      return p
    } catch {
      return null
    }
  }, [])

  const refreshCandidates = useCallback(async (id: string) => {
    try {
      const r = await listPersonaArtCandidates(id)
      setCandidates(r.items)
      if (r.selected && Object.keys(r.selected).length > 0) setArtMeta(r.selected)
    } catch {
      /* 候选列表失败不影响主流程 */
    }
  }, [])

  const resume = useCallback(async (id: string) => {
    setBusy('resume')
    try {
      const res = await getPersonaById(id)
      setDraft(mergeDraft(clone(EMPTY_DRAFT), (res.raw || {}) as unknown as Partial<PersonaWizardDraft>))
      setPid(id)
      setPidTouched(true)
      setSavedPid(id)
      const p = await loadProgress(id)
      await refreshCandidates(id)
      if (!p) setStep(2)
      else if (p.missing.length === 0) setStep(4)
      else if (p.items.find(i => i.key === 'art')?.ok) setStep(3)
      else setStep(2)
    } catch (e) {
      showToast(`读取档案失败：${errMsg(e)}`, 'err')
    } finally {
      setBusy('')
    }
  }, [loadProgress, refreshCandidates])

  async function onQuiz() {
    const answers = quizAnswers.map(a => a.trim()).filter(Boolean)
    if (!answers.length) { showToast('至少写一句，才有东西可分析', 'err'); return }
    if (busy) return
    setBusy('quiz')
    try {
      const r = await ascendQuiz(answers)
      if (r.skipped) { showToast('没有有效回答，已跳过', 'err'); return }
      setQuizResult(r)
      // 只填空字段：用户自己写的不覆盖——这是"给起点"，不是"替你定稿"
      setDraft(d => ({
        ...d,
        identity: {
          ...d.identity,
          self_description: d.identity.self_description.trim()
            || r.suggestion.self_description_seed || '',
        },
        voice: {
          ...d.voice,
          base_tone: d.voice.base_tone.trim() || r.suggestion.base_tone || '',
        },
      }))
      showToast('已填入「一句话定位」与「语气基调」（原有内容未覆盖）', 'ok')
    } catch (e) {
      showToast(`分析失败：${e instanceof Error ? e.message : String(e)}`, 'err')
    } finally {
      setBusy('')
    }
  }

  useEffect(() => {
    let alive = true
    ;(async () => {
      try {
        const me = await whoami()
        if (!alive) return
        setIsAdmin(me.role === 'admin')
        if (me.role !== 'admin') return
        const list = await listPersonas()
        if (!alive) return
        setPersonas(list.personas.map(p => (typeof p === 'string' ? { id: p, name: p } : { id: p.persona_id, name: p.name })))
        const wanted = params.get('persona_id')
        if (wanted) await resume(wanted)
      } catch (e) {
        if (!alive) return
        setIsAdmin(true)                      // 拿不到身份时别把页面锁死，操作会再报错
        showToast(`身份检查失败：${errMsg(e)}`, 'err')
      }
    })()
    return () => { alive = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  useEffect(() => {
    if (step === 2 && savedPid) void refreshCandidates(savedPid)
    if (step === 3 && savedPid) void loadVoice(savedPid)
    if (step === 4 && savedPid) void loadProgress(savedPid)
    if (step === 4 && savedPid) void loadAscended(savedPid)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [step, savedPid])

  async function loadVoice(id: string) {
    try {
      const r = await listVoiceRefs()
      const it = r.items.find(x => x.persona_id === id) || null
      setVoiceInfo(it)
      setTranscript(it?.transcript || '')
      setVoiceStamp(Date.now())
    } catch {
      /* 参考音信息失败不阻塞 */
    }
  }

  const onNameChange = (v: string) => {
    patch(d => { d.identity.name = v })
    if (!pidTouched) setPid(genPid(v))
  }

  const fillTemplate = () => {
    setDraft(localTemplate(draft.identity.name, draft.identity.self_description))
    if (!pid && draft.identity.name) setPid(genPid(draft.identity.name))
    showToast('已填入模板，可逐条改')
  }

  const draftWithLLM = async () => {
    const name = draft.identity.name.trim()
    if (!name) { showToast('先填名称', 'err'); return }
    setBusy('draft')
    try {
      const r = await draftPersona({ name, tagline: draft.identity.self_description, style: draft.voice.base_tone })
      setDraft(mergeDraft(clone(EMPTY_DRAFT), r.draft))
      if (!pidTouched) setPid(genPid(name))
      showToast(r.note, r.source === 'llm' ? 'ok' : 'info')
    } catch (e) {
      showToast(`LLM 补全失败：${errMsg(e)}`, 'err')
    } finally {
      setBusy('')
    }
  }

  const savePersona = async () => {
    const body = clone(draft)
    body.identity.name = body.identity.name.trim()
    if (!body.identity.name) { showToast('名称必填', 'err'); return }
    if (!body.identity.self_description.trim()) { showToast('一句话定位必填', 'err'); return }
    if (!body.voice.base_tone.trim()) { showToast('语气基调必填', 'err'); return }
    if (body.values.length === 0) { showToast('至少写一条价值观', 'err'); return }
    if (body.voice.forbidden_phrases.length === 0) { showToast('至少写一条禁语（防 OOC）', 'err'); return }
    if (!body.boundaries.refuse_when_asked_if_ai.trim()) { showToast('被问「你是不是 AI」时的回答必填', 'err'); return }

    const id = pid || genPid(body.identity.name)
    setBusy('save-persona')
    try {
      await saveWizardPersona({ ...body, persona_id: id })
      setPid(id)
      setSavedPid(id)
      showToast('人设已保存，接着选形象')
      await loadProgress(id)
      setStep(2)
    } catch (e) {
      showToast(`保存失败：${errMsg(e)}`, 'err')
    } finally {
      setBusy('')
    }
  }

  const doSearch = async () => {
    if (!query.trim()) { showToast('先填检索词', 'err'); return }
    setBusy('search')
    try {
      const r = await searchPersonaArt(savedPid, query.trim(), 6)
      setCandidates(prev => uniqueCandidates(r.candidates, prev))
      if (!r.ok) showToast(r.reason || '没有可用的检索结果', 'err')
      else showToast(`找到 ${r.candidates.length} 张可商用素材${r.skipped.length ? `，跳过 ${r.skipped.length} 张` : ''}`)
    } catch (e) {
      showToast(`检索失败：${errMsg(e)}`, 'err')
    } finally {
      setBusy('')
    }
  }

  const doGenerate = async () => {
    if (!prompt.trim()) { showToast('先写生图提示词', 'err'); return }
    setBusy('gen')
    try {
      const r = await generatePersonaArt(savedPid, { prompt: prompt.trim(), size: artSize, n: artN })
      setCandidates(prev => uniqueCandidates(r.candidates, prev))
      if (!r.ok) showToast(r.reason || '生图失败', 'err')
      else showToast(r.reason ? `已生成候选（${r.reason}）` : `已生成 ${r.candidates.length} 张候选`)
    } catch (e) {
      showToast(`生图失败：${errMsg(e)}`, 'err')
    } finally {
      setBusy('')
    }
  }

  const doUploadArt = async (file: File) => {
    setBusy('upload-art')
    try {
      await uploadPersonaArt(savedPid, file)
      showToast('立绘已上传，正在检查')
      const r = await checkPersonaArt(savedPid)
      setCheck(r.check)
      await refreshCandidates(savedPid)
      await loadProgress(savedPid)
    } catch (e) {
      showToast(`上传失败：${errMsg(e)}`, 'err')
    } finally {
      setBusy('')
    }
  }

  const chooseCandidate = async (c: ArtCandidate) => {
    setBusy(`select-${c.candidate_id}`)
    try {
      const r = await selectPersonaArt(savedPid, c.candidate_id)
      setCheck(r.check)
      setArtMeta({
        origin: r.selected.origin, source: r.selected.source, license: r.selected.license,
        ai_generated: r.selected.ai_generated, commercial_ok: r.selected.commercial_ok,
      })
      await loadProgress(savedPid)
      if (r.check.ok === false) showToast('已选用，但检查有未通过项，按建议调整', 'err')
      else if (r.check.ok === null) showToast('已选用（检查器不可用，未能检查）', 'info')
      else showToast('已选用，检查通过')
    } catch (e) {
      showToast(`选用失败：${errMsg(e)}`, 'err')
    } finally {
      setBusy('')
    }
  }

  const doUploadVoice = async (file: File) => {
    setBusy('upload-voice')
    try {
      const r = await uploadVoiceRef(savedPid, file)
      setVoiceStamp(Date.now())
      showToast(`参考音已生效（${(r.duration_ms / 1000).toFixed(1)}s）`)
      await loadVoice(savedPid)
      await loadProgress(savedPid)
    } catch (e) {
      showToast(`上传参考音失败：${errMsg(e)}`, 'err')
    } finally {
      setBusy('')
    }
  }

  const saveTranscript = async () => {
    setBusy('transcript')
    try {
      await setVoiceRefTranscript(savedPid, transcript)
      showToast(transcript.trim() ? '逐字稿已保存' : '逐字稿已清空（将走跨语种克隆）')
      await loadVoice(savedPid)
    } catch (e) {
      showToast(`保存逐字稿失败：${errMsg(e)}`, 'err')
    } finally {
      setBusy('')
    }
  }

  const speak = async (text: string) => {
    if (!savedPid) return
    setBusy('speak')
    try {
      const r = (await ttsSpeak(text, savedPid)) as { audio_b64?: string; ok?: boolean }
      if (r?.audio_b64) setAudioSrc(`data:audio/wav;base64,${r.audio_b64}`)
      else showToast('没有拿到音频（检查音色是否可用）', 'err')
    } catch (e) {
      showToast(`试听失败：${errMsg(e)}`, 'err')
    } finally {
      setBusy('')
    }
  }

  async function loadAscended(id: string) {
    try {
      const r = await listAscendedPersonas()
      setAscended(r.personas.some(x => x.persona_id === id))
    } catch {
      setAscended(null)          // 读不到就按未知处理：按钮仍可点，由后端幂等兜底
    }
  }

  const doAscend = async () => {
    if (!savedPid) return
    setBusy('ascend')
    try {
      const r = await ascendApply({ persona_id: savedPid, mark_ascended: true })
      setAscended(true)
      showToast(r.already_ascended ? '这个档案已经飞升过了' : '飞升完成', 'ok')
    } catch (e) {
      showToast(`飞升失败：${errMsg(e)}`, 'err')
    } finally {
      setBusy('')
    }
  }

  const openChat = async () => {
    if (!savedPid) return
    setBusy('chat')
    try {
      await activatePersona(savedPid)
      await setRoomPersona(savedPid)
      navigate('/room')
    } catch (e) {
      showToast(`开聊失败：${errMsg(e)}`, 'err')
    } finally {
      setBusy('')
    }
  }

  const reachable = (n: number) => n === 1 || (!!savedPid && (n < 4 || !!progress?.ready_to_chat))
  const samples = (draft.voice.examples.length > 0 ? draft.voice.examples : [
    `你好，我是${draft.identity.name || '这个人'}。`,
    '今天过得怎么样？',
    '如果不知道怎么开始，就从一件小事说起。',
  ]).slice(0, 3)
  const cardArt = String(progress?.card?.art || artMeta.art || '')
  const cardArtUrl = personaArtUrl(cardArt)

  if (isAdmin === false) {
    return (
      <div>
        <div className="page-header"><h2>人格创建向导</h2></div>
        <div className="page-body">
          <div className="card" style={{ padding: 16 }}>
            创建人格需要 admin 权限。当前身份只能浏览已发布的人格。
          </div>
        </div>
      </div>
    )
  }

  return (
    <div>
      <div className="page-header">
        <h2>人格创建向导</h2>
        <span className="sub">人设 → 形象 → 声音，三步走完；每步都可随时离开，回来接着填</span>
        {!savedPid && personas.length > 0 && (
          <select
            className="select"
            style={{ marginLeft: 'auto', maxWidth: 240 }}
            defaultValue=""
            onChange={e => { if (e.target.value) void resume(e.target.value) }}
          >
            <option value="">继续已有草稿…</option>
            {personas.map(p => <option key={p.id} value={p.id}>{p.name}（{p.id}）</option>)}
          </select>
        )}
      </div>

      <div className="page-body">
        {mock && (
          <div className="card" style={{ padding: 12, marginBottom: 12, color: '#ffc9a3' }}>
            Mock 模式不支持创建人格；请先连上后端再使用本向导。
          </div>
        )}

        {/* 步骤条 */}
        <div style={{ display: 'flex', gap: 8, marginBottom: 14, flexWrap: 'wrap' }}>
          {STEPS.map(s => {
            const active = step === s.n
            return (
              <button
                key={s.n}
                className={`btn${active ? ' primary' : ''}`}
                style={{ fontSize: 12 }}
                disabled={!reachable(s.n) || !!busy}
                onClick={() => setStep(s.n)}
              >
                {s.n}. {s.title}
                <span style={{ opacity: 0.6, marginLeft: 4 }}>{s.sub}</span>
              </button>
            )
          })}
          {savedPid && (
            <span style={{ marginLeft: 'auto', fontSize: 12, opacity: 0.6, alignSelf: 'center' }}>
              档案：{savedPid}
            </span>
          )}
        </div>

        {step === 1 && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            {/* 问卷起步：把 /ascend/quiz 接回来——它之前是"后端有能力、前端没入口" */}
            <div className="card" style={{ padding: 14 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <strong style={{ fontSize: 13 }}>没头绪？先聊三句，给你一个起点</strong>
                <button className="btn" style={{ marginLeft: 'auto' }}
                  onClick={() => setQuizOpen(v => !v)}>
                  {quizOpen ? '收起' : '展开'}
                </button>
              </div>
              {quizOpen && (
                <div style={{ marginTop: 10, display: 'grid', gap: 8 }}>
                  <div style={{ fontSize: 11, color: 'var(--dim)' }}>
                    启发式分析（不是心理测量），只填到你留空的字段里，最终由你定稿。
                  </div>
                  {[
                    '你希望它是个什么样的人？（性格、气质）',
                    '它平时怎么说话？（长句还是短句、爱不爱开玩笑）',
                    '你最想让它帮你做什么、或聊什么？',
                  ].map((q, i) => (
                    <label key={i} style={{ fontSize: 12 }}>
                      {q}
                      <textarea
                        className="input"
                        rows={2}
                        value={quizAnswers[i] || ''}
                        onChange={e => setQuizAnswers(a => {
                          const n = [...a]; n[i] = e.target.value; return n
                        })}
                        style={{ width: '100%', resize: 'vertical', marginTop: 4 }}
                      />
                    </label>
                  ))}
                  <div style={{ display: 'flex', gap: 10, alignItems: 'center' }}>
                    <button className="btn primary" disabled={busy === 'quiz'} onClick={onQuiz}>
                      {busy === 'quiz' ? '分析中…' : '生成草稿起点'}
                    </button>
                    {quizResult && (
                      <span style={{ fontSize: 11, color: 'var(--dim)' }}>
                        情感基线 {quizResult.dominant_emotion} · {quizResult.communication_style}
                      </span>
                    )}
                  </div>
                </div>
              )}
            </div>
            <div className="card" style={{ padding: 14 }}>
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
                <label style={{ fontSize: 12 }}>
                  名称（必填）
                  <input className="input" value={draft.identity.name}
                    onChange={e => onNameChange(e.target.value)} placeholder="例如：阿遥" />
                </label>
                <label style={{ fontSize: 12 }}>
                  档案 ID
                  <input className="input" value={pid}
                    onChange={e => { setPid(e.target.value.trim()); setPidTouched(true) }}
                    placeholder="自动生成，可改" disabled={!!savedPid} />
                </label>
              </div>
              <label style={{ fontSize: 12, display: 'block', marginTop: 10 }}>
                一句话定位（必填）
                <input className="input" value={draft.identity.self_description}
                  onChange={e => patch(d => { d.identity.self_description = e.target.value })}
                  placeholder="例如：一个住在旧书店里、说话慢半拍的观察者" />
              </label>
              <div style={{ display: 'flex', gap: 8, marginTop: 12, alignItems: 'center' }}>
                <button className="btn" onClick={fillTemplate} disabled={!!busy}>用模板填充六段</button>
                <button className="btn" onClick={draftWithLLM}
                  disabled={!!busy || !draft.identity.name.trim()}>
                  {busy === 'draft' ? 'LLM 起草中…' : '让 LLM 帮我补全'}
                </button>
                <span style={{ fontSize: 12, opacity: 0.6 }}>六段都可以手改，LLM 只是起草。</span>
              </div>
            </div>

            <div className="card" style={{ padding: 14, display: 'grid', gap: 10 }}>
              <label style={{ fontSize: 12 }}>
                自我描述（第一人称，80 字内）
                <textarea className="textarea" rows={3} value={draft.identity.self_description}
                  onChange={e => patch(d => { d.identity.self_description = e.target.value })} />
              </label>
              <label style={{ fontSize: 12 }}>
                来历 / 背景（一句话）
                <input className="input" value={draft.identity.origin}
                  onChange={e => patch(d => { d.identity.origin = e.target.value })} />
              </label>
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
                <label style={{ fontSize: 12 }}>
                  语气基调
                  <input className="input" value={draft.voice.base_tone}
                    onChange={e => patch(d => { d.voice.base_tone = e.target.value })} />
                </label>
                <label style={{ fontSize: 12 }}>
                  句式
                  <input className="input" value={draft.voice.sentence_length}
                    onChange={e => patch(d => { d.voice.sentence_length = e.target.value })} />
                </label>
              </div>
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
                <label style={{ fontSize: 12 }}>
                  口头禅（一行一条）
                  <textarea className="textarea" rows={3} value={joinLines(draft.voice.verbal_tics)}
                    onChange={e => patch(d => { d.voice.verbal_tics = lines(e.target.value) })} />
                </label>
                <label style={{ fontSize: 12 }}>
                  禁语 / 防 OOC（一行一条，至少 1 条）
                  <textarea className="textarea" rows={3} value={joinLines(draft.voice.forbidden_phrases)}
                    onChange={e => patch(d => { d.voice.forbidden_phrases = lines(e.target.value) })} />
                </label>
              </div>
              <label style={{ fontSize: 12 }}>
                价值观（一行一条）
                <textarea className="textarea" rows={3} value={joinLines(draft.values)}
                  onChange={e => patch(d => { d.values = lines(e.target.value) })} />
              </label>
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
                <label style={{ fontSize: 12 }}>
                  被问「你是不是 AI」时怎么答
                  <textarea className="textarea" rows={2} value={draft.boundaries.refuse_when_asked_if_ai}
                    onChange={e => patch(d => { d.boundaries.refuse_when_asked_if_ai = e.target.value })} />
                </label>
                <label style={{ fontSize: 12 }}>
                  敏感话题（一行一条）
                  <textarea className="textarea" rows={2} value={joinLines(draft.boundaries.sensitive_topics)}
                    onChange={e => patch(d => { d.boundaries.sensitive_topics = lines(e.target.value) })} />
                </label>
              </div>
            </div>

            <div>
              <button className="btn primary" onClick={savePersona} disabled={!!busy}>
                {busy === 'save-persona' ? '保存中…' : savedPid ? '保存并继续' : '保存人设 → 下一步'}
              </button>
            </div>
          </div>
        )}

        {step === 2 && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            <div className="card" style={{ padding: 14 }}>
              <div style={{ display: 'flex', gap: 8, marginBottom: 12 }}>
                <button className={`btn${artTab === 'search' ? ' primary' : ''}`} onClick={() => setArtTab('search')}>网络检索原型</button>
                <button className={`btn${artTab === 'gen' ? ' primary' : ''}`} onClick={() => setArtTab('gen')}>AI 生图</button>
                <button className={`btn${artTab === 'upload' ? ' primary' : ''}`} onClick={() => setArtTab('upload')}>本地上传</button>
              </div>

              {artTab === 'search' && (
                <div>
                  <div style={{ fontSize: 12, opacity: 0.7, marginBottom: 8 }}>
                    用于「已有网络 IP 角色」找原型。只展示可商用或明确授权的素材；检索不到时会提示改走 AI 生图。
                  </div>
                  <div style={{ display: 'flex', gap: 8 }}>
                    <input className="input" value={query} onChange={e => setQuery(e.target.value)}
                      placeholder="例如：银发 少女 立绘 全身" onKeyDown={e => { if (e.key === 'Enter') void doSearch() }} />
                    <button className="btn primary" onClick={doSearch} disabled={!!busy}>
                      {busy === 'search' ? '检索中…' : '检索'}
                    </button>
                  </div>
                </div>
              )}

              {artTab === 'gen' && (
                <div>
                  <div style={{ fontSize: 12, opacity: 0.7, marginBottom: 8 }}>
                    用于原创角色。没有配置生图服务时会生成带「AI 生成」标记的本地占位图，之后可随时替换。
                  </div>
                  <textarea className="textarea" rows={3} value={prompt}
                    onChange={e => setPrompt(e.target.value)}
                    placeholder="例如：一位穿深色风衣的年轻女性，半身像，柔和轮廓光，干净背景，动漫立绘风格" />
                  <div style={{ display: 'flex', gap: 8, marginTop: 8, flexWrap: 'wrap' }}>
                    <select className="select" value={artSize} onChange={e => setArtSize(e.target.value)}>
                      {ART_SIZES.map(s => <option key={s.v} value={s.v}>{s.label}</option>)}
                    </select>
                    <select className="select" value={artN} onChange={e => setArtN(Number(e.target.value))}>
                      {[1, 2, 3, 4].map(n => <option key={n} value={n}>{n} 张</option>)}
                    </select>
                    <button className="btn primary" onClick={doGenerate} disabled={!!busy}>
                      {busy === 'gen' ? '生成中…' : '生成候选'}
                    </button>
                  </div>
                </div>
              )}

              {artTab === 'upload' && (
                <div>
                  <div style={{ fontSize: 12, opacity: 0.7, marginBottom: 8 }}>
                    自备立绘（PNG / JPEG / WEBP，≤8MB）。上传后会自动跑一遍构图/嘴部/光照检查。
                  </div>
                  <input type="file" accept="image/png,image/jpeg,image/webp"
                    onChange={e => { const f = e.target.files?.[0]; if (f) void doUploadArt(f); e.currentTarget.value = '' }}
                    disabled={!!busy} />
                </div>
              )}
            </div>

            {candidates.length > 0 && (
              <div className="card" style={{ padding: 14 }}>
                <div style={{ fontWeight: 600, marginBottom: 10 }}>候选（{candidates.length}）</div>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(150px, 1fr))', gap: 10 }}>
                  {candidates.map(c => (
                    <div key={c.candidate_id} className="card" style={{ padding: 8 }}>
                      <img src={personaArtUrl(c.preview_url)} alt={c.title}
                        style={{ width: '100%', height: 150, objectFit: 'cover', borderRadius: 6, background: '#111' }} />
                      <div style={{ fontSize: 12, marginTop: 6, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                        {c.title || '未命名'}
                      </div>
                      <Badges c={c} />
                      <button className="btn primary" style={{ width: '100%', marginTop: 8, fontSize: 12 }}
                        onClick={() => chooseCandidate(c)} disabled={!!busy}>
                        {busy === `select-${c.candidate_id}` ? '选用中…' : '选用这张'}
                      </button>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {check && <CheckPanel check={check} />}

            {cardArtUrl && (
              <div className="card" style={{ padding: 14, display: 'flex', gap: 12, alignItems: 'center' }}>
                <img src={cardArtUrl} alt="已选定立绘"
                  style={{ width: 90, height: 120, objectFit: 'cover', borderRadius: 6, background: '#111' }} />
                <div style={{ fontSize: 12, lineHeight: 1.7 }}>
                  <div style={{ fontWeight: 600 }}>当前立绘</div>
                  <div>来源：{String(artMeta.source || '未知')}</div>
                  <div>授权：{String(artMeta.license || '未标注')}</div>
                  {artMeta.ai_generated === true && <div style={{ color: '#ffd9a0' }}>AI 生成</div>}
                </div>
              </div>
            )}

            <div style={{ display: 'flex', gap: 8 }}>
              <button className="btn" onClick={() => setStep(3)} disabled={!!busy}>跳过，去声音 →</button>
              <button className="btn primary" onClick={() => setStep(3)} disabled={!!busy}>下一步</button>
            </div>
          </div>
        )}

        {step === 3 && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            <div style={{ display: 'flex', gap: 8 }}>
              <button className={`btn${voiceTab === 'quick' ? ' primary' : ''}`} onClick={() => setVoiceTab('quick')}>快速音色（推荐）</button>
              <button className={`btn${voiceTab === 'train' ? ' primary' : ''}`} onClick={() => setVoiceTab('train')}>精调音色</button>
            </div>

            {voiceTab === 'quick' && (
              <div className="card" style={{ padding: 14, display: 'flex', flexDirection: 'column', gap: 10 }}>
                <div style={{ fontSize: 12, opacity: 0.75 }}>
                  上传 3~10s 干净人声 + 逐字稿，立即可用；不需要训练。产品只保存
                  NexusFlow 稳定 Profile/版本 ID，下一次合成即由共享层授权推理。
                </div>
                <input type="file" accept="audio/wav,audio/x-wav"
                  onChange={e => { const f = e.target.files?.[0]; if (f) void doUploadVoice(f); e.currentTarget.value = '' }}
                  disabled={!!busy} />
                {voiceInfo?.has_wav && (
                  <div style={{ fontSize: 12, opacity: 0.8 }}>
                    已上传：{(voiceInfo.duration_ms / 1000).toFixed(1)}s / {(voiceInfo.bytes / 1024).toFixed(0)}KB
                  </div>
                )}
                <label style={{ fontSize: 12 }}>
                  逐字稿（参考音里实际说的字；留空 = 走跨语种克隆）
                  <textarea className="textarea" rows={3} value={transcript}
                    onChange={e => setTranscript(e.target.value)} />
                </label>
                <div style={{ display: 'flex', gap: 8 }}>
                  <button className="btn" onClick={saveTranscript} disabled={!!busy}>
                    {busy === 'transcript' ? '保存中…' : '保存逐字稿'}
                  </button>
                  {voiceInfo?.has_wav && (
                    <audio controls src={`${voiceRefUrl(savedPid)}?t=${voiceStamp}`} style={{ height: 32 }} />
                  )}
                </div>
                <div style={{ borderTop: '1px solid rgba(255,255,255,.08)', paddingTop: 10 }}>
                  <div style={{ fontSize: 12, opacity: 0.75, marginBottom: 6 }}>合成试听</div>
                  <div style={{ display: 'flex', gap: 8 }}>
                    <input className="input" value={ttsText} onChange={e => setTtsText(e.target.value)}
                      placeholder={`你好，我是${draft.identity.name || '这个人'}。`} />
                    <button className="btn" onClick={() => speak(ttsText || `你好，我是${draft.identity.name || '这个人'}。`)}
                      disabled={!!busy}>试听</button>
                  </div>
                  {audioSrc && <audio controls src={audioSrc} style={{ marginTop: 8, height: 32 }} />}
                </div>
              </div>
            )}

            {voiceTab === 'train' && (
              <div className="card" style={{ padding: 14, display: 'flex', flexDirection: 'column', gap: 8 }}>
                <div style={{ fontSize: 13, fontWeight: 600 }}>精调音色（NexusFlow 共享工作台）</div>
                <div style={{ fontSize: 12, opacity: 0.85, lineHeight: 1.8 }}>
                  训练数据集、参数、进度、模型产物和发布审核统一在 NexusFlow
                  「语音工作台」管理。
                </div>
                <div style={{ fontSize: 12, opacity: 0.6 }}>
                  数字人不再启动本地 RVC 训练进程；已发布版本会自动出现在本产品的
                  共享音色映射中。
                </div>
                <button className="btn" onClick={() => window.location.assign('/admin/engine/voice-workbench')}>
                  打开语音工作台 →
                </button>
              </div>
            )}

            <div style={{ display: 'flex', gap: 8 }}>
              <button className="btn" onClick={() => setStep(4)} disabled={!!busy}>跳过，看人格卡 →</button>
              <button className="btn primary" onClick={() => setStep(4)} disabled={!!busy}>下一步</button>
            </div>
          </div>
        )}

        {step === 4 && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            <div className="card" style={{ padding: 16, display: 'flex', gap: 16, alignItems: 'flex-start' }}>
              {cardArtUrl ? (
                <img src={cardArtUrl} alt="人格立绘"
                  style={{ width: 160, height: 210, objectFit: 'cover', borderRadius: 8, background: '#111' }} />
              ) : (
                <div style={{ width: 160, height: 210, borderRadius: 8, background: '#15161a',
                  display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: 12, opacity: 0.5 }}>
                  未选形象
                </div>
              )}
              <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                <div style={{ fontSize: 22, fontWeight: 700 }}>{draft.identity.name || '未命名人格'}</div>
                <div style={{ fontSize: 13, opacity: 0.8 }}>{draft.identity.self_description}</div>
                <div style={{ fontSize: 12, opacity: 0.65 }}>档案：{savedPid}</div>
                {cardArtUrl && (
                  <div style={{ fontSize: 12, opacity: 0.75, display: 'flex', gap: 6, flexWrap: 'wrap', marginTop: 4 }}>
                    {artMeta.ai_generated === true && (
                      <span className="tag" style={{ background: '#7a4a12', color: '#ffd9a0' }}>AI 生成</span>
                    )}
                    <span className="tag">{String(artMeta.source || '来源未知')}</span>
                    <span className="tag">{String(artMeta.license || '授权未标注')}</span>
                  </div>
                )}
              </div>
            </div>

            <div className="card" style={{ padding: 14 }}>
              <div style={{ fontWeight: 600, marginBottom: 8 }}>完成度</div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                {(progress?.items || []).map(it => (
                  <div key={it.key} style={{ fontSize: 12, display: 'flex', gap: 8 }}>
                    <span style={{ color: it.ok ? '#9be7b0' : '#ffc9a3', width: 16 }}>{it.ok ? '✓' : '·'}</span>
                    <span style={{ fontWeight: 600, width: 130 }}>{it.title}</span>
                    <span style={{ opacity: 0.8 }}>{it.detail}</span>
                    {!it.ok && <span style={{ opacity: 0.55 }}>— {it.hint}</span>}
                  </div>
                ))}
                {!progress && <div style={{ fontSize: 12, opacity: 0.6 }}>正在读取完成度…</div>}
              </div>
            </div>

            <div className="card" style={{ padding: 14 }}>
              <div style={{ fontWeight: 600, marginBottom: 8 }}>试听 3 句</div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                {samples.map((s, i) => (
                  <div key={i} style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                    <span style={{ fontSize: 12, opacity: 0.8, flex: 1 }}>{s}</span>
                    <button className="btn" style={{ fontSize: 12 }} onClick={() => speak(s)} disabled={!!busy}>试听</button>
                  </div>
                ))}
              </div>
              {audioSrc && <audio controls src={audioSrc} style={{ marginTop: 8, height: 32 }} />}
            </div>

            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
              <button className="btn primary" onClick={openChat} disabled={!!busy || !progress?.ready_to_chat}>
                {busy === 'chat' ? '准备中…' : '直接开聊 →'}
              </button>
              <button className="btn" onClick={doAscend} disabled={!!busy || !savedPid || ascended === true}
                title="给这个档案盖「已飞升」里程碑：管理台会显示徽标，2D 页随机上台也能抽到它">
                {busy === 'ascend' ? '飞升中…' : ascended === true ? '✓ 已飞升' : '完成飞升'}
              </button>
              <button className="btn" onClick={() => setStep(2)}>回去改形象</button>
              <button className="btn" onClick={() => setStep(1)}>回去改人设</button>
            </div>
            {ascended === true && (
              <div style={{ fontSize: 12, color: '#9be7b0' }}>
                已写入「已飞升」里程碑：管理台人格卡会带徽标，2D 页随机上台可抽到。
              </div>
            )}
            {progress && !progress.ready_to_chat && (
              <div style={{ fontSize: 12, color: '#ffc9a3' }}>人设还没填完整，先回第①步补齐必填项。</div>
            )}
          </div>
        )}
      </div>
    </div>
  )
}
