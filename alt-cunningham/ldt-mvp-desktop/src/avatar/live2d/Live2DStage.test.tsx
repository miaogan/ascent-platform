import { render, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { Live2DStage } from './Live2DStage'
import { HIYORI_SAMPLE } from './manifest'

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('Live2DStage failure states', () => {
  it('renders a loading state while the model probe is pending', async () => {
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({} as unknown as WebGLRenderingContext)
    let finishProbe: ((response: Response) => void) | undefined
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation(
        () => new Promise<Response>((resolve) => { finishProbe = resolve }),
      ),
    )
    const { getByRole } = render(<Live2DStage enabled manifest={HIYORI_SAMPLE} />)
    expect(getByRole('status').textContent).toContain('Live2D 加载中')
    finishProbe?.({ ok: false, status: 404 } as Response)
    await waitFor(() => {
      expect(getByRole('status').textContent).toContain('MODEL_MISSING')
    })
  })

  it('reports the explicit placeholder rollback state when disabled', async () => {
    const onStatus = vi.fn()
    const { container } = render(
      <Live2DStage enabled={false} manifest={HIYORI_SAMPLE} onStatus={onStatus} />,
    )
    expect(container.firstChild).toBeNull()
    await waitFor(() => {
      expect(onStatus).toHaveBeenCalledWith(
        expect.objectContaining({ phase: 'fallback' }),
      )
    })
  })

  it('renders a visible WebGL failure instead of a blank stage', async () => {
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
    const onStatus = vi.fn()
    const { getByRole, getByTestId } = render(
      <Live2DStage enabled manifest={HIYORI_SAMPLE} onStatus={onStatus} />,
    )
    await waitFor(() => {
      expect(getByTestId('live2d-stage').dataset.errorCode).toBe('WEBGL_UNAVAILABLE')
    })
    expect(getByRole('status').textContent).toContain('占位诊断画面')
    expect(onStatus).toHaveBeenCalledWith(
      expect.objectContaining({ code: 'WEBGL_UNAVAILABLE' }),
    )
  })

  it('renders a model-missing state with the local fetch instruction', async () => {
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({} as WebGLRenderingContext)
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({ ok: false, status: 404 } as Response),
    )
    const { getByRole, getByTestId } = render(
      <Live2DStage enabled manifest={HIYORI_SAMPLE} />,
    )
    await waitFor(() => {
      expect(getByTestId('live2d-stage').dataset.errorCode).toBe('MODEL_MISSING')
    })
    expect(getByRole('status').textContent).toContain('fetch-live2d-assets.ps1')
  })
})
