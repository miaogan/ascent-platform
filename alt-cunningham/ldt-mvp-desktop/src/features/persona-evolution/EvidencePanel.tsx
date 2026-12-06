import type {
  CoreMemory,
  EvolutionEvidence,
  EvolutionEvidenceItem,
} from './types'

function labelCategory(category?: string): string {
  const labels: Record<string, string> = {
    identity_fact: '身份事实',
    values: '价值观',
    experience: '经历',
    relationship: '关系',
    style: '表达风格',
    knowledge: '知识',
  }
  return category ? labels[category] || category : '未分类'
}

function EvidenceCard({ item }: { item: EvolutionEvidenceItem }) {
  const source = item.source ?? {}
  return (
    <article className="persona-evidence-card">
      <div className="persona-evidence-meta">
        <span>{labelCategory(item.category)}</span>
        <span>{Math.round((item.confidence ?? 0) * 100)}% 置信度</span>
      </div>
      <blockquote>{item.quote || '（无原句）'}</blockquote>
      {item.statement && <p>{item.statement}</p>}
      <dl>
        <div><dt>来源材料</dt><dd>{source.title || source.file_name || source.material_id || '—'}</dd></div>
        <div><dt>task_id</dt><dd><code>{source.task_id || '—'}</code></dd></div>
        <div><dt>chunk_id</dt><dd><code>{source.chunk_id || '—'}</code></dd></div>
        <div><dt>检索分</dt><dd>{typeof source.retrieval_score === 'number' ? source.retrieval_score.toFixed(4) : '—'}</dd></div>
      </dl>
    </article>
  )
}

function Memories({ rows }: { rows: CoreMemory[] }) {
  if (!rows.length) return null
  return (
    <div className="persona-memories">
      <h3>核心记忆</h3>
      {rows.map((memory) => (
        <p key={JSON.stringify(memory)}>
          <b>{memory.subject || 'I'} {memory.predicate || 'knows'}</b>{' '}
          {memory.object || '—'}
        </p>
      ))}
    </div>
  )
}

export default function EvidencePanel({
  evidence,
  inlineItems,
  memories,
  narrative,
  boundaries,
  loading,
  error,
  onRetry,
}: {
  evidence: EvolutionEvidence | null
  inlineItems: EvolutionEvidenceItem[]
  memories: CoreMemory[]
  narrative: string
  boundaries?: Record<string, unknown>
  loading: boolean
  error: string | null
  onRetry: () => void
}) {
  const items = evidence?.items?.length ? evidence.items : inlineItems
  return (
    <aside className="persona-panel persona-evidence" aria-labelledby="persona-evidence-title">
      <div className="persona-panel-heading">
        <div>
          <h2 id="persona-evidence-title">证据依据</h2>
          <p>原句、检索来源与记忆影响</p>
        </div>
        <span className="persona-count">{items.length}</span>
      </div>
      {loading && (
        <div className="persona-skeleton small" role="status" aria-label="正在加载证据">
          <span /><span /><span className="tall" />
        </div>
      )}
      {!loading && error && (
        <div className="persona-module-error" role="alert">
          <span>{error}</span>
          <button type="button" className="btn" onClick={onRetry}>重新读取证据</button>
        </div>
      )}
      {!loading && !error && items.length === 0 && (
        <div className="persona-neutral">
          <strong>无证据依据</strong>
          <span>该版本或草稿没有关联的引用证据。</span>
        </div>
      )}
      <div className="persona-evidence-list">
        {items.map((item, index) => <EvidenceCard key={item.evidence_id || index} item={item} />)}
      </div>
      <Memories rows={memories} />
      <div className="persona-narrative">
        <h3>自我叙事</h3>
        <p>{narrative || '（未写入）'}</p>
      </div>
      {boundaries && Object.keys(boundaries).length > 0 && (
        <div className="persona-boundaries">
          <h3>边界修改提示</h3>
          <p>服务端会保留既有安全边界；以下内容仅用于审阅对照。</p>
          <pre>{JSON.stringify(boundaries, null, 2)}</pre>
        </div>
      )}
    </aside>
  )
}
