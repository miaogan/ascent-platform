import { useMemo } from 'react'

import DiffView from '../../components/DiffView'
import { sectionChanges, versionDiff } from './diff'
import PersonaSections from './PersonaSections'
import type { PersonaVersion } from './types'

export default function VersionDetail({
  version,
  base,
  loading,
  error,
  stale,
  onRetry,
}: {
  version: PersonaVersion | null
  base: PersonaVersion | null
  loading: boolean
  error: string | null
  stale: boolean
  onRetry: () => void
}) {
  const diff = useMemo(
    () => version ? versionDiff(version, base) : '',
    [base, version],
  )
  const changes = useMemo(
    () => sectionChanges(base?.six_sections ?? null, version?.six_sections ?? {}),
    [base, version],
  )
  if (!version) {
    return (
      <section className="persona-panel persona-workbench">
        {loading ? <WorkbenchSkeleton /> : (
          <div className="persona-neutral tall">
            <strong>{error ? '版本详情读取失败' : '选择一个版本'}</strong>
            <span>{error || '左侧时间线保存了可审计的基线、发布和回滚记录。'}</span>
            {error && (
              <button type="button" className="btn" onClick={onRetry}>重新读取详情</button>
            )}
          </div>
        )}
      </section>
    )
  }
  return (
    <section className="persona-panel persona-workbench" aria-labelledby="persona-version-heading">
      <div className="persona-panel-heading">
        <div>
          <h2 id="persona-version-heading">v{version.version_no} · 版本详情</h2>
          <p>{version.version_id}</p>
        </div>
        <div className="persona-heading-badges">
          <span className={`persona-status status-${version.status}`}>
            {version.status === 'baseline' ? '基线'
              : version.status === 'published' ? '发布'
                : version.status === 'rollback' ? '回滚' : version.status}
          </span>
          {stale && <span className="persona-status status-stale">stale · 刷新失败</span>}
        </div>
      </div>
      {error && (
        <div className="persona-module-error" role="alert">
          <span>{error}</span>
          <button type="button" className="btn" onClick={onRetry}>重新读取详情</button>
        </div>
      )}
      <PersonaSections sections={version.six_sections} changes={changes} />
      <div className="persona-diff-heading">
        <h3>统一 Diff</h3>
        <span>客户端基于两个版本详情计算</span>
      </div>
      <div id="persona-diff">
        <DiffView
          diff={diff}
          collapsedAfter={180}
          ariaLabel={`v${version.version_no} 统一差异`}
          emptyText={version.base_version_id && !base
            ? '基线版本详情不可用，暂不能生成可靠 Diff。'
            : '该版本没有可显示的差异。'}
        />
      </div>
      {version.restored_version_id && (
        <div className="persona-integrity">
          <span>回滚完整性</span>
          <b>
            restored_version_id = {version.restored_version_id}
            {version.restored_version_id === version.rollback_point?.restored_version_id
              ? ' · 一致' : ' · 请核对'}
          </b>
        </div>
      )}
    </section>
  )
}

export function WorkbenchSkeleton() {
  const slots = ['identity', 'voice', 'values', 'boundaries', 'memory', 'profiles']
  return (
    <div className="persona-skeleton" role="status" aria-label="正在加载版本详情">
      <span className="wide" />
      <div className="persona-skeleton-grid">
        {slots.map((slot) => <span key={slot} />)}
      </div>
      <span className="tall" />
    </div>
  )
}
