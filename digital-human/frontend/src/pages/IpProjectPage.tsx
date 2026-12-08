// IP 项目集（IP 工厂）
// 一台 IP = 一个 project，底下挂若干角色；每个角色三件事：
//   内在（人格六段草稿）→ 校验 → 外在（关联音色模型 / 立绘）
// 全过之后 admin 一键「灌库」：写全局 persona.yaml + 事实 + 团队经历 + 挂团队。
// 后端 12 个接口一直存在但前端零入口，这个页面就是补上它。
// RBAC：guest 一律 403（页面直接显示锁）；user 只能管自己的、不能灌库；admin 全量。

import { useCallback, useEffect, useState } from 'react'
import { showToast } from '../components/Toast'
import {
  whoami, isMockMode,
  createIpProject, listIpProjects, getIpProject, addIpCharacter,
  saveIpDraft, linkIpVoice, linkIpAppearance,
  validateIpProject, applyIpProject, archiveIpProject, deleteIpProject,
  ipProjectAudit, voiceModelList,
  type IpProject, type IpCharacter, type IpAuditRow, type VoiceModelBrief,
} from '../api'

const STATE_META: Record<string, { label: string; color: string }> = {
  draft: { label: '草稿', color: 'var(--dim)' },
  building: { label: '构建中', color: 'var(--warn)' },
  ready: { label: '待灌库', color: 'var(--accent)' },
  applied: { label: '已灌库', color: 'var(--ok)' },
  archived: { label: '已归档', color: 'var(--dim)' },
}

const CHAR_STATE_META: Record<string, { label: string; color: string }> = {
  empty: { label: '空壳', color: 'var(--dim)' },
  drafted: { label: '已补草稿', color: 'var(--warn)' },
  validated: { label: '校验通过', color: 'var(--accent)' },
  seeded: { label: '已灌库', color: 'var(--ok)' },
}

interface DraftForm {
  name: string
  self_description: string
  origin: string
  base_tone: string
  sentence_length: string
  verbal_tics: string
  forbidden_phrases: string
  values: string
  refuse_when_asked_if_ai: string
  sensitive_topics: string
  facts: string
  // profiles.private / profiles.public：镜头内外的自我披露度（灌库校验必填）
  prOpenness: string
  prDisclosure: string
  prAsk: boolean
  puOpenness: string
  puDisclosure: string
  puAsk: boolean
}

const EMPTY_FORM: DraftForm = {
  name: '', self_description: '', origin: '',
  base_tone: '', sentence_length: '中等', verbal_tics: '', forbidden_phrases: '',
  values: '', refuse_when_asked_if_ai: '', sensitive_topics: '', facts: '',
  prOpenness: '0.5', prDisclosure: 'medium', prAsk: false,
  puOpenness: '0.3', puDisclosure: 'low', puAsk: false,
}

// 逗号/顿号/换行都当分隔符：中文输入法下用户不会只敲英文逗号
function splitList(s: string): string[] {
  return s.split(/[,，、\n]/).map(x => x.trim()).filter(Boolean)
}

export default function IpProjectPage() {
  const mock = isMockMode()
  const [role, setRole] = useState('guest')
  const [roleLoaded, setRoleLoaded] = useState(false)
  const [busy, setBusy] = useState(false)

  const [projects, setProjects] = useState<IpProject[]>([])
  const [showNew, setShowNew] = useState(false)
  const [npName, setNpName] = useState('')
  const [npSlug, setNpSlug] = useState('')
  const [npDesc, setNpDesc] = useState('')
  const [npTeam, setNpTeam] = useState('')

  // 钻取：当前打开的 IP 集
  const [detail, setDetail] = useState<{ project: IpProject; characters: IpCharacter[] } | null>(null)

  // 加角色
  const [showAdd, setShowAdd] = useState(false)
  const [acPid, setAcPid] = useState('')
  const [acName, setAcName] = useState('')
  const [acDesc, setAcDesc] = useState('')

  // 草稿编辑器：一次只开一个角色
  const [editChar, setEditChar] = useState<string | null>(null)
  const [form, setForm] = useState<DraftForm>(EMPTY_FORM)

  // 外在维度：每角色各自的下拉/输入暂存值
  const [voicePick, setVoicePick] = useState<Record<string, string>>({})
  const [portraitPick, setPortraitPick] = useState<Record<string, string>>({})
  const [models, setModels] = useState<VoiceModelBrief[]>([])

  // 校验结果 / 审计
  const [validation, setValidation] = useState<{ ok: boolean; results: any[]; state?: string } | null>(null)
  const [audit, setAudit] = useState<IpAuditRow[] | null>(null)

  const isAdmin = role === 'admin'

  const loadProjects = useCallback(async () => {
    try {
      const r = await listIpProjects()
      setProjects(r.projects || [])
    } catch (e: any) { showToast('加载失败：' + (e.message || e), true) }
  }, [])

  useEffect(() => {
    whoami().then(w => { setRole(w.role); setRoleLoaded(true) }).catch(() => { setRole('guest'); setRoleLoaded(true) })
  }, [])

  useEffect(() => {
    if (!roleLoaded || role === 'guest' || mock) return
    loadProjects()
    // 音色下拉：只要能试听/已发布的（后端也只允许这两种关联）
    voiceModelList()
      .then(r => setModels((r.models || []).filter(m => m.state === 'ready' || m.state === 'published')))
      .catch(() => { /* 无音色模型时不影响页面 */ })
  }, [roleLoaded, role, mock, loadProjects])

  const openProject = async (id: string) => {
    setBusy(true); setValidation(null); setAudit(null); setEditChar(null)
    try {
      const d = await getIpProject(id)
      setDetail({ project: d.project, characters: d.characters || [] })
      // 把已关联的值回填到暂存控件，避免下拉显示为空
      const vp: Record<string, string> = {}
      const pp: Record<string, string> = {}
      ;(d.characters || []).forEach(c => {
        if (c.voice_model_id) vp[c.char_id] = c.voice_model_id
        if (c.portrait_path) pp[c.char_id] = c.portrait_path
      })
      setVoicePick(vp); setPortraitPick(pp)
    } catch (e: any) { showToast('打开失败：' + (e.message || e), true) }
    finally { setBusy(false) }
  }

  const handleCreate = async () => {
    const name = npName.trim(); const slug = npSlug.trim()
    if (!name || !slug) { showToast('名称和 slug 必填', true); return }
    if (!/^[a-z0-9_-]{2,32}$/.test(slug)) { showToast('slug 只能用小写字母/数字/_-（2~32 位）', true); return }
    setBusy(true)
    try {
      const r = await createIpProject({ name, slug, description: npDesc.trim(), team_name: npTeam.trim() })
      showToast('✓ 已创建 ' + r.project.project_id)
      setShowNew(false); setNpName(''); setNpSlug(''); setNpDesc(''); setNpTeam('')
      await loadProjects()
      openProject(r.project.project_id)
    } catch (e: any) { showToast('创建失败：' + (e.message || e), true) }
    finally { setBusy(false) }
  }

  const afterCharChange = (c: IpCharacter) => {
    setDetail(d => d ? { ...d, characters: d.characters.map(x => x.char_id === c.char_id ? c : x) } : d)
  }

  const handleAddChar = async () => {
    if (!detail) return
    const pid = acPid.trim(); const name = acName.trim()
    if (!pid || !name) { showToast('persona_id 和角色名必填', true); return }
    setBusy(true)
    try {
      const r = await addIpCharacter(detail.project.project_id, { persona_id: pid, name, role_desc: acDesc.trim() })
      setDetail(d => d ? { ...d, characters: [...d.characters, r.character], project: { ...d.project, state: r.project_state as IpProject['state'] } } : d)
      showToast('✓ 已添加角色 ' + name)
      setShowAdd(false); setAcPid(''); setAcName(''); setAcDesc('')
    } catch (e: any) { showToast('添加失败：' + (e.message || e), true) }
    finally { setBusy(false) }
  }

  const openEditor = (c: IpCharacter) => {
    if (editChar === c.char_id) { setEditChar(null); return }
    setEditChar(c.char_id)
    setForm({
      name: String(c.identity?.name || c.name || ''),
      self_description: String(c.identity?.self_description || c.role_desc || ''),
      origin: String(c.identity?.origin || ''),
      base_tone: String(c.voice?.base_tone || ''),
      sentence_length: String(c.voice?.sentence_length || '中等'),
      verbal_tics: (c.voice?.verbal_tics || []).join('，'),
      forbidden_phrases: (c.voice?.forbidden_phrases || []).join('，'),
      values: (c.values || []).join('\n'),
      refuse_when_asked_if_ai: String(c.boundaries?.refuse_when_asked_if_ai || ''),
      sensitive_topics: (c.boundaries?.sensitive_topics || []).join('，'),
      facts: (c.facts || []).map(f => [f.subject, f.predicate, f.obj ?? f.object].join(' | ')).join('\n'),
      prOpenness: String(c.profile_private?.openness ?? 0.5),
      prDisclosure: String(c.profile_private?.self_disclosure || 'medium'),
      prAsk: !!c.profile_private?.may_ask_personal,
      puOpenness: String(c.profile_public?.openness ?? 0.3),
      puDisclosure: String(c.profile_public?.self_disclosure || 'low'),
      puAsk: !!c.profile_public?.may_ask_personal,
    })
  }

  const handleSaveDraft = async () => {
    if (!editChar) return
    const facts = form.facts.split('\n').map(l => l.split('|').map(s => s.trim()))
      .filter(p => p.length >= 3 && p[0] && p[1] && p[2])
      .map(p => ({ subject: p[0], predicate: p[1], obj: p[2] }))
    const openness = (v: string, fallback: number) => {
      const n = Number(v)
      return Number.isFinite(n) ? Math.min(1, Math.max(0, n)) : fallback
    }
    setBusy(true)
    try {
      const r = await saveIpDraft(editChar, {
        identity: {
          name: form.name.trim(),
          self_description: form.self_description.trim(),
          origin: form.origin.trim(),
        },
        voice: {
          base_tone: form.base_tone.trim(),
          sentence_length: form.sentence_length,
          verbal_tics: splitList(form.verbal_tics),
          forbidden_phrases: splitList(form.forbidden_phrases),
        },
        values: form.values.split('\n').map(s => s.trim()).filter(Boolean),
        boundaries: {
          // 安全不变量，不给 UI 开关：任何人格都不许声称自己是真人
          never_claim_human: true,
          refuse_when_asked_if_ai: form.refuse_when_asked_if_ai.trim(),
          sensitive_topics: splitList(form.sensitive_topics),
        },
        profile_private: {
          openness: openness(form.prOpenness, 0.5),
          self_disclosure: form.prDisclosure,
          may_ask_personal: form.prAsk,
        },
        profile_public: {
          openness: openness(form.puOpenness, 0.3),
          self_disclosure: form.puDisclosure,
          may_ask_personal: form.puAsk,
          // 直播被问必须承认是 AI（后端也强制）
          must_disclose_ai: true,
        },
        facts,
      })
      afterCharChange(r.character)
      setEditChar(null)
      showToast('✓ 草稿已保存（该角色需重新校验）')
    } catch (e: any) { showToast('保存失败：' + (e.message || e), true) }
    finally { setBusy(false) }
  }

  const refreshDetail = async () => {
    if (!detail) return
    try {
      const d = await getIpProject(detail.project.project_id)
      setDetail({ project: d.project, characters: d.characters || [] })
    } catch { /* ignore */ }
  }

  const handleLinkVoice = async (c: IpCharacter, modelId: string) => {
    setBusy(true)
    try {
      const r = await linkIpVoice(c.char_id, modelId || null)
      afterCharChange(r.character)
      showToast(modelId ? '✓ 已关联音色' : '已解除音色')
    } catch (e: any) { showToast('关联失败：' + (e.message || e), true) }
    finally { setBusy(false) }
  }

  const handleLinkAppearance = async (c: IpCharacter) => {
    const path = (portraitPick[c.char_id] || '').trim()
    setBusy(true)
    try {
      const r = await linkIpAppearance(c.char_id, path || null)
      afterCharChange(r.character)
      showToast(path ? '✓ 已关联立绘' : '已解除立绘')
    } catch (e: any) { showToast('关联失败：' + (e.message || e), true) }
    finally { setBusy(false) }
  }

  const handleValidate = async () => {
    if (!detail) return
    setBusy(true)
    try {
      const r = await validateIpProject(detail.project.project_id)
      setValidation({ ok: r.ok, results: r.results || [], state: r.project_state })
      showToast(r.ok ? '✓ 全部角色通过，已转「待灌库」' : '有角色未通过，看下方明细', !r.ok)
      await refreshDetail()
    } catch (e: any) { showToast('校验失败：' + (e.message || e), true) }
    finally { setBusy(false) }
  }

  const handleApply = async () => {
    if (!detail) return
    const n = detail.characters.length
    if (!confirm(`灌库会把 ${n} 个角色写入全局人格、事实与团队经历，并挂到团队「${detail.project.team_name || detail.project.slug}」。\n\n确定执行？`)) return
    setBusy(true)
    try {
      const r = await applyIpProject(detail.project.project_id)
      showToast('✓ 灌库完成：' + (r.personas ? r.personas.length + ' 个角色' : detail.project.project_id))
      await refreshDetail(); await loadProjects()
    } catch (e: any) { showToast('灌库失败：' + (e.message || e), true) }
    finally { setBusy(false) }
  }

  const handleArchive = async () => {
    if (!detail) return
    if (!confirm(`归档 ${detail.project.name}？归档后不再出现在构建列表，但可硬删。`)) return
    setBusy(true)
    try {
      const r = await archiveIpProject(detail.project.project_id)
      setDetail(d => d ? { ...d, project: r.project } : d)
      showToast('已归档')
      await loadProjects()
    } catch (e: any) { showToast('归档失败：' + (e.message || e), true) }
    finally { setBusy(false) }
  }

  const handleDelete = async () => {
    if (!detail) return
    if (!confirm(`硬删 ${detail.project.name}？角色一并级联删除，不可恢复。`)) return
    setBusy(true)
    try {
      await deleteIpProject(detail.project.project_id)
      showToast('已删除')
      setDetail(null); await loadProjects()
    } catch (e: any) { showToast('删除失败：' + (e.message || e), true) }
    finally { setBusy(false) }
  }

  const handleAudit = async () => {
    if (!detail) return
    if (audit) { setAudit(null); return }
    try {
      const r = await ipProjectAudit(detail.project.project_id, 50)
      setAudit(r.audit || [])
    } catch (e: any) { showToast('读取审计失败：' + (e.message || e), true) }
  }

  if (!roleLoaded) {
    return <div><div className="page-header"><h2>IP 项目集</h2></div></div>
  }
  if (role === 'guest') {
    return (
      <div>
        <div className="page-header"><h2>IP 项目集</h2><span className="sub">需要登录</span></div>
        <div className="page-body">
          <div className="card">
            <b>访客不可见</b>
            <p style={{ fontSize: 12, color: 'var(--fg-2)', margin: '6px 0' }}>
              IP 集是 IP 工厂的构建工作台（只暴露未灌库的草稿），后端对 guest 一律 403。
              右上角切成「用户」或「管理员」再来。
            </p>
          </div>
        </div>
      </div>
    )
  }

  const projectState = detail ? (STATE_META[detail.project.state] || STATE_META.draft) : null

  return (
    <div>
      <div className="page-header">
        <h2>IP 项目集</h2>
        <span className="sub">
          {detail ? `${detail.project.slug} · ${detail.characters.length} 个角色` : `${projects.length} 个 IP 集`}
        </span>
        <span style={{ marginLeft: 'auto', display: 'flex', gap: 8 }}>
          {detail ? (
            <button className="btn" onClick={() => { setDetail(null); setAudit(null); setValidation(null); loadProjects() }}>
              ← 返回列表
            </button>
          ) : (
            <button className="btn primary" onClick={() => setShowNew(true)}>+ 新建 IP 集</button>
          )}
        </span>
      </div>

      <div className="page-body">
        {!detail && (
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(300px, 1fr))', gap: 16 }}>
            {projects.length === 0 && (
              <div className="card">
                <b>还没有 IP 集</b>
                <p style={{ fontSize: 12, color: 'var(--fg-2)', margin: '6px 0' }}>
                  新建一个 IP 集（slug 会成为 persona_id 前缀）→ 添加角色 → 逐角色补六段
                  → 校验 → admin 灌库。
                </p>
              </div>
            )}
            {projects.map(p => {
              const m = STATE_META[p.state] || STATE_META.draft
              return (
                <div key={p.project_id} className="card" style={{ cursor: 'pointer' }} onClick={() => openProject(p.project_id)}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                    <b>{p.name}</b>
                    <span className="badge" style={{ color: m.color, borderColor: m.color }}>{m.label}</span>
                    <span style={{ marginLeft: 'auto', fontSize: 11, color: 'var(--dim)', fontFamily: 'monospace' }}>{p.slug}</span>
                  </div>
                  <div style={{ fontSize: 12, color: 'var(--fg-2)', marginTop: 6, minHeight: 32 }}>
                    {p.description || '（无描述）'}
                  </div>
                  <div style={{ fontSize: 11, color: 'var(--dim)', marginTop: 8 }}>
                    团队：{p.team_name || p.slug} · 灌库 {p.apply_count} 次
                    {p.applied_at ? ` · 最近 ${new Date(p.applied_at).toLocaleDateString()}` : ''}
                  </div>
                </div>
              )
            })}
          </div>
        )}

        {detail && (
          <>
            <div className="card">
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                <b style={{ fontSize: 15 }}>{detail.project.name}</b>
                <span className="badge" style={{ color: projectState!.color, borderColor: projectState!.color }}>{projectState!.label}</span>
                <span style={{ fontSize: 11, color: 'var(--dim)' }}>团队 {detail.project.team_name || detail.project.slug}</span>
                <span style={{ marginLeft: 'auto', display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                  <button className="btn" disabled={busy} onClick={() => setShowAdd(true)}>+ 加角色</button>
                  <button className="btn" disabled={busy} onClick={handleValidate}>校验</button>
                  <button className="btn primary" disabled={busy || !isAdmin} title={isAdmin ? '' : '灌库仅管理员可执行'} onClick={handleApply}>灌库</button>
                  <button className="btn" disabled={busy} onClick={handleArchive}>归档</button>
                  <button className="btn" disabled={busy || detail.project.state !== 'archived'} title="仅归档后可硬删" onClick={handleDelete}>删除</button>
                  <button className="btn" onClick={handleAudit}>{audit ? '收起审计' : '审计日志'}</button>
                </span>
              </div>
              <div style={{ fontSize: 12, color: 'var(--fg-2)', marginTop: 6 }}>{detail.project.description || '（无描述）'}</div>
              <div style={{ fontSize: 11, color: 'var(--dim)', marginTop: 4 }}>
                灌库 {detail.project.apply_count} 次
                {detail.project.applied_at ? ` · 最近 ${new Date(detail.project.applied_at).toLocaleString()} by ${detail.project.applied_by || '-'}` : ''}
                · {detail.characters.length} 个角色
              </div>
            </div>

            {validation && (
              <div className="card" style={{ borderLeft: `3px solid ${validation.ok ? 'var(--ok)' : '#ff6b6b'}` }}>
                <b>{validation.ok ? '✓ 校验全部通过' : '✗ 校验未通过'}</b>
                <div style={{ fontSize: 12, marginTop: 6 }}>
                  {validation.results.map((r: any) => (
                    <div key={r.char_id} style={{ padding: '4px 0', borderTop: '1px dashed var(--line)' }}>
                      <span style={{ color: r.ok ? 'var(--ok)' : '#ff6b6b' }}>{r.ok ? '✓' : '✗'}</span>{' '}
                      <b>{r.name}</b> <span style={{ color: 'var(--dim)', fontFamily: 'monospace' }}>{r.persona_id}</span>
                      {(r.errors || []).map((e: string) => (
                        <div key={e} style={{ color: '#ff6b6b', fontSize: 11, marginLeft: 16 }}>· {e}</div>
                      ))}
                      {(r.warnings || []).map((w: string) => (
                        <div key={w} style={{ color: 'var(--warn)', fontSize: 11, marginLeft: 16 }}>· {w}</div>
                      ))}
                    </div>
                  ))}
                </div>
              </div>
            )}

            {audit && (
              <div className="card">
                <b>审计日志（最近 50 条）</b>
                <pre style={{ marginTop: 8, maxHeight: 260, overflow: 'auto', fontSize: 11, background: 'var(--bg-2)', padding: 8, borderRadius: 6 }}>
                  {audit.length === 0 ? '（暂无）' : audit.map(a =>
                    `${new Date(a.ts).toLocaleString()}  ${a.action.padEnd(16)} ${a.actor.padEnd(12)} ${a.old_state || '-'}→${a.new_state || '-'}`
                  ).join('\n')}
                </pre>
              </div>
            )}

            {detail.characters.length === 0 && (
              <div className="card"><b>还没有角色</b>
                <p style={{ fontSize: 12, color: 'var(--fg-2)', margin: '6px 0' }}>
                  角色先把人格六段补全（内在），再关联音色模型与立绘（外在），三者齐了才是完整数字人。
                </p>
              </div>
            )}

            {detail.characters.map(c => {
              const cm = CHAR_STATE_META[c.state] || CHAR_STATE_META.empty
              const rd = c.readiness
              return (
                <div key={c.char_id} className="card">
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                    <b>{c.name}</b>
                    <span style={{ fontSize: 11, color: 'var(--dim)', fontFamily: 'monospace' }}>{c.persona_id}</span>
                    <span className="badge" style={{ color: cm.color, borderColor: cm.color }}>{cm.label}</span>
                    <span style={{ fontSize: 11, color: rd.full_digital_human ? 'var(--ok)' : 'var(--dim)' }}>
                      {rd.label}
                    </span>
                    {rd.capabilities.map(cap => (
                      <span key={cap} className="badge" style={{ fontSize: 10 }}>{cap}</span>
                    ))}
                    <button className="btn" style={{ marginLeft: 'auto', padding: '2px 10px', fontSize: 12 }} onClick={() => openEditor(c)}>
                      {editChar === c.char_id ? '收起' : '补全草稿'}
                    </button>
                  </div>
                  <div style={{ fontSize: 11, color: 'var(--dim)', marginTop: 4 }}>{c.role_desc || '（无角色定位）'}</div>

                  {/* 外在维度：音色 / 立绘，独立落库，不需要「保存草稿」 */}
                  <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', marginTop: 8 }}>
                    <span style={{ fontSize: 11, color: 'var(--dim)' }}>音色</span>
                    <select
                      className="input" style={{ maxWidth: 220, fontSize: 12 }}
                      value={voicePick[c.char_id] ?? ''}
                      onChange={e => setVoicePick(s => ({ ...s, [c.char_id]: e.target.value }))}
                    >
                      <option value="">（不关联）</option>
                      {models.map(m => (
                        <option key={m.model_id} value={m.model_id}>{m.name} [{m.state}]</option>
                      ))}
                    </select>
                    <button className="btn" style={{ padding: '2px 10px', fontSize: 11 }} disabled={busy}
                      onClick={() => handleLinkVoice(c, voicePick[c.char_id] ?? '')}>关联</button>

                    <span style={{ fontSize: 11, color: 'var(--dim)', marginLeft: 8 }}>立绘</span>
                    <input className="input" style={{ maxWidth: 240, fontSize: 12 }}
                      placeholder="models/personas/xxx.png"
                      value={portraitPick[c.char_id] ?? ''}
                      onChange={e => setPortraitPick(s => ({ ...s, [c.char_id]: e.target.value }))} />
                    <button className="btn" style={{ padding: '2px 10px', fontSize: 11 }} disabled={busy}
                      onClick={() => handleLinkAppearance(c)}>关联</button>
                  </div>

                  {editChar === c.char_id && (
                    <div style={{ marginTop: 10, borderTop: '1px dashed var(--line)', paddingTop: 10 }}>
                      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
                        <label style={{ fontSize: 11 }}>名字
                          <input className="input" style={{ width: '100%' }} value={form.name}
                            onChange={e => setForm(f => ({ ...f, name: e.target.value }))} />
                        </label>
                        <label style={{ fontSize: 11 }}>出身 / 来源
                          <input className="input" style={{ width: '100%' }} value={form.origin}
                            onChange={e => setForm(f => ({ ...f, origin: e.target.value }))} />
                        </label>
                      </div>
                      <label style={{ fontSize: 11, display: 'block', marginTop: 8 }}>自我描述
                        <textarea className="input" style={{ width: '100%', minHeight: 54 }}
                          value={form.self_description}
                          onChange={e => setForm(f => ({ ...f, self_description: e.target.value }))} />
                      </label>
                      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8, marginTop: 8 }}>
                        <label style={{ fontSize: 11 }}>语气基调
                          <input className="input" style={{ width: '100%' }} value={form.base_tone}
                            onChange={e => setForm(f => ({ ...f, base_tone: e.target.value }))} />
                        </label>
                        <label style={{ fontSize: 11 }}>句长偏好
                          <select className="input" style={{ width: '100%' }} value={form.sentence_length}
                            onChange={e => setForm(f => ({ ...f, sentence_length: e.target.value }))}>
                            <option value="短">短</option>
                            <option value="中等">中等</option>
                            <option value="长">长</option>
                          </select>
                        </label>
                        <label style={{ fontSize: 11 }}>口头禅（逗号分隔）
                          <input className="input" style={{ width: '100%' }} value={form.verbal_tics}
                            onChange={e => setForm(f => ({ ...f, verbal_tics: e.target.value }))} />
                        </label>
                        <label style={{ fontSize: 11 }}>禁用词（逗号分隔）
                          <input className="input" style={{ width: '100%' }} value={form.forbidden_phrases}
                            onChange={e => setForm(f => ({ ...f, forbidden_phrases: e.target.value }))} />
                        </label>
                      </div>
                      <label style={{ fontSize: 11, display: 'block', marginTop: 8 }}>价值观（一行一条）
                        <textarea className="input" style={{ width: '100%', minHeight: 54 }} value={form.values}
                          onChange={e => setForm(f => ({ ...f, values: e.target.value }))} />
                      </label>
                      <label style={{ fontSize: 11, display: 'block', marginTop: 8 }}>被问「你是不是 AI」时怎么答（必填）
                        <input className="input" style={{ width: '100%' }} value={form.refuse_when_asked_if_ai}
                          onChange={e => setForm(f => ({ ...f, refuse_when_asked_if_ai: e.target.value }))} />
                      </label>
                      <label style={{ fontSize: 11, display: 'block', marginTop: 8 }}>敏感话题（逗号分隔）
                        <input className="input" style={{ width: '100%' }} value={form.sensitive_topics}
                          onChange={e => setForm(f => ({ ...f, sensitive_topics: e.target.value }))} />
                      </label>

                      {/* profiles 是灌库校验的硬性必填：镜头内外两套披露度 */}
                      <div style={{ marginTop: 10, padding: 8, borderRadius: 8, border: '1px solid var(--line)' }}>
                        <div style={{ fontSize: 11, color: 'var(--dim)', marginBottom: 6 }}>
                          披露度（校验必填）· private = 私下对话，public = 镜头前
                        </div>
                        {([
                          { k: 'pr', label: 'private', openness: form.prOpenness, disclosure: form.prDisclosure, ask: form.prAsk },
                          { k: 'pu', label: 'public', openness: form.puOpenness, disclosure: form.puDisclosure, ask: form.puAsk },
                        ] as const).map(row => (
                          <div key={row.k} style={{ display: 'flex', alignItems: 'center', gap: 8, marginTop: 4, flexWrap: 'wrap' }}>
                            <b style={{ fontSize: 11, width: 54 }}>{row.label}</b>
                            <span style={{ fontSize: 11, color: 'var(--dim)' }}>openness</span>
                            <input className="input" style={{ width: 64, fontSize: 12 }} value={row.openness}
                              onChange={e => setForm(f => row.k === 'pr'
                                ? { ...f, prOpenness: e.target.value } : { ...f, puOpenness: e.target.value })} />
                            <span style={{ fontSize: 11, color: 'var(--dim)' }}>披露</span>
                            <select className="input" style={{ width: 90, fontSize: 12 }} value={row.disclosure}
                              onChange={e => setForm(f => row.k === 'pr'
                                ? { ...f, prDisclosure: e.target.value } : { ...f, puDisclosure: e.target.value })}>
                              <option value="high">high</option>
                              <option value="medium">medium</option>
                              <option value="low">low</option>
                            </select>
                            <label style={{ fontSize: 11, display: 'flex', alignItems: 'center', gap: 4 }}>
                              <input type="checkbox" checked={row.ask}
                                onChange={e => setForm(f => row.k === 'pr'
                                  ? { ...f, prAsk: e.target.checked } : { ...f, puAsk: e.target.checked })} />
                              可主动反问
                            </label>
                          </div>
                        ))}
                        <div style={{ fontSize: 10, color: 'var(--dim)', marginTop: 4 }}>
                          public 会自动带 must_disclose_ai=true；never_claim_human 固定 true，不给开关。
                        </div>
                      </div>
                      <label style={{ fontSize: 11, display: 'block', marginTop: 8 }}>预置事实（一行一条：主体 | 谓语 | 宾语）
                        <textarea className="input" style={{ width: '100%', minHeight: 54 }}
                          placeholder="我 | 喜欢 | 下雨天" value={form.facts}
                          onChange={e => setForm(f => ({ ...f, facts: e.target.value }))} />
                      </label>
                      <div style={{ display: 'flex', gap: 8, marginTop: 10 }}>
                        <button className="btn primary" disabled={busy} onClick={handleSaveDraft}>保存草稿</button>
                        <button className="btn" onClick={() => setEditChar(null)}>取消</button>
                        <span style={{ fontSize: 11, color: 'var(--dim)', alignSelf: 'center' }}>
                          保存后状态回到「已补草稿」，需要重新校验。
                        </span>
                      </div>
                    </div>
                  )}
                </div>
              )
            })}
          </>
        )}
      </div>

      {/* 新建 IP 集 */}
      {showNew && (
        <div style={{
          position: 'fixed', inset: 0, background: 'rgba(0,0,0,.55)', display: 'flex',
          alignItems: 'center', justifyContent: 'center', zIndex: 40, padding: 16,
        }} onClick={() => setShowNew(false)}>
          <div className="card" style={{ width: 'min(560px, 100%)', maxHeight: '90vh', overflow: 'auto' }}
            onClick={e => e.stopPropagation()}>
            <b>新建 IP 集</b>
            <label style={{ fontSize: 11, display: 'block', marginTop: 8 }}>名称
              <input className="input" style={{ width: '100%' }} value={npName}
                onChange={e => setNpName(e.target.value)} placeholder="大肥鱼宇宙" />
            </label>
            <label style={{ fontSize: 11, display: 'block', marginTop: 8 }}>slug（英文，作 persona_id 前缀）
              <input className="input" style={{ width: '100%' }} value={npSlug}
                onChange={e => setNpSlug(e.target.value.toLowerCase())} placeholder="dfy" />
            </label>
            <label style={{ fontSize: 11, display: 'block', marginTop: 8 }}>团队名（灌库时挂这个团队）
              <input className="input" style={{ width: '100%' }} value={npTeam}
                onChange={e => setNpTeam(e.target.value)} placeholder="留空则用 slug" />
            </label>
            <label style={{ fontSize: 11, display: 'block', marginTop: 8 }}>描述
              <textarea className="input" style={{ width: '100%', minHeight: 60 }} value={npDesc}
                onChange={e => setNpDesc(e.target.value)} />
            </label>
            <div style={{ display: 'flex', gap: 8, marginTop: 12 }}>
              <button className="btn primary" disabled={busy} onClick={handleCreate}>创建</button>
              <button className="btn" onClick={() => setShowNew(false)}>取消</button>
            </div>
          </div>
        </div>
      )}

      {/* 加角色 */}
      {showAdd && detail && (
        <div style={{
          position: 'fixed', inset: 0, background: 'rgba(0,0,0,.55)', display: 'flex',
          alignItems: 'center', justifyContent: 'center', zIndex: 40, padding: 16,
        }} onClick={() => setShowAdd(false)}>
          <div className="card" style={{ width: 'min(520px, 100%)' }} onClick={e => e.stopPropagation()}>
            <b>添加角色</b>
            <label style={{ fontSize: 11, display: 'block', marginTop: 8 }}>persona_id（灌库时会落到这个名字）
              <input className="input" style={{ width: '100%' }} value={acPid}
                onChange={e => setAcPid(e.target.value.trim())} placeholder={`${detail.project.slug}_01`} />
            </label>
            <label style={{ fontSize: 11, display: 'block', marginTop: 8 }}>角色名
              <input className="input" style={{ width: '100%' }} value={acName}
                onChange={e => setAcName(e.target.value)} placeholder="澄" />
            </label>
            <label style={{ fontSize: 11, display: 'block', marginTop: 8 }}>角色定位
              <input className="input" style={{ width: '100%' }} value={acDesc}
                onChange={e => setAcDesc(e.target.value)} placeholder="主唱 / 冷面吐槽担当" />
            </label>
            <div style={{ display: 'flex', gap: 8, marginTop: 12 }}>
              <button className="btn primary" disabled={busy} onClick={handleAddChar}>添加</button>
              <button className="btn" onClick={() => setShowAdd(false)}>取消</button>
            </div>
          </div>
        </div>
      )}

    </div>
  )
}
