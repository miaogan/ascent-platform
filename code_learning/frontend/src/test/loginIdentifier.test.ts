import { describe, expect, it } from 'vitest'

import { LOGIN_IDENTIFIER_INPUT_TYPE } from '../pages/LoginPage'

describe('login identifier input', () => {
  it('accepts the seeded username without HTML email validation', () => {
    expect(LOGIN_IDENTIFIER_INPUT_TYPE).toBe('text')
  })
})
