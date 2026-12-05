import assert from 'node:assert/strict'
import test from 'node:test'
import {
  TtsClientError,
  checkTtsCapabilities,
  synthesizeSpeech,
} from '../src/quick-case/ttsClient.mjs'

function jsonResponse(status, body) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

test('capability probe accepts a healthy self-hosted Kokoro service', async () => {
  const calls = []
  const result = await checkTtsCapabilities({
    baseUrl: '/tts',
    fetchImpl: async (url, options) => {
      calls.push({ url, options })
      return jsonResponse(200, {
        ok: true,
        engine: 'kokoro',
        code: 'OK',
        repo: 'hexgrad/Kokoro-82M-v1.1-zh',
        release: 'v1.1-zh',
        license: 'Apache-2.0',
        voice: 'zf_001',
        voices: 75,
        sample_rate: 24000,
        model: {
          repo: 'hexgrad/Kokoro-82M-v1.1-zh',
          release: 'v1.1-zh',
          license: 'Apache-2.0',
          sha256_expected: 'a'.repeat(64),
          sha256_actual: 'a'.repeat(64),
          path: '/cache/kokoro.pth',
          offline: true,
        },
        device: {
          requested_device: 'auto',
          effective_device: 'cpu',
          cpu_available: true,
          cuda_available: false,
        },
      })
    },
  })
  assert.equal(result.device.effective_device, 'cpu')
  assert.equal(calls[0].url, '/tts/capabilities')
})

test('capability probe preserves an explicit unavailable code', async () => {
  await assert.rejects(
    checkTtsCapabilities({
      baseUrl: '/tts',
      fetchImpl: async () => jsonResponse(503, {
        ok: false,
        code: 'MODEL_NOT_INSTALLED',
        error: 'offline snapshot missing',
      }),
    }),
    error => error instanceof TtsClientError
      && error.code === 'MODEL_NOT_INSTALLED'
      && error.status === 503,
  )
})

test('speech request posts the pinned voice and returns audio bytes', async () => {
  let request
  const audio = new Uint8Array(48)
  audio.set([82, 73, 70, 70])
  const bytes = await synthesizeSpeech('你好', {
    baseUrl: '/tts',
    voice: 'zf_001',
    speed: 0.94,
    fetchImpl: async (url, options) => {
      request = { url, options, body: JSON.parse(options.body) }
      return new Response(audio, {
        status: 200,
        headers: { 'Content-Type': 'audio/wav' },
      })
    },
  })
  assert.equal(request.url, '/tts/audio/speech')
  assert.equal(request.body.voice, 'zf_001')
  assert.equal(request.body.input, '你好')
  assert.equal(request.body.response_format, 'wav')
  assert.equal(bytes.byteLength, audio.byteLength)
})

test('speech request rejects a false non-audio success', async () => {
  await assert.rejects(
    synthesizeSpeech('你好', {
      baseUrl: '/tts',
      fetchImpl: async () => new Response('ok', {
        status: 200,
        headers: { 'Content-Type': 'text/plain' },
      }),
    }),
    error => error instanceof TtsClientError && error.code === 'SYNTHESIS_FAILED',
  )
})

test('frontend request timeout is explicit and never becomes a fallback', async () => {
  const fetchImpl = (_url, options) => new Promise((_resolve, reject) => {
    options.signal.addEventListener('abort', () => {
      const error = new Error('aborted')
      error.name = 'AbortError'
      reject(error)
    })
  })
  await assert.rejects(
    synthesizeSpeech('你好', { baseUrl: '/tts', timeoutMs: 5, fetchImpl }),
    error => error instanceof TtsClientError && error.code === 'TTS_TIMEOUT',
  )
})
