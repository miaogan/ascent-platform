import type { CodeSubmissionItem } from '../../api/types'
import { formatWrongTime, promptPreview } from '../../lib/practice'
import { PromptBody } from '../exam/PromptBody'
import { Card } from '../ui/Card'
import { Chip } from '../ui/Chip'
import { EmptyState } from '../ui/EmptyState'
import { Pagination } from '../ui/Pagination'

export interface CodeSubmissionHistoryProps {
  items: CodeSubmissionItem[]
  total: number
  page: number
  pageSize: number
  onPageChange: (page: number) => void
  expandedId: string | null
  onToggle: (id: string) => void
  onStartPractice: () => void
}

const RUNTIME_LABEL: Record<string, string> = {
  python: 'Python',
  node: 'Node.js',
}

/**
 * 代码提交历史：练习 / 笔试的正式判分都会留档；示例运行不记录。
 * 列表只读，展开后展示完整题面与当时提交的代码。
 */
export function CodeSubmissionHistory({
  items,
  total,
  page,
  pageSize,
  onPageChange,
  expandedId,
  onToggle,
  onStartPractice,
}: CodeSubmissionHistoryProps) {
  if (total === 0) {
    return (
      <EmptyState
        reason="还没有代码提交记录：练习或笔试里提交一次代码题，就会在这里留档"
        actionLabel="去练习"
        onAction={onStartPractice}
      />
    )
  }

  return (
    <Card className="sc-qa-wrongbook">
      <div className="sc-qa-wrong-head">
        <p className="sc-qa-hint">
          练习与笔试的每次代码判分都会留档；「运行示例」不记录。
        </p>
        <p className="sc-qa-wrong-total">
          <span>共</span>
          <span className="sc-mono">{total}</span>
          <span>次</span>
        </p>
      </div>

      <ul className="sc-qa-wrong-list">
        {items.map((item) => {
          const expanded = expandedId === item.id
          const runtimeLabel = RUNTIME_LABEL[item.runtime] ?? item.runtime
          return (
            <li key={item.id} className="sc-qa-wrong-row">
              <div className="sc-qa-wrong-prompt">
                <span className="sc-qa-wrong-text">
                  {promptPreview(item.prompt || '（题目已下线，仅保留提交代码）')}
                </span>
                <button
                  type="button"
                  className="sc-btn sc-btn--ghost is-sm"
                  aria-expanded={expanded}
                  onClick={() => onToggle(item.id)}
                >
                  {expanded ? '收起' : '展开'}
                </button>
              </div>

              {expanded ? (
                <div className="sc-qa-wrong-full">
                  {item.prompt ? (
                    <PromptBody prompt={item.prompt} textClassName="sc-qa-wrong-full-text" />
                  ) : null}
                  <div className="sc-upload-summary">
                    <p className="sc-sandbox-label">{`提交代码（${runtimeLabel}）`}</p>
                    <pre className="sc-sandbox-output">{item.code || '（空）'}</pre>
                  </div>
                  <div className="sc-qa-feedback-head">
                    <span
                      className={item.correct ? 'sc-qa-mark is-correct' : 'sc-qa-mark is-wrong'}
                    >
                      {item.correct ? '✓ 全部用例通过' : '✗ 未全部通过'}
                    </span>
                    <span className="sc-qa-answer-label">
                      {`通过 ${item.passed} / ${item.total} 个用例`}
                    </span>
                  </div>
                </div>
              ) : null}

              <div className="sc-qa-wrong-meta">
                <Chip label={item.source === 'exam' ? '笔试' : '练习'} />
                <Chip label={runtimeLabel} />
                {item.direction ? <Chip label={item.direction} tone="direction" /> : null}
                <span className="sc-mono sc-qa-wrong-time">
                  {formatWrongTime(item.created_at)}
                </span>
                <span className="sc-mono sc-qa-wrong-count">
                  {`通过 ${item.passed}/${item.total}`}
                </span>
              </div>
            </li>
          )
        })}
      </ul>

      <Pagination
        page={page}
        pageSize={pageSize}
        total={total}
        onChange={onPageChange}
        label="代码提交记录分页"
      />
    </Card>
  )
}
