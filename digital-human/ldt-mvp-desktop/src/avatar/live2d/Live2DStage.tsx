import {
  forwardRef,
  useEffect,
  useImperativeHandle,
  useRef,
  useState,
} from 'react'
import type { Live2DModelManifest } from './manifest'
import { Live2DRenderer } from './renderer'
import type {
  Live2DMetrics,
  Live2DStatus,
} from './types'

export interface Live2DStageHandle {
  handleMessage(message: Record<string, unknown>): void
  metrics(): Live2DMetrics | null
}

interface Props {
  enabled: boolean
  manifest: Live2DModelManifest
  onStatus?: (status: Live2DStatus) => void
  onMetrics?: (metrics: Live2DMetrics) => void
}

export const Live2DStage = forwardRef<Live2DStageHandle, Props>(
  function Live2DStage({ enabled, manifest, onStatus, onMetrics }, ref) {
    const canvasRef = useRef<HTMLCanvasElement>(null)
    const rendererRef = useRef<Live2DRenderer | null>(null)
    const callbackRef = useRef({ onStatus, onMetrics })
    const [metrics, setMetrics] = useState<Live2DMetrics | null>(null)
    const [status, setStatus] = useState<Live2DStatus>({
      phase: enabled ? 'loading' : 'fallback',
      detail: enabled ? '等待初始化' : '占位诊断模式（Live2D 功能开关关闭）',
      modelId: manifest.id,
    })

    useEffect(() => {
      callbackRef.current = { onStatus, onMetrics }
    }, [onStatus, onMetrics])

    useImperativeHandle(
      ref,
      () => ({
        handleMessage(message: Record<string, unknown>) {
          rendererRef.current?.handleMessage(message)
        },
        metrics() {
          return rendererRef.current?.metrics() || null
        },
      }),
      [],
    )

    useEffect(() => {
      if (!enabled || !canvasRef.current) {
        const disabled = {
          phase: 'fallback' as const,
          detail: '占位诊断模式（Live2D 功能开关关闭）',
          modelId: manifest.id,
        }
        setStatus(disabled)
        callbackRef.current.onStatus?.(disabled)
        return
      }
      const renderer = new Live2DRenderer(canvasRef.current, {
        modelUrl: manifest.modelUrl,
        modelId: manifest.id,
        onStatus(next) {
          setStatus(next)
          callbackRef.current.onStatus?.(next)
        },
      })
      rendererRef.current = renderer
      void renderer.mount()
      const metricsTimer = window.setInterval(() => {
        const next = renderer.metrics()
        setMetrics(next)
        callbackRef.current.onMetrics?.(next)
      }, 1000)
      return () => {
        window.clearInterval(metricsTimer)
        renderer.destroy()
        if (rendererRef.current === renderer) rendererRef.current = null
      }
    }, [enabled, manifest.id, manifest.modelUrl])

    if (!enabled) return null
    const failed = status.phase === 'fallback'
    return (
      <div
        data-testid="live2d-stage"
        data-status={status.phase}
        data-error-code={status.code || ''}
        data-render-fps={metrics?.renderFps || 0}
        data-rendered-frames={metrics?.renderedFrames || 0}
        data-accepted-frames={metrics?.acceptedFrames || 0}
        data-stale-frames={metrics?.staleFrames || 0}
        data-mouth-open={metrics?.lastParameters?.mouthOpen.toFixed(3) || ''}
        data-eye-open={metrics?.lastParameters?.eyeLOpen.toFixed(3) || ''}
        data-head-x={metrics?.lastParameters?.angleX.toFixed(3) || ''}
        data-head-y={metrics?.lastParameters?.angleY.toFixed(3) || ''}
        data-head-z={metrics?.lastParameters?.angleZ.toFixed(3) || ''}
        data-breath={metrics?.lastParameters?.breath.toFixed(3) || ''}
        style={{ position: 'absolute', inset: 0, pointerEvents: 'none' }}
      >
        <canvas
          ref={canvasRef}
          aria-label={`Live2D ${manifest.title}`}
          style={{
            position: 'absolute',
            inset: 0,
            width: '100%',
            height: '100%',
            opacity: status.phase === 'ready' ? 1 : 0,
            transition: 'opacity 180ms ease',
          }}
        />
        <div
          style={{
            position: 'absolute',
            right: 12,
            bottom: 10,
            maxWidth: 340,
            color: 'rgba(235,244,250,.62)',
            fontSize: 9,
            lineHeight: 1.3,
            textAlign: 'right',
            textShadow: '0 1px 3px rgba(0,0,0,.8)',
          }}
        >
          {manifest.attribution}
        </div>
        {status.phase !== 'ready' && (
          <div
            role="status"
            className={`live2d-status ${failed ? 'warn' : ''}`}
            style={{
              position: 'absolute',
              left: 16,
              bottom: 16,
              maxWidth: 460,
              padding: '9px 12px',
              borderRadius: 8,
              background: failed ? 'rgba(74,35,15,.9)' : 'rgba(10,20,35,.82)',
              color: '#f2f7fb',
              fontSize: 12,
              lineHeight: 1.45,
              border: `1px solid ${failed ? 'rgba(255,174,92,.55)' : 'rgba(116,180,225,.35)'}`,
            }}
          >
            <strong>
              {status.phase === 'loading'
                ? 'Live2D 加载中'
                : `Live2D 不可用${status.code ? ` · ${status.code}` : ''}`}
            </strong>
            {status.detail && <div>{status.detail}</div>}
            {manifest.attribution && (
              <div style={{ opacity: 0.72, marginTop: 4 }}>{manifest.attribution}</div>
            )}
          </div>
        )}
      </div>
    )
  },
)
