import type { ReactNode } from 'react'
import type { ExamQuestion, PerQuestionResult } from '../../api/types'
import { Card } from '../ui/Card'
import { Chip } from '../ui/Chip'
import { PromptBody } from './PromptBody'

/**
 * 笔试 / 练习题卡：单选 / 多选 / 判断 / 简答共用一张卡（DESIGN §2.4）。
 * 选项行用原生 radio / checkbox（`base.css` 已对 `.sc-opt input` 定过 1em 尺寸），因此键盘与读屏天然可用。
 * 传 `review` 即切复核态：`.sc-opt.is-correct/.is-wrong` 着色 + 头部 ✔/✗ 文字；传 `locked` 为提交中锁定。
 * 组件不发请求、不 import api（TECHNICAL §3.2 硬规则 1）。
 *
 * r11 三处改动（**零新 kind 分支**）：
 * 1. `KIND_LABEL` 增 `judge`（纯文案，判断题天然落 `kind !== 'multiple'` 的 radio 分支）；
 * 2. 可选 `footer` 插槽（选项组之后、`Card` 之内），练习页在里放判分反馈与解析；
 * 3. 题面改走 `PromptBody`：含围栏时渲染 `.sc-qa-code` 代码块，**无围栏题面输出与改前逐字相同**。
 */
export interface ExamQuestionCardProps {
  /** 题目序号，从 0 开始，渲染为 Q1 */
  index: number
  question: ExamQuestion
  /** 单选 / 多选为选项 key 数组，简答为字符串 */
  value: string[] | string
  onChange: (value: string[] | string) => void
  /** 复核态（判分后传入）：只读 + 正确/错误着色 */
  review?: PerQuestionResult | null
  /** 提交中：只读但仍展示已选内容（不清空作答） */
  locked?: boolean
  /** 卡片底部插槽（r11）：练习页放「判分反馈 + 解析」；不传时卡片结构与改前一致 */
  footer?: ReactNode
}

const KIND_LABEL: Record<ExamQuestion['kind'], string> = {
  single: '单选',
  multiple: '多选',
  judge: '判断',
  text: '简答',
  code: '代码',
}

/** 把「key 数组 / 简答文本 / null」统一看成 key 集合。 */
function keysOf(value: string[] | string | null | undefined): string[] {
  if (value === null || value === undefined) return []
  if (Array.isArray(value)) return value
  return value === '' ? [] : [value]
}

function displayAnswer(value: string[] | string | null | undefined): string {
  if (value === null || value === undefined || value === '') return '未作答'
  if (Array.isArray(value)) return value.length === 0 ? '未作答' : value.join('、')
  return value
}

/** 简答长文本在复核行里截断，避免撑破窄栏。 */
function truncate(text: string, max = 60): string {
  return text.length > max ? `${text.slice(0, max)}…` : text
}

export function ExamQuestionCard({
  index,
  question,
  value,
  onChange,
  review = null,
  locked = false,
  footer = null,
}: ExamQuestionCardProps) {
  const disabled = locked || review !== null
  const mine = keysOf(value)
  const correctKeys = question.kind === 'text' ? [] : keysOf(review?.correct_answer)
  const correct = review?.correct

  const toggle = (key: string) => {
    if (disabled) return
    if (question.kind === 'multiple') {
      const next = mine.includes(key) ? mine.filter((k) => k !== key) : [...mine, key].sort()
      onChange(next)
      return
    }
    onChange([key])
  }

  const markText =
    review === null ? null : correct === true ? '✔ 正确' : correct === false ? '✗ 错误' : '· 已提交'

  return (
    <Card className="sc-qcard">
      <div className="sc-qcard-head">
        <span className="sc-mono">{`Q${index + 1}`}</span>
        <Chip label={KIND_LABEL[question.kind]} />
        {question.direction ? <Chip label={question.direction} tone="direction" /> : null}
        {markText ? (
          <span
            className={
              correct === true ? 'sc-delta-up' : correct === false ? 'sc-delta-down' : undefined
            }
          >
            {markText}
          </span>
        ) : null}
      </div>

      <PromptBody prompt={question.prompt} />

      {question.kind === 'code' ? (
        <>
          <textarea
            className="sc-sandbox-code"
            value={Array.isArray(value) ? '' : value}
            onChange={(event) => onChange(event.target.value)}
            placeholder="在这里写代码：从 /tmp/input.json 读取输入，用 print / console.log 输出"
            aria-label={`第 ${index + 1} 题代码作答`}
            spellCheck={false}
            maxLength={20000}
            rows={14}
            disabled={disabled}
          />
          {review !== null && review.cases.some((item) => !item.ok) ? (
            <ul className="sc-sandbox-cases">
              {review.cases
                .filter((item) => !item.ok)
                .map((item) => (
                  <li className="sc-sandbox-case" key={`case-${item.index}`}>
                    <div className="sc-sandbox-case-head">
                      <span className="sc-sandbox-label">用例 {item.index}</span>
                      <span className="sc-sandbox-status is-bad">未通过</span>
                    </div>
                    {item.error ? <p className="sc-sandbox-error">{item.error}</p> : null}
                    <div className="sc-sandbox-case-fields">
                      <div>
                        <p className="sc-sandbox-label">期望输出</p>
                        <pre className="sc-sandbox-output">{item.expected || '（空）'}</pre>
                      </div>
                      <div>
                        <p className="sc-sandbox-label">实际输出</p>
                        <pre className="sc-sandbox-output">{item.actual || '（空）'}</pre>
                      </div>
                    </div>
                    {item.stderr ? (
                      <pre className="sc-sandbox-output is-error">{item.stderr}</pre>
                    ) : null}
                  </li>
                ))}
            </ul>
          ) : null}
        </>
      ) : question.kind === 'text' ? (
        review !== null ? (
          <div className="sc-qcard-hint">
            <p>你的作答：{truncate(displayAnswer(value))}</p>
            <p>参考答案：{displayAnswer(review.correct_answer) || '本卷未记录'}</p>
          </div>
        ) : (
          <textarea
            value={Array.isArray(value) ? '' : value}
            onChange={(event) => onChange(event.target.value)}
            placeholder="写下你的思路（简答题不计入客观题数）"
            aria-label={`第 ${index + 1} 题作答`}
            disabled={disabled}
          />
        )
      ) : (
        <div className="sc-upload-summary">
          {question.options.map((option) => {
            const selected = mine.includes(option.key)
            const isCorrect = review !== null && correctKeys.includes(option.key)
            const isWrong = review !== null && selected && !correctKeys.includes(option.key)
            const classes = ['sc-opt']
            if (isCorrect) classes.push('is-correct')
            else if (isWrong) classes.push('is-wrong')
            else if (selected) classes.push('is-selected')

            return (
              <label
                key={option.key}
                className={classes.join(' ')}
                aria-disabled={disabled || undefined}
              >
                <input
                  type={question.kind === 'multiple' ? 'checkbox' : 'radio'}
                  name={`exam-${question.id}`}
                  checked={selected}
                  disabled={disabled}
                  onChange={() => toggle(option.key)}
                />
                <span className="sc-opt-key">{option.key}</span>
                <span className="sc-opt-text">{option.text}</span>
              </label>
            )
          })}
        </div>
      )}

      {footer}
    </Card>
  )
}
