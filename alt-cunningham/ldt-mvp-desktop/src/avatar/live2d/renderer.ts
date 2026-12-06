import { loadLive2D } from '../../live2d'
import { RequestFrameGate } from './frameGate'
import {
  clamp,
  createIdleMotion,
  Live2DParameterSmoother,
  mapDriveFrame,
  neutralTargets,
} from './parameterMapper'
import type {
  AvatarDriveFrame,
  Live2DErrorCode,
  Live2DMetrics,
  Live2DRendererOptions,
  Live2DStatus,
} from './types'

const PARAMETER_IDS = {
  mouthOpen: ['ParamMouthOpenY'],
  mouthForm: ['ParamMouthForm'],
  eyeLOpen: ['ParamEyeLOpen'],
  eyeROpen: ['ParamEyeROpen'],
  eyeBallX: ['ParamEyeBallX'],
  eyeBallY: ['ParamEyeBallY'],
  angleX: ['ParamAngleX'],
  angleY: ['ParamAngleY'],
  angleZ: ['ParamAngleZ'],
  browLY: ['ParamBrowLY'],
  browRY: ['ParamBrowRY'],
  cheek: ['ParamCheek'],
  bodyAngleX: ['ParamBodyAngleX'],
  bodyAngleY: ['ParamBodyAngleY'],
  bodyAngleZ: ['ParamBodyAngleZ'],
  breath: ['ParamBreath'],
} as const

type ParameterKey = keyof typeof PARAMETER_IDS

function supportsWebGL2D() {
  try {
    const probe = document.createElement('canvas')
    return Boolean(
      probe.getContext('webgl2') ||
        probe.getContext('webgl') ||
        probe.getContext('experimental-webgl'),
    )
  } catch {
    return false
  }
}

function errorCode(error: unknown): Live2DErrorCode {
  const name = String((error as { name?: string } | null)?.name || '')
  const message = String((error as { message?: string } | null)?.message || error)
  if (name === 'Live2DSdkError' || /cubismcore|pixi\.live2d|script/i.test(message)) {
    return 'SDK_UNAVAILABLE'
  }
  if (/404|not found|failed to fetch|network/i.test(message)) {
    return 'MODEL_MISSING'
  }
  return 'MODEL_LOAD_FAILED'
}

function conciseError(error: unknown) {
  return String((error as { message?: string } | null)?.message || error)
    .replace(/[A-Za-z]:\\[^\s]+/g, '<local-path>')
    .slice(0, 240)
}

/**
 * Browser adapter around Pixi + Cubism. Product code talks only in
 * AvatarDriveFrame and normalized targets; SDK-specific details stay here.
 */
export class Live2DRenderer {
  private readonly canvas: HTMLCanvasElement
  private readonly options: Live2DRendererOptions
  private readonly gate = new RequestFrameGate()
  private readonly smoother = new Live2DParameterSmoother()
  private readonly idle = createIdleMotion()
  private app: any = null
  private model: any = null
  private resizeObserver: ResizeObserver | null = null
  private raf = 0
  private disposed = false
  private frame: AvatarDriveFrame | null = null
  private lastAnimationTime: number | null = null
  private renderedFrames = 0
  private renderWindowStart = 0
  private lastParameterDomUpdate = 0
  private renderFps = 0
  private acceptedFrames = 0
  private staleFrames = 0
  private firstFrameTsMs: number | null = null
  private lastFrameTsMs: number | null = null
  private appliedParameterIds = new Set<string>()

  constructor(canvas: HTMLCanvasElement, options: Live2DRendererOptions) {
    this.canvas = canvas
    this.options = options
  }

  private status(status: Live2DStatus) {
    if (!this.disposed) this.options.onStatus?.(status)
  }

  async mount() {
    this.status({
      phase: 'loading',
      modelId: this.options.modelId,
      detail: '正在检查 WebGL 与模型资源',
    })
    if (!supportsWebGL2D()) {
      this.status({
        phase: 'fallback',
        code: 'WEBGL_UNAVAILABLE',
        modelId: this.options.modelId,
        detail: '当前浏览器或显卡未提供 WebGL，已保留占位诊断画面',
      })
      return false
    }
    try {
      const probe = await fetch(this.options.modelUrl, { method: 'HEAD', cache: 'no-store' })
      if (!probe.ok) {
        throw Object.assign(new Error(`模型资源不可用（HTTP ${probe.status}）`), {
          name: 'Live2DModelMissing',
        })
      }
    } catch {
      this.status({
        phase: 'fallback',
        code: 'MODEL_MISSING',
        modelId: this.options.modelId,
        detail:
          '未找到本地授权 Live2D 模型；请运行 assets/fetch-live2d-assets.ps1，当前使用占位回滚模式',
      })
      return false
    }

    try {
      const PIXI = await loadLive2D()
      if (this.disposed) return false
      this.app = new PIXI.Application({
        view: this.canvas,
        backgroundAlpha: 0,
        antialias: true,
        autoStart: true,
        width: Math.max(1, this.canvas.clientWidth),
        height: Math.max(1, this.canvas.clientHeight),
      })
      const model = await PIXI.live2d.Live2DModel.from(this.options.modelUrl, {
        autoInteract: false,
      })
      if (this.disposed) {
        this.releaseResources()
        return false
      }
      this.model = model
      model.internalModel?.motionManager?.stopAllMotions?.()
      model.anchor.set(0.5, 0.5)
      model.scale.set(1)
      this.app.stage.addChild(model)
      model.on('beforeModelUpdate', () => this.applyParameters())
      this.fit()
      if (typeof ResizeObserver !== 'undefined') {
        this.resizeObserver = new ResizeObserver(() => this.fit())
        this.resizeObserver.observe(this.canvas)
      }
      window.addEventListener('resize', this.fit)
      document.addEventListener('visibilitychange', this.onVisibilityChange)
      this.status({
        phase: 'ready',
        modelId: this.options.modelId,
        detail: `Live2D 已加载 · ${this.appliedParameterIds.size} 个兼容参数`,
      })
      this.renderWindowStart = performance.now()
      this.raf = requestAnimationFrame(this.tick)
      return true
    } catch (error) {
      this.status({
        phase: 'fallback',
        code: errorCode(error),
        modelId: this.options.modelId,
        detail: `${conciseError(error)}；当前使用占位回滚模式`,
      })
      this.releaseResources()
      return false
    }
  }

  startRequest(requestId: string) {
    this.gate.start(requestId)
    this.frame = null
    this.smoother.reset(neutralTargets())
  }

  finishRequest(requestId?: string) {
    this.gate.finish(requestId)
    this.frame = null
  }

  applyFrame(frame: AvatarDriveFrame) {
    const result = this.gate.accept(frame)
    if (!result.accepted) {
      this.staleFrames += 1
      return false
    }
    this.frame = frame
    this.acceptedFrames += 1
    if (result.timestampMs !== null) {
      if (this.firstFrameTsMs === null) this.firstFrameTsMs = result.timestampMs
      this.lastFrameTsMs = result.timestampMs
    }
    return true
  }

  handleMessage(message: Record<string, unknown>) {
    const type = String(message.type || '')
    if (type === 'started') {
      const requestId = String(
        message.request_id || message.media_id || message.utterance_id || '',
      )
      if (requestId) this.startRequest(requestId)
      return
    }
    if (type === 'drive') {
      this.applyFrame(message as AvatarDriveFrame)
      return
    }
    if (type === 'stop') {
      this.finishRequest(String(message.request_id || ''))
    }
  }

  private fit = () => {
    if (!this.app || !this.model || this.disposed) return
    const width = Math.max(1, this.canvas.clientWidth)
    const height = Math.max(1, this.canvas.clientHeight)
    this.app.renderer.resize(width, height)
    const modelWidth = Math.max(
      1,
      Number(this.model.internalModel?.width || this.model.width || 1),
    )
    const modelHeight = Math.max(
      1,
      Number(this.model.internalModel?.height || this.model.height || 1),
    )
    const scale = Math.min(width / modelWidth, height / modelHeight) * 0.92
    this.model.scale.set(scale)
    this.model.x = width / 2
    this.model.y = height / 2
  }

  private onVisibilityChange = () => {
    this.lastAnimationTime = null
  }

  private tick = (now: number) => {
    if (this.disposed) return
    this.raf = requestAnimationFrame(this.tick)
    const dt =
      this.lastAnimationTime === null
        ? 1 / 60
        : clamp((now - this.lastAnimationTime) / 1000, 0, 0.1)
    this.lastAnimationTime = now
    const target = mapDriveFrame(this.frame || {}, now / 1000, dt, this.idle)
    this.smoother.step(target, dt, true)
    if (now - this.lastParameterDomUpdate >= 100) {
      const snapshot = this.smoother.snapshot()
      this.canvas.dataset.live2dMouthOpen = snapshot.mouthOpen.toFixed(3)
      this.canvas.dataset.live2dEyeOpen = snapshot.eyeLOpen.toFixed(3)
      this.canvas.dataset.live2dHeadX = snapshot.angleX.toFixed(3)
      this.canvas.dataset.live2dHeadY = snapshot.angleY.toFixed(3)
      this.canvas.dataset.live2dHeadZ = snapshot.angleZ.toFixed(3)
      this.canvas.dataset.live2dBreath = snapshot.breath.toFixed(3)
      this.lastParameterDomUpdate = now
    }
    this.renderedFrames += 1
    if (now - this.renderWindowStart >= 1000) {
      this.renderFps =
        (this.renderedFrames * 1000) / Math.max(1, now - this.renderWindowStart)
      this.renderedFrames = 0
      this.renderWindowStart = now
    }
  }

  private applyParameters() {
    if (!this.model || this.disposed) return
    const core = this.model.internalModel?.coreModel
    if (!core) return
    const values = this.smoother.snapshot()
    const parameterCount = Number(core.getParameterCount?.() || 0)
    const applied = (key: ParameterKey) => {
      for (const id of PARAMETER_IDS[key]) {
        const index = Number(core.getParameterIndex?.(id))
        if (!Number.isInteger(index) || index < 0 || index >= parameterCount) continue
        let normalized = values[key]
        if (key === 'mouthOpen' || key === 'cheek' || key === 'breath') {
          normalized = clamp(normalized, 0, 1)
        }
        const minimum = Number(core.getParameterMinimumValue?.(index) ?? 0)
        const maximum = Number(core.getParameterMaximumValue?.(index) ?? 1)
        const value =
          normalized >= 0
            ? minimum + normalized * (maximum - minimum)
            : minimum + (normalized + 1) * (maximum - minimum)
        core.setParameterValueByIndex(index, clamp(value, minimum, maximum))
        this.appliedParameterIds.add(id)
        return
      }
    }
    for (const key of Object.keys(PARAMETER_IDS) as ParameterKey[]) applied(key)
  }

  metrics(): Live2DMetrics {
    return {
      renderedFrames: this.renderedFrames,
      renderFps: Math.round(this.renderFps * 10) / 10,
      acceptedFrames: this.acceptedFrames,
      staleFrames: this.staleFrames,
      firstFrameTsMs: this.firstFrameTsMs,
      lastFrameTsMs: this.lastFrameTsMs,
      activeRequestId: this.gate.requestId,
      disposed: this.disposed,
      lastParameters: this.smoother.snapshot(),
    }
  }

  private releaseResources() {
    cancelAnimationFrame(this.raf)
    this.raf = 0
    this.resizeObserver?.disconnect()
    this.resizeObserver = null
    window.removeEventListener('resize', this.fit)
    document.removeEventListener('visibilitychange', this.onVisibilityChange)
    try {
      this.model?.destroy()
    } catch {
      // Model teardown is best-effort after a partial SDK failure.
    }
    this.model = null
    try {
      this.app?.destroy(false)
    } catch {
      // React may reuse the canvas in development StrictMode.
    }
    this.app = null
    this.frame = null
  }

  destroy() {
    if (this.disposed) return
    this.disposed = true
    this.releaseResources()
    this.gate.reset()
  }
}
