import { useCallback, useEffect, useRef, useState } from 'react'
import {
  listGroups, createGroup, joinGroup, leaveGroup, deleteGroup,
  groupChat, groupHistory, listPersonas, isMockMode,
  type Group, type GroupSummary, type GroupSession,
} from '../api'

const PCOLORS = ['#5aa7ff', '#b478ff', '#51d88a', '#ffb454', '#ff6b6b', '#f4d35e', '#4ecdc4', '#ff8fa3']

function pcolor(pid: string): string {
  let h = 0
  for (const c of pid) h = (h * 31 + c.charCodeAt(0)) >>> 0
  return PCOLORS[h % PCOLORS.length]
}

interface Message {
  id: number
  kind: 'user' | 'ai' | 'sys'
  who: string
  text: string
  isChain?: boolean
  round?: number
  subtopic?: string
}

/** 一场讨论的 transcript → 气泡消息（回放与实时共用同一套渲染）。 */
function sessionToMessages(s: GroupSession, startId: number): Message[] {
  const out: Message[] = []
  let id = startId
  if (s.topic && (s.mode === 'topic' || s.mode === 'free')) {
    out.push({ id: id++, kind: 'sys', who: '主持人',
      text: `主题：${s.topic}${s.subtopics?.length ? `（拆成 ${s.subtopics.length} 个子议题）` : ''}` })
  }
  for (const t of s.turns) {
    if (t.role === 'user') {
      out.push({ id: id++, kind: 'user', who: '你', text: t.text })
    } else {
      out.push({ id: id++, kind: 'ai', who: t.persona_id, text: t.text,
        round: t.round, subtopic: t.subtopic || undefined })
    }
  }
  return out
}

export default function GroupPage() {
  const [groups, setGroups] = useState<Record<string, Group>>({})
  // guest/user 拿到的是脱敏 `{gid: 成员数}`：单独存，展示为只读条目，
  // 不能过滤成 {} 后说"还没有讨论组"（那是把"无权看"说成"没有"）。
  const [maskedGroups, setMaskedGroups] = useState<Record<string, number>>({})
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [personas, setPersonas] = useState<string[]>([])
  const [activeGroup, setActiveGroup] = useState<string | null>(null)
  const [messages, setMessages] = useState<Message[]>([])
  const [input, setInput] = useState('')
  const [respondMode, setRespondMode] = useState<'random1' | 'random2' | 'random3'>('random1')
  const [selectedPersona, setSelectedPersona] = useState('')
  const [smart, setSmart] = useState(false)
  const [sending, setSending] = useState(false)
  const msgId = useRef(1)
  const chatEndRef = useRef<HTMLDivElement>(null)

  // ---- N2 星型讨论组 ----
  const [mode, setMode] = useState<'user' | 'topic' | 'free'>('user')
  const [topic, setTopic] = useState('')
  const [rounds, setRounds] = useState(3)
  const [sessionId, setSessionId] = useState('')
  const [summary, setSummary] = useState<GroupSummary | null>(null)
  // 当前发言人高亮：turn_start 点亮、turn_end 熄灭
  const [speaking, setSpeaking] = useState<string | null>(null)
  const [replaying, setReplaying] = useState(false)
  const wsRef = useRef<WebSocket | null>(null)

  // 表单状态
  const [newGid, setNewGid] = useState('')
  const [newName, setNewName] = useState('')
  const [newMembers, setNewMembers] = useState('')

  useEffect(() => {
    loadData()
  }, [])

  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [messages])

  const loadData = async () => {
    setLoading(true)
    try {
      const [gl, pl] = await Promise.all([listGroups(), listPersonas()])
      // listGroups 在 guest/user 下脱敏为 {gid: 成员数}——本页是管理向，只保留完整 Group 对象
      const full: Record<string, Group> = {}
      const masked: Record<string, number> = {}
      for (const [gid, v] of Object.entries(gl.groups || {})) {
        if (v && typeof v === 'object' && Array.isArray((v as Group).members)) full[gid] = v as Group
        else masked[gid] = typeof v === 'number' ? v : 0
      }
      setGroups(full)
      setMaskedGroups(masked)
      setPersonas((pl.personas || []).map(p => (typeof p === 'string' ? p : p.persona_id)))
      setError(null)
    } catch (e: any) {
      // 加载失败留在页面上可重试，不塞进聊天流（否则会被当成对话内容）
      setError(e?.message || String(e))
    } finally { setLoading(false) }
  }

  const pushSys = (text: string) => {
    setMessages((m) => [...m, { id: msgId.current++, kind: 'sys', who: '系统', text }])
  }

  const pushMsg = (kind: 'user' | 'ai', who: string, text: string, isChain = false) => {
    setMessages((m) => [...m, { id: msgId.current++, kind, who, text, isChain }])
  }

  // ---- 回放：进组/切组拉历史，刷新不再丢消息 ----
  const replay = useCallback(async (gid: string) => {
    setReplaying(true)
    setSummary(null)
    setSessionId('')
    setMessages([])
    try {
      const h = await groupHistory(gid, undefined, 1)
      const latest = h.sessions[0]
      if (!latest) {
        pushSys('这个组还没有讨论记录，说点什么开始吧')
        return
      }
      msgId.current = 1
      setMessages(sessionToMessages(latest, msgId.current))
      msgId.current += latest.turns.length + 2
      setSummary(latest.summary)
      setSessionId(latest.session_id)
    } catch (e: any) {
      pushSys('历史加载失败：' + (e.message || e))
    } finally {
      setReplaying(false)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // ---- /ws/group：订阅编排事件（当前发言人高亮 + 逐条气泡） ----
  useEffect(() => {
    if (!activeGroup || isMockMode()) return
    let sock: WebSocket
    try {
      const base = location.origin.replace(/^http/, 'ws')
      sock = new WebSocket(base + '/ws/group')
    } catch { return }
    wsRef.current = sock
    sock.onopen = () => sock.send(JSON.stringify({ type: 'join', group_id: activeGroup }))
    sock.onmessage = (ev) => {
      let d: any
      try { d = JSON.parse(ev.data) } catch { return }
      if (d.group_id && d.group_id !== activeGroup) return
      if (d.type === 'turn_start') setSpeaking(d.persona_id)
      else if (d.type === 'token') pushMsg('ai', d.persona_id, d.text)
      else if (d.type === 'turn_end') setSpeaking(null)
      else if (d.type === 'summary') setSummary(d.summary || null)
    }
    return () => {
      wsRef.current = null
      try { sock.close() } catch { /* ignore */ }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeGroup])

  // 切组时自动回放（含首次加载后选中的组）
  useEffect(() => {
    if (!activeGroup) { setMessages([]); setSummary(null); return }
    replay(activeGroup)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeGroup])

  const handleCreate = async () => {
    if (!newGid.trim()) { pushSys('先填组 id'); return }
    const members = newMembers.split(/[,，\s]+/).map((s) => s.trim()).filter(Boolean)
    try {
      await createGroup(newGid.trim(), newName.trim() || undefined, members)
      pushSys(`✓ 已建组 ${newGid}`)
      setNewGid(''); setNewName(''); setNewMembers('')
      setActiveGroup(newGid)
      await loadData()
    } catch (e: any) {
      pushSys('建组失败：' + (e.message || e))
    }
  }

  const handleJoin = async (pid: string) => {
    if (!activeGroup) { pushSys('先选一个组'); return }
    try {
      await joinGroup(activeGroup, pid)
      pushSys(`✓ ${pid} 加入 ${activeGroup}`)
      await loadData()
    } catch (e: any) {
      pushSys('加入失败：' + (e.message || e))
    }
  }

  const handleLeave = async (pid: string) => {
    if (!activeGroup) { pushSys('先选一个组'); return }
    try {
      await leaveGroup(activeGroup, pid)
      pushSys(`✓ ${pid} 离开 ${activeGroup}`)
      await loadData()
    } catch (e: any) {
      pushSys('移出失败：' + (e.message || e))
    }
  }

  const handleDelete = async () => {
    if (!activeGroup) { pushSys('先选一个组'); return }
    if (!confirm(`删除讨论组 ${activeGroup}？（组记忆保留在记忆库，只删登记表）`)) return
    try {
      await deleteGroup(activeGroup)
      pushSys(`✓ 已删 ${activeGroup}`)
      setActiveGroup(null)
      setMessages([])
      await loadData()
    } catch (e: any) {
      pushSys('删除失败：' + (e.message || e))
    }
  }

  const send = async () => {
    if (!activeGroup || sending) return
    // topic/free 用主题框；user 用输入框
    const isTalk = mode !== 'user'
    const topicText = topic.trim()
    // topic 必须有主题；free 可留空（后端兜底为「自由讨论」）
    if (mode === 'user' ? !input.trim() : (mode === 'topic' && !topicText)) return
    const text = isTalk ? (topicText || '自由讨论') : input.trim()
    if (!isTalk) setInput('')
    setSending(true)
    setSummary(null)

    let n = 1
    if (respondMode === 'random2') n = 2
    else if (respondMode === 'random3') n = 3

    // 主题讨论开场先本地落一条（WS 只推人格发言，不回推主题）
    if (isTalk) pushSys(mode === 'topic' ? `主持人拆题：${text}` : `自由讨论开场：${text}`)
    else pushMsg('user', '你', text)

    try {
      const resp = await groupChat({
        group_id: activeGroup,
        text: isTalk ? '' : text,
        n,
        persona_id: isTalk ? undefined : (selectedPersona || undefined),
        smart: isTalk ? true : smart,
        mode,
        topic: isTalk ? text : undefined,
        rounds: isTalk ? rounds : undefined,
        session_id: isTalk ? undefined : (sessionId || undefined),
      })
      if (resp.session_id) setSessionId(resp.session_id)
      if (resp.subtopics?.length) {
        pushSys('子议题：\n' + resp.subtopics.map((s, i) => `${i + 1}. ${s}`).join('\n'))
      }
      // topic/free 有 WS 时气泡已实时推过，只补断线兜底；user 模式后端不广播，总是走这里
      const wsOpen = wsRef.current?.readyState === WebSocket.OPEN
      if (!isTalk || !wsOpen) {
        for (const rep of (resp.turns || resp.replies || [])) {
          if (rep.ok && rep.reply) pushMsg('ai', rep.persona_id, rep.reply, rep.is_chain)
          else if (!rep.ok) pushSys(`✗ ${rep.persona_id} 回复失败：${rep.error || '未知'}`)
        }
      }
      if (resp.summary) setSummary(resp.summary)
    } catch (e: any) {
      pushSys('对话失败：' + (e.message || e))
    } finally {
      setSending(false)
      setSpeaking(null)
    }
  }

  const g = activeGroup ? groups[activeGroup] : null
  const remainingPersonas = g ? personas.filter((p) => !g.members.includes(p)) : personas
  const mock = isMockMode()

  return (
    <div style={{ display: 'flex', height: '100%' }}>
      {/* 左栏 */}
      <div style={{ width: 340, borderRight: '1px solid var(--border)', overflowY: 'auto', padding: 16 }}>
        {mock && (
          <div style={{ padding: '8px 12px', marginBottom: 12, background: 'rgba(138,92,246,.1)', borderRadius: 6, fontSize: 12, color: 'var(--dim)' }}>
            访客演示：可看讨论组列表，建组/聊天需登录
          </div>
        )}
        {!mock && (
        <div className="card">
          <h3>新建讨论组</h3>
          <input className="input" placeholder="组 id（字母数字_-）" value={newGid} onChange={(e) => setNewGid(e.target.value)} style={{ marginBottom: 8 }} />
          <input className="input" placeholder="展示名（可空）" value={newName} onChange={(e) => setNewName(e.target.value)} style={{ marginBottom: 8 }} />
          <input className="input" placeholder="初始成员（逗号分隔）" value={newMembers} onChange={(e) => setNewMembers(e.target.value)} style={{ marginBottom: 8 }} />
          <button className="btn primary w-full" onClick={handleCreate}>＋ 建组</button>
        </div>
        )}

        <div className="card">
          <h3>全部讨论组（{Object.keys(groups).length + Object.keys(maskedGroups).length}）</h3>
          {loading && <div className="text-dim" style={{ fontSize: 12 }}>加载中…</div>}
          {!loading && error && (
            <div style={{ color: 'var(--err)', fontSize: 12 }}>
              加载失败：{error}
              <button className="btn" style={{ marginLeft: 10, padding: '2px 10px', fontSize: 12 }} onClick={loadData}>重试</button>
            </div>
          )}
          {!loading && Object.keys(maskedGroups).length > 0 && (
            <div style={{ fontSize: 12, color: 'var(--warn)', marginBottom: 8 }}>
              当前身份只能看到讨论组数量，成员名单需登录后查看。
            </div>
          )}
          {Object.keys(maskedGroups).sort().map((gid) => (
            <div
              key={`masked-${gid}`}
              style={{ padding: '10px 12px', marginBottom: 8, borderRadius: 10, opacity: 0.75, border: '1px solid var(--border)' }}
            >
              <div style={{ fontWeight: 600, fontSize: 13 }}>{gid}</div>
              <div style={{ fontSize: 11, color: 'var(--fg-2)', marginTop: 2 }}>{maskedGroups[gid]} 人 · 名单不可见</div>
            </div>
          ))}
          {Object.keys(groups).sort().map((gid) => {
            const grp = groups[gid]
            return (
              <div
                key={gid}
                onClick={() => setActiveGroup(gid)}
                style={{
                  padding: '10px 12px', marginBottom: 8, borderRadius: 10, cursor: 'pointer',
                  border: `1px solid ${gid === activeGroup ? 'var(--accent)' : 'var(--border)'}`,
                  background: gid === activeGroup ? 'var(--accent-soft)' : 'transparent',
                }}
              >
                <div style={{ fontWeight: 600, fontSize: 13 }}>{grp.name}</div>
                <div style={{ fontSize: 11, color: 'var(--fg-2)', marginTop: 2 }}>{gid} · {grp.members.length} 人</div>
                <div style={{ marginTop: 4 }}>
                  {grp.members.map((m) => (
                    <span key={m} style={{ display: 'inline-flex', alignItems: 'center', gap: 4, background: 'var(--bg-2)', borderRadius: 99, padding: '2px 8px', fontSize: 11, margin: '2px 4px 0 0' }}>
                      <span style={{ width: 8, height: 8, borderRadius: '50%', background: pcolor(m) }} />
                      {m}
                    </span>
                  ))}
                </div>
              </div>
            )
          })}
          {!loading && !error && Object.keys(groups).length === 0 && Object.keys(maskedGroups).length === 0 && (
            <div className="text-dim" style={{ fontSize: 12 }}>还没有讨论组</div>
          )}
        </div>

        {g && (
          <div className="card">
            <h3>当前组管理</h3>
            <div className="flex gap-2" style={{ marginBottom: 8 }}>
              <select className="select" style={{ flex: 1 }} onChange={(e) => e.target.value && handleJoin(e.target.value)}>
                <option value="">拉入人格…</option>
                {remainingPersonas.map((p) => <option key={p} value={p}>{p}</option>)}
              </select>
            </div>
            <div className="flex gap-2" style={{ marginBottom: 8 }}>
              <select className="select" style={{ flex: 1 }} onChange={(e) => e.target.value && handleLeave(e.target.value)}>
                <option value="">移出人格…</option>
                {g.members.map((m) => <option key={m} value={m}>{m}</option>)}
              </select>
            </div>
            <button className="btn danger w-full" onClick={handleDelete}>删除当前组</button>
          </div>
        )}
      </div>

      {/* 右栏 */}
      <div style={{ flex: 1, display: 'flex', flexDirection: 'column' }}>
        <div style={{ flex: 1, overflowY: 'auto', padding: '16px 24px' }}>
          {!activeGroup && <div className="msg sys"><div className="bd">先选一个组，或在左侧建一个。</div></div>}
          {replaying && <div className="text-dim" style={{ fontSize: 12 }}>回放上一场讨论…</div>}
          {messages.map((m) => (
            <div
              key={m.id}
              className={`msg ${m.kind}`}
              style={speaking === m.who && m.kind === 'ai'
                ? { boxShadow: '0 0 0 2px var(--accent)', borderRadius: 12 } : undefined}
            >
              <div className="who">
                {m.kind === 'ai' && <span style={{ width: 8, height: 8, borderRadius: '50%', background: pcolor(m.who), display: 'inline-block' }} />}
                {m.who}
                {m.round ? <span className="badge" style={{ marginLeft: 4 }}>第 {m.round} 轮</span> : null}
                {m.isChain && <span className="badge" style={{ marginLeft: 4 }}>接话</span>}
              </div>
              <div className="bd" style={{ whiteSpace: 'pre-wrap' }}>{m.text}</div>
            </div>
          ))}
          {speaking && !messages.some((m) => m.who === speaking) && (
            <div className="msg ai">
              <div className="who">{speaking}<span className="badge" style={{ marginLeft: 4 }}>发言中…</span></div>
            </div>
          )}
          {summary && (
            <div className="card" style={{ marginTop: 12 }}>
              <h3>本场总结</h3>
              {summary.consensus.map((c, i) => (
                <div key={`c${i}`} style={{ fontSize: 13, marginBottom: 4 }}>共识：{c}</div>
              ))}
              {summary.divergence.map((d, i) => (
                <div key={`d${i}`} style={{ fontSize: 13, marginBottom: 4, color: 'var(--warn)' }}>分歧：{d}</div>
              ))}
              {summary.open_questions.length > 0 && (
                <div style={{ fontSize: 12, color: 'var(--dim)', marginTop: 6 }}>
                  待议：{summary.open_questions.slice(0, 4).join('；')}
                </div>
              )}
              <div style={{ fontSize: 11, color: 'var(--dim)', marginTop: 8 }}>
                {summary.support.length > 0 && <>支持：{summary.support.join('、')}　</>}
                {summary.oppose.length > 0 && <>反对：{summary.oppose.join('、')}　</>}
                {summary.neutral.length > 0 && <>未表态：{summary.neutral.join('、')}</>}
              </div>
            </div>
          )}
          <div ref={chatEndRef} />
        </div>

        {activeGroup && (
          <div style={{ padding: '12px 24px', borderTop: '1px solid var(--border)' }}>
            <div className="flex gap-2" style={{ marginBottom: 8 }}>
              <select className="select" style={{ width: 130 }} value={mode}
                onChange={(e) => setMode(e.target.value as 'user' | 'topic' | 'free')}>
                <option value="user">和人格聊</option>
                <option value="topic">主题讨论</option>
                <option value="free">自由讨论</option>
              </select>
              <select className="select" style={{ width: 120 }} value={respondMode} onChange={(e) => setRespondMode(e.target.value as any)}>
                <option value="random1">随机 1 人</option>
                <option value="random2">随机 2 人</option>
                <option value="random3">随机 3 人</option>
              </select>
              {mode === 'user' && (
                <select className="select" style={{ width: 140 }} value={selectedPersona} onChange={(e) => setSelectedPersona(e.target.value)}>
                  <option value="">（不指定）</option>
                  {g?.members.map((m) => <option key={m} value={m}>{m}</option>)}
                </select>
              )}
              {mode !== 'user' && (
                <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 12, color: 'var(--fg-2)' }}>
                  轮次 {rounds}
                  <input type="range" min={1} max={5} value={rounds}
                    onChange={(e) => setRounds(Number(e.target.value))} style={{ width: 90 }} />
                </label>
              )}
              {mode === 'user' && (
                <label style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: 12, color: 'var(--fg-2)' }}>
                  <input type="checkbox" checked={smart} onChange={(e) => setSmart(e.target.checked)} />
                  智能选人
                </label>
              )}
            </div>
            <div className="flex gap-2">
              {mode === 'user' ? (
                <textarea
                  className="textarea"
                  style={{ flex: 1 }}
                  placeholder="对讨论组说点什么…（Enter 发送，Shift+Enter 换行）"
                  value={input}
                  onChange={(e) => setInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send() }
                  }}
                />
              ) : (
                <textarea
                  className="textarea"
                  style={{ flex: 1 }}
                  placeholder={mode === 'topic'
                    ? '输入讨论主题（可用；分句拆子议题），人格们会围绕它逐轮发言…'
                    : '给个由头（可空），让人格们自己聊…'}
                  value={topic}
                  onChange={(e) => setTopic(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send() }
                  }}
                />
              )}
              <button className="btn primary" onClick={send} disabled={sending || replaying}>
                {sending ? (mode === 'user' ? '发送中…' : '讨论中…') : (mode === 'user' ? '发送' : '开聊')}
              </button>
            </div>
            {speaking && (
              <div style={{ fontSize: 11, color: 'var(--dim)', marginTop: 6 }}>{speaking} 正在发言…</div>
            )}
          </div>
        )}
      </div>
    </div>
  )
}
