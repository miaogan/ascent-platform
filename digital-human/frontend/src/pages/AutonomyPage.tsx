import { useCallback, useEffect, useState } from 'react'
import {
  autonomyHeartbeat, autonomyHeartbeatStart, autonomyHeartbeatStop,
  autonomyState, autonomyTick, isMockMode, whoami,
  type AutonomyHeartbeatStatus, type AutonomyStateResponse,
} from '../api'

/** 判定原因 → 人类可读文案。 */
const REASONS: Record<string, string> = {
  ok: '条件满足',
  kill_switch: '急停触发中',
  cooldown: '冷却中',
  quota: '本小时配额用完',
  social_low: '社交欲还不够高',
  no_episodes: '近期没有新经历',
  no_llm: '没有可用的 LLM',
}

const reasonText = (r: string) => REASONS[r] || r

/** 三维进度条（energy/mood/social 0~1）。 */
function Meter({ label, value, hint, color }: { label: string; value: number; hint: string; color: string }) {
  const pct = Math.round(Math.max(0, Math.min(1, value)) * 100)
  return (
    <div style={{ marginBottom: 14 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 12, marginBottom: 4 }}>
        <span style={{ fontWeight: 600 }}>{label}</span>
        <span style={{ color: 'var(--fg-2)', fontFamily: 'monospace' }}>{(value ?? 0).toFixed(2)}</span>
      </div>
      <div style={{ height: 8, background: 'var(--bg-2)', borderRadius: 99, overflow: 'hidden' }}>
        <div style={{ height: '100%', width: `${pct}%`, background: color, borderRadius: 99, transition: 'width 0.5s ease' }} />
      </div>
      <div style={{ fontSize: 11, color: 'var(--fg-2)', marginTop: 3 }}>{hint}</div>
    </div>
  )
}

export default function AutonomyPage() {
  const [st, setSt] = useState<AutonomyStateResponse | null>(null)
  const [hb, setHb] = useState<AutonomyHeartbeatStatus | null>(null)
  const [role, setRole] = useState<string>('')
  const [loading, setLoading] = useState(true)
  const [acting, setActing] = useState(false)
  const [err, setErr] = useState('')
  const mock = isMockMode()

  const refresh = useCallback(async () => {
    try {
      setErr('')
      // 内在状态 user+；心跳 admin（403 时静默降级为 null，页面隐藏控制区）
      const [stateData, hbData] = await Promise.all([
        autonomyState(),
        autonomyHeartbeat().catch(() => null),
      ])
      setSt(stateData)
      setHb(hbData)
    } catch (e: any) {
      setErr(e?.message || '读取失败')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    refresh()
    whoami().then(w => setRole(w.role)).catch(() => setRole('guest'))
    const t = setInterval(refresh, 10_000)
    return () => clearInterval(t)
  }, [refresh])

  const toggleHeartbeat = async () => {
    if (!hb || acting) return
    setActing(true)
    try {
      const next = hb.running
        ? await autonomyHeartbeatStop()
        : await autonomyHeartbeatStart()
      setHb(next)
    } catch (e: any) {
      setErr(e?.message || '操作失败')
    } finally {
      setActing(false)
    }
  }

  const manualTick = async () => {
    setActing(true)
    try {
      // 手动一拍（admin）：触发后刷新状态视图
      await autonomyTick(undefined, false)
      await refresh()
    } catch { /* tick 403 等：刷新视图即可 */ }
    finally { setActing(false) }
  }

  if (mock) {
    return (
      <div style={{ padding: 60, textAlign: 'center' }}>
        <div style={{ fontSize: 48, marginBottom: 16 }}>🌙</div>
        <h2>自主循环需后端在线</h2>
        <p style={{ color: 'var(--dim)' }}>
          内在状态、自主反思与主动消息都由后端引擎驱动，访客演示模式仅展示静态说明。
        </p>
      </div>
    )
  }

  const isAdmin = role === 'admin'
  const s = st?.state

  return (
    <div>
      <div className="page-header">
        <h2>自主循环</h2>
        <span className="sub">她的内在状态与自主行动</span>
        {st && <span className="badge">{st.persona_id}</span>}
        {st?.kill_switch && <span className="badge" style={{ background: 'var(--warn)', color: '#fff' }}>急停中</span>}
        <button className="btn primary" style={{ marginLeft: 'auto' }} onClick={refresh} disabled={loading}>
          {loading ? '刷新中…' : '刷新'}
        </button>
      </div>
      <div className="page-body">
        {err && <div className="card" style={{ borderColor: 'var(--warn)' }}>⚠ {err}</div>}

        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(300px, 1fr))', gap: 16 }}>
          {/* 内在状态（心理账本） */}
          <div className="card">
            <h3>内在状态</h3>
            {s ? (
              <>
                <Meter label="⚡ 精力" value={s.energy} hint="白天回升、夜里回落；聊天消耗一点"
                       color="var(--accent)" />
                <Meter label="🌤 心情" value={s.mood} hint="向基线缓慢回归；夸夸会涨、骂骂会跌"
                       color="#f59e0b" />
                <Meter label="💬 社交欲" value={s.social} hint={`静默时积累，攒到 ${st?.limits.speak_threshold.toFixed(2)} 就想主动开口`}
                       color="#10b981" />
              </>
            ) : (
              <div style={{ color: 'var(--fg-2)', fontSize: 13 }}>{loading ? '读取中…' : '内在状态不可用'}</div>
            )}
          </div>

          {/* 现在会做什么（判定） */}
          <div className="card">
            <h3>此刻的判定</h3>
            {st ? (
              <>
                <Row k="现在想主动说话吗" v={st.can_speak ? '想' : '不想'}
                     cls={st.can_speak ? 'ok' : 'dim'} />
                <Row k="原因" v={reasonText(st.speak_reason)} cls="dim" />
                <Row k="现在会自我反思吗" v={st.can_reflect ? '会' : '不会'}
                     cls={st.can_reflect ? 'ok' : 'dim'} />
                <Row k="原因" v={reasonText(st.reflect_reason)} cls="dim" />
                <Row k="说话冷却" v={`${Math.round(st.limits.min_interval_s / 60)} 分钟`} cls="dim" />
                <Row k="每小时配额" v={`${st.limits.max_per_hour} 条`} cls="dim" />
              </>
            ) : (
              <div style={{ color: 'var(--fg-2)', fontSize: 13 }}>{loading ? '读取中…' : '判定不可用'}</div>
            )}
          </div>

          {/* 心跳（admin） */}
          <div className="card">
            <h3>自主心跳</h3>
            {hb ? (
              <>
                <Row k="配置开关" v={hb.enabled ? '开（配置默认启动）' : '关（可手动启动）'}
                     cls={hb.enabled ? 'ok' : 'dim'} />
                <Row k="运行状态" v={hb.running ? `运行中 · 已拍 ${hb.beat_count} 次` : '未运行'}
                     cls={hb.running ? 'ok' : 'dim'} />
                <Row k="节拍间隔" v={`${Math.round(hb.interval_s)}s ±${Math.round((hb.jitter_ratio || 0) * 100)}%`} cls="dim" />
                <Row k="主动播报" v={hb.speak ? '开（口型+TTS）' : '关（只写记忆）'} cls="dim" />
                {hb.last_error && <Row k="最近错误" v={hb.last_error.slice(0, 60)} cls="err" />}
                {isAdmin && (
                  <div style={{ display: 'flex', gap: 8, marginTop: 12 }}>
                    <button className={`btn ${hb.running ? '' : 'primary'}`} onClick={toggleHeartbeat} disabled={acting}>
                      {acting ? '处理中…' : hb.running ? '停止心跳' : '启动心跳'}
                    </button>
                    <button className="btn" onClick={manualTick} disabled={acting}>手动一拍</button>
                  </div>
                )}
                {!isAdmin && (
                  <p style={{ fontSize: 11, color: 'var(--fg-2)', marginTop: 10 }}>
                    心跳启停需管理员账号。
                  </p>
                )}
              </>
            ) : (
              <div style={{ color: 'var(--fg-2)', fontSize: 13 }}>
                {loading ? '读取中…' : '心跳状态需管理员账号可见'}
              </div>
            )}
          </div>
        </div>

        <p style={{ fontSize: 12, color: 'var(--fg-2)', marginTop: 8 }}>
          心跳是后台定时器：每一拍推进心理账本、到点自主反思（沉淀事实+写日报）、
          社交欲够高且冷却配额允许时主动开口。所有自主动作默认落「今天」档，
          经红线过闸、受急停约束；急停触发中心跳照跑但反思与主动消息全部跳过。
        </p>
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
