import type {
  AvatarDriveFrame,
  Live2DParameterTargets,
} from './types'

export const clamp = (value: number, minimum: number, maximum: number) =>
  Math.min(maximum, Math.max(minimum, value))

export const clamp01 = (value: unknown) => {
  const numeric = Number(value)
  return Number.isFinite(numeric) ? clamp(numeric, 0, 1) : 0
}

const finite = (value: unknown, fallback = 0) => {
  const numeric = Number(value)
  return Number.isFinite(numeric) ? numeric : fallback
}

const nibble = (value: unknown) => {
  const numeric = Number(value)
  return Number.isFinite(numeric) ? clamp(numeric, -1, 1) : 0
}

const EMA_TAU_SECONDS: Record<keyof Live2DParameterTargets, number> = {
  mouthOpen: 0.035,
  mouthForm: 0.055,
  eyeLOpen: 0.05,
  eyeROpen: 0.05,
  eyeBallX: 0.16,
  eyeBallY: 0.16,
  angleX: 0.22,
  angleY: 0.18,
  angleZ: 0.22,
  browLY: 0.12,
  browRY: 0.12,
  cheek: 0.2,
  bodyAngleX: 0.3,
  bodyAngleY: 0.3,
  bodyAngleZ: 0.3,
  breath: 0.3,
}

const MAX_DELTA_PER_SECOND: Record<keyof Live2DParameterTargets, number> = {
  mouthOpen: 5.5,
  mouthForm: 4.0,
  eyeLOpen: 8.0,
  eyeROpen: 8.0,
  eyeBallX: 2.5,
  eyeBallY: 2.5,
  angleX: 2.5,
  angleY: 2.5,
  angleZ: 2.5,
  browLY: 3.5,
  browRY: 3.5,
  cheek: 4.0,
  bodyAngleX: 1.5,
  bodyAngleY: 1.5,
  bodyAngleZ: 1.5,
  breath: 2.0,
}

const TARGET_LIMITS: Record<keyof Live2DParameterTargets, [number, number]> = {
  mouthOpen: [0, 1],
  mouthForm: [-1, 1],
  eyeLOpen: [0, 1],
  eyeROpen: [0, 1],
  eyeBallX: [-1, 1],
  eyeBallY: [-1, 1],
  angleX: [-1, 1],
  angleY: [-1, 1],
  angleZ: [-1, 1],
  browLY: [-1, 1],
  browRY: [-1, 1],
  cheek: [0, 1],
  bodyAngleX: [-1, 1],
  bodyAngleY: [-1, 1],
  bodyAngleZ: [-1, 1],
  breath: [0, 1],
}

export function neutralTargets(): Live2DParameterTargets {
  return {
    mouthOpen: 0,
    mouthForm: 0,
    eyeLOpen: 1,
    eyeROpen: 1,
    eyeBallX: 0,
    eyeBallY: 0,
    angleX: 0,
    angleY: 0,
    angleZ: 0,
    browLY: 0,
    browRY: 0,
    cheek: 0,
    bodyAngleX: 0,
    bodyAngleY: 0,
    bodyAngleZ: 0,
    breath: 0.5,
  }
}

function viseme(frame: AvatarDriveFrame, key: string): number {
  return clamp01(frame.visemes?.[key])
}

function seeded(seed: number) {
  let value = seed >>> 0
  return () => {
    value = (Math.imul(value, 1664525) + 1013904223) >>> 0
    return value / 0x100000000
  }
}

export interface IdleMotionState {
  nextBlinkAt: number
  blinkStartedAt: number
  nextGazeAt: number
  gazeX: number
  gazeY: number
  nextGazeTargetAt: number
  targetGazeX: number
  targetGazeY: number
}

export function createIdleMotion(seed = 28): IdleMotionState {
  const random = seeded(seed)
  return {
    nextBlinkAt: 2.2 + random() * 3.1,
    blinkStartedAt: -1,
    nextGazeAt: 2.5 + random() * 3,
    gazeX: 0,
    gazeY: 0,
    nextGazeTargetAt: 3.5 + random() * 3,
    targetGazeX: (random() - 0.5) * 0.36,
    targetGazeY: (random() - 0.5) * 0.2,
  }
}

function blinkAt(state: IdleMotionState, timeSeconds: number) {
  if (state.blinkStartedAt < 0 && timeSeconds >= state.nextBlinkAt) {
    state.blinkStartedAt = timeSeconds
  }
  if (state.blinkStartedAt < 0) return 0
  const elapsed = timeSeconds - state.blinkStartedAt
  if (elapsed >= 0.2) {
    state.blinkStartedAt = -1
    state.nextBlinkAt = timeSeconds + 2.4 + ((Math.sin(timeSeconds * 7.13) + 1) / 2) * 3.4
    return 0
  }
  if (elapsed < 0.055) return elapsed / 0.055
  if (elapsed < 0.085) return 1
  return 1 - (elapsed - 0.085) / 0.115
}

function updateGaze(state: IdleMotionState, timeSeconds: number, dt: number) {
  if (timeSeconds >= state.nextGazeTargetAt) {
    const phase = Math.sin(timeSeconds * 2.37) * 0.5 + 0.5
    state.targetGazeX = (phase - 0.5) * 0.36
    state.targetGazeY = (Math.cos(timeSeconds * 1.71) * 0.5) * 0.18
    state.nextGazeTargetAt = timeSeconds + 2.8 + phase * 3.4
  }
  const alpha = 1 - Math.exp(-dt / 0.24)
  state.gazeX += (state.targetGazeX - state.gazeX) * alpha
  state.gazeY += (state.targetGazeY - state.gazeY) * alpha
  return { x: state.gazeX, y: state.gazeY }
}

/**
 * Converts a transport frame plus deterministic idle motion into product-level
 * Live2D targets. Speech owns the mouth; idle actions add only non-mouth motion.
 */
export function mapDriveFrame(
  frame: AvatarDriveFrame,
  timeSeconds: number,
  dt: number,
  idle: IdleMotionState,
): Live2DParameterTargets {
  const targets = neutralTargets()
  const a2d = frame.a2d || {}
  const mouth = clamp01(frame.mouth)
  const energy = clamp01(frame.energy)
  const visemeOpen = clamp01(
    viseme(frame, 'aa') * 0.9 +
      viseme(frame, 'oh') * 0.82 +
      viseme(frame, 'ou') * 0.66 +
      viseme(frame, 'ee') * 0.42 +
      viseme(frame, 'ih') * 0.36,
  )
  const baseOpen = Math.max(mouth, visemeOpen)
  targets.mouthOpen = clamp01(baseOpen * (0.82 + energy * 0.18))

  const visemeForm = nibble(
    viseme(frame, 'ee') +
      viseme(frame, 'ih') * 0.8 -
      viseme(frame, 'ou') * 0.85 -
      viseme(frame, 'oh') * 0.55,
  )
  const curve = nibble(a2d.mouth_curve)
  targets.mouthForm = nibble(visemeForm * 0.55 + curve * 0.8)

  const transportBlink = clamp01(frame.blink)
  const idleBlink = clamp01(blinkAt(idle, timeSeconds))
  const blink = Math.max(transportBlink, idleBlink)
  const eyeOpen = clamp01(a2d.eye_open === undefined ? 1 : a2d.eye_open)
  targets.eyeLOpen = clamp01(eyeOpen * (1 - blink * 0.96))
  targets.eyeROpen = targets.eyeLOpen

  const idleGaze = updateGaze(idle, timeSeconds, dt)
  targets.eyeBallX = nibble(nibble(a2d.gaze_x) + idleGaze.x)
  targets.eyeBallY = nibble(nibble(a2d.gaze_y) + idleGaze.y)

  const headTilt = nibble(a2d.head_tilt)
  const headNod = nibble(a2d.head_nod)
  const sway = nibble(a2d.sway)
  targets.angleX = nibble(sway * 0.22 + Math.sin(timeSeconds * 0.57) * 0.055)
  targets.angleY = nibble(headNod * 0.34 + Math.sin(timeSeconds * 0.41) * 0.035)
  targets.angleZ = nibble(headTilt * 0.45 + Math.sin(timeSeconds * 0.33) * 0.025)

  const browRaise = clamp01(a2d.brow_raise)
  const browFurrow = clamp01(a2d.brow_furrow)
  const brow = nibble(browRaise - browFurrow)
  targets.browLY = brow
  targets.browRY = brow
  targets.cheek = clamp01(a2d.blush)

  const breath = Math.sin(timeSeconds * Math.PI * 2 / 4.2)
  targets.breath = clamp01(0.5 + breath * 0.18)
  targets.bodyAngleX = nibble(targets.angleX * 0.35)
  targets.bodyAngleY = nibble(targets.angleY * 0.28 + breath * 0.018)
  targets.bodyAngleZ = nibble(targets.angleZ * 0.3)

  // Keep the mapper's output deterministic and within the declared contract.
  for (const key of Object.keys(targets) as Array<keyof Live2DParameterTargets>) {
    const [minimum, maximum] = TARGET_LIMITS[key]
    targets[key] = clamp(finite(targets[key]), minimum, maximum)
  }
  return targets
}

export class Live2DParameterSmoother {
  private readonly current = neutralTargets()

  reset(targets = neutralTargets()) {
    Object.assign(this.current, targets)
  }

  step(
    target: Live2DParameterTargets,
    dt: number,
    enabled = true,
  ): Live2DParameterTargets {
    const elapsed = clamp(finite(dt, 1 / 60), 0, 0.1)
    for (const key of Object.keys(this.current) as Array<keyof Live2DParameterTargets>) {
      const [minimum, maximum] = TARGET_LIMITS[key]
      const desired = clamp(finite(target[key]), minimum, maximum)
      if (!enabled) {
        this.current[key] = desired
        continue
      }
      const alpha = 1 - Math.exp(-elapsed / EMA_TAU_SECONDS[key])
      let next = this.current[key] + (desired - this.current[key]) * alpha
      const maximumDelta = MAX_DELTA_PER_SECOND[key] * elapsed
      next = clamp(next, this.current[key] - maximumDelta, this.current[key] + maximumDelta)
      this.current[key] = clamp(next, minimum, maximum)
    }
    return { ...this.current }
  }

  snapshot(): Live2DParameterTargets {
    return { ...this.current }
  }
}
