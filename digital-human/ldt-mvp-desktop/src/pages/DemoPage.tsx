import { useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import {
  chat, getPersona, health, killSwitchStatus, listGroups, listPersonas,
  listSnapshots, memoryRecall, sandboxProposals, ttsSpeak,
} from '../api'

/**
 * 演示台：按固定顺序把「造出来的东西」逐个验一遍，给拍视频一个不会点错的轨道。
 *
 * 它不替代各页面，只做三件事：
 *   1. 把每一幕的讲解词放在正中间（照着念就行，不用背）；
 *   2. 每幕点一下就跑真实接口，把结果写成「通过 / 未验证 / 失败」；
 *   3. 验完直接「打开画面」跳到对应页面，省掉现场翻侧栏。
 *
 * 刻意只读：不建人格、不改档案、不拉闸。唯一有副作用的是第 3 幕的试听，
 * 它真的会让后端合成一句话（并广播到 /ws/drive），这本身就是演示内容。
 */

type Check = { label: string; ok: boolean | null; detail: string }

const ok = (label: string, detail: string): Check => ({ label, ok: true, detail })
const bad = (label: string, detail: string): Check => ({ label, ok: false, detail })
const skip = (label: string, detail: string): Check => ({ label, ok: null, detail })

interface Act {
  id: string
  title: string
  /** 画面里出现什么，讲解词就围绕它说 */
  narration: string
  route: string
  action: string
  run: () => Promise<Check[]>
}

const ACTS: Act[] = [
  {
    id: 'persona',
    title: '人格档案',
    narration:
      '她的「是谁」不写在数据库里，而是一份能 diff、能回滚的档案：身份、语气、价值观、'
      + '禁语、私密/公开两套边界。改一句话，下一次开口就不同。',
    route: '/ascend',
    action: '打开档案页',
    run: async () => {
      const out: Check[] = []
      const list = await listPersonas()
      const ids = list.personas.map(p => (typeof p === 'string' ? p : p.persona_id))
      out.push(ids.length
        ? ok('人格档案', `${ids.length} 份：${ids.slice(0, 6).join('、')}${ids.length > 6 ? '…' : ''}`)
        : bad('人格档案', '一份都没有，先去「造人」向导建一个'))
      out.push(list.active ? ok('当前激活', list.active) : skip('当前激活', '未激活，回退默认档案'))
      const p = await getPersona()
      // raw 仅 admin 可读；guest/user 后端回 {} + public_card（脱敏）。
      // 必须判空：直接读 p.raw.identity.name 会在非 admin 身份下 TypeError（2026-11-16 审查）。
      const name = p.raw?.identity?.name || p.public_card?.name
      const desc = p.raw?.identity?.self_description || p.public_card?.description || ''
      if (name) {
        out.push(ok('档案校验',
          `${name} · ${desc.slice(0, 40)}`
          + (p.raw?.identity ? '' : '（当前身份为脱敏公开卡片，六段原文仅 admin 可读）')))
      } else {
        out.push(bad('档案校验', '既无六段原文也无公开卡片，先去「造人」向导建档案'))
      }
      return out
    },
  },
  {
    id: 'chat',
    title: '对话 + 记忆',
    narration:
      '每句话都会先召回记忆：向量检索拿语义相近的，近期高显著度的兜底。'
      + '所以她会记得上次聊过的事，而不是每次都从零开始。',
    route: '/room',
    action: '去聊天室说一句',
    run: async () => {
      const out: Check[] = []
      const r = await chat({ user_input: '用一句话介绍你自己。' })
      out.push(r.reply
        ? ok('对话回复', `${r.elapsed_ms}ms · ${r.reply.slice(0, 60)}${r.reply.length > 60 ? '…' : ''}`)
        : bad('对话回复', '回复为空'))
      const m = await memoryRecall('我是谁')
      out.push(m.text.trim()
        ? ok('记忆召回', `${m.elapsed_ms}ms · ${m.text.length} 字${m.truncated ? '（已截断）' : ''}`)
        : skip('记忆召回', '零命中；新库属正常，先聊几轮再看'))
      return out
    },
  },
  {
    id: 'voice',
    title: '出声与口型',
    narration:
      '后端只推驱动量：开口度、眨眼、情绪。渲染在前端 GPU 上，所以显存几乎不涨，'
      + '形象换一个 .vrm 文件就行，不用重训。',
    route: '/vtuber2d',
    action: '看 2D 形象',
    run: async () => {
      const out: Check[] = []
      const h = await health()
      out.push(h.tts?.will_speak
        ? ok('TTS 引擎', h.tts.engine || '已就绪')
        : bad('TTS 引擎', h.tts?.reason || '未就绪'))
      out.push(h.drive?.rate_hz
        ? ok('驱动通道', `${h.drive.rate_hz} Hz · source=${h.drive.source || 'idle'}`)
        : skip('驱动通道', '健康信息里没有驱动段'))
      const t0 = performance.now()
      const sp = await ttsSpeak('这是演示台的一句试听。', undefined, { broadcast: true }) as {
        has_audio?: boolean; duration_ms?: number; engine?: string
      }
      const synthMs = performance.now() - t0
      const audioMs = Number(sp.duration_ms || 0)
      // 耗时并进这一行而不是单列一条 skip：并进去才不会把「真的出声了」判成未验证。
      // 数字如实写：本机 CV3 比实时慢，演示时不假装是实时对话。
      if (sp.has_audio && audioMs > 0) {
        out.push(ok('实际出声',
          `${sp.engine || 'TTS'} · ${Math.round(audioMs)}ms 音频`
          + ` · ${(synthMs / 1000).toFixed(1)}s 合成 · RTF ${(synthMs / audioMs).toFixed(2)}`
          + '（本机受显存/功耗限制，不强求实时）'))
      } else {
        out.push(bad('实际出声', '合成没有返回音频'))
      }
      return out
    },
  },
  {
    id: 'group',
    title: '多人格讨论组',
    narration:
      '同一 IP 下的角色可以坐一桌：每轮由发言者自己接话，成员之间不做点对点直连——'
      + '防止私下串联跑偏，也让每句话都可回放。',
    route: '/group',
    action: '进讨论组',
    run: async () => {
      const out: Check[] = []
      const g = await listGroups()
      out.push(g.count > 0 ? ok('讨论组', `已建 ${g.count} 个`) : skip('讨论组', '还没建组，去讨论组页建一个'))
      const first = Object.entries(g.groups)[0]
      if (first) {
        const [gid, info] = first
        const members = typeof info === 'number' ? info : info.members.length
        out.push(ok('首个组', `${gid} · ${members} 位成员`))
      }
      return out
    },
  },
  {
    id: 'sandbox',
    title: '沙箱与回滚',
    narration:
      '她想改自己，得先写提案：预审 → 人审 → 才落到明天档。拉闸一键让所有自主写变成只读，'
      + '记忆快照可以整份退回。',
    route: '/sandbox',
    action: '看沙箱',
    run: async () => {
      const out: Check[] = []
      const sp = await sandboxProposals()
      out.push(ok('明天档提案', `${sp.count} 条`))
      const sn = await listSnapshots()
      out.push(ok('记忆快照', `${sn.count} 个锚点`))
      try {
        const ks = await killSwitchStatus()
        out.push(ks.kill_switch.tripped
          ? bad('红线急停', '已拉闸：所有自主写被拒，需要手动复位')
          : ok('红线急停', `未拉闸 · 近期命中 ${ks.kill_switch.recent_hits}`))
      } catch {
        out.push(skip('红线急停', '当前身份无权限（仅 admin 可读）'))
      }
      return out
    },
  },
]

const VERDICT = {
  pass: { text: '通过', color: 'var(--ok)' },
  fail: { text: '失败', color: 'var(--err)' },
  unverified: { text: '未验证', color: 'var(--warn)' },
}

function verdictOf(checks: Check[]): keyof typeof VERDICT {
  if (checks.some(c => c.ok === false)) return 'fail'
  if (checks.some(c => c.ok === null)) return 'unverified'
  return 'pass'
}

export default function DemoPage() {
  const [index, setIndex] = useState(0)
  const [results, setResults] = useState<Record<string, Check[]>>({})
  const [busy, setBusy] = useState('')
  const navigate = useNavigate()
  const act = ACTS[index]

  const done = useMemo(
    () => ACTS.filter(a => results[a.id]).length,
    [results],
  )

  const runAct = async (i: number) => {
    const target = ACTS[i]
    setBusy(target.id)
    try {
      const checks = await target.run()
      setResults(prev => ({ ...prev, [target.id]: checks }))
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e)
      setResults(prev => ({ ...prev, [target.id]: [bad('本幕执行中断', msg)] }))
    } finally {
      setBusy('')
    }
  }

  const runAll = async () => {
    for (let i = 0; i < ACTS.length; i += 1) {
      setIndex(i)
      // eslint-disable-next-line no-await-in-loop
      await runAct(i)
    }
  }

  const checks = results[act.id] || []
  const verdict = checks.length ? VERDICT[verdictOf(checks)] : null

  return (
    <div>
      <div className="page-header">
        <h2>演示台</h2>
        <span className="sub">五幕导览 · 按顺序跑一遍真实链路 · 已完成 {done}/{ACTS.length}</span>
        <span className={`badge ${verdict ? (verdictOf(checks) === 'pass' ? 'ok' : verdictOf(checks) === 'fail' ? 'err' : 'warn') : ''}`}
          style={{ marginLeft: 'auto' }}>
          {busy ? '运行中…' : verdict ? verdict.text : '未运行'}
        </span>
      </div>

      <div className="page-body" style={{ display: 'grid', gridTemplateColumns: '260px 1fr', gap: 16 }}>
        <div className="card" style={{ padding: 8 }}>
          {ACTS.map((a, i) => {
            const r = results[a.id]
            const state = r ? VERDICT[verdictOf(r)] : null
            return (
              <button
                key={a.id}
                onClick={() => setIndex(i)}
                style={{
                  display: 'block', width: '100%', textAlign: 'left', cursor: 'pointer',
                  background: i === index ? 'var(--bg-2)' : 'transparent',
                  border: '1px solid ' + (i === index ? 'var(--accent)' : 'transparent'),
                  borderRadius: 8, padding: '10px 12px', marginBottom: 4,
                  color: 'var(--fg-0)', font: 'inherit',
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                  <span style={{ color: 'var(--dim)', fontSize: 12 }}>0{i + 1}</span>
                  <span style={{ fontWeight: 600 }}>{a.title}</span>
                  <span style={{ marginLeft: 'auto', fontSize: 11, color: state?.color || 'var(--dim)' }}>
                    {state ? state.text : '—'}
                  </span>
                </div>
              </button>
            )
          })}
          <button className="btn primary" disabled={!!busy} onClick={runAll} style={{ width: '100%', marginTop: 8 }}>
            {busy ? '运行中…' : '从头跑一遍'}
          </button>
        </div>

        <div className="card">
          <h3 style={{ marginTop: 0 }}>{act.title}</h3>
          <p style={{ fontSize: 15, lineHeight: 1.8, color: 'var(--fg-0)', margin: '4px 0 16px' }}>
            {act.narration}
          </p>

          <div style={{ display: 'flex', gap: 8, marginBottom: 16 }}>
            <button className="btn primary" disabled={!!busy} onClick={() => runAct(index)}>
              {busy === act.id ? '验证中…' : '运行本幕'}
            </button>
            <button className="btn" onClick={() => navigate(act.route)}>{act.action}</button>
          </div>

          {checks.length === 0 && (
            <div style={{ fontSize: 12, color: 'var(--dim)' }}>
              点「运行本幕」会用真实接口验一遍；没跑过 ≠ 通过。
            </div>
          )}

          {checks.map((c, i) => (
            <div key={i} style={{
              display: 'flex', gap: 10, padding: '8px 0',
              borderTop: i === 0 ? 'none' : '1px solid var(--border)', fontSize: 13,
            }}>
              <span style={{
                flex: '0 0 54px', color: c.ok === true ? 'var(--ok)' : c.ok === false ? 'var(--err)' : 'var(--warn)',
                fontWeight: 600,
              }}>
                {c.ok === true ? '通过' : c.ok === false ? '失败' : '未验证'}
              </span>
              <span style={{ flex: '0 0 120px', color: 'var(--fg-1)' }}>{c.label}</span>
              <span style={{ color: 'var(--fg-2)' }}>{c.detail}</span>
            </div>
          ))}
        </div>
      </div>
    </div>
  )
}
