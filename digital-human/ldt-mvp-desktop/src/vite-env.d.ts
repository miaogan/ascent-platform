/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_LDT_PROFILE?: 'public' | 'local'
  readonly VITE_TTS_BASE_URL?: string
  readonly VITE_TTS_TIMEOUT_MS?: string
}

interface ImportMeta {
  readonly env: ImportMetaEnv
}
