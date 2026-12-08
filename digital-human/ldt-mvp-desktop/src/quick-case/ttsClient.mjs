const DEFAULT_TIMEOUT_MS = 60000

export class TtsClientError extends Error {
  constructor(code, message, status = 0, detail = '') {
    super(message)
    this.name = 'TtsClientError'
    this.code = code
    this.status = status
    this.detail = detail
  }
}

export function ttsBaseUrl() {
  const configured = import.meta.env?.VITE_TTS_BASE_URL
  return String(configured || '/tts').replace(/\/$/, '')
}

export function ttsTimeoutMs() {
  const configured = Number(import.meta.env?.VITE_TTS_TIMEOUT_MS)
  return Number.isFinite(configured) && configured >= 1000
    ? configured
    : DEFAULT_TIMEOUT_MS
}

async function fetchWithTimeout(url, options, timeoutMs, fetchImpl) {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), timeoutMs)
  try {
    return await fetchImpl(url, { ...options, signal: controller.signal })
  } catch (error) {
    if (error?.name === 'AbortError') {
      throw new TtsClientError(
        'TTS_TIMEOUT',
        `自托管 TTS 请求超过 ${Math.round(timeoutMs / 1000)} 秒`,
      )
    }
    throw new TtsClientError(
      'CAPABILITY_UNAVAILABLE',
      `无法连接自托管 TTS 服务：${error?.message || String(error)}`,
    )
  } finally {
    clearTimeout(timer)
  }
}

async function errorFromResponse(response) {
  let body = {}
  try {
    body = await response.json()
  } catch {
    // The status and text are still useful when an intermediary returns HTML.
  }
  const detail = typeof body.error === 'string'
    ? body.error
    : typeof body.detail === 'string'
      ? body.detail
      : `HTTP ${response.status}`
  return new TtsClientError(
    typeof body.code === 'string' ? body.code : 'CAPABILITY_UNAVAILABLE',
    detail,
    response.status,
    JSON.stringify(body),
  )
}

export async function checkTtsCapabilities(options = {}) {
  const {
    baseUrl = ttsBaseUrl(),
    timeoutMs = 5000,
    fetchImpl = globalThis.fetch,
  } = options
  if (typeof fetchImpl !== 'function') {
    throw new TtsClientError('CAPABILITY_UNAVAILABLE', '当前运行环境没有 fetch')
  }
  const response = await fetchWithTimeout(
    `${baseUrl}/capabilities`,
    { method: 'GET', headers: { Accept: 'application/json' } },
    timeoutMs,
    fetchImpl,
  )
  if (!response.ok) throw await errorFromResponse(response)
  let body
  try {
    body = await response.json()
  } catch {
    throw new TtsClientError('CAPABILITY_UNAVAILABLE', 'TTS 能力接口返回的不是 JSON')
  }
  if (body?.ok !== true || body?.engine !== 'kokoro') {
    throw new TtsClientError(
      body?.code || 'CAPABILITY_UNAVAILABLE',
      body?.reason || '自托管 Kokoro TTS 未就绪',
    )
  }
  return body
}

export async function synthesizeSpeech(text, options = {}) {
  const {
    baseUrl = ttsBaseUrl(),
    timeoutMs = ttsTimeoutMs(),
    voice = 'zf_001',
    speed = 0.94,
    fetchImpl = globalThis.fetch,
  } = options
  if (!text.trim()) {
    throw new TtsClientError('INVALID_INPUT', '待合成文本不能为空')
  }
  if (typeof fetchImpl !== 'function') {
    throw new TtsClientError('CAPABILITY_UNAVAILABLE', '当前运行环境没有 fetch')
  }
  const response = await fetchWithTimeout(
    `${baseUrl}/audio/speech`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'audio/wav' },
      body: JSON.stringify({
        model: 'kokoro',
        input: text,
        voice,
        response_format: 'wav',
        speed,
      }),
    },
    timeoutMs,
    fetchImpl,
  )
  if (!response.ok) throw await errorFromResponse(response)
  const contentType = response.headers.get('Content-Type') || ''
  if (!contentType.toLowerCase().startsWith('audio/')) {
    throw new TtsClientError(
      'SYNTHESIS_FAILED',
      `TTS 返回了非音频内容：${contentType || 'unknown'}`,
      response.status,
    )
  }
  const audio = await response.arrayBuffer()
  if (audio.byteLength < 44) {
    throw new TtsClientError('SYNTHESIS_FAILED', 'TTS 返回的音频为空或不完整')
  }
  return audio
}
