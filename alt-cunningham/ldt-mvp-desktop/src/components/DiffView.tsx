import { useId, useMemo, useState } from 'react'

export interface DiffViewProps {
  diff: string
  emptyText?: string
  collapsedAfter?: number
  maxHeight?: number
  ariaLabel?: string
}

interface DiffLine {
  text: string
  kind: 'added' | 'removed' | 'meta' | 'context'
}

export function classifyDiffLine(line: string): DiffLine['kind'] {
  if (line.startsWith('@@') || line.startsWith('diff ') || line.startsWith('index ')) {
    return 'meta'
  }
  if (line.startsWith('+') && !line.startsWith('+++')) return 'added'
  if (line.startsWith('-') && !line.startsWith('---')) return 'removed'
  return 'context'
}

export default function DiffView({
  diff,
  emptyText = '（无 diff）',
  collapsedAfter = 800,
  maxHeight = 460,
  ariaLabel = '统一差异',
}: DiffViewProps) {
  const [expanded, setExpanded] = useState(false)
  const id = useId()
  const lines = useMemo(() => {
    const seen = new Map<string, number>()
    return diff.split('\n').map((text) => {
      const kind = classifyDiffLine(text)
      const count = seen.get(text) || 0
      seen.set(text, count + 1)
      return { text, kind, key: `${kind}:${text}:${count}` }
    })
  }, [diff])
  if (!diff) {
    return <div style={{ color: 'var(--fg-2)', fontSize: 12 }}>{emptyText}</div>
  }
  const shouldCollapse = lines.length > collapsedAfter && !expanded
  const shown = shouldCollapse ? lines.slice(0, collapsedAfter) : lines
  return (
    <div>
      <section aria-label={ariaLabel}>
        <pre
          id={id}
          style={{
            margin: 0,
            padding: 12,
            background: 'var(--bg-0)',
            border: '1px solid var(--border)',
            borderRadius: 8,
            fontSize: 12,
            lineHeight: 1.55,
            overflow: 'auto',
            maxHeight,
            fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace',
          }}
        >
          {shown.map((line) => (
            <div
              key={line.key}
              style={{
                color: line.kind === 'added' ? 'var(--ok)'
                  : line.kind === 'removed' ? 'var(--err)'
                    : line.kind === 'meta' ? 'var(--accent)' : 'var(--fg-1)',
                background: line.kind === 'added' ? 'rgba(74,222,128,0.09)'
                  : line.kind === 'removed' ? 'rgba(248,113,113,0.09)' : 'transparent',
                whiteSpace: 'pre-wrap',
                wordBreak: 'break-word',
              }}
            >
              {line.text || ' '}
            </div>
          ))}
        </pre>
      </section>
      {lines.length > collapsedAfter && (
        <button
          type="button"
          className="btn"
          aria-controls={id}
          aria-expanded={expanded}
          onClick={() => setExpanded((value) => !value)}
          style={{ marginTop: 8 }}
        >
          {expanded ? '折叠大 Diff' : `展开全部 ${lines.length} 行`}
        </button>
      )}
    </div>
  )
}
