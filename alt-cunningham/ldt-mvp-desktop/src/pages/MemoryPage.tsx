// 记忆浏览器（React 版）· 移植自 demo/memory.html
// 统计卡 + tabs（全部/事件/事实）+ /memory/list 列表 + 导出 MD/JSON + recall 检索

import { useEffect, useState, useCallback } from 'react'
import {
  memoryStats, memoryRecall, memoryRecallDetail, deleteMemory,
  whoami, isMockMode, getToken, ApiError,
  type MemoryStats, type RecallDetail,
} from '../api'
import { showToast } from '../components/Toast'

interface MemItem {
  kind: 'episodic' | 'semantic'; id?: number | string; text: string; ts?: number; salience?: number
  confidence?: number; emotion?: string; shareable?: boolean; archived?: boolean; profile?: string
}

const fmtTime = (ms?: number) => {
  if (!ms) return '—'
  const d = new Date(ms); const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getMonth() + 1}-${d.getDate()} ${p(d.getHours())}:${p(d.getMinutes())}`
}

export default function MemoryPage() {
  const [stats, setStats] = useState<MemoryStats | null>(null)
  const [query, setQuery] = useState('')
  const [result, setResult] = useState<{ text: string; elapsed_ms: number; truncated?: boolean } | null>(null)
  // 召回明细：逐条解释「为什么是它」。拿不到也不影响主链路（只少一屏解释）。
  const [detail, setDetail] = useState<RecallDetail | null>(null)
  const [searching, setSearching] = useState(false)
  const [kind, setKind] = useState<'all' | 'episodic' | 'semantic'>('all')
  const [items, setItems] = useState<MemItem[]>([])
  const [conn, setConn] = useState<boolean | null>(null)
  // 三态分离：403 = 权限不足（不是"没有数据"）；其他失败 = 错误态（可重试）；2xx 空列表才是空态
  const [role, setRole] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [denied, setDenied] = useState(false)

  const loadStats = useCallback(async () => {
    try { setStats(await memoryStats()); setConn(true) }
    catch (e) {
      if (e instanceof ApiError && e.status === 403) setDenied(true)
      else setConn(false)
    }
  }, [])

  const loadList = useCallback(async () => {
    setLoading(true)
    try {
      // 必须带身份令牌：否则后端按缺省 local/admin 处理，普通用户会看到管理员的全部记忆
      const token = getToken()
      const r = await fetch(`/api/memory/list?kind=${kind}&limit=80`, {
        cache: 'no-store',
        headers: token ? { 'X-Session-Token': token } : {},
      })
      if (r.status === 403) { setDenied(true); setItems([]); setError(null); return }
      if (!r.ok) {
        const body = await r.json().catch(() => ({}))
        const message = body?.error?.message || body?.detail || `HTTP ${r.status}`
        throw new Error(message)
      }
      const b = await r.json()
      setItems(b.items || [])
      setError(null)
    } catch (e: any) {
      setItems([])
      setError(e?.message || String(e))
    } finally { setLoading(false) }
  }, [kind])

  // 删除一条：确认后调 DELETE，成功后本地剔除并刷新统计（不必整页重载）
  const deleteOne = useCallback(async (m: MemItem) => {
    if (m.id === undefined) return
    const preview = m.text.length > 60 ? m.text.slice(0, 60) + '…' : m.text
    if (!window.confirm(`删除这条记忆？\n\n${preview}\n\n删除后不再参与检索，但审计会留下删除记录。`)) return
    try {
      await deleteMemory(m.kind, m.id)
      setItems(prev => prev.filter(x => !(x.kind === m.kind && x.id === m.id)))
      void loadStats()
      showToast('已删除这条记忆', 'ok')
    } catch (e: any) {
      showToast(`删除失败：${e?.message || e?.detail || e}`, 'err')
    }
  }, [loadStats])

  useEffect(() => { loadStats() }, [loadStats])
  useEffect(() => { loadList() }, [loadList])

  // 先拿身份，避免"无权限"被后面的 403 静默吞成空列表
  useEffect(() => {
    let alive = true
    whoami()
      .then(w => { if (alive) setRole(w.role) })
      .catch(() => { if (alive) setRole('guest') })
    return () => { alive = false }
  }, [])

  // 访客演示模式：记忆是 user+ 严格隔离，guest 不可见
  if (isMockMode()) {
    return (
      <div style={{ padding: 60, textAlign: 'center' }}>
        <div style={{ fontSize: 48, marginBottom: 16 }}>🔒</div>
        <h2>记忆对访客不可见</h2>
        <p style={{ color: 'var(--dim)' }}>记忆属个人数据严格隔离，需登录账号。</p>
      </div>
    )
  }

  // 403 / guest：权限态，不能落成"还没有记忆"
  if (denied || role === 'guest') {
    return (
      <div style={{ padding: 60, textAlign: 'center' }}>
        <div style={{ fontSize: 48, marginBottom: 16 }}>🔒</div>
        <h2>没有查看记忆的权限</h2>
        <p style={{ color: 'var(--dim)' }}>记忆按账号严格隔离，当前身份（{role || '访客'}）无权读取。</p>
      </div>
    )
  }

  const search = async () => {
    if (!query.trim() || searching) return
    setSearching(true)
    setDetail(null)
    try {
      const q = query.trim()
      const [r, d] = await Promise.all([
        memoryRecall(q),
        memoryRecallDetail(q).catch(() => null),
      ])
      setResult({ text: r.text, elapsed_ms: r.elapsed_ms, truncated: r.truncated })
      setDetail(d)
    } catch (e: any) {
      setResult({ text: '检索失败：' + (e.message || e), elapsed_ms: 0 })
    } finally { setSearching(false) }
  }

  // ---- 导出 ----
  const download = (name: string, content: string, mime: string) => {
    const blob = new Blob([content], { type: mime })
    const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = name
    document.body.appendChild(a); a.click(); a.remove()
    setTimeout(() => URL.revokeObjectURL(a.href), 800)
  }
  const exportMd = () => {
    if (!items.length) return
    const kindName = kind === 'episodic' ? '事件记忆' : kind === 'semantic' ? '事实记忆' : '全部记忆'
    let md = `# 数字分身 · ${kindName}回放\n\n导出时间：${new Date().toLocaleString('zh-CN')}  ·  共 ${items.length} 条\n\n---\n\n`
    items.forEach((m, i) => {
      const kn = m.kind === 'episodic' ? '事件' : '事实'
      const tags = [m.shareable ? '可公开' : null, m.archived ? '已归档' : null, m.profile || null].filter(Boolean).join(' · ')
      md += `## ${i + 1}. [${kn}] ${fmtTime(m.ts)}\n\n${m.text}\n\n`
      const meta: string[] = []
      if (m.salience !== undefined) meta.push(`显著度 ${(m.salience * 100).toFixed(0)}%`)
      if (m.confidence !== undefined) meta.push(`置信 ${(m.confidence * 100).toFixed(0)}%`)
      if (m.emotion) meta.push(`情绪 ${m.emotion}`)
      if (tags) meta.push(tags)
      if (meta.length) md += `> ${meta.join(' ｜ ')}\n\n`
      md += `---\n\n`
    })
    download(`memory-${kind}-${Date.now()}.md`, md, 'text/markdown;charset=utf-8')
  }
  const exportJson = () => {
    if (!items.length) return
    download(`memory-${kind}-${Date.now()}.json`,
      JSON.stringify({ exported_at: new Date().toISOString(), kind, count: items.length, items }, null, 2),
      'application/json;charset=utf-8')
  }

  return (
    <div>
      <div className="page-header">
        <h2>记忆浏览器</h2>
        <span className="sub">三层记忆 · 检索回放</span>
        <span className={`badge ${conn === null ? '' : conn ? 'ok' : 'err'}`} style={{ marginLeft: 'auto' }}>
          {conn === null ? '探测中…' : conn ? '后端在线' : '后端离线'}
        </span>
      </div>
      <div className="page-body">
        {stats && (
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(5, 1fr)', gap: 12, marginBottom: 20 }}>
            <StatCard label="事件记忆" value={stats.episodic} color="#5aa7ff" />
            <StatCard label="事实记忆" value={stats.semantic} color="#51d88a" />
            <StatCard label="已归档" value={stats.archived} color="#7a7a90" />
            <StatCard label="被拦截" value={stats.rejected_writes} color={stats.rejected_writes > 0 ? '#fbbf24' : '#4ade80'} />
            <StatCard label="总条数" value={stats.episodic + stats.semantic} color="#b478ff" />
          </div>
        )}

        <div className="card" style={{ marginBottom: 20 }}>
          <h3>检索记忆</h3>
          <div className="flex gap-2" style={{ marginBottom: 12 }}>
            <input className="input" style={{ flex: 1 }} placeholder="输入关键词检索记忆…" value={query} onChange={(e) => setQuery(e.target.value)}
              onKeyDown={(e) => { if (e.key === 'Enter') search() }} />
            <button className="btn primary" onClick={search} disabled={searching}>{searching ? '检索中…' : '检索'}</button>
          </div>
          {result && (
            <div>
              <div style={{ fontSize: 11, color: 'var(--fg-2)', marginBottom: 8 }}>
                耗时 {result.elapsed_ms}ms{result.truncated ? ' · 结果已按预算截断' : ''}
                {detail ? ` · 命中 ${detail.counts.total} 条（事件 ${detail.counts.episodic} / 事实 ${detail.counts.semantic}）` : ''}
              </div>

              {detail && detail.items.length > 0 && (
                <div style={{ marginBottom: 14 }}>
                  <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 10 }}>
                    {detail.summary.map(s => <span key={s} className="tag">{s}</span>)}
                    <span className="tag">范围 {detail.scope.persona_id || '全人格'}</span>
                  </div>
                  {detail.items.map(it => {
                    const bar = it.score > 0 ? Math.max(0, Math.min(1, it.score)) : Math.max(0, Math.min(1, it.salience))
                    return (
                      <div key={`${it.kind}-${it.row_id}`} style={{ padding: '10px 0', borderBottom: '1px dashed var(--border)' }}>
                        <div style={{ display: 'flex', gap: 6, alignItems: 'center', marginBottom: 4, flexWrap: 'wrap' }}>
                          <span className={`badge ${it.kind === 'episodic' ? '' : 'ok'}`} style={{ fontSize: 11 }}>
                            {it.kind === 'episodic' ? '事件' : '事实'}
                          </span>
                          {it.reasons.map(r => <span key={r} className="tag">{r}</span>)}
                          <span style={{ marginLeft: 'auto', fontSize: 11, color: 'var(--fg-2)' }}>
                            {it.age_days < 1 ? '今天' : `${it.age_days} 天前`}
                          </span>
                        </div>
                        <div style={{ fontSize: 13, lineHeight: 1.6 }}>{it.text}</div>
                        <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginTop: 6 }}>
                          <div style={{ flex: '0 0 120px', height: 4, borderRadius: 2, background: 'var(--bg-2)' }}>
                            <div style={{ width: `${bar * 100}%`, height: '100%', borderRadius: 2, background: 'var(--accent)' }} />
                          </div>
                          <span style={{ fontSize: 11, color: 'var(--fg-2)' }}>{it.why}</span>
                        </div>
                      </div>
                    )
                  })}
                </div>
              )}

              <details>
                <summary style={{ fontSize: 11, color: 'var(--fg-2)', cursor: 'pointer', marginBottom: 6 }}>
                  模型实际看到的上下文
                </summary>
                <div style={{ background: 'var(--bg-2)', borderRadius: 10, padding: 16, fontSize: 13, lineHeight: 1.7, whiteSpace: 'pre-wrap' }}>
                  {result.text || '（无命中）'}
                </div>
              </details>
            </div>
          )}
        </div>

        <div className="card">
          <div style={{ display: 'flex', gap: 4, marginBottom: 12, alignItems: 'center' }}>
            {([['all', '全部'], ['episodic', '事件'], ['semantic', '事实']] as const).map(([k, label]) => (
              <button key={k} className={`btn ${kind === k ? 'primary' : ''}`} style={{ padding: '5px 14px', fontSize: 12 }} onClick={() => setKind(k)}>{label}</button>
            ))}
            <span style={{ marginLeft: 'auto', display: 'flex', gap: 6 }}>
              <button className="btn" style={{ padding: '4px 10px', fontSize: 12 }} onClick={exportMd} title="导出 Markdown">⬇ 导出 MD</button>
              <button className="btn" style={{ padding: '4px 10px', fontSize: 12 }} onClick={exportJson} title="导出 JSON">⬇ 导出 JSON</button>
            </span>
          </div>
          {loading && items.length === 0 && <div style={{ color: 'var(--fg-2)', fontSize: 12, padding: 8 }}>加载中…</div>}
          {!loading && error && (
            <div style={{ color: 'var(--err)', fontSize: 12, padding: 8 }}>
              读取失败：{error}
              <button className="btn" style={{ marginLeft: 10, padding: '2px 10px', fontSize: 12 }} onClick={loadList}>重试</button>
            </div>
          )}
          {!loading && !error && items.length === 0 && <div style={{ color: 'var(--fg-2)', fontSize: 12, padding: 8 }}>这一层还没有记忆</div>}
          {items.map((m, i) => (
            <div key={i} style={{ padding: '10px 0', borderBottom: '1px dashed var(--border)' }}>
              <div style={{ display: 'flex', gap: 6, alignItems: 'center', marginBottom: 4, flexWrap: 'wrap' }}>
                <span className={`badge ${m.kind === 'episodic' ? '' : 'ok'}`} style={{ fontSize: 11 }}>{m.kind === 'episodic' ? '事件' : '事实'}</span>
                {m.shareable && <span className="badge" style={{ fontSize: 11 }}>可公开</span>}
                {m.archived && <span className="badge warn" style={{ fontSize: 11 }}>已归档</span>}
                {m.profile && <span className="badge" style={{ fontSize: 11 }}>{m.profile}</span>}
                <span style={{ marginLeft: 'auto', fontSize: 11, color: 'var(--fg-2)' }}>{fmtTime(m.ts)}</span>
              </div>
              <div style={{ fontSize: 13, lineHeight: 1.6 }}>{m.text}</div>
              <div style={{ fontSize: 11, color: 'var(--fg-2)', marginTop: 4, display: 'flex', gap: 12 }}>
                {m.kind === 'episodic' && m.salience !== undefined && <span>显著度 <b>{(m.salience * 100).toFixed(0)}%</b></span>}
                {m.kind === 'semantic' && m.confidence !== undefined && <span>置信 <b>{(m.confidence * 100).toFixed(0)}%</b></span>}
                {m.emotion && <span>情绪 {m.emotion}</span>}
                <button
                  className="btn"
                  style={{ marginLeft: 'auto', padding: '1px 8px', fontSize: 11 }}
                  title="删除这条记忆（不再参与检索；审计留痕）"
                  onClick={() => void deleteOne(m)}
                >删除</button>
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  )
}

function StatCard({ label, value, color }: { label: string; value: number; color: string }) {
  return (
    <div className="card" style={{ textAlign: 'center', padding: 12 }}>
      <div style={{ fontSize: 26, fontWeight: 700, color }}>{value}</div>
      <div style={{ fontSize: 12, color: 'var(--fg-2)', marginTop: 4 }}>{label}</div>
    </div>
  )
}
