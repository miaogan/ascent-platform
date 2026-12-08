import { useLocation } from 'react-router-dom'

/**
 * 管理壳（epic/blend 阶段 5）：同源内嵌 NexusFlow 控制台。
 *
 * 鉴权只依赖同源 HttpOnly Cookie（`nf_at` / `nf_rt`），iframe 不接收任何 token 注入；
 * 真正的访问控制由 Nginx `/_admin_gate`（auth_request → `/api/internal/admin-gate`）
 * 兜底：非管理员即使手动输入本路由，也只会拿到 404 页面外壳。
 * `?conversation_id=` / `?trace_id=` 原样透传给控制台做深链。
 */
export default function AdminConsolePage() {
  const { search } = useLocation()
  // 深链：`conversation_id` 直接进问答页；其余参数原样带到首页。
  const params = new URLSearchParams(search)
  const conversationId = params.get('conversation_id')
  let path = '/admin/engine/'
  if (conversationId) {
    path = `/admin/engine/chat?conversation_id=${encodeURIComponent(conversationId)}`
  } else if (search) {
    path = `/admin/engine/${search}`
  }
  return (
    <div className="sc-admin-console">
      <iframe
        className="sc-admin-frame"
        src={path}
        title="引擎控制台"
        // 同源内嵌的最小集合：脚本、Cookie/存储、表单。
        sandbox="allow-scripts allow-same-origin allow-forms"
        referrerPolicy="same-origin"
      />
    </div>
  )
}
