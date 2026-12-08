import { useEffect, useState } from 'react'

import { api } from '../../api/client'
import type { SandboxRunResult } from '../../api/types'
import { Button } from '../ui/Button'

/** 判分口径的前端镜像：统一换行、去每行行尾空白、去末尾空行（与 `sandbox_judge.normalize_output` 一致）。 */
function normalizeOutput(text: string): string {
  const lines = text.replace(/\r\n/g, '\n').replace(/\r/g, '\n').split('\n').map((line) => line.trimEnd())
  while (lines.length > 0 && lines[lines.length - 1] === '') lines.pop()
  return lines.join('\n')
}

export interface CodeSampleRunnerProps {
  runtime: 'python' | 'node'
  /** 当前编辑器里的代码（由页面持有状态） */
  code: string
  /** 公开示例输入（写入沙箱内 /tmp/input.json） */
  inputJson: string
  /** 公开示例的期望输出 */
  expectedStdout: string
  /** 提交中 / 已判分时禁用，避免重复打沙箱 */
  disabled?: boolean
}

/**
 * 代码题「运行示例」：只跑题库公开的第一条用例，展示实际输出并与期望对比。
 *
 * 边界：不写库、不判分、不占用正式提交机会；正式提交仍由服务端按全部用例判分。
 */
export function CodeSampleRunner({
  runtime,
  code,
  inputJson,
  expectedStdout,
  disabled = false,
}: CodeSampleRunnerProps) {
  const [running, setRunning] = useState(false)
  const [result, setResult] = useState<SandboxRunResult | null>(null)
  const [error, setError] = useState('')

  // 代码或示例变化后旧结果自动失效，避免把上一次的输出误当成本次结果。
  useEffect(() => {
    setResult(null)
    setError('')
  }, [code, runtime, inputJson])

  const run = async () => {
    if (code.trim() === '') {
      setError('先写代码，再运行示例')
      return
    }
    setRunning(true)
    setError('')
    try {
      setResult(
        await api.sandboxExecute({
          runtime,
          code,
          input_json: inputJson,
          timeout_s: 10,
        }),
      )
    } catch (exc) {
      const message = (exc as { message?: string }).message
      setError(message ?? '运行示例失败，请稍后重试')
    } finally {
      setRunning(false)
    }
  }

  const matched =
    result !== null &&
    result.error === '' &&
    normalizeOutput(result.stdout) === normalizeOutput(expectedStdout)

  return (
    <div className="sc-upload-summary">
      <div className="sc-sandbox-actions">
        <Button
          type="button"
          variant="secondary"
          size="sm"
          loading={running}
          disabled={disabled}
          onClick={() => void run()}
        >
          {result === null ? '运行示例' : '重新运行示例'}
        </Button>
        <span className="sc-sandbox-hint">
          示例只跑 1 条公开用例；正式提交仍按题库全部用例判分。
        </span>
      </div>

      {inputJson ? (
        <>
          <p className="sc-sandbox-label">示例输入（/tmp/input.json）</p>
          <pre className="sc-sandbox-output">{inputJson}</pre>
        </>
      ) : null}
      <p className="sc-sandbox-label">示例期望输出</p>
      <pre className="sc-sandbox-output">{expectedStdout || '（空）'}</pre>

      {error ? <p className="sc-sandbox-error">{error}</p> : null}
      {result ? (
        <>
          <div className="sc-sandbox-result-head">
            <span className={`sc-sandbox-status ${matched ? 'is-ok' : 'is-bad'}`}>
              {matched ? '与示例一致' : '与示例不一致'}
            </span>
            {result.error ? <span className="sc-sandbox-hint">{result.error}</span> : null}
          </div>
          <p className="sc-sandbox-label">实际输出</p>
          <pre className={`sc-sandbox-output ${matched ? '' : 'is-error'}`}>
            {result.stdout || '（空）'}
          </pre>
          {result.stderr ? (
            <pre className="sc-sandbox-output is-error">{result.stderr}</pre>
          ) : null}
        </>
      ) : null}
    </div>
  )
}
