export interface TtsDeviceCapabilities {
  requested_device: string
  effective_device: string
  cpu_available: boolean
  cuda_available: boolean
  torch_available?: boolean
  torch_version?: string
  gpu_name?: string
  gpu_free_bytes?: number
  reason?: string
}

export interface TtsCapabilities {
  ok: true
  engine: 'kokoro'
  code: 'OK'
  repo: string
  release: string
  license: string
  voice: string
  voice_sha256: string
  voice_license: string
  voices: number
  sample_rate: number
  model: {
    repo: string
    release: string
    license: string
    sha256_expected: string
    sha256_actual: string
    path: string
    offline: boolean
  }
  device: TtsDeviceCapabilities
}

export class TtsClientError extends Error {
  constructor(code: string, message: string, status?: number, detail?: string)
  code: string
  status: number
  detail: string
}

export function ttsBaseUrl(): string
export function ttsTimeoutMs(): number
export function checkTtsCapabilities(options?: {
  baseUrl?: string
  timeoutMs?: number
  fetchImpl?: typeof fetch
}): Promise<TtsCapabilities>
export function synthesizeSpeech(text: string, options?: {
  baseUrl?: string
  timeoutMs?: number
  voice?: string
  speed?: number
  fetchImpl?: typeof fetch
}): Promise<ArrayBuffer>
