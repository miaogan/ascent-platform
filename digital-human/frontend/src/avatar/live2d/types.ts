export type Live2DPhase = 'idle' | 'loading' | 'ready' | 'fallback'

export type Live2DErrorCode =
  | 'WEBGL_UNAVAILABLE'
  | 'SDK_UNAVAILABLE'
  | 'MODEL_MISSING'
  | 'MODEL_LOAD_FAILED'
  | 'RENDER_FAILED'
  | 'DISPOSED'

export interface Live2DStatus {
  phase: Live2DPhase
  code?: Live2DErrorCode
  detail?: string
  modelId?: string
}

/**
 * Product-level animation input. It intentionally does not expose Cubism
 * parameter IDs, so transport and rendering can evolve independently.
 */
export interface AvatarDriveFrame {
  request_id?: string
  media_id?: string
  ts_ms?: number
  offset_ms?: number
  mouth?: number
  blink?: number
  energy?: number
  expr?: string
  source?: string
  visemes?: Record<string, unknown> | null
  a2d?: Record<string, unknown> | null
}

export interface Live2DParameterTargets {
  mouthOpen: number
  mouthForm: number
  eyeLOpen: number
  eyeROpen: number
  eyeBallX: number
  eyeBallY: number
  angleX: number
  angleY: number
  angleZ: number
  browLY: number
  browRY: number
  cheek: number
  bodyAngleX: number
  bodyAngleY: number
  bodyAngleZ: number
  breath: number
}

export interface Live2DMetrics {
  renderedFrames: number
  renderFps: number
  acceptedFrames: number
  staleFrames: number
  firstFrameTsMs: number | null
  lastFrameTsMs: number | null
  activeRequestId: string
  disposed: boolean
  lastParameters: Live2DParameterTargets | null
}

export interface Live2DRendererOptions {
  modelUrl: string
  modelId?: string
  onStatus?: (status: Live2DStatus) => void
}
