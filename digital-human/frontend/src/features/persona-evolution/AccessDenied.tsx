import { useEffect, useRef } from 'react'

export default function AccessDenied({
  signedOut = false,
  onRetry,
}: {
  signedOut?: boolean
  onRetry?: () => void
}) {
  const heading = useRef<HTMLHeadingElement>(null)
  useEffect(() => {
    heading.current?.focus()
  }, [])
  return (
    <main className="persona-denied">
      <div className="persona-denied-mark" aria-hidden="true">403</div>
      <h1 ref={heading} tabIndex={-1}>
        {signedOut ? '登录状态已失效' : '没有管理人格的权限'}
      </h1>
      <p>
        {signedOut
          ? '未提交的说明已保留。重新登录后会返回当前地址，不会自动重发任何发布或回滚请求。'
          : '人格管理只向管理员开放。普通用户可使用公开人格相关功能，但不会读取版本、草稿或证据。'}
      </p>
      {onRetry && (
        <button type="button" className="btn" onClick={onRetry}>
          重新检查权限
        </button>
      )}
    </main>
  )
}
