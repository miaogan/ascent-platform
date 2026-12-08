// Live2D 运行时加载器：把 public/vendor 下的 UMD 脚本按依赖序动态加载，
// 返回全局 PIXI 与 PIXI.live2d 命名空间。避免把它们塞进 npm 依赖——
// pixi-live2d-display 对 pixi.js 版本非常敏感，vendor 里是实测兼容的固定组合。
import { isLocalProfile } from './runtimeProfile'

declare global {
  interface Window {
    PIXI?: any
    Live2DCubismCore?: any
  }
}

let loading: Promise<any> | null = null
const scriptLoads = new Map<string, Promise<void>>()

export class Live2DSdkError extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'Live2DSdkError'
  }
}

function loadScript(src: string): Promise<void> {
  const existing = scriptLoads.get(src)
  if (existing) return existing
  const pending = new Promise<void>((resolve, reject) => {
    const current = document.querySelector<HTMLScriptElement>(
      `script[data-ldt="${src}"]`,
    )
    const s = current || document.createElement('script')
    if (!current) {
      s.src = src
      s.async = false
      s.dataset.ldt = src
    }
    if (s.dataset.loaded === 'true') {
      resolve()
      return
    }
    s.onload = () => {
      s.dataset.loaded = 'true'
      resolve()
    }
    s.onerror = () => reject(new Live2DSdkError(`加载脚本失败: ${src}`))
    if (!current) document.head.appendChild(s)
  })
  scriptLoads.set(src, pending)
  pending.catch(() => scriptLoads.delete(src))
  return pending
}

export function loadLive2D(): Promise<any> {
  if (!isLocalProfile()) {
    return Promise.reject(new Error('Live2D/Cubism 仅限显式本地 profile；公开构建不加载受限运行时或角色素材。'))
  }
  if (window.PIXI?.live2d) return Promise.resolve(window.PIXI)
  if (loading) return loading
  loading = (async () => {
    // 顺序敏感：cubismcore → pixi → pixi-live2d-display
    await loadScript('/vendor/live2dcubismcore.min.js')
    if (!window.Live2DCubismCore) {
      throw new Live2DSdkError('Live2D Cubism Core 未注册')
    }
    await loadScript('/vendor/pixi.min.js')
    await loadScript('/vendor/pixi-live2d-display.cubism4.min.js')
    if (!window.PIXI?.live2d) throw new Live2DSdkError('PIXI.live2d 未注册')
    return window.PIXI
  })()
  loading.catch(() => { loading = null })
  return loading
}
