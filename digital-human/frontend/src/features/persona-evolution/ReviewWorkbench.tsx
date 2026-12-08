import { useMemo } from 'react'

import DiffView from '../../components/DiffView'
import { sectionChangesFromYaml } from './diff'
import PersonaSections from './PersonaSections'
import { WorkbenchSkeleton } from './VersionDetail'
import type { PersonaDraft } from './types'

export default function ReviewWorkbench({
  draft,
  loading,
  error,
  stale,
  conflict,
  onRetry,
}: {
  draft: PersonaDraft | null
  loading: boolean
  error: string | null
  stale: boolean
  conflict: string
  onRetry: () => void
}) {
  const changes = useMemo(
    () => sectionChangesFromYaml(draft?.old_yaml || '', draft?.new_yaml || ''),
    [draft],
  )
  if (!draft) {
    return (
      <section className="persona-panel persona-workbench">
        {loading ? <WorkbenchSkeleton /> : (
          <div className="persona-neutral tall">
            <strong>{error ? '草稿详情读取失败' : '没有选中的草稿'}</strong>
            <span>{error || '草稿发布前不会改变当前人格。'}</span>
            {error && (
              <button type="button" className="btn" onClick={onRetry}>重新读取详情</button>
            )}
          </div>
        )}
      </section>
    )
  }
  return (
    <section className="persona-panel persona-workbench" aria-labelledby="persona-draft-heading">
      <div className="persona-panel-heading">
        <div>
          <h2 id="persona-draft-heading">草稿审阅 · {draft.draft_id}</h2>
          <p>发布前只读 · 人工确认后才写入版本台账</p>
        </div>
        <div className="persona-heading-badges">
          <span className={`persona-status ${stale ? 'status-stale' : 'status-draft'}`}>
            {stale ? 'stale · 基线已过期' : 'draft · 待审'}
          </span>
          {conflict && <span className="persona-status status-conflict">conflict</span>}
        </div>
      </div>
      {(error || conflict) && (
        <div className={`persona-module-error ${conflict ? 'conflict' : ''}`} role="alert">
          <div>
            <strong>{conflict ? '草稿冲突' : '刷新失败'}</strong>
            <span>{conflict || error}</span>
          </div>
          {error && !conflict && (
            <button type="button" className="btn" onClick={onRetry}>重新读取详情</button>
          )}
        </div>
      )}
      <PersonaSections sections={draft.six_sections} changes={changes} />
      <div className="persona-diff-heading">
        <h3>建议变更</h3>
        <span>{stale ? '只读：不会再自动重试发布' : '统一 Diff · 按段核对'}</span>
      </div>
      <div id="persona-diff">
        <DiffView diff={draft.diff} collapsedAfter={180} ariaLabel="草稿统一差异" />
      </div>
      <dl className="persona-facts">
        <div><dt>基线 SHA</dt><dd>{draft.base_sha256 || '—'}</dd></div>
        <div><dt>创建者</dt><dd>{draft.created_by || '—'}</dd></div>
        <div><dt>证据包</dt><dd>{draft.evidence_id || '—'}</dd></div>
        <div><dt>自动重试</dt><dd>不可重试错误不会重发</dd></div>
      </dl>
    </section>
  )
}
