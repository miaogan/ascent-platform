import type { PersonaDraft, PersonaVersion, UnknownOperation } from './types'

export default function DecisionBar({
  draft,
  version,
  latestVersionId,
  stale,
  conflict,
  locked,
  unknown,
  verification,
  onPublish,
  onRollback,
  onRecheck,
}: {
  draft: PersonaDraft | null
  version: PersonaVersion | null
  latestVersionId: string
  stale: boolean
  conflict: boolean
  locked: boolean
  unknown: UnknownOperation | null
  verification: string
  onPublish: () => void
  onRollback: () => void
  onRecheck: () => void
}) {
  if (unknown) {
    return (
      <section className="persona-decision unknown" aria-label="操作结果未知">
        <div className="persona-decision-copy" role="alert">
          <strong>操作结果尚未确认 · unknown</strong>
          <span>
            {unknown.action === 'publish' ? '发布' : '回滚'}请求没有安全返回。
            服务端可能已经生效，不能普通重试。
          </span>
          <span>{unknown.message}</span>
        </div>
        <button type="button" className="btn primary" disabled={locked} onClick={onRecheck}>
          重新核对
        </button>
        <a className="btn" href="/">离开页面</a>
      </section>
    )
  }
  const publishable = Boolean(
    draft && draft.status === 'draft' && !stale && !conflict && !locked,
  )
  const rollbackTarget = version && version.version_id !== latestVersionId
    ? version
    : null
  return (
    <section className="persona-decision" aria-label="人格变更决策">
      <div className="persona-decision-copy" aria-live="polite">
        {verification ? <strong>{verification}</strong> : (
          <>
            <strong>
              {draft ? '草稿已就绪，发布仍待人工确认' : '只读版本浏览'}
            </strong>
            <span>
              {stale || conflict
                ? '当前写入已禁用；保留 Diff 与说明，不会自动重试。'
                : '发布与回滚不会乐观更新，也不会自动补发。'}
            </span>
          </>
        )}
      </div>
      <div className="persona-decision-actions">
        {draft && (
          <button
            type="button"
            className="btn primary"
            disabled={!publishable}
            onClick={onPublish}
          >
            {conflict ? '发布已禁用 · conflict' : stale ? '发布已禁用 · stale' : '发布此草稿'}
          </button>
        )}
        {version && (
          <button
            type="button"
            className="btn danger"
            disabled={!rollbackTarget || stale || locked}
            onClick={onRollback}
          >
            {version.version_id === latestVersionId ? '台账最新版本无需回滚' : '回滚到该版本'}
          </button>
        )}
      </div>
    </section>
  )
}
