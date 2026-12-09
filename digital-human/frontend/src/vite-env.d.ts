/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_LDT_PROFILE?: 'public' | 'local'
  readonly VITE_TTS_BASE_URL?: string
  readonly VITE_TTS_TIMEOUT_MS?: string
  /**
   * 直播间舞台的 model3.json 站内路径，例如 `/models/live2d/hiyori/Hiyori.model3.json`。
   * 留空表示不加载模型；仓库不分发任何 Live2D 模型，由部署方自行放置。
   */
  readonly VITE_ROOM_MODEL_URL?: string
  /**
   * 情绪标签 → 模型自带 exp3 表情名的 JSON 映射，例如
   * `{"positive":"开心兴奋","angry":"生气"}`。由 scripts/fetch-whale-girl.mjs 写入
   * .env.local；解析失败时全部退回参数回落，不会白屏。
   */
  readonly VITE_ROOM_EMOTION_MAP?: string
}

interface ImportMeta {
  readonly env: ImportMetaEnv
}
