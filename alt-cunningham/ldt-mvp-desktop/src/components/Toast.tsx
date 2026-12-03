// 全站唯一 Toast 实现：三态（ok / info / err）+ 可堆叠 + 可关闭 + 长文本可滚动。
// 页面不再各自维护 toast state / 定时器；只调用 showToast(text, tone?, ms?)。
// 第二参兼容旧的布尔写法（true → err、false → ok），页面迁移时调用点零改动。
import { useEffect, useState } from 'react'

export type ToastTone = 'ok' | 'info' | 'err'

interface ToastItem { id: number; text: string; tone: ToastTone }

const OK_MS = 3600   // 成功 / 中性：与 AscendPage、IpProjectPage 原停留时长一致
const ERR_MS = 5000  // 失败：留足阅读长 detail 的时间（对齐 CANCEL_ERR_TOAST_MS）
const MAX_STACK = 4  // 同时最多 4 条，超出丢弃最早的，避免遮住整页

let seq = 0
let items: ToastItem[] = []
const timers = new Map<number, ReturnType<typeof setTimeout>>()
let listeners: Array<(list: ToastItem[]) => void> = []

function emit() {
  const snapshot = items.slice()
  listeners.forEach((l) => l(snapshot))
}

function schedule(id: number, ms: number) {
  const prev = timers.get(id)
  if (prev) clearTimeout(prev)
  timers.set(id, setTimeout(() => dismissToast(id), ms))
}

export function dismissToast(id: number) {
  const t = timers.get(id)
  if (t) clearTimeout(t)
  timers.delete(id)
  if (!items.some((i) => i.id === id)) return
  items = items.filter((i) => i.id !== id)
  emit()
}

/**
 * 弹出一条提示。
 * @param tone 'ok' | 'info' | 'err'（兼容布尔：true=err、false=ok）
 * @param ms   停留毫秒；不传时 ok/info 3.6s、err 5s。传 0 表示不自动消失（只能手动关）。
 */
export function showToast(text: string, tone: ToastTone | boolean = 'ok', ms?: number) {
  const body = String(text ?? '')
  if (!body) return
  const t: ToastTone = typeof tone === 'boolean' ? (tone ? 'err' : 'ok') : tone
  const stay = ms ?? (t === 'err' ? ERR_MS : OK_MS)

  // 同文案同语气去重：重置停留时间，而不是堆两条
  const dup = items.find((i) => i.text === body && i.tone === t)
  if (dup) {
    if (stay > 0) schedule(dup.id, stay)
    emit()
    return
  }

  // 超出上限：先移除最早的一条（并清掉它的定时器）
  if (items.length >= MAX_STACK) {
    const oldest = items[0]
    const timer = timers.get(oldest.id)
    if (timer) clearTimeout(timer)
    timers.delete(oldest.id)
    items = items.slice(1)
  }

  const id = ++seq
  items = [...items, { id, text: body, tone: t }]
  if (stay > 0) schedule(id, stay)
  emit()
}

// 全局挂载一次（AppLayout）。页面通过 showToast 直接调用，不依赖 props/context。
export function ToastHost() {
  const [list, setList] = useState<ToastItem[]>(items.slice())

  useEffect(() => {
    listeners.push(setList)
    setList(items.slice())
    return () => {
      listeners = listeners.filter((l) => l !== setList)
    }
  }, [])

  if (list.length === 0) return null

  return (
    <div className="toast-host">
      {list.map((t) => (
        <div
          key={t.id}
          className={`toast${t.tone === 'err' ? ' is-err' : t.tone === 'info' ? ' is-info' : ''}`}
          role={t.tone === 'err' ? 'alert' : 'status'}
          aria-live={t.tone === 'err' ? 'assertive' : 'polite'}
        >
          <span className="toast-text">{t.text}</span>
          <button className="toast-close" onClick={() => dismissToast(t.id)} aria-label="关闭提示">×</button>
        </div>
      ))}
    </div>
  )
}
