"""配置加载：YAML → 强类型 dataclass，附带合法性校验。"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

import yaml

_HHMM = re.compile(r"([01]?\d|2[0-3]):[0-5]\d")

# Kokoro 音色 id 的形状：语言前缀 + 性别 + 编号（zf_001 / zm_010 / af_maple）。
# 只验形状不验全集——白名单在服务端（scripts/serve_kokoro.py 的 VOICES）。
_KOKORO_VOICE_REF = re.compile(r"[a-z]{2}_[a-z0-9]+")

def _require(cond: bool, msg: str) -> None:
    """配置校验的显式失败——不要用 assert。

    ``python -O`` 会把 assert 整段剥离；生产上若用 -O 启动，所有配置校验
    静默失效，错误配置一路跑到运行时才炸（更糟的是静默用错值却不报错）。
    """
    if not cond:
        raise ValueError(msg)


# ${ENV_VAR} 展开：密钥不进配置文件时的替代写法。
# 例：api_key: ${DASHSCOPE_API_KEY}   未设置时原样保留，由后端报"缺 key"。
_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _expand_env(value: Any) -> Any:
    """把字符串里的 ${ENV_VAR} 替换为环境变量值。

    环境变量**未设置时替换为空串**（不是原样保留 "${VAR}"）——原样保留会让
    请求带着字面量 "${VAR}" 发出去，报一个看不懂的 401；替换成空串则由
    ``DialogueConfig._validate_llm_chain`` 明确报出"云端地址但没有 api_key"。
    """
    if not isinstance(value, str):
        return value
    return _ENV_REF.sub(lambda m: os.environ.get(m.group(1), ""), value)


@dataclass
class VideoConfig:
    source: int = 0
    width: int = 1280
    height: int = 720
    fps: int = 30
    face_model: str = "models/face/buffalo_l"
    swapper: str = "models/face/inswapper_128.onnx"
    enhancer: str = "none"          # none | gfpgan
    output: str = "pyvirtualcam"


@dataclass
class AudioConfig:
    input_device: str = "Microphone"
    sample_rate: int = 48000
    rvc_model: str = "models/rvc/self.pth"
    rvc_index: str = "models/rvc/self.index"
    pitch: int = 0
    output_device: str = "VB-Audio Cable"
    block_ms: int = 40             # 每次送 RVC 的块长
    denoise: bool = False
    vad: bool = False
    mute: bool = False


@dataclass
class SyncConfig:
    audio_buffer_ms: int = 80
    max_video_queue: int = 2
    drift_tolerance_ms: int = 40
    skip_threshold_ms: int = 120      # 落后超过此值改为"拨时钟"而非"丢帧"
    max_video_ahead_ms: int = 120


@dataclass
class AvatarConfig:
    """AVATAR 模式：静态人像 + 口型驱动。"""
    engine: str = "wav2lip"                  # wav2lip | musetalk
    portrait: str = "data/figure/portrait.jpg"
    # 2026-11-16 新增：零素材模式（不想提供本人照片/录音）。
    # ``portrait_source`` 告诉 AvatarService 这张底图**不是真人照片**：
    #   real      → 走 InsightFace 检测嘴部 ROI（旧行为）
    #   synthetic → 跳过检测，直接用 ``mouth_roi`` 或缓存里的 ROI
    #               （动漫脸/VRoid 渲染图 InsightFace 基本检不出）
    portrait_source: str = "real"            # real | synthetic
    # synthetic 模式的嘴部 ROI，像素 (x, y, w, h)。
    # 留空时尝试读 data/figure/mouth_cache_synthetic.json；再没有就几何回退（会告警）。
    mouth_roi: tuple[int, int, int, int] | None = None
    model_path: str = "models/avatar/wav2lip.pth"
    checkpoint: str = ""
    mouth_ratio: float = 1.0                 # 仅几何回退时生效的 ROI 缩放
    timeline_seconds: float = 12.0           # 语音时间轴容量，够 TTS 一句长话
    min_speech_coverage: float = 0.15        # 低于此覆盖率视为静音，不跑模型
    # 推理精度。默认 False —— 2026-11-16 在 RTX 4070 Laptop + torch 2.6.0+cu124
    # 上实测：fp16 会让 decoder 溢出成 NaN（96×96×3 里 12687 个 NaN），
    # 不报错，只表现为嘴部区域糊成一团且每帧相同。引擎侧有自动回退兜底，
    # 但既然本机一定会回退，不如直接 fp32：8GB 卡上峰值约 3GB，够用。
    fp16: bool = False

    def __post_init__(self) -> None:
        # YAML 读出来是 list，而字段标的是 tuple —— 在这里归一，
        # 让「类型标注」和「运行时实际类型」对得上。
        # 顺便把配置写错的情况挡在加载阶段：只写 3 个数时，
        # 原来的报错发生在 _locate_mouth_synthetic 解包那一行，
        # 站在用户视角完全看不出是配置的问题。
        roi = self.mouth_roi
        if roi is not None:
            vals = tuple(int(v) for v in roi)
            _require(len(vals) == 4, (
                f"avatar.mouth_roi 需要 4 个整数 (x, y, w, h)，收到 {len(vals)} 个: {roi}"))
            _require(vals[2] > 0 and vals[3] > 0, (
                f"avatar.mouth_roi 的宽高必须为正数，收到 w={vals[2]} h={vals[3]}"))
            self.mouth_roi = vals



@dataclass
class DialogueConfig:
    """AVATAR 模式：ASR → LLM → TTS。"""
    enabled: bool = True
    asr_model: str = "large-v3-turbo"        # faster-whisper；8GB 下 turbo 比 large 快 3–4 倍
    # 8GB 显存下 ASR 要和 Wav2Lip / CosyVoice 抢显存，写死 cuda+float16 会在
    # 模型没下完或显存不够时把服务直接带崩。默认 auto：resolve_device() 会检测
    # torch.cuda.is_available()，没有 CUDA 就退 CPU。
    # 原来默认是 "cuda"，而 resolve_device 对**显式** cuda 直接返回、不做检测——
    # 无 GPU 机器上加载失败后走 StubASR（静音），用户只会以为麦克风坏了。
    asr_device: str = "auto"                 # cuda | cpu | auto（auto=能用到 cuda 才用）
    asr_compute_type: str = "int8_float16"   # int8_float16 比 float16 省约一半显存，精度损失可忽略
    llm_base_url: str = "http://127.0.0.1:11434/v1"   # Ollama / vLLM / llama.cpp 通用
    llm_model: str = "qwen2.5:7b-instruct"
    llm_api_key: str = ""
    temperature: float = 0.7
    max_tokens: int = 256
    # 人格：外置文件（运行时只读）。persona_path 缺失时回退到下面的 system_prompt。
    persona_path: str = "data/persona/persona.yaml"
    profile: str = "private"                 # private | public（同一人格的两副面具）
    # 记忆：三层记忆（事件/事实/关系），SQLite；写过滤与审计见 libs/memory.py
    memory_enabled: bool = True
    memory_path: str = "data/memory/memory.db"
    memory_top_k: int = 5                    # 语义检索条数
    memory_token_budget: int = 400           # 记忆摘要段注入 prompt 的 token 硬上限
    # embedding 后端：crc32（默认，零依赖/离线可测/兼容老库 256 维）| sentence
    # （BGE-small-zh 真语义，512 维，CPU 可跑）。维度是库级属性，换后端需重建/迁移库。
    memory_embed_backend: str = "crc32"
    system_prompt: str = (
        "你是主播的数字分身，用第一人称、口语化、简短地回答。"
        "每次回答控制在 2 句话以内，不用列表和标题。"
    )
    history_turns: int = 6
    # nexusflow is the shared VoxCPM2 default. Explicit local engines are only
    # for whole-product rollback to an older release.
    # nexusflow | cosyvoice | kokoro | edge | gptsovits | none
    # cosyvoice 装不上时会自动退到 edge（见 services/audio/tts.build_tts）；
    # kokoro 服务没起时同样退到 edge，不会哑掉。
    tts_engine: str = "nexusflow"
    tts_voice: str = "zh-CN-XiaoyiNeural"    # EdgeTTS 默认音色（未登记人格走这里）
    # —— 零素材引擎（Kokoro-82M）：不碰任何本人录音，用模型自带音色包 ——
    # 它跑在独立进程（.venv-ml），API 主进程不装 torch，故走 HTTP。
    # 起服务：.venv-ml\Scripts\python.exe scripts\serve_kokoro.py --port 9881
    tts_kokoro_url: str = "http://127.0.0.1:9881"
    # 形如 zf_001（中文女声）/ zm_010（中文男声）/ af_maple（英语女声）。
    # **引擎切 kokoro 时这个字段才是默认音色**；tts_voice 是 Edge 的名字，
    # 拿它喂 Kokoro 会被服务端拒（见 KokoroTTS.set_voice）。
    tts_kokoro_voice: str = "zf_001"
    tts_kokoro_speed: float = 1.0
    # 共享语音底座（Ascent/NexusFlow）。产品只保存稳定 ID，不依赖本机路径；
    # 授权、租户隔离、模型版本、试听/推理与生成音频资产均由共享层管理。
    tts_nexusflow_url: str = ""
    # Runtime credential chain. The configuration contains only secret
    # references; API keys, passwords and short-lived tokens never enter YAML.
    # Supported refs: env:NAME, file:path and dotenv:path#NAME.
    tts_nexusflow_auth_mode: str = "auto"
    tts_nexusflow_api_key_ref: str = "env:LDT_NEXUSFLOW_API_KEY"
    tts_nexusflow_username_ref: str = "env:LDT_NEXUSFLOW_USERNAME"
    tts_nexusflow_password_ref: str = "env:LDT_NEXUSFLOW_PASSWORD"
    tts_nexusflow_tenant_id: str = ""
    # Explicit local-development fallback. The file is ignored by Git and may
    # contain NEXUSFLOW_API_KEY or NEXUSFLOW_USERNAME/PASSWORD.
    tts_nexusflow_local_secret_file: str = "configs/secrets/nexusflow.local.env"
    # Deprecated explicit token escape hatch for local debugging only. Normal
    # operation resolves a scoped API key or service-account credential above.
    tts_nexusflow_token: str = ""
    tts_nexusflow_voice_profile: str = ""
    tts_nexusflow_voice_model: str = ""
    tts_nexusflow_engine: str = "voxcpm2"
    tts_nexusflow_product: str = "alt_cunningham"
    tts_nexusflow_account: str = ""
    tts_nexusflow_persona: str = ""
    tts_nexusflow_project: str = ""
    tts_nexusflow_persona_models: dict = field(default_factory=dict)
    tts_nexusflow_timeout_s: float = 300.0
    # Reference uploads always create shared Profile/version IDs. There is no
    # product-local reference or voice-model control plane.
    voice_nexusflow_authorization_source: str = ""
    # 按人格覆盖 Edge 源音色。硬规则：源音色必须与人格性别一致，
    # 不允许女声源转男声（或反向）——RVC 只换音色，不换性别。
    # 新增角色时在这里登记；未登记的会回落到 tts_voice。
    tts_persona_voice: dict = field(
        default_factory=dict)
    tts_model_dir: str = "models/tts/CosyVoice2-0.5B"
    tts_api_url: str = "http://127.0.0.1:9880"
    tts_prompt_wav: str = "data/consent/prompt_10s.wav"   # 本人 10 秒参考音
    # 参考音的**逐字转录**，和录音内容必须一字不差。
    # 空着会让 CosyVoice 整体幻觉（实测吐 12 秒和原文无关的胡话），
    # 所以留空时 CosyVoice 会被判为不可用、自动退到 Edge——见
    # services/audio/tts.cosyvoice_readiness。
    tts_prompt_text: str = ""
    # CosyVoice 是**源码仓库**而不是 pip 包，装完依赖也 import 不到：
    # 得把仓库根（以及它自带的 third_party/Matcha-TTS）挂进 sys.path。
    # 留空则取环境变量 COSYVOICE_ROOT；两个都没有就当它没装。
    tts_cosyvoice_root: str = ""
    vad_rms_threshold: float = 0.012
    vad_silence_ms: int = 450
    # 云通道降级（本地引擎/模型不可用时的第二、三档，见 libs/backends.py）：
    # 留空 = 不启用该档，自动退到零依赖占位（heuristic chat / silent tts / stub asr）。
    tts_cloud_url: str = ""                  # OpenAI 兼容 /audio/speech 地址
    tts_cloud_model: str = "tts-1"
    tts_cloud_voice: str = "alloy"
    tts_voice_map: dict = field(default_factory=dict)   # 语种 → 音色，如 {"zh":"alloy","en":"echo"}
    asr_cloud_url: str = ""                  # OpenAI 兼容 /audio/transcriptions 地址
    asr_cloud_model: str = "whisper-1"
    cloud_api_key: str = ""
    # 表达层（libs/expression.py）：情感韵律映射 + 多语言音色路由
    # 关掉 = 不按句切分、不按情绪改韵律、不动标点，整段直接丢给引擎。
    # 注意：**首尾空白的裁剪不受它管**——那是口型时间轴的修正（见 tts.trim_silence），
    # 不是表达功能。
    expression_enabled: bool = True
    # 引擎自己不吃韵律参数（takes_prosody() == False）时，在 PCM 上落韵律
    prosody_enabled: bool = True
    # LLM 多级降级链（libs/backends.py）：list[dict]，每档 {label, base_url, model, api_key}。
    # 非空时**忽略上面的 llm_base_url / llm_model**，按数组顺序依次尝试，
    # 首包超时（默认 3s）或报错就换下一档，全挂才落到零依赖启发式。
    # api_key 支持 ${ENV_VAR}，不想把密钥写进配置文件时用。
    llm_chain: list = field(default_factory=list)


@dataclass
class NexusFlowConfig:
    """Authenticated platform boundary for all fused AI capabilities.

    ``enabled`` is intentionally explicit. When false, the legacy local
    development stack keeps working; when true, callers must fail closed and
    must not fall back to a local model, vector store, heuristic reply or silent
    media placeholder.
    """

    enabled: bool = False
    base_url: str = "http://127.0.0.1:18080"
    container_base_url: str = "http://edge:8080"
    use_container_url: bool = False
    tenant_id: str = "default"
    account_id: str = ""
    persona_id: str = "_default"
    team_id: str = "_default"
    profile: str = "private"
    shareable: bool = False
    chat_model: str = "deepseek-chat"
    embedding_model: str = "BAAI/bge-m3"
    knowledge_base_id: str = "default"
    api_key: str = ""
    jwt: str = ""
    timeout_s: float = 20.0
    stream_timeout_s: float = 120.0
    max_retries: int = 1
    retry_backoff_s: float = 0.25
    verify_tls: bool = True

    def resolved_base_url(self) -> str:
        raw = self.container_base_url if self.use_container_url else self.base_url
        return str(raw or "").rstrip("/")

    @property
    def bearer_token(self) -> str:
        return str(self.jwt or self.api_key or "").strip()

    @property
    def auth_mode(self) -> str:
        if self.jwt:
            return "jwt"
        if self.api_key:
            return "api_key"
        return "none"


@dataclass
class ReflectConfig:
    """反思循环（离线，P5）：回顾对话 → 抽事实 → 更新自我叙事 → 生成日报。

    ``memory_path`` 默认必须与对话服务指向同一个库，否则反思看不到对话。
    确实要指向归档库/测试库时，显式打开 ``allow_divergent_paths`` ——原来改错
    一处不报错、反思静默读空库，只能靠日志发现。

    ``llm_*`` 有意与 dialogue 不同：反思是离线任务，用更小的模型即可
    （example 里 dialogue 是 7b、reflect 是 3b）。这不是双写缺陷，不校验一致。
    """
    enabled: bool = True
    memory_path: str = "data/memory/memory.db"
    persona_path: str = "data/persona/persona.yaml"
    allow_divergent_paths: bool = False     # true=刻意让反思读另一个库/人格
    report_dir: str = "data/reports"
    reasoner: str = "heuristic"              # heuristic | llm
    window_hours: int = 24                   # 回顾窗口
    max_episodes: int = 50                   # 最多回顾多少条对话
    max_intimacy_delta: float = 0.02         # 单次亲密度变化上限（§9.1）
    daily_at: str = "03:30"                  # --loop 每日触发时刻 HH:MM
    llm_base_url: str = "http://127.0.0.1:11434/v1"
    llm_model: str = "qwen2.5:3b-instruct"
    llm_api_key: str = ""


@dataclass
class ControlConfig:
    host: str = "127.0.0.1"
    port: int = 8765

    def __post_init__(self) -> None:
        # 强制本地绑定：合规要求，不做远端访问
        if self.host not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError(f"control.host 必须是回环地址，当前为 {self.host!r}")


@dataclass
class SingingConfig:
    """SINGING / DUET 模式：仿声纹唱歌引擎 + 歌词对齐。

    engine 决定底层实现：
        svc_rvc_sing  → so-vits-svc v4 / RVC singing（歌声转换，需要训练集）
        svs_fishspeech → Fish-Speech / Minimax（零样本 SVS，30s 参考音色即可）
        none / passthrough → 输出静音占位，便于调试下游同步链路

    out_queue 决定音频写到哪条队列：默认 converted_audio（与 dialogue/audio 共用），
    singing_audio 用于"sync 单独扩展"的场景——两种都被 sync 消费。
    """

    enabled: bool = True
    engine: str = "passthrough"                   # passthrough | soulx_singer | svc_rvc_sing | svs_fishspeech
    out_queue: str = "converted_audio"           # converted_audio | singing_audio
    # —— SoulX-Singer（SVC 免转录歌声转换，首选；独立 venv + 子进程桥接）——
    soulx_repo: str = ""                          # 缺省自动定位 third_party/SoulX-Singer
    soulx_python: str = ""                        # 缺省自动找 .venv-ml（可设 LDT_ML_PYTHON 覆盖）
    soulx_model: str = ""                         # 缺省 pretrained_models/SoulX-Singer/model-svc.pt
    soulx_rmvpe: str = ""                         # 缺省 .../SoulX-Singer-Preprocess/rmvpe/rmvpe.pt
    soulx_prompt_wav: str = "data/consent/prompt_30s.wav"  # 本人参考音色（可复用 TTS 那段）
    soulx_device: str = "cuda"                    # cuda | cpu
    soulx_fp16: bool = True                       # 8GB 显存建议开
    soulx_hf_endpoint: str = ""                   # HF 镜像（缺省回落 hf-mirror.com），whisper-base 首次拉取用
    # —— SVC（RVC singing）配置 ——
    rvc_model: str = "models/rvc/self_sing.pth"
    rvc_index: str = "models/rvc/self_sing.index"
    f0_method: str = "rmvpe_sing"                 # rmvpe_sing | harvest | crepe
    pitch: int = 0                                # 半音，整体升/降调
    # —— SVS（Fish-Speech）配置 ——
    svs_backend: str = "none"                     # none | fishspeech | minimax
    svs_prompt_wav: str = "data/consent/prompt_30s.wav"  # 30s 参考音色音频
    # —— 歌词对齐 ——
    lyric_align: str = "forced"                   # forced | midi | heuristic
    auto_lipsync: bool = True                     # 唱歌也驱动口型（复用 avatar 链路）
    # —— DUET 模式 ——
    duet_mix_db: float = 0.0                      # 分身通道相对麦克风通道的增益 dB


@dataclass
class AutonomyConfig:
    """自主心跳（路线 B 阶段 5）：后台线程定时调 libs/autonomy.tick。

    enabled **默认 false**——心跳是「行为改变」级开关（开启即数字人自主行动），
    必须显式打开才生效；tick 内部自带频控（6h 反思冷却 + 30min 主动消息
    冷却 + 小时配额 + 红线过闸 + 急停闸），这里只管「跑不跑、多久一拍」。

    background_personas（多心跳人格并行）：额外拥有独立心跳的人格列表——
    「不在线直播、但后台也活着」的人格各自积累内在状态/自主反思/偶发主动
    消息。**主心跳永远管激活人格**；这里列出的 id 若恰好是激活人格会被
    后台心跳跳过（防双重漂移：同一人格两颗心跳会双倍推进心理账本）。
    后台拍恒 speak=False（TTS 音色按激活人格，后台人格不发声），主动消息
    仍经 WS 推送到房间（观众可见「她在后台也想说话」）。
    """
    enabled: bool = False
    interval_s: float = 60.0            # 心跳间隔（秒），tick 自带频控
    jitter_ratio: float = 0.2           # 间隔抖动 ±20%
    speak: bool = True                  # 主动消息是否经 drive hub 播报
    background_personas: tuple[str, ...] = ()   # 后台心跳人格（缺省空=旧行为）

    def __post_init__(self) -> None:
        if float(self.interval_s) <= 0:
            raise ValueError(f"autonomy.interval_s 必须为正，当前 {self.interval_s!r}")
        if not 0.0 <= float(self.jitter_ratio) < 1.0:
            raise ValueError(
                f"autonomy.jitter_ratio 必须在 [0, 1)，当前 {self.jitter_ratio!r}")
        # background_personas 规范化：str 化 + 去重保序 + 空 id 拒收。
        # id 合法性（字符集/穿越）不在配置层查——人格档案存在性由心跳接线时
        # 按建档现查（缺档案的人格跳过，不阻塞主心跳启动）。
        seen: list[str] = []
        for p in self.background_personas:
            pid = str(p).strip()
            if not pid:
                raise ValueError("autonomy.background_personas 含空人格 id")
            if pid not in seen:
                seen.append(pid)
        self.background_personas = tuple(seen)


@dataclass
class ComplianceConfig:
    """AI 生成内容标识（显式 + 隐式）。

    法律依据：《人工智能生成合成内容标识办法》（2025-09-01 施行）——生成合成
    内容既要**可见提示**（画面角标/音频提示），也要**文件元数据属性标记**。
    两者缺一都不合规，所以 ``enabled`` 默认 True，且不提供"只开一半"的开关
    （``label`` 与 ``embed_metadata`` 分开只是为了适配"纯直播不出片"的场景）。

    ``provider`` 是法律要求的"服务提供者名称"，留空会让 ``libs.compliance.verify``
    判为标识不完整——这一项不建议改空。
    """

    enabled: bool = True
    label_text: str = "AI 生成 · 虚拟形象"
    notice_text: str = "本画面由人工智能生成合成，人物形象与声音均为虚拟，非真人。"
    position: str = "bottom-right"        # bottom-right | bottom-left | top-right | top-left
    opacity: float = 0.72                 # 角标底板不透明度
    font_px: int = 18                     # 相对 720p，前端按容器高等比缩放
    embed_metadata: bool = True           # 导出成片时写入隐式标识
    provider: str = "LDT 数字分身（本地部署）"
    # ---- 音频显式标识（办法要求音频"以声音提示"；角标对纯音频流无效）----
    # 频次策略：会话首句必播，之后每 interval_s 秒复述一次（<=0 = 只播一次）。
    # 逐句播报会毁掉直播体验，用户会直接关掉——那才是真正的不合规。
    audio_announce: bool = True
    audio_announce_text: str = "本内容由人工智能生成合成，声音为虚拟合成，非真人。"
    audio_announce_interval_s: float = 600.0

    def __post_init__(self) -> None:
        from libs.compliance import POSITIONS
        if self.position not in POSITIONS:
            raise ValueError(
                f"compliance.position 只能是 {POSITIONS}，当前 {self.position!r}")
        if not 0.0 < float(self.opacity) <= 1.0:
            raise ValueError(
                f"compliance.opacity 必须在 (0, 1]，当前 {self.opacity!r}")
        if self.enabled and not str(self.label_text).strip():
            # 允许关标识（enabled=False）是一种"知道自己在做什么"的选择；
            # 但开着却给空文案，就是"看起来配了、实际什么都没显示"。
            raise ValueError("compliance.label_text 不能为空——空角标等于没有显式标识")
        if self.enabled and not str(self.provider).strip():
            raise ValueError("compliance.provider 不能为空——元数据缺服务提供者判为不合规")
        if self.enabled and self.audio_announce and not str(self.audio_announce_text).strip():
            raise ValueError("compliance.audio_announce_text 不能为空——"
                            "开了语音提示却没文案，等于没提示")
        if float(self.audio_announce_interval_s) < 0:
            raise ValueError("compliance.audio_announce_interval_s 不能为负"
                             "（0 = 只提示一次）")


@dataclass
class AppConfig:
    video: VideoConfig = field(default_factory=VideoConfig)
    audio: AudioConfig = field(default_factory=AudioConfig)
    sync: SyncConfig = field(default_factory=SyncConfig)
    control: ControlConfig = field(default_factory=ControlConfig)
    avatar: AvatarConfig = field(default_factory=AvatarConfig)
    dialogue: DialogueConfig = field(default_factory=DialogueConfig)
    nexusflow: NexusFlowConfig = field(default_factory=NexusFlowConfig)
    singing: SingingConfig = field(default_factory=SingingConfig)
    reflect: ReflectConfig = field(default_factory=ReflectConfig)
    autonomy: AutonomyConfig = field(default_factory=AutonomyConfig)
    compliance: ComplianceConfig = field(default_factory=ComplianceConfig)

    def validate(self) -> None:
        _require(self.video.fps in (24, 25, 30), "fps 仅支持 24/25/30")
        _require(self.video.width * self.video.height <= 1280 * 720, "MVP 上限 720p")
        _require(self.video.enhancer in ("none", "gfpgan", "codeformer"), "video.enhancer 只能是 none / gfpgan / codeformer")
        _require(10 <= self.sync.audio_buffer_ms <= 300, "sync.audio_buffer_ms 必须在 [10, 300]")
        _require(1 <= self.sync.max_video_queue <= 4, "sync.max_video_queue 必须在 [1, 4]")
        _require(20 <= self.sync.drift_tolerance_ms <= 100, "sync.drift_tolerance_ms 必须在 [20, 100]")
        _require(self.sync.skip_threshold_ms > self.sync.drift_tolerance_ms,
            "skip_threshold 必须大于 drift_tolerance，否则补偿动作会互相打架")
        _require(self.avatar.engine in ("wav2lip", "musetalk"), "avatar.engine 只能是 wav2lip / musetalk")
        _require(self.avatar.portrait_source in ("real", "synthetic"),
            "avatar.portrait_source 只能是 real / synthetic")
        if self.avatar.engine == "musetalk":
            # 直接拒绝，而不是让它静默变成"一张不动的照片"。
            # services/avatar/musetalk.py 现在是 IMPLEMENTED=False：推理要接
            # whisper 特征 + VAE latent blending + 25fps→30fps 对齐，三处都没做。
            # 8GB 显存也放不下（峰值约 4.0GB）。
            raise ValueError(
                "avatar.engine=musetalk 尚未实现（services/avatar/musetalk.py 里 "
                "IMPLEMENTED=False）——配了它画面会是静止底图，日志里看不出问题。"
                "请改用 wav2lip；真要实现请按顺序补齐上述三处，再把 IMPLEMENTED 改回 True。")
        _require(self.dialogue.tts_engine in ("cosyvoice", "kokoro", "edge", "gptsovits", "nexusflow", "none"), "dialogue.tts_engine 只能是 cosyvoice / kokoro / edge / gptsovits / nexusflow / none")
        _require(
            self.dialogue.tts_nexusflow_engine in ("voxcpm2", "cosyvoice", "rvc"),
            "dialogue.tts_nexusflow_engine 只能是 voxcpm2 / cosyvoice / rvc",
        )
        if self.dialogue.tts_engine == "kokoro":
            # 只校验"形状"（zf_001 这种），不去抄一份音色全集——上游会加音色，
            # 本地抄一份迟早过期。真正的白名单在服务端（未知音色回 400）。
            if not _KOKORO_VOICE_REF.fullmatch(self.dialogue.tts_kokoro_voice or ""):
                raise ValueError(
                    f"dialogue.tts_kokoro_voice 形状不对：{self.dialogue.tts_kokoro_voice!r}"
                    "（应形如 zf_001 / zm_010 / af_maple；"
                    "别填 Edge 的 zh-CN-XiaoyiNeural，那不是 Kokoro 音色）")
            _require(0.5 <= float(self.dialogue.tts_kokoro_speed) <= 2.0,
                "tts_kokoro_speed 必须在 [0.5, 2.0]——超出这个区间人声会明显失真")
        _require(self.dialogue.profile in ("private", "public"),
            "dialogue.profile 只能是 private / public")
        _require(self.dialogue.memory_top_k >= 1, "memory_top_k 至少为 1")
        _require(self.dialogue.memory_token_budget >= 50, "memory_token_budget 太小会把关系段砍光")
        _require(self.reflect.reasoner in ("heuristic", "llm"),
            "reflect.reasoner 只能是 heuristic / llm")
        _require(self.reflect.window_hours >= 1, "reflect.window_hours 至少为 1")
        _require(self.reflect.max_episodes >= 1, "reflect.max_episodes 至少为 1")
        _require(0.0 < self.reflect.max_intimacy_delta <= 0.05,
            "reflect.max_intimacy_delta 必须在 (0, 0.05]——单次变化太大关系会变得廉价")
        _require(_HHMM.fullmatch(self.reflect.daily_at),
            "reflect.daily_at 必须是 HH:MM（如 03:30）")
        _require(self.singing.engine in ("passthrough", "soulx_singer", "svc_rvc_sing", "svs_fishspeech"),
            "singing.engine 只能是 passthrough / soulx_singer / svc_rvc_sing / svs_fishspeech")
        _require(self.singing.lyric_align in ("forced", "midi", "heuristic"),
            "singing.lyric_align 只能是 forced / midi / heuristic")
        _require(self.singing.out_queue in ("converted_audio", "singing_audio"),
            "singing.out_queue 只能是 converted_audio / singing_audio")
        self._validate_llm_chain()
        self._validate_shared_paths()
        self._validate_nexusflow()

    def _validate_shared_paths(self) -> None:
        """对话与反思共用的库/人格路径默认必须一致。

        这两个字段在 dialogue 与 reflect 里各写一份。改错一处时反思会静默读
        空库 or 按别人的人格写日报——没有异常、没有日志，只在"日报怎么是空的"
        时才被发现。要么报错，要么让使用者显式声明"我就是要用不同的"。

        llm_* 不在这里校验：反思用离线小模型是有意设计。
        """
        if bool(getattr(self.reflect, "allow_divergent_paths", False)):
            return
        pairs = (
            ("memory_path", self.dialogue.memory_path, self.reflect.memory_path,
             "反思会看不到对话记录，抽不出事实、日报是空的"),
            ("persona_path", self.dialogue.persona_path, self.reflect.persona_path,
             "反思会按另一个人格的自我叙事写日报"),
        )
        for item in pairs:
            name, a, b, why = item
            if str(a) != str(b):
                raise ValueError(
                    f"dialogue.{name} 与 reflect.{name} 不一致（{a!r} vs {b!r}）——{why}。"
                    "改成同一个值；若刻意指向归档库/测试库，显式设 "
                    "reflect.allow_divergent_paths: true，并在配置旁写明原因。")

    def _validate_llm_chain(self) -> None:
        """降级链每档必须自带 base_url + model，否则启动即失败（别等到说话时才哑）。

        校验的是"形状"，不是"连通性"——连通性要真发一次请求才知道，
        由 BackendChain 在首包超时后自动换档处理。
        """
        chain = self.dialogue.llm_chain or []
        if not isinstance(chain, list):
            raise ValueError("dialogue.llm_chain 必须是列表")
        if chain and not (self.dialogue.llm_base_url and self.dialogue.llm_model):
            # 配了链就不再要求单点字段，但反过来：单点没了也不算错（向后兼容）
            pass
        for i, ep in enumerate(chain):
            if not isinstance(ep, dict):
                raise ValueError(f"dialogue.llm_chain[{i}] 必须是 dict，当前 {type(ep).__name__}")
            missing = [k for k in ("base_url", "model") if not ep.get(k)]
            if missing:
                raise ValueError(f"dialogue.llm_chain[{i}] 缺少字段 {missing}")
            if not ep.get("api_key") and not self.dialogue.cloud_api_key:
                # 本地端点（127.0.0.1）允许无 key；云端没有 key 一定调不通，提前说
                url = str(ep["base_url"])
                if "127.0.0.1" not in url and "localhost" not in url:
                    raise ValueError(
                        f"dialogue.llm_chain[{i}]（{ep.get('label') or ep['model']}）"
                        f"是云端地址但没有 api_key——云端接口无 key 必然 401。"
                        f"要么补 api_key，要么改用 ${{ENV_VAR}} 形式。"
                    )

    def _validate_nexusflow(self) -> None:
        nf = self.nexusflow
        _require(nf.profile in ("private", "public"),
                 "nexusflow.profile must be private or public")
        _require(float(nf.timeout_s) > 0, "nexusflow.timeout_s must be positive")
        _require(float(nf.stream_timeout_s) > 0,
                 "nexusflow.stream_timeout_s must be positive")
        _require(int(nf.max_retries) >= 0, "nexusflow.max_retries cannot be negative")
        if not nf.enabled:
            return
        _require(bool(nf.resolved_base_url()), "nexusflow.base_url cannot be empty")
        _require(bool(str(nf.chat_model).strip()),
                 "nexusflow.chat_model cannot be empty")
        _require(bool(str(nf.embedding_model).strip()),
                 "nexusflow.embedding_model cannot be empty")
        _require(bool(nf.bearer_token),
                 "nexusflow requires api_key or jwt when enabled")
        _require(bool(str(nf.account_id).strip()),
                 "nexusflow.account_id cannot be empty when enabled")


def _build(cls, data: dict[str, Any]):
    known = {f.name for f in fields(cls)}
    unknown = set(data) - known
    if unknown:
        raise ValueError(f"{cls.__name__} 存在未知字段: {sorted(unknown)}")
    data = {k: _expand_env(v) for k, v in data.items()}
    if isinstance(data.get("llm_chain"), list):
        data["llm_chain"] = [
            {k: _expand_env(v) for k, v in ep.items()} if isinstance(ep, dict) else ep
            for ep in data["llm_chain"]
        ]
    return cls(**data)


def load_config(path: str | Path) -> AppConfig:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    dialogue_raw = dict(raw.get("dialogue", {}))
    # Older releases exposed this switch for a product-local reference store.
    # Accept and drop it so existing configs still boot after the control plane
    # removal; reference uploads now always resolve through shared stable IDs.
    dialogue_raw.pop("voice_ref_backend", None)
    cfg = AppConfig(
        video=_build(VideoConfig, raw.get("video", {})),
        audio=_build(AudioConfig, raw.get("audio", {})),
        sync=_build(SyncConfig, raw.get("sync", {})),
        control=_build(ControlConfig, raw.get("control", {})),
        avatar=_build(AvatarConfig, raw.get("avatar", {})),
        dialogue=_build(DialogueConfig, dialogue_raw),
        nexusflow=_build(NexusFlowConfig, raw.get("nexusflow", {})),
        singing=_build(SingingConfig, raw.get("singing", {})),
        reflect=_build(ReflectConfig, raw.get("reflect", {})),
        autonomy=_build(AutonomyConfig, raw.get("autonomy", {})),
        compliance=_build(ComplianceConfig, raw.get("compliance", {})),
    )
    cfg.validate()
    return cfg
