import { describe, expect, it } from 'vitest'
import {
  createIdleMotion,
  Live2DParameterSmoother,
  mapDriveFrame,
  neutralTargets,
} from './parameterMapper'

describe('Live2D parameter mapper', () => {
  it('maps visemes and audio energy to bounded mouth values', () => {
    const idle = createIdleMotion()
    const result = mapDriveFrame(
      {
        mouth: 0.35,
        energy: 0.8,
        visemes: { aa: 0.9, ih: 0.2, ou: 0.1 },
        a2d: { mouth_curve: 0.4 },
      },
      1,
      1 / 60,
      idle,
    )
    expect(result.mouthOpen).toBeGreaterThan(0.7)
    expect(result.mouthOpen).toBeLessThanOrEqual(1)
    expect(result.mouthForm).toBeGreaterThan(0)
  })

  it('blinks without overriding the expression eye baseline', () => {
    const idle = createIdleMotion()
    const result = mapDriveFrame(
      { blink: 1, a2d: { eye_open: 0.7 } },
      1,
      1 / 60,
      idle,
    )
    expect(result.eyeLOpen).toBeLessThan(0.1)
    expect(result.eyeROpen).toBe(result.eyeLOpen)
  })

  it('adds breathing and slight head motion even without a drive frame', () => {
    const idle = createIdleMotion()
    const result = mapDriveFrame({}, 1.05, 1 / 60, idle)
    expect(result.breath).not.toBe(0.5)
    expect(Math.abs(result.angleX)).toBeGreaterThan(0)
    expect(result.mouthOpen).toBe(0)
  })

  it('ignores unknown a2d fields and malformed numbers', () => {
    const idle = createIdleMotion()
    const result = mapDriveFrame(
      {
        mouth: Number.NaN,
        energy: Number.POSITIVE_INFINITY,
        a2d: { not_a_live2d_parameter: 99, head_nod: 'bad' },
      },
      3,
      1 / 60,
      idle,
    )
    expect(result.mouthOpen).toBe(0)
    expect(Object.values(result).every(Number.isFinite)).toBe(true)
  })
})

describe('Live2D parameter smoothing', () => {
  it('approaches a target without exceeding the per-frame delta bounds', () => {
    const smoother = new Live2DParameterSmoother()
    smoother.reset(neutralTargets())
    const first = smoother.step({ ...neutralTargets(), mouthOpen: 1, angleZ: 1 }, 1 / 60)
    expect(first.mouthOpen).toBeGreaterThan(0)
    expect(first.mouthOpen).toBeLessThan(0.12)
    expect(first.angleZ).toBeGreaterThan(0)
    expect(first.angleZ).toBeLessThan(0.05)
    const next = smoother.step({ ...neutralTargets(), mouthOpen: 1, angleZ: 1 }, 1 / 60)
    expect(next.mouthOpen).toBeGreaterThan(first.mouthOpen)
    expect(next.mouthOpen).toBeLessThanOrEqual(1)
  })

  it('switches immediately when smoothing is explicitly disabled', () => {
    const smoother = new Live2DParameterSmoother()
    const result = smoother.step(
      { ...neutralTargets(), mouthOpen: 1, eyeLOpen: 0.2 },
      1 / 60,
      false,
    )
    expect(result.mouthOpen).toBe(1)
    expect(result.eyeLOpen).toBe(0.2)
  })
})
