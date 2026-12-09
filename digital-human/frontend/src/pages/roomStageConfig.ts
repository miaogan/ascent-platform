// 直播间舞台的模型配置。
//
// 舞台原先写死鲸鱼娘（c_0120）的模型路径与 exp3 表情名。那套素材是 CC BY-NC-SA 4.0
// 受限资产：不进公开树、不可商用，且本机多数时候没有模型文件。写死之后，公开构建
// 一进 /room 就会去请求一个不存在的路径，最后只显示「模型加载失败」。
//
// 这里把「用哪个模型」和「情绪怎么表现」拆成两件事：
//   - 模型来源由部署方通过 VITE_ROOM_MODEL_URL 指定，默认不配置；
//   - 情绪表现按模型能力二选一：模型自带 exp3 表情就用表情表，否则回落到参数驱动。
// 两者都通过能力探测决定，不再假设某个具体模型一定存在。

export interface StageParamPose {
  /** 眼睛开合：1 = 正常睁开，0 = 闭合。 */
  eyeOpen?: number
  /** 嘴角：正值上扬，负值下撇。 */
  mouthForm?: number
  /** 眉毛高度：正值上扬，负值下压。 */
  browY?: number
  /** 眉毛角度：正值上挑，负值内蹙。 */
  browAngle?: number
  /** 脸颊红晕：0–1。 */
  cheek?: number
}

/**
 * 后端 8 个情绪标签 → 舞台表现。
 *
 * `exp3` 是模型自带表情名（对应 model3.json 的 Expressions.Name）；`pose` 是参数回落。
 * 一个模型可以两种都提供，优先用 exp3；只有 pose 时用参数合成。
 * 表情名和参数都是模型相关的，所以跟着模型配置走，不写死在页面里。
 */
export interface StageEmotion {
  exp3?: string
  pose?: StageParamPose
}

export interface StageModelConfig {
  /** model3.json 的站内绝对路径；空串表示未配置本地模型。 */
  url: string
  /** 该模型的情绪表现表；缺省时全部按 neutral 处理。 */
  emotions: Record<string, StageEmotion>
}

/** 8 个情绪标签的通用参数回落，适配标准 Cubism 参数命名的模型。 */
const DEFAULT_POSES: Record<string, StageParamPose> = {
  positive: { eyeOpen: 1, mouthForm: 0.8, browY: 0.4, cheek: 0.5 },
  excited: { eyeOpen: 1, mouthForm: 1, browY: 0.8, cheek: 0.7 },
  negative: { eyeOpen: 0.75, mouthForm: -0.7, browY: -0.5, browAngle: -0.5 },
  angry: { eyeOpen: 0.9, mouthForm: -0.5, browY: -0.7, browAngle: -0.9 },
  curious: { eyeOpen: 1, mouthForm: 0.1, browY: 0.7, browAngle: 0.4 },
  tired: { eyeOpen: 0.45, mouthForm: -0.1, browY: -0.3, browAngle: -0.2 },
  hesitant: { eyeOpen: 0.85, mouthForm: -0.2, browY: -0.2, browAngle: -0.4 },
  neutral: {},
}

/**
 * 读部署方配置的舞台模型。
 *
 * 公开构建默认没有模型——这是有意的：受限角色素材不能进公开树，仓库也不分发任何
 * Live2D 模型。要在本地看舞台，需要显式配置模型 URL 并以 local profile 构建。
 *
 * 情绪表有两个来源，合并后 exp3 优先：
 *   - `VITE_ROOM_EMOTION_MAP`：标签 → 模型自带表情名（JSON）。模型作者画好的表情
 *     比参数合成更完整，所以自带表情的模型应当走这条路径。
 *   - `DEFAULT_POSES`：没有配置映射、或映射里缺某个标签时的参数回落。
 */
export function stageModelConfig(): StageModelConfig {
  const url = (import.meta.env.VITE_ROOM_MODEL_URL || '').trim()
  const configured = parseEmotionMap(import.meta.env.VITE_ROOM_EMOTION_MAP)
  const emotions: Record<string, StageEmotion> = {}
  for (const [tag, pose] of Object.entries(DEFAULT_POSES)) {
    const exp3 = configured[tag]
    emotions[tag] = exp3 ? { exp3, pose } : { pose }
  }
  // 配置里出现但不在默认表里的标签也照样生效，避免模型标签集变更时被静默丢掉。
  for (const [tag, exp3] of Object.entries(configured)) {
    if (!(tag in emotions) && exp3) emotions[tag] = { exp3 }
  }
  return { url, emotions }
}

/**
 * 解析 `VITE_ROOM_EMOTION_MAP`。
 *
 * 这个变量由 scripts/fetch-whale-girl.mjs 写入 .env.local，值是 JSON。解析失败时
 * 退回空表（全部走参数回落）而不是抛错：配置写坏了不该让整个页面白屏。
 */
function parseEmotionMap(raw: unknown): Record<string, string> {
  if (typeof raw !== 'string' || !raw.trim()) return {}
  try {
    const parsed: unknown = JSON.parse(raw)
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {}
    const out: Record<string, string> = {}
    for (const [tag, name] of Object.entries(parsed as Record<string, unknown>)) {
      if (typeof name === 'string' && name.trim()) out[tag] = name.trim()
    }
    return out
  } catch {
    return {}
  }
}
