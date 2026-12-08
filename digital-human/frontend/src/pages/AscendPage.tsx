// 飞升 · 管理台（三 tab）
// tab1「IP 集」：team 卡片网格 → 点击进入该 team 的人格列表（激活/修改/删除）
// tab2「虚拟群组」：group 卡片网格 → 进入聊天跳 /group，管理成员（拉人/移出/删组）
// tab3「音色」：音色模型工厂（上传素材 → 训练 → demo 试听 → 发布）
// IP 集 = team（长期归属，一人一格）；虚拟群组 = group（临时会话圈，跨 IP 组合）
// 音色工厂原本是独立页签 /voice-model，2026-10-26 按用户要求并进飞升，
// 与人格塑造同属「塑造一个数字人」的内外两条腿（内在=人格，外在=声音）。
// RBAC：admin 全量操作；guest/user 只读 + 脱敏（后端 /team/list /group/list 只回成员数，不回名单）
// 数据：/team/list + /persona?persona_id=x + /group/list + /persona/list

import { useCallback, useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { showToast } from '../components/Toast'
import {
  listPersonas, deletePersona, getPersonaById, savePersona, listAscendedPersonas,
  listTeams, createTeam,
  listGroups, createGroup, joinGroup, leaveGroup, deleteGroup,
  whoami, isMockMode, writeFact, writeNarrative, assignTeam,
  uploadPersonaArt, deletePersonaArt, personaArtUrl,
  listVoiceRefs, uploadVoiceRef, deleteVoiceRef, setVoiceRefTranscript,
  listSnapshots, createSnapshot, rollbackSnapshot,
  ttsSpeak, ttsStop, ascendUnmark,
  type PersonaData, type Group, type VoiceRefInfo, type SnapshotMeta,
} from '../api'
import VoiceModelPage from './VoiceModelPage'

interface PersonaCard {
  persona_id: string
  name: string
  description: string
  origin: string
  base_tone: string
  is_active: boolean
  full?: PersonaData  // admin 加载后填充
}

// 一个 IP 集 = 一个 team + 其成员的 persona 卡片
// members 仅 admin 能拿到名单；guest/user 只有 size（成员数），members 为空
interface IpGroup {
  team_id: string
  size: number
  members: PersonaCard[]
}

const EMPTY_PERSONA: PersonaData = {
  identity: { name: '', self_description: '', origin: '' },
  voice: { base_tone: '', sentence_length: '中等', verbal_tics: [], forbidden_phrases: [] },
  values: [],
  boundaries: { refuse_when_asked_if_ai: '', sensitive_topics: [] },
}

const PCOLORS = ['#5aa7ff', '#b478ff', '#51d88a', '#ffb454', '#ff6b6b', '#f4d35e', '#4ecdc4', '#ff8fa3']
// 参考音试听的固定句子：同一句才能对比「该人格音色 vs 缺省音色」的差别
const VOICE_PREVIEW_TEXT = '今天也来陪我聊两句吧，我一直在等你。'
function pcolor(pid: string): string {
  let h = 0
  for (const c of pid) h = (h * 31 + c.charCodeAt(0)) >>> 0
  return PCOLORS[h % PCOLORS.length]
}
// 取名字首字符作头像字
function initialOf(name: string): string {
  return (name || '?').trim().charAt(0).toUpperCase()
}

export default function AscendPage() {
  const navigate = useNavigate()
  const [tab, setTab] = useState<'ip' | 'group' | 'voice'>('ip')

  // 共享
  const [role, setRole] = useState<string>('guest')
  const [loading, setLoading] = useState(true)

  // IP 集
  const [ipGroups, setIpGroups] = useState<IpGroup[]>([])
  const [openTeam, setOpenTeam] = useState<string | null>(null)  // 钻取：当前点开的 team
  const [activeId, setActiveId] = useState('')
  const [newTeamId, setNewTeamId] = useState('')
  const [showNewTeam, setShowNewTeam] = useState(false)

  // 虚拟群组（admin 拿完整 Group；guest 只有 {gid: 成员数}，归入 groupSizes）
  const [groups, setGroups] = useState<Record<string, Group>>({})
  const [groupSizes, setGroupSizes] = useState<Record<string, number>>({})
  const [newGid, setNewGid] = useState('')
  const [newGName, setNewGName] = useState('')
  const [showNewGroup, setShowNewGroup] = useState(false)
  const [manageGid, setManageGid] = useState<string | null>(null)  // 成员管理弹窗
  const [allPersonaIds, setAllPersonaIds] = useState<string[]>([])
  // 已飞升人格 + 其已绑定的音色模型（音色训练入口按这个过滤）
  const [ascendedIds, setAscendedIds] = useState<Set<string>>(new Set())
  const [voiceByPersona, setVoiceByPersona] = useState<Record<string, { model_id: string; name: string; state: string }>>({})
  const [voiceFilter, setVoiceFilter] = useState<{ persona_id: string; name: string } | null>(null)

  // 离开音色 tab 后清掉「从 IP 卡片带入的人格筛选」，避免下次切回来还带着
  // 取消飞升：只从可上台池移出，不删记忆也不解绑音色——飞升是"够格上台"的
  // 标记，不是角色资产。所以二次确认里要写清"不会删角色"。
  async function onUnmark(pid: string, name: string) {
    if (!window.confirm(
      `把「${name}」从已飞升池撤下？\n\n`
      + '· 记忆、音色、人格档案都保留\n'
      + '· 如果它正在直播间上台，会一并被撤下\n'
      + '· 想彻底删除角色请用「人格」页的删除')) return
    try {
      const r = await ascendUnmark(pid)
      showToast(r.note || '已撤下', 'ok', 0)
      await loadAll(role)
    } catch (e) {
      showToast(`撤下失败：${e instanceof Error ? e.message : String(e)}`, 'err', 0)
    }
  }

  useEffect(() => { if (tab !== 'voice') setVoiceFilter(null) }, [tab])

  // 人格编辑弹窗
  const [editId, setEditId] = useState<string | null>(null)  // null=关，''=新建，否则=编辑该 id
  const [eData, setEData] = useState<PersonaData>(EMPTY_PERSONA)
  const [eTics, setETics] = useState<string[]>([])
  const [eBans, setEBans] = useState<string[]>([])
  const [eSens, setESens] = useState<string[]>([])
  const [eValues, setEValues] = useState<string[]>([])
  const [saving, setSaving] = useState(false)
  // 人格「内在」的两条补充链路：核心记忆（喂事实）与自我叙事（L3）。
  // 原本只在 /persona「人格补全向导」页有，2026-10-26 并进飞升后补到这里，
  // 这样 /persona 页签才能安全下线而不丢功能。
  const [factSub, setFactSub] = useState('')
  const [factPred, setFactPred] = useState('')
  const [factObj, setFactObj] = useState('')
  const [factShare, setFactShare] = useState(false)
  const [narrative, setNarrative] = useState('')
  // 团队归属：原本是 /persona 页右栏的独有能力，随人格一并并进飞升
  const [eTeam, setETeam] = useState('_default')
  // 外观：2D 形象用。四个基色 + 立绘 + 立绘显示参数（缩放/偏移/翻转/底色）。
  // 基色空 = 按 persona_id 稳定派生；art 空 = 没有立绘，退回程序化色块人形。
  type AppKey = 'skin' | 'hair' | 'eye' | 'cloth' | 'art'
    | 'art_scale' | 'art_x' | 'art_y' | 'art_flip' | 'art_bg'
  const [eApp, setEApp] = useState<Partial<Record<AppKey, string>>>({})
  const [artBusy, setArtBusy] = useState(false)
  // 参考音（TTS 音色素材）：与人格档案独立落盘，上传即生效，不等「保存」。
  // 没有它的人格会静默用全局音色说话——所以「谁缺」要显式列出来。
  const [vRefInfo, setVRefInfo] = useState<VoiceRefInfo | null>(null)
  const [vRefBusy, setVRefBusy] = useState(false)
  const [vTranscript, setVTranscript] = useState('')
  const [vMissing, setVMissing] = useState<string[]>([])
  const [vSampleBusy, setVSampleBusy] = useState(false)
  const previewRef = useRef<HTMLAudioElement | null>(null)
  // 快照 / 回退（三备份容灾）：锚点=人格+记忆整份只读副本，回退是整份退回
  const [snaps, setSnaps] = useState<SnapshotMeta[]>([])
  const [snapBusy, setSnapBusy] = useState(false)
  const [snapNote, setSnapNote] = useState('')

  // 打开人格编辑弹窗时拉一次参考音清单（含缺口名单），回填状态与逐字稿
  useEffect(() => {
    if (!editId) { setVRefInfo(null); setVTranscript(''); return }
    let alive = true
    listVoiceRefs()
      .then(r => {
        if (!alive) return
        setVMissing(r.missing || [])
        const info = (r.items || []).find(i => i.persona_id === editId) || null
        setVRefInfo(info)
        setVTranscript(info?.transcript || '')
      })
      .catch(() => { /* 离线 / 无权限：不阻塞人格编辑 */ })
    return () => { alive = false }
  }, [editId])

  // 打开已有的人格时拉一次锚点快照（新建还没落盘，没有快照可列）
  useEffect(() => {
    if (!editId) { setSnaps([]); return }
    let alive = true
    listSnapshots(editId)
      .then(r => { if (alive) setSnaps(r.snapshots || []) })
      .catch(() => { /* 离线 / 无权限：不阻塞人格编辑 */ })
    return () => { alive = false }
  }, [editId])

  const isAdmin = role === 'admin'
  const mock = isMockMode()

  // 拉单个 persona 的卡片信息（走 api.ts 统一带 X-Session-Token：
  // 裸 fetch 不带令牌会被后端判成 local/admin，非 admin 身份也能拿到六段原文）
  const fetchCard = useCallback(async (pid: string, active: string): Promise<PersonaCard> => {
    try {
      const d = await getPersonaById(pid)
      const idnt = (d.raw?.identity) || {}
      return {
        persona_id: pid,
        name: idnt.name || d.public_card?.name || pid,
        description: (idnt.self_description || d.public_card?.description || '').slice(0, 80),
        origin: idnt.origin || '',
        base_tone: d.raw?.voice?.base_tone || '',
        is_active: pid === active,
        full: d.raw,
      }
    } catch {
      return { persona_id: pid, name: pid, description: '', origin: '', base_tone: '', is_active: pid === active }
    }
  }, [])

  const loadAll = useCallback(async (currentRole: string) => {
    setLoading(true)
    const admin = currentRole === 'admin'
    try {
      const pl = await listPersonas()
      const active = pl.active || '_default'
      setActiveId(active)
      const ids: string[] = (pl.personas || []).map((p: any) => typeof p === 'string' ? p : p.persona_id)
      setAllPersonaIds(ids)

      // 飞升名单 + 每人已绑定的音色模型（失败不阻断 IP 集渲染）
      try {
        const ad = await listAscendedPersonas()
        const pods: any[] = ad.personas || []
        setAscendedIds(new Set(pods.map((p) => p.persona_id)))
        const vm: Record<string, { model_id: string; name: string; state: string }> = {}
        pods.forEach((p) => { if (p.voice) vm[p.persona_id] = p.voice })
        setVoiceByPersona(vm)
      } catch { /* ignore */ }

      // team 映射 → IP 集
      // admin：teams = {tid: [成员 id 数组]}；guest/user：teams = {tid: 成员数}
      const tl = await listTeams()
      const rawTeams = tl.teams || {}
      const ipList: IpGroup[] = []
      const assigned = new Set<string>()
      for (const tid of Object.keys(rawTeams).sort()) {
        const v: any = (rawTeams as any)[tid]
        if (Array.isArray(v)) {
          // admin：有成员名单
          v.forEach((m: string) => assigned.add(m))
          const members = await Promise.all(v.map((m: string) => fetchCard(m, active)))
          ipList.push({ team_id: tid, size: v.length, members })
        } else {
          // guest/user：只有成员数，无名单
          ipList.push({ team_id: tid, size: typeof v === 'number' ? v : 0, members: [] })
        }
      }
      // 未进任何 team 的人格归「未分组」虚拟集（仅 admin 能确定归属，guest 看不到名单故跳过）
      if (admin) {
        const loose = ids.filter(id => !assigned.has(id))
        if (loose.length > 0) {
          const members = await Promise.all(loose.map(m => fetchCard(m, active)))
          ipList.push({ team_id: '(未分组)', size: loose.length, members })
        }
      }
      setIpGroups(ipList)

      // group 列表
      // admin：groups = {gid: {name, members, created_ms}}；guest/user：groups = {gid: 成员数}
      const gl = await listGroups()
      const rawGroups = (gl.groups || {}) as any
      const fullGroups: Record<string, Group> = {}
      const sizes: Record<string, number> = {}
      for (const gid of Object.keys(rawGroups)) {
        const v = rawGroups[gid]
        if (v && typeof v === 'object' && Array.isArray(v.members)) {
          fullGroups[gid] = v as Group
          sizes[gid] = v.members.length
        } else {
          sizes[gid] = typeof v === 'number' ? v : 0
        }
      }
      setGroups(fullGroups)
      setGroupSizes(sizes)
    } catch (e: any) {
      showToast('加载失败：' + (e.message || e), true)
    } finally {
      setLoading(false)
    }
  }, [fetchCard])

  const loadRole = useCallback(async () => {
    let r = 'guest'
    try { const w = await whoami(); r = w.role } catch { r = 'guest' }
    setRole(r)
    loadAll(r)
  }, [loadAll])

  useEffect(() => { loadRole() }, [loadRole])

  // ============ IP 集操作 ============
  const handleCreateTeam = async () => {
    const tid = newTeamId.trim()
    if (!tid) { showToast('先填 IP id', true); return }
    try {
      await createTeam(tid)
      showToast(`✓ 已建 IP 集 ${tid}`)
      setNewTeamId(''); setShowNewTeam(false)
      loadAll(role)
    } catch (e: any) { showToast('建 IP 失败：' + (e.message || e), true) }
  }

  // ============ 虚拟群组操作 ============
  const handleCreateGroup = async () => {
    const gid = newGid.trim()
    if (!gid) { showToast('先填群组 id', true); return }
    try {
      await createGroup(gid, newGName.trim() || undefined, [])
      showToast(`✓ 已建群组 ${gid}`)
      setNewGid(''); setNewGName(''); setShowNewGroup(false)
      loadAll(role)
    } catch (e: any) { showToast('建群组失败：' + (e.message || e), true) }
  }

  const handleJoin = async (gid: string, pid: string) => {
    try { await joinGroup(gid, pid); showToast(`✓ ${pid} 加入 ${gid}`); loadAll(role) }
    catch (e: any) { showToast('加入失败：' + (e.message || e), true) }
  }
  const handleLeave = async (gid: string, pid: string) => {
    try { await leaveGroup(gid, pid); showToast(`✓ ${pid} 移出 ${gid}`); loadAll(role) }
    catch (e: any) { showToast('移出失败：' + (e.message || e), true) }
  }
  const handleDeleteGroup = async (gid: string) => {
    if (!confirm(`删除群组 ${gid}？（组记忆保留，只删登记）`)) return
    try { await deleteGroup(gid); showToast(`✓ 已删 ${gid}`); setManageGid(null); loadAll(role) }
    catch (e: any) { showToast('删除失败：' + (e.message || e), true) }
  }

  // ============ 人格操作 ============
  const openNew = () => {
    setEditId('')
    setEData(EMPTY_PERSONA)
    setETics([]); setEBans([]); setESens([]); setEValues([])
    setEApp({})
  }
  const openEdit = (c: PersonaCard) => {
    if (!c.full) { showToast('非管理员看不到六段原文，无法编辑', true); return }
    setEditId(c.persona_id)
    setEData(c.full)
    setETics([...(c.full.voice?.verbal_tics || [])])
    setEBans([...(c.full.voice?.forbidden_phrases || [])])
    setESens([...(c.full.boundaries?.sensitive_topics || [])])
    setEValues([...(c.full.values || [])])
    // 团队归属：从已加载的 IP 集里反查该人格当前属于哪个团队
    // （后端 /team/list 只给「团队→成员」，没有「成员→团队」的反查接口）
    let owned = '_default'
    for (const g of ipGroups) {
      if (g.members.some(m => m.persona_id === c.persona_id)) { owned = g.team_id; break }
    }
    setETeam(owned)
    const ap = (c.full as any)?.appearance || {}
    setEApp({
      skin: ap.skin || '', hair: ap.hair || '', eye: ap.eye || '', cloth: ap.cloth || '',
      art: ap.art || '',
      // 显示参数：空 = 用默认（1 / 0 / 不翻转 / 渐变底）。只给有立绘的档案带出来。
      art_scale: ap.art ? (ap.art_scale || '1') : '',
      art_x: ap.art ? (ap.art_x || '0') : '',
      art_y: ap.art ? (ap.art_y || '0') : '',
      art_flip: ap.art ? (ap.art_flip || '') : '',
      art_bg: ap.art ? (ap.art_bg || '') : '',
    })
  }
  const handleSave = async () => {
    if (editId === null) return
    setSaving(true)
    try {
      const payload: PersonaData = {
        identity: {
          name: eData.identity?.name || '',
          self_description: eData.identity?.self_description || '',
          origin: eData.identity?.origin || '',
        },
        voice: {
          base_tone: eData.voice?.base_tone || '',
          sentence_length: eData.voice?.sentence_length || '中等',
          verbal_tics: eTics,
          forbidden_phrases: eBans,
        },
        values: eValues.filter(v => v.trim()),
        boundaries: {
          refuse_when_asked_if_ai: eData.boundaries?.refuse_when_asked_if_ai || '',
          sensitive_topics: eSens,
        },
      }
      const pid = editId || (eData.identity?.name || '').toLowerCase().replace(/[^a-z0-9]/g, '') || 'persona_' + Date.now()
      // 外观：只带已配置的项（基色 + 立绘 + 显示参数；全空就不带，让后端保持原样）
      const app: Record<string, string> = {}
      for (const k of ['skin', 'hair', 'eye', 'cloth'] as const) {
        if (eApp[k]) app[k] = eApp[k] as string
      }
      if (eApp.art) {
        app.art = eApp.art
        for (const k of ['art_scale', 'art_x', 'art_y', 'art_flip', 'art_bg'] as const) {
          if (eApp[k]) app[k] = eApp[k] as string
        }
      }
      // 走 api.ts：统一带 X-Session-Token + 统一错误文案（裸 fetch 无令牌 = 被后端判成 admin）
      await savePersona(payload, { persona_id: pid, appearance: app })
      showToast(`✓ 人格 ${pid} 已保存`)
      setEditId(null)
      loadAll(role)
    } catch (e: any) { showToast('保存失败：' + (e.message || e), true) }
    finally { setSaving(false) }
  }
  // 立绘上传：立即落盘并写 appearance.art（不等「保存」），随后预览即时可见。
  // 直播间固定 Live2D 不受影响，只有 2D 页会用这张图。
  const handleUploadArt = async (file: File) => {
    if (!editId) { showToast('先保存人格，再上传立绘', true); return }
    if (file.size > 8 * 1024 * 1024) { showToast('立绘不能超过 8MB', true); return }
    setArtBusy(true)
    try {
      const r = await uploadPersonaArt(editId, file)
      setEApp(a => ({ ...a, art: r.art }))
      showToast('✓ 立绘已上传')
      loadAll(role)   // 刷新卡片里的 appearance，免得关掉弹窗再打开时预览丢失
    } catch (e: any) {
      showToast('上传失败：' + (e.message || e), true)
    } finally { setArtBusy(false) }
  }
  const handleDeleteArt = async () => {
    if (editId) {
      try { await deletePersonaArt(editId) }
      catch (e: any) { showToast('删除失败：' + (e.message || e), true); return }
    }
    setEApp(a => {
      const n = { ...a }
      for (const k of ['art', 'art_scale', 'art_x', 'art_y', 'art_flip', 'art_bg'] as const) delete n[k]
      return n
    })
    showToast('✓ 立绘已删除')
    loadAll(role)
  }
  // 翻转用 "x" / "y" / "xy" 打包存（与后端 appearance.art_flip 同构）
  const setFlip = (axis: 'x' | 'y', on: boolean) => setEApp(a => {
    const cur = a.art_flip || ''
    const next = on ? (cur.includes(axis) ? cur : cur + axis) : cur.replace(axis, '')
    const packed = next.includes('x') && next.includes('y') ? 'xy'
      : next.includes('x') ? 'x' : next.includes('y') ? 'y' : ''
    return { ...a, art_flip: packed }
  })

  // 参考音：上传即落盘并热切换 TTS 音色，不等「保存」。
  // 建议 3~10 秒单人干声——太长模型会拖，太短音色不稳。
  const handleUploadVoiceRef = async (file: File) => {
    if (!editId) { showToast('先保存人格，再上传参考音', true); return }
    if (file.size > 12 * 1024 * 1024) { showToast('参考音不能超过 12MB', true); return }
    if (!/\.wav$/i.test(file.name) && file.type !== 'audio/wav' && file.type !== 'audio/x-wav') {
      showToast('只支持 WAV（16bit PCM 最稳）', true); return
    }
    setVRefBusy(true)
    try {
      const r = await uploadVoiceRef(editId, file)
      setVRefInfo(v => ({
        persona_id: editId, has_wav: true, has_transcript: r.has_transcript,
        duration_ms: r.duration_ms, bytes: r.bytes,
        transcript: v?.transcript || '',
      }))
      setVMissing(m => m.filter(x => x !== editId))
      showToast(`✓ 参考音已上传（${(r.duration_ms / 1000).toFixed(1)}s）`)
    } catch (e: any) {
      showToast('上传失败：' + (e.message || e), true)
    } finally { setVRefBusy(false) }
  }

  const handleSaveTranscript = async () => {
    if (!editId || !vRefInfo?.has_wav) { showToast('先上传参考音，再写逐字稿', true); return }
    try {
      const r: any = await setVoiceRefTranscript(editId, vTranscript)
      setVRefInfo(v => v ? { ...v, has_transcript: !!r.has_transcript,
        transcript: r.has_transcript ? vTranscript.trim() : '' } : v)
      showToast(r.has_transcript ? '✓ 逐字稿已保存（走零样本克隆）'
        : '✓ 已清空逐字稿（改走跨语种克隆）')
    } catch (e: any) { showToast('保存失败：' + (e.message || e), true) }
  }

  const handleDeleteVoiceRef = async () => {
    if (!editId) return
    try { await deleteVoiceRef(editId) }
    catch (e: any) { showToast('删除失败：' + (e.message || e), true); return }
    previewRef.current?.pause()
    previewRef.current = null
    setVRefInfo(null)
    setVTranscript('')
    setVMissing(m => (m.includes(editId) ? m : [...m, editId]))
    showToast('✓ 参考音已删除（该人格将回退全局音色）')
  }

  // 试听：同一句话分别用「该人格参考音」与「缺省音色」合成，差别一听就出来
  const handlePreviewVoice = async (usePersona: boolean) => {
    if (!editId) return
    setVSampleBusy(true)
    previewRef.current?.pause()
    try {
      const r: any = await ttsSpeak(VOICE_PREVIEW_TEXT, usePersona ? editId : undefined)
      if (!r?.audio_b64) { showToast('引擎没有产出音频（看顶栏「语音」状态）', true); return }
      const a = new Audio('data:audio/wav;base64,' + r.audio_b64)
      previewRef.current = a
      a.play().catch(() => { /* 浏览器拦自动播放：用户再点一次即可 */ })
    } catch (e: any) {
      showToast('试听失败：' + (e.message || e), true)
    } finally { setVSampleBusy(false) }
  }

  const handleStopVoice = () => {
    previewRef.current?.pause()
    previewRef.current = null
    ttsStop().catch(() => { /* 离线时忽略 */ })
  }

  // 打锚点：把当前人格 + 记忆固化成一份只读快照（改 prompt / 开自主循环前先打）
  const handleCreateSnapshot = async () => {
    if (!editId) { showToast('新人格先保存，再打锚点', true); return }
    setSnapBusy(true)
    try {
      const r = await createSnapshot(editId, snapNote.trim())
      setSnaps(list => [r.snapshot, ...list])
      setSnapNote('')
      showToast('✓ 已打锚点 ' + r.snapshot.snapshot_id)
    } catch (e: any) { showToast('打锚点失败：' + (e.message || e), true) }
    finally { setSnapBusy(false) }
  }

  // 回退是整份（人格+记忆），不可细粒度——所以必须二次确认
  const handleRollback = async (snap: SnapshotMeta) => {
    const when = new Date(snap.created_at).toLocaleString()
    if (!confirm(`回退到 ${snap.snapshot_id}（${when}）？\n\n人格档案与记忆会整份退回该锚点，当前改动会丢失。`)) return
    setSnapBusy(true)
    try {
      await rollbackSnapshot(snap.snapshot_id)
      showToast('✓ 已回退到 ' + snap.snapshot_id + '，请关掉弹窗重新打开查看')
      await loadRole()   // 重拉人格列表（回退后名字/描述可能变）
    } catch (e: any) { showToast('回退失败：' + (e.message || e), true) }
    finally { setSnapBusy(false) }
  }
  // 内在补充链路 ①：喂一条核心事实进记忆库（归到当前编辑的人格名下）
  const handleWriteFact = async () => {
    if (!factSub.trim() || !factPred.trim() || !factObj.trim()) {
      showToast('主体/谓语/宾语都要填', true); return
    }
    try {
      // editId='' 表示「新建人格」还没落盘，此时没有 id，按缺省归属写入
      await writeFact(factSub.trim(), factPred.trim(), factObj.trim(), 0.9, factShare, editId || undefined)
      showToast('✓ 已喂入记忆'); setFactObj('')
    } catch (e: any) { showToast('写入失败：' + (e.message || e), true) }
  }

  // 团队归属：把当前编辑的人格划到某个 IP 集（团队）名下
  const handleAssignTeam = async () => {
    if (!editId) { showToast('先保存人格，再归属团队', true); return }
    try {
      await assignTeam(eTeam, editId)
      showToast(`✓ ${editId} 已归入 ${eTeam}`)
      loadAll(role)
    } catch (e: any) { showToast('归属失败：' + (e.message || e), true) }
  }

  // 内在补充链路 ②：写自我叙事（L3，人格对自己的持续性描述）
  const handleWriteNarrative = async () => {
    if (!narrative.trim()) { showToast('先写自我叙事', true); return }
    try {
      await writeNarrative(narrative.trim(), editId || undefined)
      showToast('✓ 自我叙事已写入')
    } catch (e: any) { showToast('写入失败：' + (e.message || e), true) }
  }

  const handleDelete = async (c: PersonaCard) => {
    if (!confirm(`确认删除人格「${c.name}」（${c.persona_id}）？\n已写入的记忆会保留（属历史资产），仅删档案。`)) return
    try { await deletePersona(c.persona_id); showToast(`✓ 已删除 ${c.persona_id}`); loadAll(role) }
    catch (e: any) { showToast('删除失败：' + (e.message || e), true) }
  }

  // 人格行（IP 集第二级用，紧凑形态）
  const PersonaRow = ({ c }: { c: PersonaCard }) => (
    <div className="card" style={{ display: 'flex', alignItems: 'center', gap: 12, padding: '10px 14px' }}>
      <div style={{
        width: 38, height: 38, borderRadius: '50%', flexShrink: 0,
        background: c.is_active ? 'rgba(81,216,138,.18)' : 'var(--bg-2)',
        color: c.is_active ? 'var(--ok)' : 'var(--dim)',
        display: 'flex', alignItems: 'center', justifyContent: 'center', fontWeight: 600, fontSize: 15,
      }}>{initialOf(c.name)}</div>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ fontWeight: 600, fontSize: 14 }}>
          {c.name}
          {c.is_active && <span style={{ marginLeft: 6, fontSize: 10, padding: '1px 7px', borderRadius: 99, background: 'rgba(81,216,138,.15)', color: 'var(--ok)' }}>激活中</span>}
          {ascendedIds.has(c.persona_id) && (
            <>
              <span style={{ marginLeft: 6, fontSize: 10, padding: '1px 7px', borderRadius: 99, background: 'rgba(255,180,84,.15)', color: 'var(--warn)' }}>已飞升</span>
              <button
                onClick={() => void onUnmark(c.persona_id, c.name)}
                title="从可上台池撤下（保留记忆与音色；正在直播会被撤下）"
                style={{
                  marginLeft: 4, fontSize: 10, padding: '1px 7px', borderRadius: 99,
                  border: 'none', cursor: 'pointer',
                  background: 'rgba(248,113,113,.12)', color: 'var(--err)',
                }}>
                撤下
              </button>
            </>
          )}
          {voiceByPersona[c.persona_id] && (
            <button
              onClick={() => {
                setVoiceFilter({ persona_id: c.persona_id, name: c.name })
                setTab('voice')
              }}
              title="在音色页只看这个人格的模型"
              style={{
                marginLeft: 6, fontSize: 10, padding: '1px 7px', borderRadius: 99,
                border: 'none', cursor: 'pointer',
                background: 'rgba(90,167,255,.12)', color: 'var(--accent)',
              }}>
              音色 · {voiceByPersona[c.persona_id].state}
            </button>
          )}
        </div>
        <div style={{ fontSize: 11, color: 'var(--dim)', marginTop: 2, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
          <code>{c.persona_id}</code>{c.base_tone && <> · {c.base_tone}</>}{c.description && <> · {c.description}</>}
        </div>
      </div>
      {isAdmin ? (
        <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexShrink: 0 }}>
          <button className="btn" style={{ fontSize: 11, padding: '4px 10px' }} onClick={() => openEdit(c)}>修改</button>
          <button className="btn danger" style={{ fontSize: 11, padding: '4px 10px' }} onClick={() => handleDelete(c)}>删除</button>
        </div>
      ) : (
        <span style={{ fontSize: 11, color: 'var(--dim)', flexShrink: 0 }}>只读</span>
      )}
    </div>
  )

  const currentTeam = openTeam ? ipGroups.find(g => g.team_id === openTeam) : null

  // ===== 主内容区（抽成变量，避免多层嵌套三元在 JSX 容器里的解析歧义） =====

  // IP 集 · 第一级：team 卡片网格
  const ipGrid = (
    <>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 14 }}>
        <span style={{ fontSize: 12, color: 'var(--dim)' }}>IP 长期归属 · 一人一格 · 团队共享记忆</span>
        {isAdmin && (
          <button className="btn primary" style={{ fontSize: 12 }} onClick={() => setShowNewTeam(true)}>＋ 新建 IP</button>
        )}
      </div>
      {ipGroups.length === 0 ? (
        <div style={{ textAlign: 'center', color: 'var(--dim)', padding: 40 }}>
          还没有 IP 集{isAdmin && '——点右上角「新建 IP」开始'}
        </div>
      ) : (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(280px, 1fr))', gap: 14 }}>
          {ipGroups.map(g => {
            const canOpen = isAdmin && g.members.length > 0
            return (
              <div
                key={g.team_id}
                className="card"
                style={{ cursor: canOpen ? 'pointer' : 'default', opacity: canOpen || isAdmin ? 1 : 0.85 }}
                onClick={() => canOpen && setOpenTeam(g.team_id)}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 8 }}>
                  <div style={{
                    width: 40, height: 40, borderRadius: 10, flexShrink: 0,
                    background: 'var(--accent-soft)', color: 'var(--accent)',
                    display: 'flex', alignItems: 'center', justifyContent: 'center', fontWeight: 600, fontSize: 16,
                  }}>{initialOf(g.team_id)}</div>
                  <div style={{ fontWeight: 600, fontSize: 15 }}>{g.team_id}</div>
                  <span style={{ marginLeft: 'auto', fontSize: 11, color: 'var(--dim)' }}>{g.size} 人格</span>
                </div>
                {g.members.length > 0 ? (
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                    {g.members.map(m => (
                      <span key={m.persona_id} style={{
                        display: 'inline-flex', alignItems: 'center', gap: 4,
                        background: 'var(--bg-2)', borderRadius: 99, padding: '2px 8px', fontSize: 11,
                      }}>
                        <span style={{ width: 8, height: 8, borderRadius: '50%', background: pcolor(m.persona_id) }} />
                        {m.name}
                      </span>
                    ))}
                  </div>
                ) : (
                  <div style={{ fontSize: 11, color: 'var(--dim)' }}>
                    {isAdmin ? '空集' : '登录管理员账号可查看成员'}
                  </div>
                )}
              </div>
            )
          })}
        </div>
      )}
    </>
  )

  // IP 集 · 第二级：该 team 的人格列表
  const ipDetail = (
    <>
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 14 }}>
        <button className="btn" style={{ fontSize: 12 }} onClick={() => setOpenTeam(null)}>← 返回 IP 集</button>
        <span style={{ fontWeight: 600, fontSize: 15 }}>{currentTeam?.team_id}</span>
        {isAdmin && (
          <div style={{ marginLeft: 'auto', display: 'flex', gap: 6 }}>
            {/* N1：三步向导（人设 → 形象 → 声音），可中断续填 */}
            <button className="btn" style={{ fontSize: 12 }} onClick={() => navigate('/persona-wizard')}>
              ✦ 创建向导
            </button>
            <button className="btn primary" style={{ fontSize: 12 }} onClick={openNew}>＋ 新建人格</button>
          </div>
        )}
      </div>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        {currentTeam?.members.map(c => <PersonaRow key={c.persona_id} c={c} />)}
        {currentTeam?.members.length === 0 && (
          <div style={{ textAlign: 'center', color: 'var(--dim)', padding: 40 }}>该 IP 集还没有人格</div>
        )}
      </div>
    </>
  )

  // 虚拟群组 tab
  const groupPanel = (
    <>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 14 }}>
        <span style={{ fontSize: 12, color: 'var(--dim)' }}>临时会话圈 · 跨 IP 组合 · 一人可多组</span>
        {isAdmin && (
          <button className="btn primary" style={{ fontSize: 12 }} onClick={() => setShowNewGroup(true)}>＋ 新建群组</button>
        )}
      </div>
      {Object.keys(groupSizes).length === 0 ? (
        <div style={{ textAlign: 'center', color: 'var(--dim)', padding: 40 }}>
          还没有虚拟群组{isAdmin && '——点右上角「新建群组」开始'}
        </div>
      ) : (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(280px, 1fr))', gap: 14 }}>
          {Object.keys(groupSizes).sort().map(gid => {
            const grp = groups[gid]  // admin 才有完整对象
            const size = groupSizes[gid]
            const gname = grp ? grp.name : gid
            return (
              <div key={gid} className="card">
                <div style={{ display: 'flex', alignItems: 'center', marginBottom: 8 }}>
                  <div style={{ fontWeight: 600, fontSize: 14 }}>{gname}</div>
                  <span style={{ marginLeft: 'auto', fontSize: 11, color: 'var(--dim)' }}>{size} 人</span>
                </div>
                {grp ? (
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4, marginBottom: 12 }}>
                    {grp.members.map(m => (
                      <span key={m} style={{
                        display: 'inline-flex', alignItems: 'center', gap: 4,
                        background: 'var(--bg-2)', borderRadius: 99, padding: '2px 8px', fontSize: 11,
                      }}>
                        <span style={{ width: 8, height: 8, borderRadius: '50%', background: pcolor(m) }} />
                        {m}
                      </span>
                    ))}
                    {grp.members.length === 0 && <span style={{ fontSize: 11, color: 'var(--dim)' }}>空组</span>}
                  </div>
                ) : (
                  <div style={{ fontSize: 11, color: 'var(--dim)', marginBottom: 12 }}>
                    登录管理员账号可查看成员
                  </div>
                )}
                <div style={{ display: 'flex', gap: 6 }}>
                  <button className="btn primary" style={{ fontSize: 11, flex: 1 }} onClick={() => navigate('/group')}>进入聊天</button>
                  {isAdmin && grp && (
                    <button className="btn" style={{ fontSize: 11 }} onClick={() => setManageGid(gid)}>管理成员</button>
                  )}
                </div>
              </div>
            )
          })}
        </div>
      )}
    </>
  )

  // 选择当前主内容
  let mainContent: React.ReactNode
  if (tab === 'voice') {
    // 音色工厂自带 page-header 与滚动布局，直接整页顶掉，不再套一层 padding
    mainContent = (
      <VoiceModelPage
        key={voiceFilter ? voiceFilter.persona_id : 'voice'}
        embedded
        initialPersonaFilter={voiceFilter}
      />
    )
  } else if (loading) {
    mainContent = <div style={{ textAlign: 'center', color: 'var(--dim)', padding: 40 }}>加载中…</div>
  } else if (tab === 'ip') {
    mainContent = openTeam === null ? ipGrid : ipDetail
  } else {
    mainContent = groupPanel
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', height: '100%' }}>
      <div className="page-header">
        <h2>飞升 · 管理台</h2>
        <span className="sub">内外合一的数字人管理台</span>
        <span className="badge" style={{ marginLeft: 'auto' }}>{role}</span>
      </div>

      {mock && (
        <div style={{
          margin: '12px 18px 0', padding: '10px 14px', borderRadius: 8,
          background: 'rgba(255,180,84,.08)', border: '1px solid rgba(255,180,84,.3)',
          fontSize: 12, color: 'var(--warn)',
        }}>
          访客演示模式：只展示 IP 集 / 群组卡片，新建/编辑/删除需后端在线 + 管理员账号。
        </div>
      )}

      {/* 这一页是『管理台』，不是『造人入口』。不写这句话，新人会在这里找"怎么飞升"。 */}
      {!mock && (
        <div style={{
          margin: '12px 18px 0', padding: '9px 14px', borderRadius: 8,
          background: 'rgba(90,167,255,.07)', border: '1px solid rgba(90,167,255,.25)',
          fontSize: 12, color: 'var(--fg-1)',
        }}>
          这里管理<strong>已经飞升</strong>的角色（IP 集 / 团队 / 音色 / 下台）。
          想让新角色飞升？
          <a href="/persona-wizard" style={{ color: 'var(--accent)', marginLeft: 6 }}>
            走「造人」向导 → 人设 · 形象 · 声音 · 完成飞升
          </a>
        </div>
      )}

      {/* 三 tab 切换 */}
      <div style={{ display: 'flex', gap: 0, padding: '12px 20px 0', borderBottom: '1px solid var(--border)' }}>
        {([['ip', 'IP 集'], ['group', '虚拟群组'], ['voice', '音色']] as const).map(([k, label]) => (
          <button
            type="button"
            key={k}
            role="tab"
            aria-selected={tab === k}
            onClick={() => { setTab(k); setOpenTeam(null) }}
            style={{
              padding: '8px 18px', fontSize: 13, fontFamily: 'inherit',
              cursor: 'pointer', marginBottom: -1, background: 'none',
              fontWeight: tab === k ? 600 : 400,
              color: tab === k ? 'var(--accent)' : 'var(--dim)',
              border: 0,
              borderBottom: `2px solid ${tab === k ? 'var(--accent)' : 'transparent'}`,
            }}
          >{label}</button>
        ))}
      </div>

      {tab === 'voice' ? (
        <div style={{ flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column' }}>
          {mainContent}
        </div>
      ) : (
        <div style={{ flex: 1, overflowY: 'auto', padding: 20 }}>
          {mainContent}
        </div>
      )}

      {/* 新建 IP 弹窗 */}
      {showNewTeam && (
        <div className="modal-mask" onClick={() => setShowNewTeam(false)}>
          <div className="modal" onClick={e => e.stopPropagation()} style={{ width: 380 }}>
            <h3>新建 IP 集</h3>
            <div className="fld"><label>IP id（字母数字_-）</label>
              <input className="input" value={newTeamId} onChange={e => setNewTeamId(e.target.value)} placeholder="如 cyberpunk" />
            </div>
            <div style={{ fontSize: 12, color: 'var(--dim)', margin: '8px 0 14px' }}>
              建的是空 IP 集（team），建好后进入它再新建/归入人格。
            </div>
            <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end' }}>
              <button className="btn" onClick={() => setShowNewTeam(false)}>取消</button>
              <button className="btn primary" onClick={handleCreateTeam}>建 IP</button>
            </div>
          </div>
        </div>
      )}

      {/* 新建群组弹窗 */}
      {showNewGroup && (
        <div className="modal-mask" onClick={() => setShowNewGroup(false)}>
          <div className="modal" onClick={e => e.stopPropagation()} style={{ width: 380 }}>
            <h3>新建虚拟群组</h3>
            <div className="fld"><label>群组 id（字母数字_-）</label>
              <input className="input" value={newGid} onChange={e => setNewGid(e.target.value)} placeholder="如 tea-party" />
            </div>
            <div className="fld"><label>展示名（可空）</label>
              <input className="input" value={newGName} onChange={e => setNewGName(e.target.value)} placeholder="如 跨界茶话会" />
            </div>
            <div style={{ fontSize: 12, color: 'var(--dim)', margin: '8px 0 14px' }}>
              建好后点「管理成员」拉入人格，再「进入聊天」。
            </div>
            <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end' }}>
              <button className="btn" onClick={() => setShowNewGroup(false)}>取消</button>
              <button className="btn primary" onClick={handleCreateGroup}>建群组</button>
            </div>
          </div>
        </div>
      )}

      {/* 群组成员管理弹窗 */}
      {manageGid !== null && groups[manageGid] && (
        <div className="modal-mask" onClick={() => setManageGid(null)}>
          <div className="modal" onClick={e => e.stopPropagation()} style={{ width: 420 }}>
            <h3>管理成员 · {groups[manageGid].name}</h3>
            <div style={{ fontSize: 12, color: 'var(--dim)', marginBottom: 8 }}>当前成员（{groups[manageGid].members.length}）</div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 6, marginBottom: 14, maxHeight: 200, overflowY: 'auto' }}>
              {groups[manageGid].members.map(m => (
                <div key={m} style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '6px 10px', background: 'var(--bg-2)', borderRadius: 8 }}>
                  <span style={{ width: 10, height: 10, borderRadius: '50%', background: pcolor(m) }} />
                  <span style={{ fontSize: 13, flex: 1 }}>{m}</span>
                  <button className="btn danger" style={{ fontSize: 11, padding: '2px 8px' }} onClick={() => handleLeave(manageGid, m)}>移出</button>
                </div>
              ))}
              {groups[manageGid].members.length === 0 && <div style={{ fontSize: 12, color: 'var(--dim)' }}>空组，先拉人</div>}
            </div>
            <div className="fld"><label>拉入人格</label>
              <select className="select" value="" onChange={e => e.target.value && handleJoin(manageGid, e.target.value)}>
                <option value="">选择要拉入的人格…</option>
                {allPersonaIds.filter(p => !groups[manageGid].members.includes(p)).map(p => (
                  <option key={p} value={p}>{p}</option>
                ))}
              </select>
            </div>
            <div style={{ display: 'flex', gap: 8, justifyContent: 'space-between', marginTop: 14 }}>
              <button className="btn danger" onClick={() => handleDeleteGroup(manageGid)}>删除群组</button>
              <button className="btn" onClick={() => setManageGid(null)}>关闭</button>
            </div>
          </div>
        </div>
      )}

      {/* 人格编辑/新建弹窗 */}
      {editId !== null && (
        <div className="modal-mask" onClick={() => setEditId(null)}>
          <div className="modal" onClick={e => e.stopPropagation()} style={{ width: 640, maxHeight: '90vh', overflowY: 'auto' }}>
            <h3>{editId === '' ? '新建人格' : `修改 · ${editId}`}</h3>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 14, fontSize: 13 }}>
              <div>
                <div style={{ fontWeight: 600, marginBottom: 6 }}>1. 身份卡 identity</div>
                <div className="fld"><label>名字</label><input className="input" value={eData.identity?.name || ''} onChange={e => setEData(d => ({ ...d, identity: { ...d.identity, name: e.target.value } }))} /></div>
                <div className="fld"><label>自我描述（我是谁）</label><textarea className="textarea" rows={3} value={eData.identity?.self_description || ''} onChange={e => setEData(d => ({ ...d, identity: { ...d.identity, self_description: e.target.value } }))} /></div>
                <div className="fld"><label>来历</label><input className="input" value={eData.identity?.origin || ''} onChange={e => setEData(d => ({ ...d, identity: { ...d.identity, origin: e.target.value } }))} /></div>
              </div>
              <div>
                <div style={{ fontWeight: 600, marginBottom: 6 }}>2. 说话风格 voice</div>
                <div className="fld"><label>语气基线</label><input className="input" value={eData.voice?.base_tone || ''} onChange={e => setEData(d => ({ ...d, voice: { ...d.voice, base_tone: e.target.value } }))} /></div>
                <div className="fld"><label>口头禅（逗号分隔）</label><input className="input" value={eTics.join(', ')} onChange={e => setETics(e.target.value.split(/[,，]/).map(x => x.trim()).filter(Boolean))} /></div>
                <div className="fld"><label>禁用语（逗号分隔）</label><input className="input" value={eBans.join(', ')} onChange={e => setEBans(e.target.value.split(/[,，]/).map(x => x.trim()).filter(Boolean))} /></div>
              </div>
              <div>
                <div style={{ fontWeight: 600, marginBottom: 6 }}>3. 价值观 values（每行一条）</div>
                <textarea className="textarea" rows={3} value={eValues.join('\n')} onChange={e => setEValues(e.target.value.split('\n').map(x => x.trim()).filter(Boolean))} />
              </div>
              <div>
                <div style={{ fontWeight: 600, marginBottom: 6 }}>4. 边界 boundaries</div>
                <div className="fld"><label>被问是否是 AI 时的回答</label><textarea className="textarea" rows={2} value={eData.boundaries?.refuse_when_asked_if_ai || ''} onChange={e => setEData(d => ({ ...d, boundaries: { ...d.boundaries, refuse_when_asked_if_ai: e.target.value } }))} /></div>
                <div className="fld"><label>敏感话题（逗号分隔）</label><input className="input" value={eSens.join(', ')} onChange={e => setESens(e.target.value.split(/[,，]/).map(x => x.trim()).filter(Boolean))} /></div>
              </div>
              <div>
                <div style={{ fontWeight: 600, marginBottom: 6 }}>5. 核心记忆（喂事实，进记忆库）</div>
                <div style={{ display: 'flex', gap: 8, marginBottom: 8 }}>
                  <input className="input" placeholder="主体" value={factSub} onChange={e => setFactSub(e.target.value)} />
                  <input className="input" placeholder="谓语" value={factPred} onChange={e => setFactPred(e.target.value)} />
                  <input className="input" placeholder="宾语" value={factObj} onChange={e => setFactObj(e.target.value)} />
                </div>
                <div style={{ display: 'flex', alignItems: 'center', gap: 16 }}>
                  <label style={{ fontSize: 12, color: 'var(--fg-2)', display: 'flex', alignItems: 'center', gap: 4 }}>
                    <input type="checkbox" checked={factShare} onChange={e => setFactShare(e.target.checked)} /> 可公开
                  </label>
                  <button className="btn primary" onClick={handleWriteFact}>＋ 喂入记忆</button>
                </div>
              </div>

              <div>
                <div style={{ fontWeight: 600, marginBottom: 6 }}>6. 自我叙事 self-narrative（L3）</div>
                <div className="fld">
                  <textarea className="textarea" rows={4} placeholder="我是溟月。我由对话和记忆塑造…"
                    value={narrative} onChange={e => setNarrative(e.target.value)} />
                </div>
                <button className="btn primary" onClick={handleWriteNarrative}>写入自我叙事</button>
              </div>

              <div>
                <div style={{ fontWeight: 600, marginBottom: 6 }}>A. 外观（2D 形象配色）</div>
                <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap' }}>
                  {([['hair', '发色'], ['eye', '瞳色'], ['cloth', '服装'], ['skin', '肤色']] as const).map(([k, label]) => (
                    <label key={k} style={{ fontSize: 12, color: 'var(--fg-2)', display: 'flex', alignItems: 'center', gap: 6 }}>
                      {label}
                      <input type="color" value={eApp[k] || (k === 'hair' ? '#7a5aa8' : k === 'eye' ? '#4f86d6' : k === 'cloth' ? '#8fd3f4' : '#ffe2d1')}
                        onChange={e => setEApp(a => ({ ...a, [k]: e.target.value }))} style={{ width: 40, height: 26 }} />
                      <button className="btn" style={{ padding: '2px 6px', fontSize: 11 }}
                        onClick={() => setEApp(a => { const n = { ...a }; delete n[k]; return n })}>清</button>
                    </label>
                  ))}
                </div>
                <div style={{ marginTop: 10, padding: 10, borderRadius: 8, border: '1px solid var(--line)' }}>
                  <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                    <span style={{ fontSize: 12, color: 'var(--fg-2)', flex: 'none' }}>立绘</span>
                    <label className="btn" style={{ padding: '2px 8px', fontSize: 12, cursor: !editId || artBusy ? 'not-allowed' : 'pointer', opacity: !editId ? 0.5 : 1 }}>
                      {artBusy ? '上传中…' : (eApp.art ? '替换图片' : '选择图片上传')}
                      <input type="file" accept="image/png,image/jpeg,image/webp,image/gif"
                        style={{ display: 'none' }} disabled={artBusy || !editId}
                        onChange={e => {
                          const f = e.target.files?.[0]
                          if (f) handleUploadArt(f)
                          e.currentTarget.value = ''
                        }} />
                    </label>
                    {!editId && <span style={{ fontSize: 11, color: 'var(--dim)' }}>新人格先保存，再上传立绘</span>}
                    {eApp.art && (
                      <button className="btn" style={{ padding: '2px 6px', fontSize: 11 }} onClick={handleDeleteArt}>
                        删除立绘
                      </button>
                    )}
                  </div>

                  {eApp.art ? (
                    <>
                      <div style={{ display: 'flex', gap: 10, marginTop: 8 }}>
                        <div style={{ width: 116, height: 116, flex: 'none', overflow: 'hidden',
                          borderRadius: 6, border: '1px solid var(--line)',
                          background: eApp.art_bg || 'rgba(0,0,0,.25)' }}>
                          <img src={personaArtUrl(eApp.art)} alt="立绘预览"
                            style={{
                              width: '100%', height: '100%', objectFit: 'contain',
                              transformOrigin: 'center',
                              transform: `translate(${(parseFloat(eApp.art_x || '0') || 0) * 50}%, ${(parseFloat(eApp.art_y || '0') || 0) * 50}%)`
                                + ` scale(${parseFloat(eApp.art_scale || '1') || 1})`
                                + ` scaleX(${(eApp.art_flip || '').includes('x') ? -1 : 1})`
                                + ` scaleY(${(eApp.art_flip || '').includes('y') ? -1 : 1})`,
                            }} />
                        </div>
                        <div style={{ flex: 1, display: 'flex', flexDirection: 'column', gap: 6 }}>
                          {([['art_scale', '缩放', 0.5, 2, 0.05, '1'],
                             ['art_x', '水平', -0.5, 0.5, 0.05, '0'],
                             ['art_y', '垂直', -0.5, 0.5, 0.05, '0']] as const).map(([k, label, min, max, step, def]) => (
                            <label key={k} style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12, color: 'var(--fg-2)' }}>
                              <span style={{ width: 30, flex: 'none' }}>{label}</span>
                              <input type="range" min={min} max={max} step={step}
                                value={eApp[k] || def}
                                onChange={e => setEApp(a => ({ ...a, [k]: e.target.value }))}
                                style={{ flex: 1 }} />
                              <span style={{ width: 40, textAlign: 'right', fontVariantNumeric: 'tabular-nums' }}>
                                {eApp[k] || def}
                              </span>
                            </label>
                          ))}
                          <div style={{ display: 'flex', gap: 14, alignItems: 'center', flexWrap: 'wrap', fontSize: 12, color: 'var(--fg-2)' }}>
                            <label style={{ display: 'flex', gap: 4, alignItems: 'center' }}>
                              <input type="checkbox" checked={(eApp.art_flip || '').includes('x')}
                                onChange={e => setFlip('x', e.target.checked)} /> 水平翻转
                            </label>
                            <label style={{ display: 'flex', gap: 4, alignItems: 'center' }}>
                              <input type="checkbox" checked={(eApp.art_flip || '').includes('y')}
                                onChange={e => setFlip('y', e.target.checked)} /> 垂直翻转
                            </label>
                            <label style={{ display: 'flex', gap: 4, alignItems: 'center' }}>
                              留白底色
                              <input type="color" value={eApp.art_bg || '#101014'}
                                onChange={e => setEApp(a => ({ ...a, art_bg: e.target.value }))}
                                style={{ width: 34, height: 24 }} />
                              {eApp.art_bg && (
                                <button className="btn" style={{ padding: '0 4px', fontSize: 10 }}
                                  onClick={() => setEApp(a => { const n = { ...a }; delete n.art_bg; return n })}>清</button>
                              )}
                            </label>
                          </div>
                        </div>
                      </div>
                      <div style={{ fontSize: 11, color: 'var(--dim)', marginTop: 6 }}>
                        缩放 1 = 刚好铺满画布；数值越小留白越多，留白处用底色（不设则用 2D 页渐变）。
                        调整后需点「保存」写入档案。
                      </div>
                    </>
                  ) : (
                    <div style={{ fontSize: 11, color: 'var(--dim)', marginTop: 6 }}>
                      支持 PNG / JPEG / WebP / GIF（≤8MB，按文件内容校验）。
                      不传则 2D 页自动找 public/models/personas/&lt;人格id&gt;.jpg。
                    </div>
                  )}

                  <div style={{ display: 'flex', gap: 8, marginTop: 8, alignItems: 'center' }}>
                    <span style={{ fontSize: 11, color: 'var(--dim)', flex: 'none' }}>或手填路径</span>
                    <input className="input" style={{ flex: 1 }} value={eApp.art || ''}
                      placeholder="/models/personas/<persona-id>.jpg（留空=退回色块人形）"
                      onChange={e => setEApp(a => ({ ...a, art: e.target.value.trim() }))} />
                  </div>
                </div>
                <div style={{ fontSize: 11, color: 'var(--dim)', marginTop: 4 }}>
                  明暗面由前端按基色现算；留空则 2D 页按人格 id 稳定派生一套配色。
                  立绘只影响 2D 页，直播间固定 Live2D 不受影响。
                </div>
              </div>

              <div>
                <div style={{ fontWeight: 600, marginBottom: 6 }}>A2. 参考音（TTS 音色）</div>
                <div style={{ padding: 10, borderRadius: 8, border: '1px solid var(--line)' }}>
                  <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                    <label className="btn" style={{ padding: '2px 8px', fontSize: 12,
                      cursor: !editId || vRefBusy ? 'not-allowed' : 'pointer', opacity: !editId ? 0.5 : 1 }}>
                      {vRefBusy ? '上传中…' : (vRefInfo?.has_wav ? '替换参考音' : '上传参考音（wav）')}
                      <input type="file" accept=".wav,audio/wav,audio/x-wav"
                        style={{ display: 'none' }} disabled={vRefBusy || !editId}
                        onChange={e => {
                          const f = e.target.files?.[0]
                          if (f) handleUploadVoiceRef(f)
                          e.currentTarget.value = ''
                        }} />
                    </label>
                    {!editId && <span style={{ fontSize: 11, color: 'var(--dim)' }}>新人格先保存，再上传参考音</span>}
                    {vRefInfo?.has_wav && (
                      <span style={{ fontSize: 11, color: 'var(--fg-2)' }}>
                        {(vRefInfo.duration_ms / 1000).toFixed(1)}s · {vRefInfo.has_transcript
                          ? '零样本（有逐字稿）' : '跨语种（无逐字稿）'}
                      </span>
                    )}
                    {vRefInfo?.has_wav && (
                      <button className="btn" style={{ padding: '2px 6px', fontSize: 11 }}
                        onClick={handleDeleteVoiceRef}>
                        删除参考音
                      </button>
                    )}
                  </div>

                  {vRefInfo?.has_wav ? (
                    <>
                      <div style={{ display: 'flex', gap: 6, marginTop: 8, flexWrap: 'wrap' }}>
                        <button className="btn" disabled={vSampleBusy}
                          onClick={() => handlePreviewVoice(true)}>试听该人格</button>
                        <button className="btn" disabled={vSampleBusy}
                          onClick={() => handlePreviewVoice(false)}>对比缺省音色</button>
                        <button className="btn" onClick={handleStopVoice}>停止</button>
                      </div>
                      <div style={{ marginTop: 8 }}>
                        <div style={{ fontSize: 11, color: 'var(--fg-2)', marginBottom: 4 }}>
                          逐字稿（可选）——与录音逐字对应时音色最像；留空则只借音色（外语原声适用）
                        </div>
                        <textarea className="input" rows={2} value={vTranscript}
                          style={{ width: '100%', resize: 'vertical' }}
                          placeholder="例：欢迎来到我的直播间，今天也一起玩吧。"
                          onChange={e => setVTranscript(e.target.value)} />
                        <button className="btn" style={{ marginTop: 4, padding: '2px 8px', fontSize: 11 }}
                          onClick={handleSaveTranscript}>保存逐字稿</button>
                      </div>
                    </>
                  ) : (
                    <div style={{ fontSize: 11, color: 'var(--dim)', marginTop: 6 }}>
                      没有参考音 → 该人格会静默用缺省全局音色说话。建议 3~10 秒单人干声（无背景音乐）。
                    </div>
                  )}
                  {vMissing.length > 0 && (
                    <div style={{ fontSize: 11, color: '#d19a2a', marginTop: 6, lineHeight: 1.5 }}>
                      缺参考音的人格（{vMissing.length}）：{vMissing.join('、')}
                    </div>
                  )}
                </div>
              </div>

              <div>
                <div style={{ fontWeight: 600, marginBottom: 6 }}>T. 团队归属（IP 集）</div>
                <div style={{ display: 'flex', gap: 8 }}>
                  <select className="select" style={{ flex: 1 }} value={eTeam} onChange={e => setETeam(e.target.value)}>
                    <option value="_default">（未分组）</option>
                    {ipGroups.map(g => <option key={g.team_id} value={g.team_id}>{g.team_id}（{g.size}人）</option>)}
                  </select>
                  <button className="btn primary" onClick={handleAssignTeam}>归属</button>
                </div>
                <div style={{ fontSize: 11, color: 'var(--dim)', marginTop: 4 }}>
                  需先保存人格再归属；一个人格只属于一个团队（换队会自动移出旧队）。
                </div>
              </div>

              {isAdmin && editId !== '' && (
                <div>
                  <div style={{ fontWeight: 600, marginBottom: 6 }}>S. 快照 / 回退（容灾）</div>
                  <div style={{ padding: 10, borderRadius: 8, border: '1px solid var(--line)' }}>
                    <div style={{ display: 'flex', gap: 8 }}>
                      <input className="input" style={{ flex: 1 }} value={snapNote}
                        placeholder="备注（如：改 prompt 前打锚）"
                        onChange={e => setSnapNote(e.target.value)} />
                      <button className="btn primary" disabled={snapBusy} onClick={handleCreateSnapshot}>
                        {snapBusy ? '处理中…' : '打锚点'}
                      </button>
                    </div>
                    {snaps.length === 0 ? (
                      <div style={{ fontSize: 11, color: 'var(--dim)', marginTop: 6 }}>
                        还没有快照。改人格 / 升 prompt / 开自主循环前建议先打一发。
                      </div>
                    ) : (
                      <div style={{ marginTop: 6, maxHeight: 150, overflowY: 'auto' }}>
                        {snaps.map((s, i) => (
                          <div key={s.snapshot_id} style={{
                            display: 'flex', alignItems: 'center', gap: 8, fontSize: 12, padding: '4px 0',
                            borderTop: i === 0 ? 'none' : '1px dashed var(--line)',
                          }}>
                            <span style={{ fontFamily: 'monospace' }}>{s.snapshot_id}</span>
                            <span style={{ color: 'var(--dim)' }}>
                              {new Date(s.created_at).toLocaleString()}
                              {s.rows ? ` · ${s.rows.episodic}/${s.rows.semantic} 行` : ''}
                              {s.note ? ` · ${s.note}` : ''}
                            </span>
                            <button className="btn" style={{ marginLeft: 'auto', padding: '1px 8px', fontSize: 11 }}
                              disabled={snapBusy} onClick={() => handleRollback(s)}>回退</button>
                          </div>
                        ))}
                      </div>
                    )}
                    <div style={{ fontSize: 11, color: 'var(--dim)', marginTop: 6 }}>
                      回退是整份（人格+记忆一起退回），不做细粒度；快照永不删除，可反复回退。
                    </div>
                  </div>
                </div>
              )}

              <div style={{ fontSize: 12, color: 'var(--dim)' }}>
                安全不变量自动勾选：不许声称自己是真人；公开段必须承认是 AI。
              </div>
              <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end' }}>
                <button className="btn" onClick={() => setEditId(null)}>取消</button>
                <button className="btn primary" onClick={handleSave} disabled={saving}>
                  {saving ? '保存中…' : '保存'}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
