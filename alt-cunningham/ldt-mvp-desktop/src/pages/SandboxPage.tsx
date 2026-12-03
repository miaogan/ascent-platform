// 明天沙箱 · 全局急停（三备份容灾 · 批 3/4）
// 两件事合在一页，因为它们同属「出事时的那张桌子」：
//   ① 急停：一键把所有人格压回只读档（与内容红线正交），拉闸/复位都要二次确认。
//   ② 明天沙箱：提案 → 审核器预审 → 人工终审（promote 晋级前自动打快照锚点），
//      外加与明天档人格的隔离对话（云端推理；未配置云端后端会报 503）。
// RBAC：读草案/读提案 user+；拉闸/复位/提案/终审/沙箱对话仅 admin。
// 访客演示模式（后端离线）整页不可用——这些都是写人格/写记忆的动作。

import { useCallback, useEffect, useState } from 'react'
import { showToast } from '../components/Toast'
import {
  whoami, isMockMode, listPersonas,
  killSwitchStatus, killSwitchTrip, killSwitchReset,
  sandboxReviewer, sandboxReviewerInstall,
  sandboxDraft, sandboxProposal, sandboxPropose, sandboxDecide, sandboxChat,
  type KillSwitchResponse, type SandboxReviewer, type SandboxDraftResponse,
  type SandboxProposal, type SandboxProposalDetail,
} from '../api'

const STATUS_META: Record<string, { label: string; cls: string }> = {
  pre_review: { label: '待预审', cls: 'warn' },
  approved: { label: '预审通过 · 待终审', cls: 'ok' },
  needs_human: { label: '需人工判定', cls: 'warn' },
  rejected: { label: '已拒绝', cls: 'err' },
  applied: { label: '已晋级', cls: 'ok' },
  discarded: { label: '已丢弃', cls: '' },
}

const VERDICT_META: Record<string, { label: string; cls: string }> = {
  approve: { label: '审核器：通过', cls: 'ok' },
  reject: { label: '审核器：拒绝', cls: 'err' },
  needs_human: { label: '审核器：交人工', cls: 'warn' },
}

const PROMOTABLE = new Set(['approved', 'needs_human'])
const TERMINAL = new Set(['applied', 'rejected', 'discarded'])

function fmtTime(ms: number): string {
  if (!ms) return '—'
  return new Date(ms).toLocaleString()
}

function personaOptions(ps: Array<string | { persona_id: string; name: string }>) {
  return ps.map(p => typeof p === 'string'
    ? { id: p, label: p }
    : { id: p.persona_id, label: p.name || p.persona_id })
}

export default function SandboxPage() {
  const mock = isMockMode()
  const [role, setRole] = useState('guest')
  const [roleLoaded, setRoleLoaded] = useState(false)
  const [busy, setBusy] = useState(false)

  // 急停
  const [ks, setKs] = useState<KillSwitchResponse | null>(null)
  const [ksReason, setKsReason] = useState('')
  const [ksConfirm, setKsConfirm] = useState<'' | 'trip' | 'reset'>('')

  // 审核器
  const [reviewer, setReviewer] = useState<SandboxReviewer | null>(null)

  // 明天档
  const [personas, setPersonas] = useState<{ id: string; label: string }[]>([])
  const [pid, setPid] = useState('')
  const [draft, setDraft] = useState<SandboxDraftResponse | null>(null)
  const [editor, setEditor] = useState('')
  const [reason, setReason] = useState('')
  const [autoReview, setAutoReview] = useState(true)

  // 提案详情 / 终审
  const [detail, setDetail] = useState<SandboxProposalDetail | null>(null)
  const [detailBusy, setDetailBusy] = useState('')
  const [decideNote, setDecideNote] = useState('')
  const [decideConfirm, setDecideConfirm] = useState<'' | 'promote' | 'reject' | 'discard'>('')

  // 沙箱对话
  const [chatText, setChatText] = useState('')
  const [chatLog, setChatLog] = useState<Array<{ who: 'me' | 'sb'; text: string; meta?: string }>>([])
  const [chatBusy, setChatBusy] = useState(false)

  const isAdmin = role === 'admin'

  const loadKs = useCallback(async () => {
    try { setKs(await killSwitchStatus()) }
    catch (e: any) { showToast('急停状态读取失败：' + (e.message || e), true) }
  }, [])

  const loadDraft = useCallback(async (personaId: string) => {
    if (!personaId) return
    try {
      const d = await sandboxDraft(personaId)
      setDraft(d)
      // 底稿优先草案；没有草案时用今天档（admin 才有）
      setEditor(d.draft_yaml || d.today_yaml || '')
    } catch (e: any) { showToast('草案读取失败：' + (e.message || e), true) }
  }, [])

  useEffect(() => {
    whoami().then(w => { setRole(w.role); setRoleLoaded(true) })
      .catch(() => { setRole('guest'); setRoleLoaded(true) })
  }, [])

  useEffect(() => {
    if (!roleLoaded || mock || role === 'guest') return
    sandboxReviewer().then(setReviewer)
      .catch(() => { /* 审核器接口偶发失败不影响其他卡片 */ })
    listPersonas().then(r => {
      const opts = personaOptions(r.personas || [])
      setPersonas(opts)
      setPid(prev => prev || r.active || opts[0]?.id || '')
    }).catch((e: any) => showToast('人格列表读取失败：' + (e.message || e), true))
    if (isAdmin) loadKs()
  }, [roleLoaded, role, mock, isAdmin, loadKs])

  // 切人格 → 拉该人格的明天档草案 + 提案
  useEffect(() => {
    if (!roleLoaded || mock || role === 'guest' || !pid) return
    setDetail(null); setDecideConfirm('')
    loadDraft(pid)
  }, [pid, roleLoaded, role, mock, loadDraft])

  const handleTrip = async () => {
    setBusy(true)
    try {
      setKs(await killSwitchTrip(ksReason.trim() || 'manual'))
      showToast('⚠ 已拉闸：所有人格降为只读')
      setKsConfirm(''); setKsReason('')
    } catch (e: any) { showToast('拉闸失败：' + (e.message || e), true) }
    finally { setBusy(false) }
  }

  const handleReset = async () => {
    setBusy(true)
    try {
      setKs(await killSwitchReset())
      showToast('✓ 急停已复位')
      setKsConfirm('')
    } catch (e: any) { showToast('复位失败：' + (e.message || e), true) }
    finally { setBusy(false) }
  }

  const handleInstallReviewer = async () => {
    setBusy(true)
    try {
      const r = await sandboxReviewerInstall()
      showToast(r.created ? '✓ 审核器人格已灌入' : (r.note || '已存在，未覆盖'))
      setReviewer(await sandboxReviewer())
    } catch (e: any) { showToast('灌入失败：' + (e.message || e), true) }
    finally { setBusy(false) }
  }

  const handlePropose = async () => {
    if (!pid) { showToast('先选人格', true); return }
    if (!editor.trim()) { showToast('提案内容不能为空', true); return }
    setBusy(true)
    try {
      const r = await sandboxPropose({
        persona_id: pid,
        new_yaml: editor,
        reason: reason.trim(),
        auto_review: autoReview,
      })
      const st = STATUS_META[r.proposal.status]?.label || r.proposal.status
      showToast(`✓ 提案已提交 · ${st}`)
      setReason('')
      await loadDraft(pid)
    } catch (e: any) { showToast('提案失败：' + (e.message || e), true) }
    finally { setBusy(false) }
  }

  const openProposal = async (p: SandboxProposal) => {
    setDetailBusy(p.proposal_id); setDecideConfirm(''); setDecideNote('')
    try {
      setDetail(await sandboxProposal(p.proposal_id, p.persona_id))
    } catch (e: any) { showToast('读取提案失败：' + (e.message || e), true) }
    finally { setDetailBusy('') }
  }

  const runDecide = async (action: 'promote' | 'reject' | 'discard') => {
    if (!detail) return
    setBusy(true)
    try {
      const r = await sandboxDecide({
        proposal_id: detail.proposal_id,
        persona_id: detail.persona_id,
        action,
        note: decideNote.trim(),
      })
      showToast(action === 'promote'
        ? `✓ 已晋级进今天档${r.snapshot ? ` · 锚点 ${r.snapshot.snapshot_id}` : '（快照失败，回退仍有旧锚点）'}`
        : `✓ 提案已${action === 'reject' ? '拒绝' : '丢弃'}`)
      setDetail(null); setDecideConfirm(''); setDecideNote('')
      await loadDraft(detail.persona_id)
    } catch (e: any) { showToast('终审失败：' + (e.message || e), true) }
    finally { setBusy(false) }
  }

  const sendChat = async () => {
    const text = chatText.trim()
    if (!text || !pid) return
    setChatBusy(true)
    setChatLog(l => [...l, { who: 'me', text }])
    setChatText('')
    try {
      const r = await sandboxChat(pid, text)
      setChatLog(l => [...l, {
        who: 'sb',
        text: r.reply,
        meta: `${r.used_draft ? '草案设定' : '今天档设定'} · ${r.memory_used ? '仅明天档记忆' : '无记忆命中'}`,
      }])
    } catch (e: any) {
      setChatLog(l => [...l, { who: 'sb', text: '（沙箱对话失败）' + (e.message || e), meta: 'err' }])
    } finally { setChatBusy(false) }
  }

  if (!roleLoaded) {
    return <div style={{ padding: 60, textAlign: 'center', color: 'var(--dim)' }}>识别身份中…</div>
  }

  if (mock || role === 'guest') {
    return (
      <div style={{ padding: 60, textAlign: 'center' }}>
        <div style={{ fontSize: 48, marginBottom: 16 }}>🔒</div>
        <h2>明天沙箱 / 急停需要登录</h2>
        <p style={{ color: 'var(--dim)' }}>
          {mock ? '后端未连接（访客演示模式）。' : '访客只能看公开内容。'}
          这里会改人格、写记忆、拉闸全局自主行动，仅管理员可操作。
        </p>
      </div>
    )
  }

  const proposals = draft?.proposals || []
  const ksState = ks?.kill_switch
  const tripped = !!ksState?.tripped

  return (
    <div>
      <div className="page-header">
        <h2>明天沙箱</h2>
        <span className="sub">提案 → 预审 → 终审 · 全局急停</span>
        <span className="badge" style={{ marginLeft: 8 }}>{role}</span>
        <button
          className="btn"
          style={{ marginLeft: 'auto' }}
          onClick={() => { if (isAdmin) loadKs(); if (pid) loadDraft(pid) }}
          disabled={busy}
        >
          刷新
        </button>
      </div>

      <div className="page-body">
        {/* ---------- 急停 ---------- */}
        <div className="card" style={{ borderLeft: `3px solid ${tripped ? 'var(--err)' : 'var(--ok)'}` }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <h3 style={{ margin: 0 }}>全局急停</h3>
            {tripped
              ? <span className="badge err">已拉闸 · 人格只读</span>
              : <span className="badge ok">正常</span>}
            {isAdmin && (
              <span style={{ fontSize: 11, color: 'var(--dim)', marginLeft: 'auto' }}>
                与内容红线两闸正交 · 重启自动复位
              </span>
            )}
          </div>

          {!isAdmin ? (
            <p style={{ fontSize: 12, color: 'var(--dim)', margin: '8px 0 0' }}>
              急停状态与操作仅管理员可用（user 可读沙箱草案与提案）。
            </p>
          ) : (
            <>
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 8, marginTop: 10 }}>
                <Info k="触发原因" v={ksState?.reason || '—'} />
                <Info k="触发时间" v={fmtTime(ksState?.ts || 0)} />
                <Info k="窗口内红线命中" v={`${ksState?.recent_hits ?? 0} 次${ksState?.auto_threshold != null ? ` / 阈值 ${ksState.auto_threshold}` : ''}`} />
              </div>

              {ks && Object.keys(ks.redline_stats || {}).length > 0 && (
                <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginTop: 10 }}>
                  {Object.entries(ks.redline_stats).map(([cat, n]) => (
                    <span key={cat} className="badge" style={{ fontFamily: 'monospace' }}>{cat} ×{n}</span>
                  ))}
                </div>
              )}

              {ksConfirm === '' && (
                <div style={{ display: 'flex', gap: 8, marginTop: 12 }}>
                  {tripped ? (
                    <button className="btn danger" disabled={busy} onClick={() => setKsConfirm('reset')}>
                      复位急停
                    </button>
                  ) : (
                    <button className="btn danger" disabled={busy} onClick={() => setKsConfirm('trip')}>
                      拉闸急停
                    </button>
                  )}
                </div>
              )}

              {ksConfirm === 'trip' && (
                <div style={{ marginTop: 12, padding: 10, background: 'var(--bg-2)', borderRadius: 6, border: '1px solid var(--line)' }}>
                  <div style={{ fontSize: 12, color: 'var(--warn)', marginBottom: 6 }}>
                    确认拉闸？所有自主人格会立刻降为 yesterday 只读档，回帖/主动消息/写记忆全部停。
                  </div>
                  <input
                    className="input"
                    placeholder="触发原因（留档排查用，可空）"
                    value={ksReason}
                    onChange={e => setKsReason(e.target.value)}
                    style={{ width: '100%', marginBottom: 8 }}
                  />
                  <div style={{ display: 'flex', gap: 8 }}>
                    <button className="btn danger" disabled={busy} onClick={handleTrip}>
                      {busy ? '拉闸中…' : '确认拉闸'}
                    </button>
                    <button className="btn" onClick={() => { setKsConfirm(''); setKsReason('') }}>取消</button>
                  </div>
                </div>
              )}

              {ksConfirm === 'reset' && (
                <div style={{ marginTop: 12, padding: 10, background: 'var(--bg-2)', borderRadius: 6, border: '1px solid var(--line)' }}>
                  <div style={{ fontSize: 12, color: 'var(--dim)', marginBottom: 8 }}>
                    确认复位？只在已经处理完触发原因后复位；否则下一次自主写还会被红线拦。
                  </div>
                  <div style={{ display: 'flex', gap: 8 }}>
                    <button className="btn primary" disabled={busy} onClick={handleReset}>
                      {busy ? '复位中…' : '确认复位'}
                    </button>
                    <button className="btn" onClick={() => setKsConfirm('')}>取消</button>
                  </div>
                </div>
              )}
            </>
          )}
        </div>

        {/* ---------- 审核器人格 ---------- */}
        <div className="card">
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <h3 style={{ margin: 0 }}>审核器人格</h3>
            {reviewer && (reviewer.installed
              ? <span className="badge ok">已就位 · {reviewer.reviewer_id}</span>
              : <span className="badge warn">未灌入</span>)}
            {isAdmin && reviewer && !reviewer.installed && (
              <button className="btn" style={{ marginLeft: 'auto' }} disabled={busy} onClick={handleInstallReviewer}>
                灌入审核器
              </button>
            )}
          </div>
          <p style={{ fontSize: 12, color: 'var(--dim)', margin: '8px 0 0' }}>
            自动预审是审核器调云端 LLM 做裁决；无云端配置时提案会落到「需人工判定」。
            已存在的审核器档案不会被覆盖（覆盖审核器 = 自我修改，必须人工审）。
          </p>
          {reviewer?.builtin_yaml && (
            <details style={{ marginTop: 8 }}>
              <summary style={{ cursor: 'pointer', fontSize: 12, color: 'var(--fg-2)' }}>查看内置审核器档案</summary>
              <pre style={{ maxHeight: 240, overflow: 'auto', fontSize: 11, background: 'var(--bg-2)', padding: 8, borderRadius: 6, whiteSpace: 'pre-wrap', marginTop: 6 }}>
                {reviewer.builtin_yaml}
              </pre>
            </details>
          )}
        </div>

        {/* ---------- 明天档草案 / 提案编辑 ---------- */}
        <div className="card">
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <h3 style={{ margin: 0 }}>明天档草案</h3>
            {draft && (draft.has_draft
              ? <span className="badge warn">有草案（与今天档不同）</span>
              : <span className="badge">无草案 · 明天档 = 今天档</span>)}
            <select
              className="select"
              value={pid}
              onChange={e => setPid(e.target.value)}
              style={{ marginLeft: 'auto', minWidth: 200 }}
            >
              {personas.map(p => <option key={p.id} value={p.id}>{p.label}（{p.id}）</option>)}
              {personas.length === 0 && <option value="">（无人格档案）</option>}
            </select>
          </div>

          {isAdmin ? (
            <>
              <div style={{ display: 'flex', gap: 8, marginTop: 10, flexWrap: 'wrap', alignItems: 'center' }}>
                <button
                  className="btn"
                  disabled={!draft?.draft_yaml}
                  title="以明天档草案为底稿"
                  onClick={() => setEditor(draft?.draft_yaml || '')}
                >
                  以草案为底
                </button>
                <button
                  className="btn"
                  disabled={!draft?.today_yaml}
                  title="以今天档六段全文为底稿（diff 最干净）"
                  onClick={() => setEditor(draft?.today_yaml || '')}
                >
                  以今天档为底
                </button>
                <span style={{ fontSize: 11, color: 'var(--dim)' }}>
                  改完的全文会先过人格安全校验，再更新草案并生成 diff；不会直接改今天档。
                </span>
              </div>
              {!draft?.today_yaml && pid && (
                <p style={{ fontSize: 11, color: 'var(--warn)', margin: '6px 0 0' }}>
                  该人格没有可导出的今天档 YAML（档案缺失），请手动填入六段全文。
                </p>
              )}
              <textarea
                className="textarea"
                value={editor}
                onChange={e => setEditor(e.target.value)}
                placeholder="粘贴/编辑修改后的六段人格 YAML 全文（identity / voice / values / boundaries / memory_policy / profiles）"
                style={{ width: '100%', minHeight: 220, marginTop: 10, fontFamily: 'monospace', fontSize: 12 }}
              />
              <div style={{ display: 'flex', gap: 8, marginTop: 8, flexWrap: 'wrap', alignItems: 'center' }}>
                <input
                  className="input"
                  placeholder="修改理由（给审核器的上下文）"
                  value={reason}
                  onChange={e => setReason(e.target.value)}
                  style={{ flex: '1 1 260px' }}
                />
                <label style={{ fontSize: 12, color: 'var(--fg-2)', display: 'flex', alignItems: 'center', gap: 6 }}>
                  <input type="checkbox" checked={autoReview} onChange={e => setAutoReview(e.target.checked)} />
                  提交后自动预审
                </label>
                <button className="btn primary" disabled={busy || !editor.trim()} onClick={handlePropose}>
                  {busy ? '提交中…' : '提交提案'}
                </button>
              </div>
            </>
          ) : (
            <p style={{ fontSize: 12, color: 'var(--dim)', margin: '10px 0 0' }}>
              提案与终审仅管理员可操作；user 可以读草案和下面已提交的提案。
            </p>
          )}

          {!isAdmin && draft?.draft_yaml && (
            <pre style={{ maxHeight: 280, overflow: 'auto', fontSize: 11, background: 'var(--bg-2)', padding: 8, borderRadius: 6, whiteSpace: 'pre-wrap', marginTop: 10 }}>
              {draft.draft_yaml}
            </pre>
          )}
        </div>

        {/* ---------- 提案列表 + 详情 ---------- */}
        <div className="card">
          <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <h3 style={{ margin: 0 }}>提案</h3>
            <span className="badge">{proposals.length} 条 · 新→旧</span>
          </div>
          {proposals.length === 0 ? (
            <p style={{ fontSize: 12, color: 'var(--dim)', margin: '8px 0 0' }}>还没有提案。</p>
          ) : (
            <div style={{ marginTop: 8 }}>
              {proposals.map(p => {
                const sm = STATUS_META[p.status] || { label: p.status, cls: '' }
                const active = detail?.proposal_id === p.proposal_id
                return (
                  <div
                    key={p.proposal_id}
                    style={{
                      padding: '8px 10px', marginBottom: 6, borderRadius: 6, cursor: 'pointer',
                      border: `1px solid ${active ? 'var(--accent)' : 'var(--line)'}`,
                      background: active ? 'var(--accent-soft)' : 'var(--bg-2)',
                    }}
                    onClick={() => openProposal(p)}
                  >
                    <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                      <span className={`badge ${sm.cls}`}>{sm.label}</span>
                      <span style={{ fontFamily: 'monospace', fontSize: 11 }}>{p.proposal_id}</span>
                      {p.identity_name && <span style={{ fontSize: 12, fontWeight: 600 }}>{p.identity_name}</span>}
                      <span style={{ fontSize: 11, color: 'var(--dim)', marginLeft: 'auto' }}>{fmtTime(p.created_at)}</span>
                    </div>
                    <div style={{ fontSize: 12, color: 'var(--fg-2)', marginTop: 4 }}>
                      {p.reason || '（未填理由）'}
                      {detailBusy === p.proposal_id && <span style={{ color: 'var(--dim)' }}> · 读取中…</span>}
                    </div>
                  </div>
                )
              })}
            </div>
          )}

          {detail && (
            <div style={{ marginTop: 12, borderTop: '1px dashed var(--border)', paddingTop: 12 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                <b style={{ fontSize: 13 }}>{detail.proposal_id}</b>
                <span className={`badge ${(STATUS_META[detail.status] || { cls: '' }).cls}`}>
                  {(STATUS_META[detail.status] || { label: detail.status }).label}
                </span>
                <span style={{ fontSize: 11, color: 'var(--dim)' }}>{detail.proposer} · {fmtTime(detail.created_at)}</span>
                <button className="btn" style={{ marginLeft: 'auto', padding: '2px 10px', fontSize: 12 }} onClick={() => setDetail(null)}>
                  关闭
                </button>
              </div>

              {detail.auto_review && (
                <div style={{ marginTop: 8, padding: 8, background: 'var(--bg-2)', borderRadius: 6 }}>
                  <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                    <span className={`badge ${(VERDICT_META[detail.auto_review.verdict || ''] || { cls: '' }).cls}`}>
                      {(VERDICT_META[detail.auto_review.verdict || ''] || { label: detail.auto_review.verdict || '—' }).label}
                    </span>
                    <span style={{ fontSize: 11, color: 'var(--dim)' }}>
                      {detail.auto_review.reviewer || '—'} · {fmtTime(detail.auto_review.reviewed_at || 0)}
                    </span>
                  </div>
                  {(detail.auto_review.reasons || []).map((r, i) => (
                    <div key={i} style={{ fontSize: 11, color: 'var(--fg-2)', marginTop: 4 }}>· {r}</div>
                  ))}
                  {(detail.auto_review.risks || []).map((r, i) => (
                    <div key={i} style={{ fontSize: 11, color: 'var(--warn)', marginTop: 4 }}>⚠ {r}</div>
                  ))}
                </div>
              )}

              <div className="text-dim" style={{ fontSize: 11, margin: '10px 0 4px' }}>diff（今天档 → 明天档）</div>
              <pre style={{
                maxHeight: 320, overflow: 'auto', fontSize: 11, background: 'var(--bg-2)',
                padding: 8, borderRadius: 6, whiteSpace: 'pre-wrap', margin: 0,
                fontFamily: 'monospace',
              }}>
                {detail.diff || '（无 diff）'}
              </pre>

              {detail.human_review && (
                <div style={{ fontSize: 11, color: 'var(--fg-2)', marginTop: 8 }}>
                  人工终审：{detail.human_review.action} · {detail.human_review.approver} · {fmtTime(detail.human_review.at)}
                  {detail.human_review.note ? ` · ${detail.human_review.note}` : ''}
                </div>
              )}

              {isAdmin && !TERMINAL.has(detail.status) && (
                <div style={{ marginTop: 10 }}>
                  <input
                    className="input"
                    placeholder="终审备注（可选）"
                    value={decideNote}
                    onChange={e => setDecideNote(e.target.value)}
                    style={{ width: '100%', marginBottom: 8 }}
                  />
                  {decideConfirm === '' ? (
                    <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                      <button
                        className="btn primary"
                        disabled={busy || !PROMOTABLE.has(detail.status)}
                        title={PROMOTABLE.has(detail.status) ? '' : '预审拒绝的提案不能晋级（只看审核器放行的 diff）'}
                        onClick={() => setDecideConfirm('promote')}
                      >
                        晋级今天档
                      </button>
                      <button className="btn" disabled={busy} onClick={() => setDecideConfirm('reject')}>拒绝</button>
                      <button className="btn" disabled={busy} onClick={() => setDecideConfirm('discard')}>丢弃</button>
                    </div>
                  ) : (
                    <div style={{ padding: 10, background: 'var(--bg-2)', borderRadius: 6, border: '1px solid var(--line)' }}>
                      <div style={{ fontSize: 12, color: decideConfirm === 'promote' ? 'var(--warn)' : 'var(--dim)', marginBottom: 8 }}>
                        {decideConfirm === 'promote'
                          ? '确认晋级？会先自动打快照锚点，再把新人格写回今天档（立即生效）。'
                          : decideConfirm === 'reject'
                            ? '确认拒绝这份提案？状态将进入终态。'
                            : '确认丢弃这份提案？状态将进入终态（已晋级的请走快照回退）。'}
                      </div>
                      <div style={{ display: 'flex', gap: 8 }}>
                        <button
                          className={`btn ${decideConfirm === 'promote' ? 'primary' : decideConfirm === 'reject' ? 'danger' : ''}`}
                          disabled={busy}
                          onClick={() => runDecide(decideConfirm)}
                        >
                          {busy ? '执行中…' : '确认'}
                        </button>
                        <button className="btn" onClick={() => setDecideConfirm('')}>取消</button>
                      </div>
                    </div>
                  )}
                </div>
              )}
            </div>
          )}
        </div>

        {/* ---------- 沙箱对话 ---------- */}
        {isAdmin && (
          <div className="card">
            <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
              <h3 style={{ margin: 0 }}>明天档对话</h3>
              <span className="badge">记忆锁 tomorrow · 不进直播/TTS</span>
            </div>
            <p style={{ fontSize: 12, color: 'var(--dim)', margin: '8px 0' }}>
              用云端 LLM 与明天档人格隔离对谈，验证草案表现。未配置云端 API 时会直接报 503（本地推理不为沙箱买单）。
            </p>
            <div style={{ maxHeight: 260, overflow: 'auto', border: '1px solid var(--line)', borderRadius: 6, padding: 8, background: 'var(--bg-2)' }}>
              {chatLog.length === 0 && <div style={{ fontSize: 12, color: 'var(--dim)' }}>（还没有对话）</div>}
              {chatLog.map((m, i) => (
                <div key={i} style={{ marginBottom: 8, textAlign: m.who === 'me' ? 'right' : 'left' }}>
                  <div style={{
                    display: 'inline-block', maxWidth: '85%', padding: '6px 10px', borderRadius: 8, fontSize: 13,
                    background: m.who === 'me' ? 'var(--accent-soft)' : 'var(--bg-1)',
                    border: '1px solid var(--line)', whiteSpace: 'pre-wrap', textAlign: 'left',
                  }}>
                    {m.text}
                  </div>
                  {m.meta && <div style={{ fontSize: 10, color: m.meta === 'err' ? 'var(--err)' : 'var(--dim)', marginTop: 2 }}>{m.meta}</div>}
                </div>
              ))}
            </div>
            <div style={{ display: 'flex', gap: 8, marginTop: 8 }}>
              <input
                className="input"
                placeholder="对明天档人格说点什么…"
                value={chatText}
                onChange={e => setChatText(e.target.value)}
                onKeyDown={e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendChat() } }}
                style={{ flex: 1 }}
              />
              <button className="btn primary" disabled={chatBusy || !chatText.trim() || !pid} onClick={sendChat}>
                {chatBusy ? '思考中…' : '发送'}
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  )
}

function Info({ k, v }: { k: string; v: string }) {
  return (
    <div style={{ padding: '6px 10px', background: 'var(--bg-2)', borderRadius: 6 }}>
      <div style={{ fontSize: 10, color: 'var(--dim)', marginBottom: 2 }}>{k}</div>
      <div style={{ fontSize: 12, fontWeight: 600 }}>{v}</div>
    </div>
  )
}
