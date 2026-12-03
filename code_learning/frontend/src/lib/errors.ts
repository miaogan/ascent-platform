const CAPABILITY_UNAVAILABLE = 'CAPABILITY_UNAVAILABLE'
const CAPABILITY_PREFIX = '该能力当前不可用'

/** Normalize backend capability failures into the user-visible contract. */
export function userFacingErrorMessage(code: string, message: string): string {
  if (code !== CAPABILITY_UNAVAILABLE) return message
  if (message.startsWith(CAPABILITY_PREFIX)) return message
  const detail = message.trim().replace(/[。；;]+$/, '')
  return detail ? `${CAPABILITY_PREFIX}：${detail}，请稍后重试` : `${CAPABILITY_PREFIX}，请稍后重试`
}
