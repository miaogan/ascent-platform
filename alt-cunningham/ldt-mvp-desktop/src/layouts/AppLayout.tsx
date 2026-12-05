import { useEffect, useRef, useState } from 'react'
import { NavLink, Outlet } from 'react-router-dom'
import { health, setMockMode, setToken, whoami, type HealthResponse } from '../api'
import { ToastHost } from '../components/Toast'
import { NAV_GROUPS } from '../nav'
import { isLocalProfile } from '../runtimeProfile'

// 三角色演示入口：点一下就换身份（后端按令牌判角色，换完 reload 重新拉数据）。
//   admin(local)      → 看得到管理页（状态/成本）
//   user(demo-user)   → 可玩可写，管理页消失
//   guest(随机新账号)  → 只读演示，写操作被拒
const ROLE_OPTIONS = [
  { id: 'admin', label: '管理员', account: 'local' },
  { id: 'user', label: '用户', account: 'demo-user' },
  { id: 'guest', label: '访客', account: '' },
] as const

export default function AppLayout() {
  const localProfile = isLocalProfile()
  const [conn, setConn] = useState<'online' | 'offline' | 'checking' | 'mock'>('checking')
  const [version, setVersion] = useState('')
  const [mock, setMock] = useState(false)
  const [role, setRole] = useState<string>('guest')
  // 语音引擎状态：降级（配了 CosyVoice 却退成 Edge）时必须看得见，
  // 否则「所有角色声音不对」只会被当成 bug 猜，没人知道是引擎没起来。
  const [tts, setTts] = useState<HealthResponse['tts'] | null>(null)
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({})

  const isAdmin = role === 'admin'

  useEffect(() => {
    if (localProfile) {
      console.warn('[LDT] profile=local · 仅本地验证：受限角色、肖像、声音和模型不得公开、截图、录屏或交付。')
    }
  }, [localProfile])

  const probe = async () => {
    try {
      const h = await health()
      setConn('online')
      setVersion(h.version || '')
      setTts(h.tts || null)
      setMockMode(false)
      setMock(false)
      // 拉角色（admin 才能看到 状态/成本 等管理页）
      try {
        const w = await whoami()
        setRole(w.role)
      } catch { setRole('guest') }
    } catch {
      // 后端离线：启用 Mock 模式
      setConn('mock')
      setMockMode(true)
      setMock(true)
      setTts(null)
      setVersion('mock')
      setRole('guest')
    }
  }

  // 轮询 15s 一次 /health + /whoami。页面切到后台（最小化/切标签）时暂停，
  // 避免后台空转请求；切回来立即补一次。
  const timerRef = useRef<number | null>(null)
  const startPolling = () => {
    if (timerRef.current) clearInterval(timerRef.current)
    timerRef.current = window.setInterval(probe, 15_000)
  }

  useEffect(() => {
    probe()
    startPolling()
    const onVis = () => {
      if (document.hidden) {
        if (timerRef.current) clearInterval(timerRef.current)
        timerRef.current = null
      } else {
        probe() // 回到前台立即刷新状态
        startPolling()
      }
    }
    document.addEventListener('visibilitychange', onVis)
    return () => {
      if (timerRef.current) clearInterval(timerRef.current)
      document.removeEventListener('visibilitychange', onVis)
    }
  }, [])

  const handleRetry = () => {
    setConn('checking')
    probe()
  }

  const toggleGroup = (label: string) => {
    setCollapsed(c => ({ ...c, [label]: !c[label] }))
  }

  const [switching, setSwitching] = useState(false)

  const switchRole = async (roleId: string) => {
    const spec = ROLE_OPTIONS.find(r => r.id === roleId)
    if (!spec) return
    setSwitching(true)
    try {
      // 访客 = 一枚随机新账号（新账号默认 guest）；其余用固定账号
      const account = spec.account || `guest-${Math.random().toString(36).slice(2, 8)}`
      if (roleId === 'user') {
        // 不带令牌发请求 = 以 local(admin) 身份提权，保证 demo-user 是 user
        await fetch('/api/auth/set_role', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ account_id: account, role: 'user' }),
        }).catch(() => undefined)
      }
      const res = await fetch('/api/auth/session', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ label: `ui-${roleId}`, account_id: account }),
      })
      const data = await res.json().catch(() => ({}))
      setToken(String(data.token || ''))
    } catch { /* 切换失败保持现状 */ }
    // reload 让所有页面以新身份重新拉数据
    window.location.reload()
  }

  return (
    <div className="app-layout">
      <aside className="sidebar">
        <div className="sidebar-header">
          <h1>LDT 数字人</h1>
          <div className={`conn-badge ${conn}`}>
            <span className="dot" />
            {conn === 'online' ? `在线 v${version}` : conn === 'mock' ? '访客演示' : conn === 'offline' ? '离线' : '探测中'}
          </div>
          {conn === 'online' && (
            <div style={{ fontSize: 11, color: 'var(--dim)', marginTop: 4 }}>
              {role}
            </div>
          )}
          {conn === 'online' && tts && (
            <div
              title={[tts.engine, tts.reason].filter(Boolean).join(' · ')}
              style={{ fontSize: 10, marginTop: 4, display: 'inline-flex', alignItems: 'center',
                gap: 5, padding: '1px 7px', borderRadius: 999, border: '1px solid var(--line)',
                color: tts.will_speak ? 'var(--fg-2)' : '#ff8a80', maxWidth: '100%' }}
            >
              <span style={{ width: 6, height: 6, borderRadius: 3, flex: 'none',
                background: tts.will_speak ? '#51d88a' : '#ff6b6b' }} />
              <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                语音 {tts.engine || '?'}
              </span>
            </div>
          )}
        </div>
        <nav className="sidebar-nav">
          {NAV_GROUPS.map((group) => {
            // 过滤 adminOnly 项
            const items = group.items.filter(it => !it.adminOnly || isAdmin)
            if (items.length === 0) return null
            const isCollapsed = collapsed[group.label]
            return (
              <div key={group.label} className="nav-group">
                {/* 用 button 而不是 div onClick：原生支持 Enter/Space + 无障碍树可识别。
                    原来键盘完全无法折叠分组（P2-6）。 */}
                <button
                  type="button"
                  className="nav-group-label"
                  aria-expanded={!isCollapsed}
                  onClick={() => toggleGroup(group.label)}
                  style={{
                    cursor: 'pointer', userSelect: 'none', display: 'flex', alignItems: 'center', gap: 6,
                    background: 'none', border: 0, font: 'inherit', color: 'inherit',
                    textAlign: 'left', width: '100%',
                  }}
                >
                  <span style={{ fontSize: 10, opacity: 0.6 }}>{isCollapsed ? '▸' : '▾'}</span>
                  <span>{group.label}</span>
                </button>
                {!isCollapsed && items.map((item) => (
                  <NavLink
                    key={item.path}
                    to={item.path}
                    className={({ isActive }) => `nav-item ${isActive ? 'active' : ''}`}
                    end={item.path === '/'}
                  >
                    <span className="nav-icon">{item.icon}</span>
                    <span className="nav-label">{item.label}</span>
                  </NavLink>
                ))}
              </div>
            )
          })}
        </nav>
        <div className="sidebar-footer">
          <div className="hint">React 版应用中心</div>
          {/* 三角色演示入口：仅开发构建可见。生产包里 import.meta.env.DEV === false，
              整块被摇掉——真实用户不会看到"切换身份"，也不会误触 set_role 提权接口。 */}
          {import.meta.env.DEV && conn !== 'mock' && (
            <div style={{ marginTop: 8 }}>
              <div style={{ fontSize: 11, color: 'var(--fg-2)', marginBottom: 4 }}>
                切换身份
              </div>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                {ROLE_OPTIONS.map(opt => {
                  const active = role === opt.id || (opt.id === 'admin' && role === 'admin')
                  return (
                    <button
                      key={opt.id}
                      className="btn"
                      disabled={switching}
                      onClick={() => switchRole(opt.id)}
                      style={{
                        padding: '2px 8px',
                        fontSize: 11,
                        opacity: switching ? 0.5 : 1,
                      }}
                    >
                      {opt.label}
                    </button>
                  )
                })}
              </div>
            </div>
          )}
        </div>
      </aside>

      <main className="main-content">
        {localProfile && (
          <div style={{
            background: 'rgba(251, 191, 36, 0.14)',
            borderBottom: '1px solid var(--warn)',
            padding: '8px 24px',
            color: 'var(--warn)',
            fontSize: 12,
            fontWeight: 600,
          }}>
            仅本地验证 · 当前构建可能启用受限素材，禁止公开、截图、录屏或作为交付产物。
          </div>
        )}
        {mock && (
          <div style={{
            background: 'linear-gradient(90deg, #8a5cf6, #f472b6)',
            padding: '8px 24px',
            display: 'flex',
            alignItems: 'center',
            gap: 12,
            fontSize: 13,
            color: '#fff',
          }}>
            <span style={{ fontWeight: 600 }}>访客演示模式</span>
            <span style={{ opacity: 0.9 }}>后端未连接，仅展示公开内容（人格卡/团队/讨论组/情绪/唱歌队列）。记忆、对话、音色工厂、IP 工厂等需登录的功能不可用。</span>
            <button
              onClick={handleRetry}
              style={{
                marginLeft: 'auto',
                background: 'rgba(255,255,255,0.2)',
                border: '1px solid rgba(255,255,255,0.4)',
                color: '#fff',
                borderRadius: 6,
                padding: '4px 12px',
                cursor: 'pointer',
                fontSize: 12,
              }}
            >
              重试连接
            </button>
          </div>
        )}
        <Outlet />
      </main>

      {/* 全站唯一 Toast 挂载点（三态 + 堆叠 + 可关闭 + 长文本可滚动） */}
      <ToastHost />
    </div>
  )
}
