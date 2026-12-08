import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { health, whoami } from '../api'
import { HOME_MODULES } from '../nav'

// 卡片清单来自 src/nav.ts，与侧栏共用同一份元数据（含 adminOnly）。
// 原来这里自己写一份：既漏了 /autonomy，又给 guest 展示 admin-only 入口。

export default function HomePage() {
  const [ok, setOk] = useState<boolean | null>(null)
  const [ver, setVer] = useState('')
  const [role, setRole] = useState('guest')

  useEffect(() => {
    const check = async () => {
      try { const h = await health(); setOk(true); setVer(h.version) }
      catch { setOk(false) }
      try { const w = await whoami(); setRole(w.role) }
      catch { setRole('guest') }
    }
    check()
    const t = setTimeout(check, 3000)  // 后端可能后起，再探一次
    return () => clearTimeout(t)
  }, [])

  const modules = HOME_MODULES.filter(m => !m.adminOnly || role === 'admin')

  return (
    <div>
      <div className="page-header">
        <h2>应用中心</h2>
        <span className="sub">React 版 · {modules.length} 个入口</span>
        <span className={`badge ${ok === null ? '' : ok ? 'ok' : 'err'}`} style={{ marginLeft: 'auto' }}>
          {ok === null ? '探测中…' : ok ? `后端在线 · v${ver}` : '后端未连接'}
        </span>
      </div>
      {ok === false && (
        <div className="card" style={{ margin: '0 24px 16px', borderLeft: '3px solid var(--warn)' }}>
          <b>没连上后端</b>
          <p style={{ fontSize: 12, color: 'var(--fg-2)', margin: '6px 0' }}>
            各模块都连本地后端（驱动帧 /ws/drive、聊天室 /ws/room、流水线 /pipeline/*）。
            后端没起时功能受限——这是预期行为。启动：<code>cd ldt-mvp && python -m services.api.main</code>
          </p>
        </div>
      )}
      <div className="page-body">
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(280px, 1fr))', gap: 16 }}>
          {modules.map((m) => (
            <Link
              key={m.path}
              to={m.path}
              style={{
                display: 'block',
                background: 'var(--bg-1)',
                border: '1px solid var(--border)',
                borderRadius: 12,
                padding: '20px',
                textDecoration: 'none',
                color: 'var(--fg-0)',
                transition: 'all 0.15s',
              }}
              onMouseEnter={(e) => {
                e.currentTarget.style.borderColor = m.color
                e.currentTarget.style.transform = 'translateY(-2px)'
              }}
              onMouseLeave={(e) => {
                e.currentTarget.style.borderColor = 'var(--border)'
                e.currentTarget.style.transform = 'none'
              }}
            >
              <div style={{ fontSize: 24, marginBottom: 8, color: m.color }}>{m.name[0]}</div>
              <div style={{ fontWeight: 600, marginBottom: 4 }}>{m.name}</div>
              <div style={{ fontSize: 12, color: 'var(--fg-2)' }}>{m.desc}</div>
            </Link>
          ))}
        </div>
      </div>
    </div>
  )
}
