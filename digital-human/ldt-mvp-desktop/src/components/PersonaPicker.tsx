// 现场选人：人格下拉选择器（替代全局「激活」开关）
// 选项 = 当前账号有权限的人格列表（GET /persona/list，guest 脱敏为 {persona_id, name}）。
// 选中值 = 本轮对话/发声用哪份人格（persona_id），缺省空串 = 后端全局激活（兜底）。
// 选择存 localStorage，跨页面记住上次选的人。

import { useEffect, useState } from 'react'
import { listPersonas } from '../api'

interface PersonaOption {
  id: string
  name: string
}

const LS_KEY = 'persona_picker_selected'

export function usePersonaSelection(): [string, (v: string) => void] {
  const [sel, setSel] = useState<string>(() => localStorage.getItem(LS_KEY) || '')
  const set = (v: string) => { setSel(v); localStorage.setItem(LS_KEY, v) }
  return [sel, set]
}

export default function PersonaPicker(props: {
  value: string
  onChange: (persona_id: string) => void
  allowDefault?: boolean        // 是否提供「默认（激活人格）」空选项
  style?: React.CSSProperties
}) {
  const { value, onChange, allowDefault = true, style } = props
  const [options, setOptions] = useState<PersonaOption[]>([])
  const [loaded, setLoaded] = useState(false)

  useEffect(() => {
    let dead = false
    ;(async () => {
      try {
        const pl = await listPersonas()
        if (dead) return
        // 统一抽 {id, name}：admin 拿 string 数组，guest 拿 {persona_id, name} 数组
        const opts: PersonaOption[] = (pl.personas || []).map((p: any) =>
          typeof p === 'string' ? { id: p, name: p } : { id: p.persona_id, name: p.name || p.persona_id }
        )
        setOptions(opts)
      } catch {
        if (!dead) setOptions([])
      } finally {
        if (!dead) setLoaded(true)
      }
    })()
    return () => { dead = true }
  }, [])

  return (
    <select
      className="select"
      value={value}
      onChange={e => onChange(e.target.value)}
      style={style}
      title="现场选人：本次对话/发声用哪份人格（缺省=全局激活）"
    >
      {allowDefault && <option value="">默认（激活人格）</option>}
      {options.map(o => <option key={o.id} value={o.id}>{o.name}</option>)}
      {!loaded && <option disabled>加载中…</option>}
      {loaded && options.length === 0 && <option disabled>（无可用人格）</option>}
    </select>
  )
}
