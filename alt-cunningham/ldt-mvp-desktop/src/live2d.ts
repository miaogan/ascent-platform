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

function loadScript(src: string): Promise<void> {
  return new Promise((resolve, reject) => {
    // 已加载过就直接 resolve（script 标签幂等）
    if (document.querySelector(`script[data-ldt="${src}"]`)) {
      resolve()
      return
    }
    const s = document.createElement('script')
    s.src = src
    s.async = false
    s.dataset.ldt = src
    s.onload = () => resolve()
    s.onerror = () => reject(new Error(`加载脚本失败: ${src}`))
    document.head.appendChild(s)
  })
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
    await loadScript('/vendor/pixi.min.js')
    await loadScript('/vendor/pixi-live2d-display.cubism4.min.js')
    if (!window.PIXI?.live2d) throw new Error('PIXI.live2d 未注册')
    return window.PIXI
  })()
  return loading
}
