import { useEffect, useState } from 'react'
import { health, memoryStats, pipelineLog, pipelineRun, pipelineStatus, roomFans, whoami, isMockMode, type HealthResponse, type MemoryStats, type PipelineLog, type PipelineStatus } from '../api'

export default function StatusPage() {
  const [h, setH] = useState<HealthResponse | null>(null)
  const [mem, setMem] = useState<MemoryStats | null>(null)
  const [pipe, setPipe] = useState<PipelineStatus | null>(null)
  const [fans, setFans] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [role, setRole] = useState<string>('guest')
  const [roleLoaded, setRoleLoaded] = useState(false)
  // 流水线：步骤日志按 key 缓存，正在跑的步骤每 2s 轮询一次 tail
  const [stepLog, setStepLog] = useState<Record<string, PipelineLog>>({})
  const [busyStep, setBusyStep] = useState('')
  const [openStep, setOpenStep] = useState('')
  const mock = isMockMode()

  const refresh = async () => {
    setLoading(true)
    try {
      // 访客演示模式：只拉 health（公开）；memory/pipeline/fans 是 user+/admin，不拉
      if (mock) {
        setH(await health())
        setMem(null); setPipe(null); setFans(0)
      } else {
        const [healthData, memData, pipeData, fansData] = await Promise.all([
          health(), memoryStats(), pipelineStatus(), roomFans(1),
        ])
        setH(healthData)
        setMem(memData)
        setPipe(pipeData)
        setFans(fansData.fans?.length || 0)
      }
      setError(null)
    } catch (e: any) {
      // 失败不能只 console.error：卡片空白会被读成"一切正常"
      setError(e?.message || String(e))
      console.error(e)
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    refresh()
    whoami().then(w => { setRole(w.role); setRoleLoaded(true) }).catch(() => { setRole('guest'); setRoleLoaded(true) })
    const h = setInterval(refresh, 10000)
    return () => clearInterval(h)
  }, [])

  // 读某步骤的最新日志；正在跑的步骤由下面的 effect 持续轮询
  const loadLog = async (step: string) => {
    try {
      const d = await pipelineLog(step)
      setStepLog(s => ({ ...s, [step]: d }))
    } catch { /* 无权限 / 离线：保持原样 */ }
  }

  const runStep = async (step: string) => {
    setBusyStep(step)
    try {
      await pipelineRun(step)
      setOpenStep(step)
      await loadLog(step)
      refresh()
    } catch (e) {
      console.error(e)
    } finally {
      setBusyStep('')
    }
  }

  // 只轮询 running=true 的步骤。依赖用 key 串，避免每次 setStepLog 都重建定时器
  const runningKeys = Object.entries(stepLog).filter(([, v]) => v.running).map(([k]) => k).join(',')
  useEffect(() => {
    if (!runningKeys) return
    const ids = runningKeys.split(',')
    const t = setInterval(() => { ids.forEach(k => loadLog(k)) }, 2000)
    return () => clearInterval(t)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runningKeys])

  // 状态仪表盘是管理员级（含资源路径/降级链/记忆统计等敏感信息）
  if (roleLoaded && role !== 'admin') {
    return (
      <div style={{ padding: 60, textAlign: 'center' }}>
        <div style={{ fontSize: 48, marginBottom: 16 }}>🔒</div>
        <h2>状态仪表盘仅管理员可见</h2>
        <p style={{ color: 'var(--dim)' }}>含资源路径、降级链、记忆统计等敏感信息。</p>
      </div>
    )
  }

  // 后端 summary 是权威（它知道"为什么退到 Edge"和"配置改了没重启"）；
  // 没有 summary 的旧后端/mock 数据退回原来的本地推断，别让状态页空白。
  const issues: string[] = h?.summary?.degraded?.length
    ? [...h.summary.degraded]
    : []
  if (!h?.summary) {
    if (h?.tts && !h.tts.will_speak) issues.push('TTS 静音')
    if (h?.reasoner === 'heuristic') issues.push('LLM 退回启发式')
    if (h?.memory?.error) issues.push('记忆读取异常')
  }

  const level = issues.length === 0 ? 'ok' : 'warn'

  return (
    <div>
      <div className="page-header">
        <h2>系统状态</h2>
        <span className="sub">数字分身体检报告</span>
        {h && <span className="badge">v{h.version || '?'}</span>}
        <button className="btn primary" style={{ marginLeft: 'auto' }} onClick={refresh} disabled={loading}>
          {loading ? '刷新中…' : '刷新'}
        </button>
      </div>
      <div className="page-body">
        {error && (
          <div className="card" style={{ borderLeft: '3px solid var(--err)' }}>
            <span style={{ fontSize: 13, color: 'var(--err)' }}>上次刷新失败：{error}</span>
            <button className="btn" style={{ marginLeft: 12, padding: '2px 10px', fontSize: 12 }} onClick={refresh} disabled={loading}>重试</button>
          </div>
        )}
        <div className="card" style={{ display: 'flex', alignItems: 'center', gap: 20 }}>
          <div style={{
            width: 56, height: 56, borderRadius: '50%',
            border: `3px solid ${level === 'ok' ? 'var(--ok)' : 'var(--warn)'}`,
            display: 'grid', placeItems: 'center',
            fontSize: 24, fontWeight: 700,
            color: level === 'ok' ? 'var(--ok)' : 'var(--warn)',
          }}>
            {level === 'ok' ? '✓' : '!'}
          </div>
          <div>
            <h3 style={{ margin: '0 0 4px', fontSize: 18 }}>
              {issues.length === 0 ? '各子系统正常' : `发现 ${issues.length} 个需关注项`}
            </h3>
            <p style={{ margin: 0, color: 'var(--fg-2)', fontSize: 13 }}>
              {issues.length === 0 ? '核心 / LLM / TTS / 驱动 / 记忆 全部就绪' : issues.join(' · ')}
            </p>
            {h && (
              <p style={{ margin: '4px 0 0', fontSize: 11, color: 'var(--fg-2)', fontFamily: 'monospace' }}>
                上线 {Math.floor(h.uptime_s / 60)}m · 记忆库 {h.memory_backend || 'MemoryStore'} ({h.memory_path || '—'})
              </p>
            )}
          </div>
        </div>

        {h?.summary && (
          <div className="card" style={{ borderLeft: `3px solid ${h.summary.degraded.length ? 'var(--warn)' : 'var(--ok)'}` }}>
            <h3 style={{ marginTop: 0 }}>运行摘要 · 当前真正生效的是什么</h3>
            <Row k="语音引擎" v={h.summary.tts.engine || '?'}
                 cls={h.summary.tts.fallback ? 'warn' : 'ok'} />
            <Row k="语音状态" v={h.summary.tts.speaks
              ? (h.summary.tts.fallback ? '降级出声' : '正常') : '静音'}
                 cls={h.summary.tts.speaks ? (h.summary.tts.fallback ? 'warn' : 'ok') : 'err'} />
            {h.summary.tts.fallback && h.summary.tts.why && (
              <div style={{ fontSize: 12, color: 'var(--warn)', padding: '6px 0 2px' }}>
                ↳ {h.summary.tts.why}
              </div>
            )}
            <Row k="语音输入 (ASR)" v={h.summary.asr.ready
              ? `就绪${h.summary.asr.device ? ` / ${h.summary.asr.device}` : ''}` : '不可用'}
                 cls={h.summary.asr.ready ? 'ok' : 'warn'} />
            {!h.summary.asr.ready && h.summary.asr.why && (
              <div style={{ fontSize: 12, color: 'var(--warn)', padding: '6px 0 2px' }}>
                ↳ {h.summary.asr.why}
              </div>
            )}
            <Row k="记忆后端" v={h.summary.memory.backend} />
            {h.summary.nexusflow?.enabled && (
              <>
                <Row
                  k="NexusFlow"
                  v={h.summary.nexusflow.ready ? '已认证，能力就绪' : '不可用'}
                  cls={h.summary.nexusflow.ready ? 'ok' : 'err'}
                />
                {!h.summary.nexusflow.ready && h.summary.nexusflow.last_failure && (
                  <div style={{ fontSize: 12, color: 'var(--err)', padding: '6px 0 2px' }}>
                    ↳ {h.summary.nexusflow.last_failure}
                  </div>
                )}
              </>
            )}
            <Row k="配置来源" v={h.summary.config.source
              + (h.summary.config.stale ? '（已改，需重启）' : '')}
                 cls={h.summary.config.stale ? 'warn' : 'dim'} />
          </div>
        )}

        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(300px, 1fr))', gap: 16 }}>
          <div className="card">
            <h3>核心 / Cortex</h3>
            <Row k="Cortex" v={h?.cortex ? '在线' : '离线'} cls={h?.cortex ? 'ok' : 'err'} />
            <Row k="Reasoner" v={h?.reasoner || '?'} cls={h?.reasoner === 'llm' ? 'ok' : 'warn'} />
            <Row k="上线时长" v={`${Math.floor((h?.uptime_s || 0) / 60)}m`} />
            <Row k="API 版本" v={`v${h?.version || '?'}`} cls="dim" />
          </div>

          <div className="card">
            <h3>LLM 降级链</h3>
            {h?.llm_chain?.length ? (
              h.llm_chain.map((c, i) => (
                <div key={i} style={{
                  padding: '6px 10px', marginBottom: 4, borderRadius: 6,
                  background: i === 0 ? 'var(--accent-soft)' : 'var(--bg-2)',
                  border: `1px solid ${i === 0 ? 'var(--accent)' : 'var(--border)'}`,
                  fontSize: 12,
                }}>
                  <span className={`badge ${i === 0 ? 'ok' : ''}`} style={{ marginRight: 6 }}>
                    {i === 0 ? '首选' : `备${i}`}
                  </span>
                  {c}
                </div>
              ))
            ) : (
              <Row k="降级链" v="未配置（启发式兜底）" cls="warn" />
            )}
          </div>

          <div className="card">
            <h3>TTS 人声</h3>
            <Row k="会出声" v={h?.tts?.will_speak ? '会' : '不会'} cls={h?.tts?.will_speak ? 'ok' : 'err'} />
            <Row k="引擎" v={h?.tts?.engine || '?'} cls={h?.tts?.will_speak ? 'ok' : 'warn'} />
            <Row k="已加载" v={h?.tts?.loaded ? '是' : '否（按需懒加载）'} cls="dim" />
          </div>

          <div className="card">
            <h3>口型驱动</h3>
            <Row k="帧率" v={`${h?.drive?.rate_hz || '?'} Hz`} cls="ok" />
            <Row k="当前源" v={h?.drive?.source || 'idle'} cls={h?.drive?.source === 'idle' ? 'dim' : 'ok'} />
            <Row k="viseme" v={h?.drive?.viseme ? '已接' : '未接'} cls={h?.drive?.viseme ? 'ok' : 'warn'} />
            <Row k="a2d 2D" v={h?.drive?.a2d ? '已接' : '未接'} cls={h?.drive?.a2d ? 'ok' : 'warn'} />
          </div>

          <div className="card">
            <h3>三层记忆</h3>
            {mock ? (
              <Row k="记忆库" v="访客不可见（需登录）" cls="dim" />
            ) : mem ? (
              <>
                <Row k="事件记忆" v={mem.episodic} cls="ok" />
                <Row k="事实记忆" v={mem.semantic} cls="ok" />
                <Row k="已归档" v={mem.archived} cls="dim" />
                <Row k="被拦截" v={mem.rejected_writes} cls={mem.rejected_writes > 0 ? 'warn' : 'dim'} />
                <div style={{ marginTop: 8 }}>
                  <div className="text-dim" style={{ fontSize: 11, marginBottom: 4 }}>容量占用（5万上限）</div>
                  <div style={{ height: 6, background: 'var(--bg-2)', borderRadius: 99, overflow: 'hidden' }}>
                    <div style={{
                      height: '100%',
                      width: `${Math.min(100, ((mem.episodic + mem.semantic) / 50000) * 100)}%`,
                      background: 'var(--accent)',
                      borderRadius: 99,
                    }} />
                  </div>
                </div>
              </>
            ) : (
              <Row k="记忆库" v="读取失败" cls="err" />
            )}
          </div>

          <div className="card">
            <h3>自主循环</h3>
            {h?.autonomy ? (
              <>
                <Row k="心跳配置" v={h.autonomy.enabled ? '开（默认启动）' : '关'} cls={h.autonomy.enabled ? 'ok' : 'dim'} />
                <Row k="心跳运行" v={h.autonomy.running ? `运行中 · ${h.autonomy.beat_count} 拍` : '未运行'}
                     cls={h.autonomy.running ? 'ok' : 'dim'} />
                <Row k="节拍间隔" v={`${Math.round(h.autonomy.interval_s)}s`} cls="dim" />
                <Row k="详情页" v="/autonomy（内在状态/判定/控制）" cls="dim" />
              </>
            ) : (
              <Row k="心跳" v="未上报（旧版后端）" cls="dim" />
            )}
          </div>

          <div className="card">
            <h3>聊天室 / 流水线</h3>
            <Row k="聊天室端点" v="/ws/room" cls="ok" />
            {mock ? (
              <>
                <Row k="上榜观众" v="访客不可见（需登录）" cls="dim" />
                <Row k="流水线" v="访客不可见（需管理员）" cls="dim" />
              </>
            ) : (
              <>
                <Row k="上榜观众" v={fans > 0 ? `${fans}+ 人` : '暂无'} cls="dim" />
                <Row k="流水线就绪" v={`${pipe?.ready || 0} 项`} cls={pipe?.blocking ? 'warn' : 'ok'} />
                <Row k="流水线缺失" v={`${pipe?.blocking || 0} 项`} cls={pipe?.blocking ? 'warn' : 'ok'} />
              </>
            )}
          </div>
        </div>

        {/* 流水线：手动触发白名单步骤 + 实时日志（原先只有就绪计数，跑起来看不到输出） */}
        {!mock && pipe?.steps?.length ? (
          <div className="card">
            <div style={{ display: 'flex', alignItems: 'baseline', gap: 8 }}>
              <h3 style={{ margin: 0 }}>流水线步骤</h3>
              <span style={{ fontSize: 11, color: 'var(--dim)' }}>按需触发 · 输出每 2s 轮询 /pipeline/log</span>
            </div>
            {pipe.steps.map(st => {
              const lg = stepLog[st.key]
              return (
                <div key={st.key} style={{ borderTop: '1px dashed var(--border)', paddingTop: 8, marginTop: 8 }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                    <span style={{ fontWeight: 600, fontSize: 13 }}>{st.title}</span>
                    <span className="badge" style={{ fontFamily: 'monospace' }}>{st.key}</span>
                    {(st.running || lg?.running) && <span className="badge warn">运行中</span>}
                    {lg?.done && lg.returncode === 0 && <span className="badge ok">成功</span>}
                    {lg?.done && lg.returncode != null && lg.returncode !== 0 && <span className="badge err">失败</span>}
                    <button
                      className="btn"
                      style={{ marginLeft: 'auto', padding: '2px 10px', fontSize: 12 }}
                      disabled={!!busyStep || st.running || !!lg?.running}
                      onClick={() => runStep(st.key)}
                      title="以零改动方式触发该步骤（后端白名单命令）"
                    >
                      {busyStep === st.key ? '启动中…' : '运行'}
                    </button>
                    <button
                      className="btn"
                      style={{ padding: '2px 10px', fontSize: 12 }}
                      onClick={() => { setOpenStep(openStep === st.key ? '' : st.key); loadLog(st.key) }}
                    >
                      {openStep === st.key ? '收起日志' : '日志'}
                    </button>
                  </div>
                  <div style={{ fontSize: 11, color: 'var(--dim)', marginTop: 4 }}>{st.note}</div>
                  {openStep === st.key && (
                    <pre style={{
                      marginTop: 6, maxHeight: 220, overflow: 'auto', fontSize: 11,
                      background: 'var(--bg-2)', padding: 8, borderRadius: 6, whiteSpace: 'pre-wrap',
                    }}>
                      {(lg?.log || []).join('\n') || (lg ? (lg.note || '（暂无输出）') : '读取中…')}
                    </pre>
                  )}
                </div>
              )
            })}
          </div>
        ) : null}
      </div>
    </div>
  )
}

function Row({ k, v, cls }: { k: string; v: string | number; cls?: string }) {
  return (
    <div style={{ display: 'flex', justifyContent: 'space-between', padding: '6px 0', borderBottom: '1px dashed var(--border)', fontSize: 13 }}>
      <span style={{ color: 'var(--fg-2)', fontSize: 12 }}>{k}</span>
      <span className={cls ? `text-${cls}` : ''} style={{ fontWeight: 600 }}>{v}</span>
    </div>
  )
}
