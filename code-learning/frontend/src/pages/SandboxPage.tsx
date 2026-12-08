/**
 * epic/blend 代码沙箱：单次运行 + 按测试用例判分。
 *
 * 明确边界：代码在 NexusFlow 沙箱里执行，输入写入 `/tmp/input.json`（沙箱没有 stdin）。
 * 判分只比对标准输出、给通过率；不写错题本、不保存代码、不做加权或部分分。
 */

import { useState } from 'react'

import { api } from '../api/client'
import type { SandboxCase, SandboxJudgeResult, SandboxRunResult } from '../api/types'
import { Button } from '../components/ui/Button'
import { Card } from '../components/ui/Card'
import { HeroEm, PageHero } from '../components/ui/PageHero'

type Runtime = 'python' | 'node'

const SAMPLE_CODE: Record<Runtime, string> = {
  python: [
    "import json",
    "",
    "with open('/tmp/input.json', encoding='utf-8') as f:",
    '    data = json.load(f)',
    '',
    "print(sum(data['nums']))",
    '',
  ].join('\n'),
  node: [
    "const fs = require('fs')",
    '',
    "const data = JSON.parse(fs.readFileSync('/tmp/input.json', 'utf8'))",
    '',
    'console.log(data.nums.reduce((sum, n) => sum + n, 0))',
    '',
  ].join('\n'),
}

const MAX_CASES = 8

const DEFAULT_CASES: SandboxCase[] = [
  { input_json: '{"nums": [1, 2, 3]}', expected_stdout: '6' },
  { input_json: '{"nums": [10, 20, 30]}', expected_stdout: '60' },
]

export default function SandboxPage() {
  const [runtime, setRuntime] = useState<Runtime>('python')
  const [code, setCode] = useState(SAMPLE_CODE.python)
  const [inputJson, setInputJson] = useState('{"nums": [1, 2, 3]}')
  const [timeoutS, setTimeoutS] = useState(20)
  const [result, setResult] = useState<SandboxRunResult | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)

  const [cases, setCases] = useState<SandboxCase[]>(DEFAULT_CASES)
  const [judge, setJudge] = useState<SandboxJudgeResult | null>(null)
  const [judgeError, setJudgeError] = useState('')
  const [judgeLoading, setJudgeLoading] = useState(false)

  const switchRuntime = (next: Runtime): void => {
    setRuntime(next)
    // 只有仍是另一门语言的示例时才替换，避免覆盖用户已经写好的代码。
    if (code === SAMPLE_CODE.python || code === SAMPLE_CODE.node) {
      setCode(SAMPLE_CODE[next])
    }
  }

  const run = async (): Promise<void> => {
    setLoading(true)
    setError('')
    try {
      setResult(
        await api.sandboxExecute({
          runtime,
          code,
          input_json: inputJson,
          timeout_s: timeoutS,
        }),
      )
    } catch (exc) {
      const message = (exc as { message?: string }).message
      setError(message ?? '代码执行失败，请稍后重试')
    } finally {
      setLoading(false)
    }
  }

  const runJudge = async (): Promise<void> => {
    setJudgeLoading(true)
    setJudgeError('')
    try {
      setJudge(
        await api.sandboxJudge({
          runtime,
          code,
          cases,
          timeout_s: timeoutS,
        }),
      )
    } catch (exc) {
      const message = (exc as { message?: string }).message
      setJudgeError(message ?? '判分失败，请稍后重试')
    } finally {
      setJudgeLoading(false)
    }
  }

  const patchCase = (index: number, patch: Partial<SandboxCase>): void => {
    setCases((prev) =>
      prev.map((item, at) => (at === index ? { ...item, ...patch } : item)),
    )
  }

  return (
    <div className="sc-sandbox">
      <PageHero
        index="22"
        kicker="SANDBOX / 沙箱"
        title={<>把代码跑起来，<HeroEm>再谈对错</HeroEm></>}
        lead={
          <>
          代码在 NexusFlow 的隔离沙箱里执行。可以单次运行看输出，也可以填几条测试用例
          逐条判分；输入会写入沙箱内的 <code>/tmp/input.json</code>。判分只比对标准输出，
          不写错题本、不保存代码。
          </>
        }
      />

      <Card className="sc-sandbox-card">
        <div className="sc-sandbox-toolbar">
          <label className="sc-sandbox-label" htmlFor="sandbox-runtime">
            运行语言
          </label>
          <select
            id="sandbox-runtime"
            className="sc-filter-select"
            value={runtime}
            onChange={(event) => switchRuntime(event.target.value as Runtime)}
          >
            <option value="python">Python 3.11</option>
            <option value="node">Node.js 18</option>
          </select>

          <label className="sc-sandbox-label" htmlFor="sandbox-timeout">
            超时（秒）
          </label>
          <input
            id="sandbox-timeout"
            className="sc-sandbox-timeout"
            type="number"
            min={1}
            max={60}
            value={timeoutS}
            onChange={(event) => setTimeoutS(Number(event.target.value) || 20)}
          />
        </div>

        <label className="sc-sandbox-label" htmlFor="sandbox-code">
          代码
        </label>
        <textarea
          id="sandbox-code"
          className="sc-sandbox-code"
          value={code}
          onChange={(event) => setCode(event.target.value)}
          spellCheck={false}
          maxLength={20000}
          rows={12}
        />

        <label className="sc-sandbox-label" htmlFor="sandbox-input">
          单次运行的输入（写入 /tmp/input.json，可留空）
        </label>
        <textarea
          id="sandbox-input"
          className="sc-sandbox-input"
          value={inputJson}
          onChange={(event) => setInputJson(event.target.value)}
          spellCheck={false}
          maxLength={8000}
          rows={3}
        />

        <div className="sc-sandbox-actions">
          <Button type="button" loading={loading} onClick={() => void run()}>
            运行一次
          </Button>
          <span className="sc-sandbox-hint">
            沙箱不可访问外网；耗时受超时限制，长任务请拆分。
          </span>
        </div>
      </Card>

      {error ? (
        <Card className="sc-sandbox-card">
          <p className="sc-sandbox-error">{error}</p>
        </Card>
      ) : null}

      {result ? (
        <Card className="sc-sandbox-card">
          <div className="sc-sandbox-result-head">
            <span className={`sc-sandbox-status ${result.success ? 'is-ok' : 'is-bad'}`}>
              {result.success ? '执行成功' : '执行失败'}
            </span>
            {result.sandbox_id ? (
              <span className="sc-sandbox-hint">sandbox {result.sandbox_id}</span>
            ) : null}
          </div>
          {result.error ? <p className="sc-sandbox-error">{result.error}</p> : null}
          <p className="sc-sandbox-label">标准输出</p>
          <pre className="sc-sandbox-output">{result.stdout || '（空）'}</pre>
          {result.stderr ? (
            <>
              <p className="sc-sandbox-label">标准错误</p>
              <pre className="sc-sandbox-output is-error">{result.stderr}</pre>
            </>
          ) : null}
        </Card>
      ) : null}

      <Card className="sc-sandbox-card">
        <div className="sc-sandbox-result-head">
          <strong className="sc-sandbox-label">测试用例判分（最多 {MAX_CASES} 条）</strong>
          <span className="sc-sandbox-hint">
            每行去行尾空白、忽略末尾空行后逐行全等才算通过；通过率 = 通过数 / 用例数。
          </span>
        </div>

        <ul className="sc-sandbox-cases">
          {cases.map((item, index) => (
            <li className="sc-sandbox-case" key={`case-${index}`}>
              <div className="sc-sandbox-case-head">
                <span className="sc-sandbox-label">用例 {index + 1}</span>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  disabled={cases.length <= 1}
                  onClick={() =>
                    setCases((prev) => prev.filter((_entry, at) => at !== index))
                  }
                >
                  删除
                </Button>
              </div>
              <div className="sc-sandbox-case-fields">
                <label className="sc-sandbox-label">
                  输入（/tmp/input.json）
                  <textarea
                    className="sc-sandbox-input"
                    value={item.input_json}
                    onChange={(event) =>
                      patchCase(index, { input_json: event.target.value })
                    }
                    spellCheck={false}
                    maxLength={4000}
                    rows={3}
                  />
                </label>
                <label className="sc-sandbox-label">
                  期望输出
                  <textarea
                    className="sc-sandbox-input"
                    value={item.expected_stdout}
                    onChange={(event) =>
                      patchCase(index, { expected_stdout: event.target.value })
                    }
                    spellCheck={false}
                    maxLength={4000}
                    rows={3}
                  />
                </label>
              </div>
            </li>
          ))}
        </ul>

        <div className="sc-sandbox-actions">
          <Button
            type="button"
            variant="secondary"
            size="sm"
            disabled={cases.length >= MAX_CASES}
            onClick={() =>
              setCases((prev) => [...prev, { input_json: '', expected_stdout: '' }])
            }
          >
            添加用例
          </Button>
          <Button type="button" loading={judgeLoading} onClick={() => void runJudge()}>
            按用例判分
          </Button>
        </div>
      </Card>

      {judgeError ? (
        <Card className="sc-sandbox-card">
          <p className="sc-sandbox-error">{judgeError}</p>
        </Card>
      ) : null}

      {judge ? (
        <Card className="sc-sandbox-card">
          <div className="sc-sandbox-result-head">
            <span
              className={`sc-sandbox-status ${judge.passed === judge.total ? 'is-ok' : 'is-bad'}`}
            >
              通过 {judge.passed} / {judge.total}
            </span>
            <span className="sc-sandbox-hint">通过率 {judge.score}%</span>
          </div>
          <ul className="sc-sandbox-cases">
            {judge.cases.map((item) => (
              <li className="sc-sandbox-case" key={`judge-${item.index}`}>
                <div className="sc-sandbox-case-head">
                  <span className="sc-sandbox-label">用例 {item.index}</span>
                  <span
                    className={`sc-sandbox-status ${item.ok ? 'is-ok' : 'is-bad'}`}
                  >
                    {item.ok ? '通过' : '未通过'}
                  </span>
                </div>
                {item.error ? <p className="sc-sandbox-error">{item.error}</p> : null}
                {!item.ok ? (
                  <div className="sc-sandbox-case-fields">
                    <div>
                      <p className="sc-sandbox-label">期望</p>
                      <pre className="sc-sandbox-output">{item.expected || '（空）'}</pre>
                    </div>
                    <div>
                      <p className="sc-sandbox-label">实际</p>
                      <pre className="sc-sandbox-output">{item.actual || '（空）'}</pre>
                    </div>
                  </div>
                ) : null}
                {item.stderr ? (
                  <pre className="sc-sandbox-output is-error">{item.stderr}</pre>
                ) : null}
              </li>
            ))}
          </ul>
        </Card>
      ) : null}
    </div>
  )
}
