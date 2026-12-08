import { describe, expect, it } from 'vitest'

import { userFacingErrorMessage } from '../lib/errors'

describe('capability unavailable message', () => {
  it('adds the stable Chinese user-facing text', () => {
    expect(userFacingErrorMessage('CAPABILITY_UNAVAILABLE', 'Qdrant 不可达')).toBe(
      '该能力当前不可用：Qdrant 不可达，请稍后重试',
    )
  })

  it('does not duplicate an existing prefix', () => {
    const message = '该能力当前不可用：NexusFlow 超时，请稍后重试'
    expect(userFacingErrorMessage('CAPABILITY_UNAVAILABLE', message)).toBe(message)
  })

  it('leaves unrelated errors unchanged', () => {
    expect(userFacingErrorMessage('VALIDATION_ERROR', '参数不合法')).toBe('参数不合法')
  })
})
