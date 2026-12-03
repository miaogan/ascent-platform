import { useMemo, useState, useEffect } from 'react'
import { whoami } from '../api'

/* ============================================================================
   成本计算器：estimate_cost.py 用量模型的 JS 版（纯前端，无需后端）。
   价格表 / token 构成 / 计费陷阱与 scripts/estimate_cost.py 完全一致。
   ========================================================================== */

// LLM：元/百万 token → [输入价, 输出价]
const LLM: Record<string, [number, number]> = {
  'qwen-plus-character': [0.8, 2.0],
  'deepseek-v4-flash': [1.0, 2.0],
  'doubao-seed-2.1-turbo': [3.0, 15.0],
  'doubao-seed-2.1-pro': [6.0, 30.0],
  'glm-5.2': [8.0, 28.0],
}
// TTS：元/万字符（1汉字=2字符）；ASR：元/小时
const TTS: Record<string, number> = {
  '本地 CosyVoice2': 0.0, 'cosyvoice-v3.5-flash': 0.8,
  'cosyvoice-v3.5-plus': 1.5, 'minimax-speech-2.8': 2.0,
}
const ASR: Record<string, number> = {
  '本地 faster-whisper': 0.0, 'paraformer': 0.288,
  '豆包 ASR 2.0': 1.0, '阿里云实时': 3.5,
}

interface Plan {
  name: string; llm: string | null; tts: string; asr: string
  note: string; vram: number; best?: boolean; flags: string[]
}
const PLANS: Plan[] = [
  { name: '全云 · 省钱', llm: 'qwen-plus-character', tts: 'cosyvoice-v3.5-flash', asr: 'paraformer',
    note: '全部走云，本地只渲染', vram: 1.2, flags: ['云端 TTS 首包延迟可能毁掉口型同步'] },
  { name: '全云 · 质量', llm: 'doubao-seed-2.1-pro', tts: 'cosyvoice-v3.5-plus', asr: '豆包 ASR 2.0',
    note: '效果最好，账单也最高', vram: 1.2, flags: ['云端 TTS 延迟风险', '对话内容全部出境'] },
  { name: '混合 · 推荐', llm: 'qwen-plus-character', tts: '本地 CosyVoice2', asr: '本地 faster-whisper',
    note: 'LLM 上云（质量敏感），TTS/ASR 本地（延迟+零成本）', vram: 5.8, best: true,
    flags: ['TTS 本地 → 口型同步不受网络抖动影响', '需 8GB 显存下做好进程互斥'] },
  { name: '全本地', llm: null, tts: '本地 CosyVoice2', asr: '本地 faster-whisper',
    note: '零月费零出境，但 7B 模型要抢显存', vram: 10.5,
    flags: ['8GB 装不下：7B(4.7)+CosyVoice(2.4)+Whisper(1.6)+Wav2Lip(1.2)≈10.5GB', '需换 3B 模型或升级显卡'] },
]
const PRESETS = [
  { name: '轻度试水', hours: 1, interval: 60, reply: 50 },
  { name: '日常陪伴', hours: 2, interval: 30, reply: 50 },
  { name: '直播 4 小时', hours: 4, interval: 15, reply: 80 },
  { name: '重度直播', hours: 8, interval: 10, reply: 100 },
]
const INPUT_TOKENS = 1410, OUTPUT_TOKENS = 80

function fmt(x: number) { return x < 0.01 ? '≈0' : '¥' + x.toFixed(x < 10 ? 2 : 0) }

export default function CostPage() {
  const [hours, setHours] = useState(2)
  const [interval, setInterval] = useState(30)
  const [reply, setReply] = useState(50)
  const [preset, setPreset] = useState<number | null>(1)
  const [role, setRole] = useState<string>('guest')
  const [roleLoaded, setRoleLoaded] = useState(false)

  useEffect(() => {
    whoami().then(w => { setRole(w.role); setRoleLoaded(true) }).catch(() => { setRole('guest'); setRoleLoaded(true) })
  }, [])

  const u = useMemo(() => {
    const days = 30
    const hoursMonth = hours * days
    const turns = Math.floor((hours * 3600) / interval) * days
    return {
      hoursMonth, turns,
      llmIn: turns * INPUT_TOKENS, llmOut: turns * OUTPUT_TOKENS,
      ttsChars: turns * reply * 2,
    }
  }, [hours, interval, reply])

  const costLLM = (name: string | null) => {
    if (!name) return 0
    const [i, o] = LLM[name]
    return (u.llmIn / 1e6) * i + (u.llmOut / 1e6) * o
  }
  const costTTS = (name: string) => (u.ttsChars / 1e4) * TTS[name]
  const costASR = (name: string) => u.hoursMonth * ASR[name]

  const rows = PLANS.map((p) => {
    const llmC = costLLM(p.llm), ttsC = costTTS(p.tts), asrC = costASR(p.asr)
    return { p, total: llmC + ttsC + asrC, llmC, ttsC, asrC }
  })
  const max = Math.max(...rows.map((r) => r.total), 0.01)

  const applyPreset = (i: number) => {
    const p = PRESETS[i]
    setHours(p.hours); setInterval(p.interval); setReply(p.reply); setPreset(i)
  }
  const touchSlider = () => setPreset(null)

  // 成本计算器是管理员级（含部署方案/价格表等运营敏感信息）
  if (roleLoaded && role !== 'admin') {
    return (
      <div style={{ padding: 60, textAlign: 'center' }}>
        <div style={{ fontSize: 48, marginBottom: 16 }}>🔒</div>
        <h2>成本计算器仅管理员可见</h2>
        <p style={{ color: 'var(--dim)' }}>含部署方案、价格表、计费陷阱等运营敏感信息。</p>
      </div>
    )
  }

  return (
    <div>
      <div className="page-header">
        <h2>成本计算器</h2>
        <span className="sub">云 API vs 本地推理 · 月账单</span>
      </div>
      <div className="page-body" style={{ maxWidth: 1080, margin: '0 auto' }}>
        <div style={{ display: 'grid', gridTemplateColumns: '340px 1fr', gap: 20 }}>
          <div>
            <div className="card">
              <h3>你的用量</h3>
              {[
                { lab: '每天运行时长', val: `${hours} 小时`, min: 0.5, max: 12, step: 0.5, v: hours, set: setHours },
                { lab: '平均互动间隔', val: `${interval} 秒/次`, min: 5, max: 120, step: 5, v: interval, set: setInterval },
                { lab: '每次回复长度', val: `${reply} 字`, min: 10, max: 200, step: 10, v: reply, set: setReply },
              ].map((s) => (
                <div key={s.lab} style={{ marginBottom: 18 }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 12, marginBottom: 6 }}>
                    <span>{s.lab}</span>
                    <span style={{ color: 'var(--accent)', fontWeight: 700 }}>{s.val}</span>
                  </div>
                  <input
                    type="range" min={s.min} max={s.max} step={s.step} value={s.v}
                    onChange={(e) => { s.set(parseFloat(e.target.value)); touchSlider() }}
                    style={{ width: '100%', accentColor: 'var(--accent)' }}
                  />
                </div>
              ))}
              <h3 style={{ marginTop: 16 }}>快捷场景</h3>
              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                {PRESETS.map((p, i) => (
                  <button
                    key={p.name}
                    onClick={() => applyPreset(i)}
                    style={{
                      fontSize: 11, padding: '5px 10px', borderRadius: 8, cursor: 'pointer',
                      background: preset === i ? 'var(--accent)' : '#20264a',
                      color: preset === i ? '#08101f' : 'var(--fg-0)',
                      border: `1px solid ${preset === i ? 'var(--accent)' : 'var(--line)'}`,
                      fontWeight: preset === i ? 600 : 400,
                    }}
                  >{p.name}</button>
                ))}
              </div>
            </div>
            <div className="card">
              <h3>按此用量，每月消耗</h3>
              <div style={{ fontSize: 12, color: 'var(--dim)', lineHeight: 1.8 }}>
                每月时长 <b style={{ color: 'var(--fg-0)' }}>{u.hoursMonth.toFixed(0)} 小时</b> · 每月轮次 <b style={{ color: 'var(--fg-0)' }}>{u.turns.toLocaleString()} 轮</b><br />
                LLM 输入 <b style={{ color: 'var(--fg-0)' }}>{(u.llmIn / 1e6).toFixed(1)}M token</b> · 输出 <b style={{ color: 'var(--fg-0)' }}>{(u.llmOut / 1e6).toFixed(1)}M token</b><br />
                TTS 字符 <b style={{ color: 'var(--fg-0)' }}>{(u.ttsChars / 1e4).toFixed(0)} 万字符</b> · ASR 时长 <b style={{ color: 'var(--fg-0)' }}>{u.hoursMonth.toFixed(0)} 小时</b>
              </div>
            </div>
          </div>

          <div>
            <div className="card">
              <h3>四种部署方案的月账单（人民币）</h3>
              <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 13 }}>
                <thead>
                  <tr>
                    {['方案', 'LLM', 'TTS', 'ASR', '月费'].map((h, i) => (
                      <th key={h} style={{
                        textAlign: i === 4 ? 'right' : 'left', fontSize: 11, color: 'var(--dim)',
                        fontWeight: 600, padding: '8px 10px', borderBottom: '1px solid var(--line)',
                      }}>{h}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {rows.map(({ p, total, llmC, ttsC, asrC }) => {
                    const cls = total < 0.01 ? 'free' : (total >= max * 0.7 && total > 5 ? 'high' : '')
                    return (
                      <tr key={p.name} style={{ background: p.best ? 'rgba(81,216,138,.06)' : 'transparent' }}>
                        <td style={{ padding: 10, borderBottom: '1px solid rgba(42,49,84,.5)', verticalAlign: 'top' }}>
                          <span style={{ fontWeight: 600 }}>{p.name}</span>
                          {p.best && <span style={{
                            fontSize: 10, color: 'var(--ok)', border: '1px solid var(--ok)',
                            borderRadius: 99, padding: '0 6px', marginLeft: 6,
                          }}>推荐</span>}
                          <div style={{ fontSize: 11, color: 'var(--dim)', marginTop: 2, lineHeight: 1.4 }}>{p.note}</div>
                          <div style={{ fontSize: 11, color: 'var(--dim)', whiteSpace: 'nowrap' }}>显存 ~{p.vram}GB</div>
                        </td>
                        <td style={{ padding: 10, borderBottom: '1px solid rgba(42,49,84,.5)', verticalAlign: 'top' }}>
                          {p.llm ? fmt(llmC) : '本地'}
                          <div style={{ fontSize: 11, color: 'var(--dim)', marginTop: 2 }}>{p.llm || 'qwen2.5:7b'}</div>
                        </td>
                        <td style={{ padding: 10, borderBottom: '1px solid rgba(42,49,84,.5)', verticalAlign: 'top' }}>
                          {fmt(ttsC)}
                          <div style={{ fontSize: 11, color: 'var(--dim)', marginTop: 2 }}>{p.tts}</div>
                        </td>
                        <td style={{ padding: 10, borderBottom: '1px solid rgba(42,49,84,.5)', verticalAlign: 'top' }}>
                          {fmt(asrC)}
                          <div style={{ fontSize: 11, color: 'var(--dim)', marginTop: 2 }}>{p.asr}</div>
                        </td>
                        <td style={{ padding: 10, borderBottom: '1px solid rgba(42,49,84,.5)', verticalAlign: 'top', textAlign: 'right' }}>
                          <span style={{
                            fontWeight: 700, whiteSpace: 'nowrap', fontSize: 14,
                            color: cls === 'free' ? 'var(--ok)' : cls === 'high' ? 'var(--warn)' : 'var(--accent)',
                          }}>{total < 0.01 ? '≈免费' : fmt(total)}</span>
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
              <div style={{ fontSize: 11, color: 'var(--dim)', marginTop: 12, lineHeight: 1.6 }}>
                <b>风险提示：</b><br />
                {PLANS.map((p) => p.flags.map((f) => (
                  <span key={p.name + f} style={{
                    display: 'inline-block', fontSize: 10, color: 'var(--warn)',
                    background: 'rgba(255,180,84,.1)', borderRadius: 4, padding: '1px 6px', margin: '2px 4px 0 0',
                  }}>{p.name}：{f}</span>
                )))}
              </div>
            </div>
            <div className="card">
              <h3>计费要点（容易算错的地方）</h3>
              <div style={{ fontSize: 11, color: 'var(--dim)', marginTop: 12, lineHeight: 1.6 }}>
                · 每轮 LLM 输入约 <b>1410 token</b>（人格 500 + 记忆摘要 400 + 历史 6 轮 480 + 当前 30），输出约 80 token。<br />
                · TTS 按字符收费时 <b>1 个汉字 = 2 个计费字符</b>（50 字回复 = 100 字符）。<br />
                · ASR 按<b>直播时长</b>算（流式通道常开），不是按说话时长。<br />
                · 价格为 2026-10-20 公开挂牌价，云厂商调价频繁，动手前请复核：
                <a href="https://help.aliyun.com/zh/model-studio/model-pricing" target="_blank" rel="noreferrer" style={{ color: 'var(--accent)' }}>阿里百炼</a> ·
                <a href="https://api-docs.deepseek.com/quick_start/pricing" target="_blank" rel="noreferrer" style={{ color: 'var(--accent)' }}>DeepSeek</a> ·
                <a href="https://www.volcengine.com/docs/82379/1544106" target="_blank" rel="noreferrer" style={{ color: 'var(--accent)' }}>火山方舟</a>。
                本页只做量级判断，不做报价。
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}
