import { useEffect, useMemo, useState } from 'react'

import {
  ApiError,
  applyProposal,
  createProposal,
  discardProposal,
  getProposal,
  getProposalJob,
  getProposalList,
  isMockMode,
  getProposalSnapshots,
  getProposalToday,
  listPersonas,
  rollbackProposal,
  type ProposalDetail,
  type ProposalJob,
  type ProposalSummary,
  type SnapshotItem,
  type TodayState,
} from '../api'
import { showToast } from '../components/Toast'

/** 状态 → 徽标文案与颜色。终态用灰、可合入用绿、被拒用红。 */
const STATUS: Record<string, { text: string; color: string }> = {
  ready: { text: '待裁决', color: 'var(--ok)' },
  applied: { text: '已合入', color: 'var(--ok)' },
  rolled_back: { text: '已回滚', color: 'var(--warn)' },
  discarded: { text: '已丢弃', color: 'var(--fg-2)' },
  rejected: { text: '门禁拒绝', color: 'var(--err)' },
  tests_failed: { text: '测试未过', color: 'var(--err)' },
  review_rejected: { text: '预审否决', color: 'var(--err)' },
  draft: { text: '草稿', color: 'var(--fg-2)' },
}

function statusOf(s: string) {
  return STATUS[s] || { text: s || '未知', color: 'var(--fg-2)' }
}

/** 按 diff 行首字符着色。只为看清改动，不做语法高亮（那是另一件事）。 */
function DiffView({ diff }: { diff: string }) {
  const lines = useMemo(() => diff.split('\n').slice(0, 800), [diff])
  if (!diff) return <div style={{ color: 'var(--fg-2)', fontSize: 12 }}>（无 diff）</div>
  return (
    <pre
      style={{
        margin: 0, padding: 12, background: 'var(--bg-0)', border: '1px solid var(--border)',
        borderRadius: 8, fontSize: 12, lineHeight: 1.55, overflow: 'auto', maxHeight: 460,
        fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace',
      }}
    >
      {lines.map((ln, i) => {
        const added = ln.startsWith('+') && !ln.startsWith('+++')
        const removed = ln.startsWith('-') && !ln.startsWith('---')
        const meta = ln.startsWith('@@') || ln.startsWith('diff ') || ln.startsWith('index ')
        return (
          <div
            key={i}
            style={{
              color: added ? 'var(--ok)' : removed ? 'var(--err)'
                : meta ? 'var(--accent)' : 'var(--fg-1)',
              background: added ? 'rgba(74,222,128,0.07)'
                : removed ? 'rgba(248,113,113,0.07)' : 'transparent',
              whiteSpace: 'pre-wrap', wordBreak: 'break-word',
            }}
          >
            {ln || ' '}
          </div>
        )
      })}
    </pre>
  )
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div style={{ display: 'flex', gap: 8, fontSize: 12, marginBottom: 4 }}>
      <span style={{ color: 'var(--fg-2)', minWidth: 64, flexShrink: 0 }}>{label}</span>
      <span style={{ color: 'var(--fg-1)', wordBreak: 'break-word' }}>{children}</span>
    </div>
  )
}

const inputStyle: React.CSSProperties = {
  width: '100%', boxSizing: 'border-box', padding: '6px 10px', fontSize: 12,
  background: 'var(--bg-0)', color: 'var(--fg-0)',
  border: '1px solid var(--border)', borderRadius: 6,
}

/** 发起提案：提交后立刻返回 job_id，生成在后台跑，这里只负责轮询。 */
function CreateForm({ onDone }: { onDone: (proposalId: string) => void }) {
  const [open, setOpen] = useState(false)
  const [personas, setPersonas] = useState<string[]>([])
  const [persona, setPersona] = useState('')
  const [task, setTask] = useState('')
  const [files, setFiles] = useState('')
  const [tests, setTests] = useState('')
  const [patch, setPatch] = useState(true)
  const [job, setJob] = useState<ProposalJob | null>(null)
  const [submitting, setSubmitting] = useState(false)

  useEffect(() => {
    if (!open || personas.length) return
    void (async () => {
      try {
        const res = await listPersonas()
        const ids = res.personas.map((p) => (typeof p === 'string' ? p : p.persona_id))
        setPersonas(ids)
        if (!persona && ids.length) setPersona(ids.includes('johnny') ? 'johnny' : ids[0])
      } catch { /* 拿不到就手填 */ }
    })()
  }, [open])

  // 轮询：2 秒一次，终态停
  useEffect(() => {
    if (!job || job.status === 'done' || job.status === 'failed') return
    const t = setTimeout(async () => {
      try {
        const next = await getProposalJob(job.job_id)
        setJob(next)
        if (next.status === 'done' && next.proposal_id) {
          showToast('提案已生成', 'ok')
          onDone(next.proposal_id)
        } else if (next.status === 'failed') {
          showToast(`生成失败：${next.error}`, 'err', 0)
        }
      } catch { /* 网络抖动继续轮询 */ }
    }, 2000)
    return () => clearTimeout(t)
  }, [job])

  async function submit() {
    const fl = files.split(/[\n,]/).map((s) => s.trim()).filter(Boolean)
    if (!persona || task.trim().length < 6 || !fl.length) {
      showToast('人格、任务（≥6 字）、目标文件都要填', 'err')
      return
    }
    setSubmitting(true)
    try {
      const r = await createProposal({
        persona_id: persona,
        task: task.trim(),
        files: fl,
        tests: tests.split(/[\n,]/).map((s) => s.trim()).filter(Boolean),
        patch,
      })
      setJob({ ok: true, job_id: r.job_id, status: 'queued', proposal_id: '', error: '' })
      showToast(r.note || '已排队', 'info')
    } catch (e) {
      showToast(`提交失败：${e instanceof Error ? e.message : String(e)}`, 'err', 0)
    } finally { setSubmitting(false) }
  }

  const running = job?.status === 'queued' || job?.status === 'running'

  return (
    <div style={{ marginTop: 10, borderTop: '1px solid var(--border)', paddingTop: 10 }}>
      <button className="btn" onClick={() => setOpen(!open)}>
        {open ? '收起' : '发起提案'}
      </button>
      {open && (
        <div style={{ marginTop: 10, display: 'grid', gap: 8 }}>
          <div style={{ display: 'grid', gridTemplateColumns: '160px 1fr', gap: 8 }}>
            <select value={persona} onChange={(e) => setPersona(e.target.value)}
                    style={inputStyle}>
              {!personas.length && <option value="">（手填 id）</option>}
              {personas.map((p) => <option key={p} value={p}>{p}</option>)}
            </select>
            <input value={task} onChange={(e) => setTask(e.target.value)}
                   placeholder="要解决什么问题（一句话，越具体越好）" style={inputStyle} />
          </div>
          <input value={files} onChange={(e) => setFiles(e.target.value)}
                 placeholder="目标文件（仓库相对路径，逗号分隔）：ldt-mvp/services/api/routers/room.py"
                 style={inputStyle} />
          <input value={tests} onChange={(e) => setTests(e.target.value)}
                 placeholder="可选：测试目标 tests/test_api_room.py（留空则不跑测试）"
                 style={inputStyle} />
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, fontSize: 12 }}>
            <label style={{ display: 'flex', alignItems: 'center', gap: 6, color: 'var(--fg-1)' }}>
              <input type="checkbox" checked={patch} onChange={(e) => setPatch(e.target.checked)} />
              定点替换（大文件必开，否则会被输出上限截断）
            </label>
            <button className="btn primary" disabled={submitting || running} onClick={submit}
                    style={{ marginLeft: 'auto', opacity: submitting || running ? 0.5 : 1 }}>
              {submitting ? '提交中…' : running ? '生成中…' : '提交'}
            </button>
          </div>
          {job && (
            <div style={{ fontSize: 12, color: running ? 'var(--warn)' : 'var(--fg-2)' }}>
              {job.status === 'queued' && '已排队，等待执行…'}
              {job.status === 'running' && '正在生成 + 跑门禁 + 跑测试（几十秒）…'}
              {job.status === 'done' && `完成：${job.proposal_id}`}
              {job.status === 'failed' && `失败：${job.error}`}
            </div>
          )}
        </div>
      )}
    </div>
  )
}

export default function ProposalPage() {
  const [items, setItems] = useState<ProposalSummary[]>([])
  const [sel, setSel] = useState('')
  const [detail, setDetail] = useState<ProposalDetail | null>(null)
  const [denied, setDenied] = useState(false)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const [filter, setFilter] = useState('')
  const [snaps, setSnaps] = useState<SnapshotItem[]>([])
  const [showSnaps, setShowSnaps] = useState(false)
  const [today, setToday] = useState<TodayState | null>(null)

  async function loadToday() {
    try { setToday(await getProposalToday()) } catch { /* 拿不到就不显示 */ }
  }

  async function loadSnaps() {
    try {
      const r = await getProposalSnapshots()
      setSnaps(r.items)
    } catch { /* 拿不到就不展示 */ }
  }

  async function loadList() {
    setLoading(true)
    setErr(null)
    try {
      const res = await getProposalList()
      setItems(res.items)
      setDenied(false)
      if (!sel && res.items.length) setSel(res.items[0].proposal_id)
    } catch (e) {
      if (e instanceof ApiError && e.status === 403) setDenied(true)
      else setErr(e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }

  async function loadDetail(id: string) {
    if (!id) { setDetail(null); return }
    try {
      setDetail(await getProposal(id))
    } catch (e) {
      setDetail(null)
      showToast(`读取提案失败：${e instanceof Error ? e.message : String(e)}`, 'err')
    }
  }

  useEffect(() => { void loadList(); void loadToday() }, [])
  useEffect(() => { void loadDetail(sel) }, [sel])

  const shown = useMemo(() => {
    const q = filter.trim().toLowerCase()
    if (!q) return items
    return items.filter((it) =>
      it.proposal_id.toLowerCase().includes(q)
      || it.persona_id.toLowerCase().includes(q)
      || (it.task || '').toLowerCase().includes(q))
  }, [items, filter])

  async function onApply() {
    if (!detail || !detail.can_apply) return
    if (!window.confirm(
      `合入这笔提案？\n\n${detail.added}+ / ${detail.removed}- 行\n`
      + '合入只写工作区、不自动提交；失败则整笔不生效。')) return
    setBusy(true)
    try {
      const r = await applyProposal(detail.proposal_id)
      showToast(r.detail || '已合入工作区（未提交）', 'ok')
      await loadList()
      await loadDetail(detail.proposal_id)
    } catch (e) {
      showToast(`合入失败：${e instanceof Error ? e.message : String(e)}`, 'err', 0)
    } finally { setBusy(false) }
  }

  async function onDiscard() {
    if (!detail || !detail.can_discard) return
    if (!window.confirm('丢弃这笔提案？worktree 会被删掉，主工作区本来就没被碰过。')) return
    setBusy(true)
    try {
      await discardProposal(detail.proposal_id)
      showToast('已丢弃', 'info')
      await loadList()
      await loadDetail(detail.proposal_id)
    } catch (e) {
      showToast(`丢弃失败：${e instanceof Error ? e.message : String(e)}`, 'err')
    } finally { setBusy(false) }
  }

  async function onRollback() {
    if (!detail || detail.status !== 'applied') return
    if (!window.confirm(
      '回滚这次合入？\n\n只会把「这笔提案碰过的文件」恢复到合入前，'
      + '你手上别的未提交改动不会被碰。')) return
    setBusy(true)
    try {
      const r = await rollbackProposal(detail.proposal_id)
      showToast(r.detail || '已回滚', 'ok', 0)
      await loadList()
      await loadDetail(detail.proposal_id)
      void loadSnaps()
    } catch (e) {
      showToast(`回滚失败：${e instanceof Error ? e.message : String(e)}`, 'err', 0)
    } finally { setBusy(false) }
  }

  if (isMockMode()) {
    return (
      <div className="card">
        <h3>明天档 · 提案裁决</h3>
        <p style={{ color: 'var(--fg-2)' }}>演示模式看不到真实提案（读的是本机 out/proposals）。</p>
      </div>
    )
  }

  if (denied) {
    return (
      <div className="card">
        <h3>没有查看提案的权限</h3>
        <p style={{ color: 'var(--fg-2)', fontSize: 13 }}>
          提案会改动项目本身，只有管理员可以查看与裁决。
        </p>
      </div>
    )
  }

  return (
    <div>
      <div className="card" style={{ marginBottom: 14 }}>
        <h3 style={{ marginTop: 0 }}>明天档 · 提案裁决</h3>
        <p style={{ color: 'var(--fg-2)', fontSize: 13, margin: 0, lineHeight: 1.7 }}>
          提案由人格在<strong>隔离 worktree</strong> 里生成，主工作区一行都没被碰过。
          合入走 <code>git apply</code>，失败则整笔不生效；合入后仍需人工提交。
          <br />
          只有「待裁决」可以合入——被预审否决的提案不能在这里翻案，要推翻预审得重新提案。
        </p>
        {today && (
          <div style={{
            display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)',
            gap: 10, marginTop: 12,
          }}>
            {[
              {
                k: '昨天 · 可退回',
                v: `${today.snapshots.count} 个快照`,
                d: today.snapshots.latest_ts
                  ? `最近 ${new Date(today.snapshots.latest_ts).toLocaleString()}`
                  : '合入时自动生成',
                c: '#c084fc',
              },
              {
                k: '今天 · 当前基线',
                v: today.code.branch && today.code.head
                  ? `${today.code.branch}@${today.code.head}` : '（读不到 git）',
                d: (today.code.dirty_files
                  ? `${today.code.dirty_files} 个文件未提交（${today.code.staged_files} 已暂存）`
                  : '工作区干净')
                  + (today.tests
                    ? ` · 测试 ${today.tests.passed} passed`
                      + (today.tests.failed ? ` / ${today.tests.failed} failed` : '')
                      + (today.tests.stale ? '（超过 24h）' : '')
                    : ' · 无测试基线'),
                c: '#5aa7ff',
              },
              {
                k: '明天 · 待裁决',
                v: `${today.proposals.ready} 笔`,
                d: today.proposals.applied_uncommitted
                  ? `另有 ${today.proposals.applied_uncommitted} 笔已合入待提交`
                  : '没有已合入未提交的改动',
                c: '#fb923c',
              },
            ].map((x) => (
              <div
                key={x.k}
                style={{
                  background: 'var(--bg-0)', border: '1px solid var(--border)',
                  borderRadius: 8, padding: '8px 10px',
                }}
              >
                <div style={{ fontSize: 11, color: x.c }}>{x.k}</div>
                <div style={{
                  fontSize: 15, color: 'var(--fg-0)', marginTop: 2,
                  fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace',
                }}>
                  {x.v}
                </div>
                <div style={{ fontSize: 11, color: 'var(--fg-2)', marginTop: 2 }}>{x.d}</div>
              </div>
            ))}
          </div>
        )}
        <CreateForm onDone={async (pid) => {
          await loadList()
          setSel(pid)
        }} />
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: 'minmax(260px, 320px) 1fr', gap: 14 }}>
        {/* 左：列表 */}
        <div className="card" style={{ padding: 0, alignSelf: 'start' }}>
          <div style={{ padding: '10px 12px', borderBottom: '1px solid var(--border)' }}>
            <input
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
              placeholder="按编号/人格/任务筛"
              style={{
                width: '100%', boxSizing: 'border-box', padding: '6px 10px', fontSize: 12,
                background: 'var(--bg-0)', color: 'var(--fg-0)',
                border: '1px solid var(--border)', borderRadius: 6,
              }}
            />
            <div style={{ color: 'var(--fg-2)', fontSize: 11, marginTop: 6 }}>
              {loading ? '加载中…' : `${shown.length} / ${items.length} 笔`}
            </div>
          </div>
          <div style={{ maxHeight: '62vh', overflow: 'auto' }}>
            {!loading && !shown.length && (
              <div style={{ padding: 16, color: 'var(--fg-2)', fontSize: 12 }}>
                {err ? `读取失败：${err}` : '还没有提案。用 scripts/propose_code_change.py 生成一笔。'}
              </div>
            )}
            {shown.map((it) => {
              const st = statusOf(it.status)
              const active = it.proposal_id === sel
              return (
                <button
                  key={it.proposal_id}
                  onClick={() => setSel(it.proposal_id)}
                  style={{
                    display: 'block', width: '100%', textAlign: 'left', cursor: 'pointer',
                    padding: '10px 12px', background: active ? 'var(--accent-soft)' : 'transparent',
                    border: 'none', borderBottom: '1px solid var(--border)', color: 'inherit',
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', gap: 6 }}>
                    <span style={{ fontSize: 12, color: 'var(--fg-0)' }}>{it.persona_id}</span>
                    <span style={{ fontSize: 11, color: st.color }}>{st.text}</span>
                  </div>
                  <div style={{ fontSize: 11, color: 'var(--fg-2)', margin: '4px 0' }}>
                    {(it.task || '').slice(0, 56)}
                  </div>
                  <div style={{ fontSize: 11, color: 'var(--fg-2)' }}>
                    <span style={{ color: 'var(--ok)' }}>+{it.added}</span>{' '}
                    <span style={{ color: 'var(--err)' }}>−{it.removed}</span>
                    {it.intent_change && <span style={{ color: 'var(--warn)' }}> · 目标变更</span>}
                    {it.review_verdict === 'reject' && <span style={{ color: 'var(--err)' }}> · 预审否决</span>}
                  </div>
                </button>
              )
            })}
          </div>
        </div>

        {/* 右：详情 */}
        <div className="card">
          {!detail && (
            <div style={{ color: 'var(--fg-2)', fontSize: 13 }}>
              左侧选一笔提案看详情。
            </div>
          )}
          {detail && (
            <>
              <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 10 }}>
                <h3 style={{ margin: 0 }}>{detail.proposal_id}</h3>
                <span style={{ fontSize: 12, color: statusOf(detail.status).color }}>
                  {statusOf(detail.status).text}
                </span>
                <span style={{ marginLeft: 'auto', display: 'flex', gap: 8 }}>
                  <button
                    className="btn primary"
                    disabled={!detail.can_apply || busy}
                    onClick={onApply}
                    style={{ opacity: detail.can_apply ? 1 : 0.45 }}
                  >
                    {busy ? '处理中…' : '合入工作区'}
                  </button>
                  {detail.status === 'applied' && (
                    <button
                      className="btn danger"
                      disabled={busy}
                      onClick={onRollback}
                    >
                      回滚这次合入
                    </button>
                  )}
                  <button
                    className="btn danger-soft"
                    disabled={!detail.can_discard || busy}
                    onClick={onDiscard}
                    style={{ opacity: detail.can_discard ? 1 : 0.45 }}
                  >
                    丢弃
                  </button>
                </span>
              </div>

              <Row label="人格">
                {detail.persona_id}
                <span style={{ color: 'var(--fg-2)' }}>（{detail.stance} 档）</span>
              </Row>
              <Row label="任务">{detail.task}</Row>
              <Row label="改动">
                <span style={{ color: 'var(--ok)' }}>+{detail.added}</span>{' '}
                <span style={{ color: 'var(--err)' }}>−{detail.removed}</span>
                {'  ·  '}{detail.files.join('、') || '（无）'}
              </Row>
              <Row label="门禁">
                {detail.gate_ok ? '通过' : '拒绝'}
                {detail.gate_reasons.length > 0 && (
                  <ul style={{ margin: '4px 0 0', paddingLeft: 18 }}>
                    {detail.gate_reasons.map((r, i) => (
                      <li key={i} style={{ color: 'var(--err)' }}>{r}</li>
                    ))}
                  </ul>
                )}
              </Row>
              <Row label="测试">{detail.tests?.summary || '未运行'}</Row>

              {detail.intent_change && (
                <div style={{
                  margin: '10px 0', padding: '8px 10px', borderRadius: 6,
                  background: 'rgba(251,191,36,0.1)', border: '1px solid rgba(251,191,36,0.35)',
                  fontSize: 12, color: 'var(--warn)',
                }}>
                  目标变更：{detail.intent_files.join('、')} —— 改的是「要做什么」，
                  会改变后续所有改动的判断基准。
                </div>
              )}

              {detail.review?.verdict && (
                <div style={{ margin: '10px 0' }}>
                  <div style={{
                    fontSize: 12, marginBottom: 4,
                    color: detail.review.verdict === 'reject' ? 'var(--err)' : 'var(--fg-1)',
                  }}>
                    语义预审：{detail.review.verdict}
                    <span style={{ color: 'var(--fg-2)' }}>（{detail.review.reviewer || '-'}）</span>
                  </div>
                  <ul style={{ margin: 0, paddingLeft: 18, fontSize: 12, color: 'var(--fg-1)' }}>
                    {(detail.review.reasons || []).map((r, i) => <li key={i}>{r}</li>)}
                  </ul>
                </div>
              )}

              {detail.risks.length > 0 && (
                <div style={{ margin: '10px 0' }}>
                  <div style={{ fontSize: 12, color: 'var(--warn)', marginBottom: 4 }}>风险标注</div>
                  <ul style={{ margin: 0, paddingLeft: 18, fontSize: 12, color: 'var(--fg-1)' }}>
                    {detail.risks.map((r, i) => <li key={i}>{r}</li>)}
                  </ul>
                </div>
              )}

              {!detail.worktree_alive && detail.status === 'ready' && (
                <div style={{ fontSize: 12, color: 'var(--err)', marginBottom: 8 }}>
                  worktree 已不存在（可能被清理），这笔无法合入，只能丢弃。
                </div>
              )}

              <div style={{ marginTop: 12 }}>
                <div style={{ fontSize: 12, color: 'var(--fg-2)', marginBottom: 6 }}>改动内容</div>
                <DiffView diff={detail.diff} />
              </div>
            </>
          )}
        </div>
      </div>

      {/* 昨天：每次合入前自动打的文件快照，是「退回去」的落点 */}
      <div className="card" style={{ marginTop: 14 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
          <h3 style={{ margin: 0 }}>昨天 · 合入前快照</h3>
          <span style={{ fontSize: 12, color: 'var(--fg-2)' }}>
            {snaps.length ? `${snaps.length} 个可退回的落点` : '还没有快照（合入时自动生成）'}
          </span>
          <button
            className="btn"
            style={{ marginLeft: 'auto' }}
            onClick={async () => {
              const next = !showSnaps
              setShowSnaps(next)
              if (next) await loadSnaps()
            }}
          >
            {showSnaps ? '收起' : '展开'}
          </button>
        </div>
        {showSnaps && (
          <div style={{ marginTop: 10, fontSize: 12 }}>
            {!snaps.length && (
              <div style={{ color: 'var(--fg-2)' }}>
                还没有快照。每次合入前会自动把目标文件拷一份到这里，回滚只动那些文件。
              </div>
            )}
            {snaps.map((s) => (
              <div
                key={s.snap_id}
                style={{
                  display: 'flex', gap: 10, padding: '6px 0',
                  borderBottom: '1px solid var(--border)', alignItems: 'baseline',
                }}
              >
                <span style={{ color: 'var(--fg-2)', minWidth: 132 }}>
                  {new Date(s.ts).toLocaleString()}
                </span>
                <span style={{ color: 'var(--fg-0)', minWidth: 190 }}>{s.proposal_id}</span>
                <span style={{ color: 'var(--fg-1)', flex: 1, wordBreak: 'break-all' }}>
                  {s.files.join('、')}
                </span>
                <span style={{ color: 'var(--fg-2)', fontFamily: 'ui-monospace, monospace' }}>
                  {(s.head || '').slice(0, 8)}
                </span>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
