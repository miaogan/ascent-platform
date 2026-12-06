import type { AvatarDriveFrame } from './types'

export type FrameGateResult =
  | { accepted: true; requestId: string; timestampMs: number | null }
  | {
      accepted: false
      reason:
        | 'foreign_request'
        | 'finished_request'
        | 'missing_request'
        | 'duplicate'
        | 'out_of_order'
      requestId: string
      timestampMs: number | null
    }

/**
 * Keeps late frames from an older request from driving the current model.
 * Idle frames without a request ID are accepted only while no request is active.
 */
export class RequestFrameGate {
  private activeRequestId = ''
  private retiredRequestId = ''
  private lastTimestampMs: number | null = null

  get requestId() {
    return this.activeRequestId
  }

  start(requestId: string) {
    const normalized = String(requestId || '').trim()
    if (!normalized || normalized === this.activeRequestId) return
    this.activeRequestId = normalized
    this.retiredRequestId = ''
    this.lastTimestampMs = null
  }

  finish(requestId?: string) {
    if (requestId && requestId !== this.activeRequestId) return
    this.retiredRequestId = this.activeRequestId
    this.activeRequestId = ''
    this.lastTimestampMs = null
  }

  accept(frame: AvatarDriveFrame): FrameGateResult {
    const frameRequestId = String(frame.request_id || frame.media_id || '').trim()
    const rawTimestamp = frame.offset_ms ?? frame.ts_ms
    const numericTimestamp = Number(rawTimestamp)
    const timestampMs = Number.isFinite(numericTimestamp) ? numericTimestamp : null

    if (!frameRequestId) {
      if (!this.activeRequestId) {
        return { accepted: true, requestId: '', timestampMs }
      }
      return {
        accepted: false,
        reason: 'missing_request',
        requestId: '',
        timestampMs,
      }
    }
    if (this.activeRequestId && frameRequestId !== this.activeRequestId) {
      return {
        accepted: false,
        reason: 'foreign_request',
        requestId: frameRequestId,
        timestampMs,
      }
    }
    if (!this.activeRequestId && frameRequestId === this.retiredRequestId) {
      return {
        accepted: false,
        reason: 'finished_request',
        requestId: frameRequestId,
        timestampMs,
      }
    }
    if (!this.activeRequestId) this.activeRequestId = frameRequestId
    if (
      timestampMs !== null &&
      this.lastTimestampMs !== null &&
      timestampMs === this.lastTimestampMs
    ) {
      return {
        accepted: false,
        reason: 'duplicate',
        requestId: frameRequestId,
        timestampMs,
      }
    }
    if (
      timestampMs !== null &&
      this.lastTimestampMs !== null &&
      timestampMs < this.lastTimestampMs
    ) {
      return {
        accepted: false,
        reason: 'out_of_order',
        requestId: frameRequestId,
        timestampMs,
      }
    }
    if (timestampMs !== null) this.lastTimestampMs = timestampMs
    return { accepted: true, requestId: frameRequestId, timestampMs }
  }

  reset() {
    this.activeRequestId = ''
    this.retiredRequestId = ''
    this.lastTimestampMs = null
  }
}
