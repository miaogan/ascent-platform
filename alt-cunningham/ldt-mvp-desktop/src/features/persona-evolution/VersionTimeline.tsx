import { useMemo, useState } from 'react'

import type { PersonaDraft, PersonaVersion } from './types'

export type VersionFilter = 'all' | 'baseline' | 'published' | 'rollback'

const FILTERS: Array<{ id: VersionFilter; label: string }> = [
  { id: 'all', label: '全部' },
  { id: 'baseline', label: '基线' },
  { id: 'published', label: '发布' },
  { id: 'rollback', label: '回滚' },
]

const STATUS_LABEL: Record<string, string> = {
  baseline: '基线',
  published: '发布',
  rollback: '回滚',
  draft: '草稿',
  stale: 'stale · 已过期',
}

export function versionStatusLabel(status: string): string {
  return STATUS_LABEL[status] || status || '未知'
}

export default function VersionTimeline({
  versions,
  drafts,
  selectedKind,
  selectedId,
  loading,
  error,
  stale,
  onSelectVersion,
  onSelectDraft,
  onRetry,
}: {
  versions: PersonaVersion[]
  drafts: PersonaDraft[]
  selectedKind: 'version' | 'draft' | null
  selectedId: string
  loading: boolean
  error: string | null
  stale: boolean
  onSelectVersion: (id: string) => void
  onSelectDraft: (id: string) => void
  onRetry: () => void
}) {
  const [filter, setFilter] = useState<VersionFilter>('all')
  const shown = useMemo(
    () => filter === 'all' ? versions : versions.filter((item) => item.status === filter),
    [filter, versions],
  )
  const pending = drafts.filter((draft) => draft.status === 'draft')
  return (
    <section className="persona-panel persona-timeline" aria-labelledby="persona-timeline-title">
      <div className="persona-panel-heading">
        <div>
          <h2 id="persona-timeline-title">版本台账</h2>
          <p>只显示台账事实，不推断当前生效指针</p>
        </div>
        <div className="persona-heading-badges">
          {stale && <span className="persona-status status-stale">stale</span>}
          <span className="persona-count">{versions.length}</span>
        </div>
      </div>
      {error && (
        <div className="persona-module-error" role="alert">
          <span>{error}</span>
          <button type="button" className="btn" onClick={onRetry}>重新读取台账</button>
        </div>
      )}
      <fieldset className="persona-filter">
        <legend className="sr-only">版本状态筛选</legend>
        {FILTERS.map((item) => (
          <button
            type="button"
            key={item.id}
            className={filter === item.id ? 'active' : ''}
            aria-pressed={filter === item.id}
            onClick={() => setFilter(item.id)}
          >
            {item.label}
          </button>
        ))}
      </fieldset>
      {!loading && !error && versions.length === 0 && (
        <div className="persona-neutral">
          <strong>版本台账为空</strong>
          <span>首次发布时会自动生成基线版本和发布版本。</span>
        </div>
      )}
      {!error && versions.length > 0 && shown.length === 0 && (
        <div className="persona-neutral">
          <strong>此筛选没有版本</strong>
          <span>切换“全部”查看完整台账。</span>
        </div>
      )}
      <div className="persona-version-list">
        {shown.map((version) => {
          const selected = selectedKind === 'version' && selectedId === version.version_id
          return (
            <button
              type="button"
              key={version.version_id}
              className={`persona-version ${selected ? 'selected' : ''}`}
              aria-current={selected ? 'true' : undefined}
              onClick={() => onSelectVersion(version.version_id)}
            >
              <span className={`persona-status status-${version.status}`}>
                {versionStatusLabel(version.status)}
              </span>
              <span className="persona-version-title">
                <b>v{version.version_no}</b>
                <time dateTime={new Date(version.created_at).toISOString()}>
                  {new Date(version.created_at).toLocaleString()}
                </time>
              </span>
              <span className="persona-version-meta">
                <span>{version.created_by || '未知操作者'}</span>
                <span>{version.source_evidence?.length || 0} 证据</span>
                <span>{version.core_memories?.length || 0} 核心记忆</span>
              </span>
              <code title={version.sha256 || ''}>
                {(version.sha256 || '无 SHA').slice(0, 12)}
              </code>
              {version.restored_version_id && (
                <span className="persona-restored">
                  恢复自 {version.restored_version_id}
                </span>
              )}
            </button>
          )
        })}
      </div>
      {pending.length > 0 && (
        <div className="persona-pending">
          <h3>待审草稿</h3>
          {pending.map((draft) => {
            const selected = selectedKind === 'draft' && selectedId === draft.draft_id
            return (
              <button
                type="button"
                key={draft.draft_id}
                className={`persona-draft-row ${selected ? 'selected' : ''}`}
                aria-current={selected ? 'true' : undefined}
                onClick={() => onSelectDraft(draft.draft_id)}
              >
                <span className="persona-status status-draft">草稿</span>
                <span>{draft.draft_id}</span>
                <time>{new Date(draft.created_at).toLocaleString()}</time>
              </button>
            )
          })}
        </div>
      )}
    </section>
  )
}
