/** AI 生成内容显式标识（合规常驻角标）。
 *
 * 法律依据：《人工智能生成合成内容标识办法》要求生成合成内容在**画面里**
 * 有可感知的提示。所以这个角标有三个刻意的设计：
 *   1. **不可关闭、不可点击**（pointerEvents:none）——标识不是 UI 控件，
 *      观众点一下就能藏起来的角标等于没有；
 *   2. **文案由后端下发**（/compliance/ai-label）——标识是合规事实，
 *      改措辞应该改配置，不该让每个页面各写一份（写死必然漏标）；
 *   3. **取不到配置也照常显示**——后端没起、Electron 换了端口，都退回内置
 *      文案。宁可措辞与配置不一致，也不能出现"画面里没有任何标识"。
 *      只有后端**明确**返回 enabled=false 才隐藏（那是显式关掉的配置选择）。
 */
import { useEffect, useState, type CSSProperties } from 'react'

import { authHeaders } from '../api'

interface LabelData {
  enabled: boolean
  text?: string
  notice?: string
  position?: string
  opacity?: number
  font_px?: number
}

/** 兜底文案镜像 libs/compliance.py 的 DEFAULT_LABEL_TEXT，改一处要改两处。 */
const FALLBACK: LabelData = {
  enabled: true,
  text: 'AI 生成 · 虚拟形象',
  position: 'bottom-right',
  opacity: 0.72,
  font_px: 18,
  notice: '本画面由人工智能生成合成，人物形象与声音均为虚拟，非真人。',
}

/** 与 RoomPage.pickApi 同一组候选：开发走 Vite proxy，Electron 直连本地端口。 */
function candidates(): string[] {
  const list: string[] = []
  try {
    if (location.protocol.startsWith('http')) list.push(location.origin + '/api')
  } catch { /* 无 location 的环境（测试）忽略 */ }
  list.push('http://127.0.0.1:8766', 'http://127.0.0.1:8000')
  return list
}

export default function AiLabel({ scale = 1 }: { scale?: number }) {
  const [data, setData] = useState<LabelData | null>(null)

  useEffect(() => {
    // 标记放 effect 内局部变量（不是 useRef）：StrictMode 二次挂载时 ref 值会
    // 残留 true，导致第二次请求的结果被当成"已取消"丢掉，角标永不出现。
    let dead = false
    ;(async () => {
      for (const base of candidates()) {
        try {
          const r = await fetch(base + '/compliance/ai-label', {
            cache: 'no-store', headers: authHeaders(),
          })
          if (!r.ok) continue
          const j = (await r.json()) as LabelData
          if (!dead) setData(j)
          return
        } catch { /* 换下一个候选基址 */ }
      }
      if (!dead) setData(FALLBACK)      // 全部失败 → 照常显示兜底角标
    })()
    return () => { dead = true }
  }, [])

  if (!data || data.enabled === false) return null

  const pos = data.position || 'bottom-right'
  const fontSize = Math.max(10, Math.round((data.font_px || 18) * scale))
  const corner: CSSProperties = { position: 'absolute', zIndex: 20 }
  const gap = Math.max(8, fontSize)
  if (pos === 'top-left') { corner.top = gap; corner.left = gap }
  else if (pos === 'top-right') { corner.top = gap; corner.right = gap }
  else if (pos === 'bottom-left') { corner.bottom = gap; corner.left = gap }
  else { corner.bottom = gap; corner.right = gap }

  return (
    <div
      title={data.notice}
      aria-label={data.notice || data.text}
      style={{
        ...corner,
        background: `rgba(0,0,0,${data.opacity ?? 0.72})`,
        color: '#fff',
        padding: `${Math.round(fontSize * 0.28)}px ${Math.round(fontSize * 0.7)}px`,
        borderRadius: Math.round(fontSize * 0.4),
        fontSize,
        fontWeight: 600,
        letterSpacing: 0.3,
        lineHeight: 1.2,
        whiteSpace: 'nowrap',
        pointerEvents: 'none',
        userSelect: 'none',
      }}
    >
      {data.text}
    </div>
  )
}
