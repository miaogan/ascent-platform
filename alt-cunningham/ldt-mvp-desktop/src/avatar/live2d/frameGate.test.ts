import { describe, expect, it } from 'vitest'
import { RequestFrameGate } from './frameGate'

describe('request-scoped Live2D frame gate', () => {
  it('accepts monotonic frames for the active media request', () => {
    const gate = new RequestFrameGate()
    gate.start('media-a')
    expect(gate.accept({ request_id: 'media-a', offset_ms: 0 }).accepted).toBe(true)
    expect(gate.accept({ request_id: 'media-a', offset_ms: 20 }).accepted).toBe(true)
  })

  it('drops late frames from an older request', () => {
    const gate = new RequestFrameGate()
    gate.start('media-b')
    const result = gate.accept({ request_id: 'media-a', offset_ms: 40 })
    expect(result).toMatchObject({ accepted: false, reason: 'foreign_request' })
  })

  it('drops duplicate and out-of-order timestamps', () => {
    const gate = new RequestFrameGate()
    gate.start('media-a')
    expect(gate.accept({ request_id: 'media-a', offset_ms: 20 }).accepted).toBe(true)
    expect(gate.accept({ request_id: 'media-a', offset_ms: 20 })).toMatchObject({
      accepted: false,
      reason: 'duplicate',
    })
    expect(gate.accept({ request_id: 'media-a', offset_ms: 10 })).toMatchObject({
      accepted: false,
      reason: 'out_of_order',
    })
  })

  it('rejects unbound frames while a request is active', () => {
    const gate = new RequestFrameGate()
    gate.start('media-a')
    expect(gate.accept({ offset_ms: 20 })).toMatchObject({
      accepted: false,
      reason: 'missing_request',
    })
  })

  it('does not let a finished request restart from a late frame', () => {
    const gate = new RequestFrameGate()
    gate.start('media-a')
    gate.finish()
    expect(gate.accept({ request_id: 'media-a', offset_ms: 100 })).toMatchObject({
      accepted: false,
      reason: 'finished_request',
    })
    gate.start('media-b')
    expect(gate.accept({ request_id: 'media-b', offset_ms: 0 }).accepted).toBe(true)
  })
})
