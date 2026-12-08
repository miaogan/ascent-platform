"""集中配置：全部经环境变量 / .env 注入，密钥只存在服务端（AC-8）。

**分工（r6 写死，两个方向都别漂）**：可调阈值（窗口天数 / 答对次数 / 近卷去重卷数）只住本文件，
一律可被环境变量覆盖；**闭集与结构闸门**（方向 / 难度 / 必备度 / 阶梯 / 题量与占比）只住
`services/rules.py`。阈值漂回 rules.py 或闭集散到 config.py，都会让面试 / 笔试 / 报告口径各自漂移
（`tests/test_engineering_gates.py::test_proficiency_thresholds_only_from_config` 反向钉住这一点）。

**AI 供应商档位（r9 写死）**：`Settings.resolve_ai()` 是「用哪套端点 / 模型 / JSON 模式 / 超时」的
**唯一解析出口** —— 出网口 `services/ai.py` 与探活 `main.health()` 都只认它返回的 `AiRuntime`，
服务层禁止再读裸配置字段（`test_r9_ai_uses_runtime_not_naked_fields` 反向钉住）。三条不变量：

1. **解析永不 raise**：配置错只置 `ready=False` + 中文 `reason`，由出网口转成既有
   `AI_UNAVAILABLE 503`；绝不让 `/health` 变 500，也不许 `Settings()` 构造期炸进程。
2. **具名档不回落全局**：`AI_PROVIDER=deepseek|lmstudio` 时 base_url / model / api_key **只读该档**，
   否则本地端点会收到云端 Key（安全边界写进解析器，不靠人记）；只有 `json_mode`（空则继承）与
   `timeout_s`（0 则继承）允许回落。
3. **闭集单源**：`json_mode` 允许值只在 `JsonMode` / `JSON_MODES` 一处，`services/ai.py` 只留一张
   `json_mode -> response_format` 投影表，两者键集相等由静态门禁牵制。
"""

from dataclasses import dataclass, field, replace
from functools import lru_cache
from typing import Any, Literal, get_args
from urllib.parse import urlparse

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

#: `json_mode` 闭集（唯一出处；`services/ai.py` 的投影表必须与它键集相等）。
JsonMode = Literal["json_object", "none"]
#: 由 `JsonMode` 派生，禁止另写一份同义 tuple（二维真相＝迟早漂）。
JSON_MODES: frozenset[str] = frozenset(get_args(JsonMode))
#: `json_mode` 缺省值：与 r8 及之前发往 DeepSeek / OpenAI 的请求体逐字一致。
DEFAULT_JSON_MODE: str = "json_object"
#: 具名档白名单（唯一出处；中文提示语里的可用值也由它拼，不另写一份）。
AI_PROVIDER_NAMES: tuple[str, ...] = ("deepseek", "lmstudio")
#: `AI_PROVIDER` 为空时解析出的供应商标识（`/health` 也报这个名字）。
LEGACY_PROVIDER: str = "legacy"

#: 供应商 → 该档 5 个扁平字段名（`base_url` / `model` / `api_key` / `json_mode` / `timeout_s`）。
#: 新增第三套供应商＝在 `Settings` 加 5 个字段 + 此表加一行，不要在解析里复制粘贴分支。
_PROFILE_FIELDS: dict[str, tuple[str, str, str, str, str]] = {
    "deepseek": (
        "ai_deepseek_base_url",
        "ai_deepseek_model",
        "ai_deepseek_api_key",
        "ai_deepseek_json_mode",
        "ai_deepseek_timeout_s",
    ),
    "lmstudio": (
        "ai_lmstudio_base_url",
        "ai_lmstudio_model",
        "ai_lmstudio_api_key",
        "ai_lmstudio_json_mode",
        "ai_lmstudio_timeout_s",
    ),
}

#: 这些供应商的 Key **必填**（云端 API，没 Key 一切调用都会 401）；不在集合里的
#: （lmstudio 本地服务）允许空 Key。就绪判定按此区分 —— r106 前的 ready 判定漏查 key，
#: 导致生产容器 Key 缺失时 /health 仍报 ai_configured=true，直到 judge --live 才暴露。
KEY_REQUIRED_PROVIDERS: frozenset[str] = frozenset({"deepseek"})

#: 空值 / 带空白的环境变量：数值与布尔字段按「没写」或「去掉空白」处理，绝不在构造期抛错。
#: 判据是**字段类型**而不是手工清单（见 `_tolerate_padded_env`）—— 清单漏一个字段，
#: 就等于留一个「运维清空一行 .env，整个进程起不来」的坑。字符串字段不受影响：
#: 「空值＝继承 / 未配置」的语义由 `resolve_ai` 自己解释，不能被吞掉。

#: r41：视觉档未开通时的**唯一**中文说明（图片入口直接透传，不静默降级成 PDF 提示）。
VISION_UNCONFIGURED_REASON = "图片识别未开通，请改用 PDF 上传"


#: 统一 AI 出网超时（秒）：所有调用点共用这一档，不再按功能各自写数值。
#: 标定依据：本机 `qwen3.5-9b`（reasoning 类）单次画像实测 201.25s，取 ≈3 倍余量；
#: 画像 / 润色 / 报告文案这类长输出任务同样受益。改这里即改全局默认。
UNIFIED_AI_TIMEOUT_S = 600.0


@dataclass(frozen=True)
class AiRuntime:
    """一次解析出来的 AI 运行期口径（出网口与探活共用同一份事实）。

    `ready=False` 时 `reason` 必为中文说明；`api_key` 用 `repr=False` 挡住日志 / 断言输出泄漏。
    """

    provider: str
    base_url: str
    model: str
    api_key: str = field(repr=False, default="")
    json_mode: str = DEFAULT_JSON_MODE
    timeout_s: float = UNIFIED_AI_TIMEOUT_S
    max_retries: int = 1
    ready: bool = False
    reason: str = ""
    #: 出网附加请求头（融合模式的显式路由标记等）；空表示按默认头出网。
    extra_headers: dict[str, str] | None = field(default=None, repr=False)


def _resolve_json_mode(raw: str) -> tuple[str, str]:
    """把任意 `json_mode` 入力收敛成闭集内的值，返回 `(生效值, 中文错误说明)`。

    空值按缺省；闭集外**回落缺省值**并给出说明（调用方据此把 `ready` 置 False），
    这样闭集外的值永远不会流进出网口的投影表查表。
    """
    mode = (raw or "").strip()
    if not mode:
        return DEFAULT_JSON_MODE, ""
    if mode in JSON_MODES:
        return mode, ""
    allowed = " / ".join(sorted(JSON_MODES))
    return DEFAULT_JSON_MODE, f"AI_JSON_MODE 取值 {mode} 不在允许范围内，可用 {allowed}"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    @model_validator(mode="before")
    @classmethod
    def _tolerate_padded_env(cls, data: Any) -> Any:
        """空值 / 带空白的数值与布尔环境变量：按「没写」或「去掉空白」处理。

        三种真实踩过的形态，任何一种都不该让进程起不来：

        - `AI_TIMEOUT_S=`（照 `.env.example` 抄完顺手清空）—— 空串进 `float()` 直接抛；
        - `COOKIE_SECURE=` —— 空串进 `bool` 校验同样抛；
        - `AI_ALLOW_PRIVATE_ENDPOINTS=" true "`（从文档复制带上了空格）—— pydantic 的
          bool 解析**不做 trim**，`' true '` 一样抛。

        判据是**字段类型**：`int` / `float` / `bool` 一律容错，`str` 不动 ——
        「空值＝继承 / 未配置」的语义由 `resolve_ai` 自己解释，不能被这里吞掉。
        """
        if not isinstance(data, dict):
            return data
        cleaned = dict(data)
        for name, value in data.items():
            if not isinstance(value, str):
                continue
            annotation = getattr(cls.model_fields.get(name), "annotation", None)
            if annotation not in (int, float, bool):
                continue
            text = value.strip()
            if not text:
                cleaned.pop(name, None)          # 空值＝没写，回落字段默认值
            elif annotation is bool:
                cleaned[name] = text             # 布尔去掉首尾空白；数值留给 pydantic 解析
        return cleaned

    # --- AI 全局（legacy：`AI_PROVIDER` 为空时逐字沿用 r8 语义） -----------------
    ai_base_url: str = "https://api.openai.com/v1"
    ai_api_key: str = ""
    ai_model: str = "gpt-4o-mini"
    ai_timeout_s: float = UNIFIED_AI_TIMEOUT_S
    ai_max_retries: int = 1
    #: 「测试连接」与用户自带端点的独立超时（秒）。AI_TIMEOUT_S=600 是给长任务用的，
    #: 拿去做连通性探测会让一次失败请求挂住十分钟，可被用来耗尽 100 条连接池。
    #: 该值同时是 SSRF 探测的时间上限，不要调大。
    ai_test_timeout_s: float = 8.0
    #: 内网部署开关：允许**用户自带** AI 端点指向私网 / 环回地址。
    #: 默认 false —— 公网部署保持 r99 的 SSRF 防护（只能指向公网地址）。
    #: 打开后仍然拒绝云元数据地址与链路本地段（内网机器也常是云主机，这条不能丢），
    #: 判据见 `services/ai/user_ai.py::validate_ai_base_url()`。
    ai_allow_private_endpoints: bool = False

    # --- AI 供应商档位（r9：`AI_PROVIDER` 空＝legacy） --------------------------
    #: 空＝legacy（直读上面的全局四项）；`deepseek` / `lmstudio` 时只读该档。
    ai_provider: str = ""
    #: 全局 JSON 模式，缺省 `json_object`。**故意用 `str`**：非法值不能抛校验错，
    #: 否则一个拼错的 `AI_JSON_MODE` 会让整批请求与用例在 `Settings()` 构造期崩掉。
    ai_json_mode: str = DEFAULT_JSON_MODE

    # deepseek 档：公开端点有稳定默认值，`json_mode` 空＝继承全局，`timeout_s` 0＝继承全局。
    ai_deepseek_base_url: str = "https://api.deepseek.com/v1"
    ai_deepseek_model: str = "deepseek-chat"
    ai_deepseek_api_key: str = ""
    ai_deepseek_json_mode: str = ""
    ai_deepseek_timeout_s: float = 0.0

    # lmstudio 档：端点默认本机；`model` 必须显式填（本地模型 id 因机器而异，且 /health 不联网探测）；
    # json_mode=none 是实测硬约束（本地端点拒绝 json_object）；timeout 见下方 600 的标定依据。
    ai_lmstudio_base_url: str = "http://localhost:1234/v1"
    ai_lmstudio_model: str = ""
    ai_lmstudio_api_key: str = ""
    ai_lmstudio_json_mode: str = "none"
    #: 标定依据（r9 复测）：本机 `qwen3.5-9b`（reasoning 类模型）单次画像实测 **201.25s**，
    #: 旧的 180s 默认值会把该链路掐成 503 `AI_UNAVAILABLE`。600s＝实测 ×3 余量（慢一档的
    #: 机器 / 更小的模型仍够用），且这只是**单请求上限**，不改变任何请求的等待语义。
    ai_lmstudio_timeout_s: float = 600.0

    # --- r41 图片简历识别（视觉档位） -----------------------------------------
    #: 视觉模型名：留空 = 图片入口未开通（接口明确返回 VISION_UNCONFIGURED_REASON）。
    #: DeepSeek 账号填 `deepseek-flash`（`deepseek-v4-pro` 不支持图像理解）。
    ai_vision_model: str = ""
    #: 留空 = 继承主档的 base_url / api_key（「同一账号、只换模型名」的默认用法）。
    ai_vision_base_url: str = ""
    ai_vision_api_key: str = ""
    #: 0 = 继承主档超时（全局 `AI_TIMEOUT_S` 或具名档 `AI_<档>_TIMEOUT_S`）。
    ai_vision_timeout_s: float = 0.0

    #: 日志级别（DEBUG / INFO / WARNING / ERROR），非法值按 INFO 处理（不因配置错起不来）。
    log_level: str = "INFO"
    #: 日志格式：`json`（默认，供 Loki 采集）或 `text`（本地人读）。
    log_format: str = "json"
    #: OpenTelemetry：默认关闭；融合部署开启后向 otel-collector 发送 trace。
    otel_enabled: bool = False
    otel_service_name: str = "code-learning"
    otel_exporter_otlp_endpoint: str = "http://otel-collector:4317"

    # --- r100 RAG 检索（embedding 档位） --------------------------------------    #: embedding 模型名：留空 = 离线确定性 HashingEmbedder（零网络 / 零 Key，CI 可复跑）；
    #: 非空 = OpenAI 兼容 `/embeddings` 端点（LM Studio 本地模型或云端 embedding 服务）。
    ai_embed_model: str = ""
    #: 留空 = 继承主档端点与 Key（「同一账号、只换模型名」的默认用法）。
    ai_embed_base_url: str = ""
    ai_embed_api_key: str = ""
    #: 远端 embedding 单批请求超时（秒）。
    ai_embed_timeout_s: float = 60.0
    #: 向量维度：**进 DDL**（rag_chunks.embedding 是 vector(dim) 列），换 embedder
    #: 导致维度变化时必须重建索引；插入前逐条校验，不匹配即中文报错。
    ai_embed_dim: int = 256
    #: 远端 embedding 单批条数（1284 道题 ÷ 32 = 41 批，足够克制）。
    ai_embed_batch: int = 32

    # --- r119 rerank 精排（可选，默认关） --------------------------------------
    #: rerank 端点：**留空 = 不精排**，检索行为与 r100 完全一致（rrf 融合序即最终序）。
    #: 两种协议的 base_url 语义不同，见下面 `ai_rerank_protocol`。
    #: 服务端配置不受 SSRF 门禁约束（内网自建 TEI / 云端 SaaS 都是管理员显式配置）。
    ai_rerank_base_url: str = ""
    #: 精排协议闭集（r120）：
    #: - `tei`（默认）：`POST {base}/rerank`，body `{query, texts}`，响应 `[{index, score}]`
    #:   —— r118 自建 TEI 容器形态；
    #: - `dashscope`：`AI_RERANK_BASE_URL` 填**完整端点 URL**（不再拼后缀），
    #:   body `{model, input:{query, documents}, parameters}`，响应 `output.results[].relevance_score`
    #:   —— 阿里云百炼 qwen3.7-text-rerank 等形态。
    ai_rerank_protocol: str = "tei"
    #: 精排模型名（仅 `dashscope` 协议必填；`tei` 协议由容器启动参数决定，留空即可）。
    ai_rerank_model: str = ""
    #: 精排 Key：留空 → 继承 `AI_EMBED_API_KEY` → 再继承主档（同一云端账号只填一次）。
    ai_rerank_api_key: str = ""
    #: 精排单次请求超时（秒）：交叉编码器对 20 条候选在 1 核 CPU 上实测亚秒到数秒。
    ai_rerank_timeout_s: float = 8.0
    #: 送精排的候选池上限：融合腿取宽到 pool 条 → 精排 → 截回 top_k；
    #: 上限 20 与检索条数口径一致（reranker 容器 2g 限额，候选更多会撞内存，见 r118 verify.md）。
    ai_rerank_pool: int = 20

    # --- r122 输入 / 输出护栏（guardrails） ------------------------------------
    #: 输入护栏档位闭集：`off` 全关 / `log` 只记命中不拦截（灰度期看真实误杀率）/
    #: `enforce` 命中即拦（默认）。规则与豁免口径见 `services/ai/guardrails.py`。
    guard_input_mode: str = "enforce"
    #: 输出护栏档位：`off` / `log` / `enforce`（默认；PII 直接打码，提示词泄漏整段拦截）。
    guard_output_mode: str = "enforce"
    #: 站方自定义屏蔽词（英文逗号分隔，大小写不敏感的子串匹配）。留空＝无附加规则。
    #: 这是给「合规词表」留的运维口子：不写代码也能加，但会被 `log` 档记录命中量。
    guard_extra_terms: str = ""

    # --- r152 nl2sql 只读数据问答 ----------------------------------------------
    #: 总开关。关掉后 `query_my_data` 的 schema 不下发给模型（`taifu.tools.tool_specs()`），
    #: 模型看不到「有这个能力」就不会去试；`TOOL_NAMES` 刻意不裁剪，万一模型仍然幻觉出
    #: 这个名字，拿到的也是「未开启」这种可读结果而不是「没有这个工具」。
    nl2sql_enabled: bool = True
    #: 单条分析查询的语句超时（秒）。`db.readonly_connection` 另把上下界硬夹在 0.1–30s，
    #: 这里配再大也不会突破 —— 同步问答本来就不该等更久。
    nl2sql_timeout_s: float = 3.0
    #: 结果行数上限：执行前由服务端**外层强制**包一层 `LIMIT`，模型自己写多大都不算数。
    nl2sql_max_rows: int = 200
    #: 回灌给模型的最多行数。超过的部分只体现在摘要里的「共 N 行」，
    #: 避免一次查询把上下文窗吃掉一半（与 `taifu.tools.MAX_RESULT_LINES` 同量级）。
    nl2sql_feed_lines: int = 12

    # --- r103 分块（按内容类型选切分器） --------------------------------------
    #: 启动时是否用种子补齐教程索引（默认开；测试与「只想要题库索引」的部署可关）。
    rag_seed_tutorials: bool = True
    #: r140：启动时是否补齐题库向量索引（默认开；离线哈希即时完成，远程 embedding
    #: 时在缺索引时重建一次。测试可关，避免与用例自己的造数计数抢写）。
    rag_seed_questions: bool = True
    #: 引擎：`auto`（装有 llama-index 时用它切 prose）/ `native`（全自研）/ `llama`（强制）。
    rag_chunker: str = "auto"
    #: prose 切分的 token 上限与重叠（llama SentenceSplitter 直接生效；native 以字符近似）。
    rag_chunk_tokens: int = 320
    rag_chunk_overlap: int = 48

    # --- r117 向量检索后端（与 DB_MODE 同构的三选一 + 自动档） -----------------
    #: `auto`：pgvector 可用则用 pgvector，否则装了 faiss 用 faiss，最后回落 sqlite。
    #: 显式档位不可用时**启动即报错**（Literal 校验 + resolve 时中文原因），不静默换档。
    vector_mode: Literal["auto", "pgvector", "sqlite", "faiss", "milvus", "nexusflow"] = "nexusflow"
    #: faiss 索引目录：每个 kind 一个 `<kind>.faiss`（向量）+ `<kind>.json`（ord→chunk_id 映射）。
    #: 默认跟 sqlite_path 同根（`data/`），备份业务库时一起拷走。
    vector_faiss_dir: str = "data/rag-vectors"
    #: Milvus 远端地址（内网 standalone 常见 `http://milvus:19530`）；留空 = 该档未配置。
    vector_milvus_uri: str = ""
    #: Milvus collection 名；留空用内置默认。
    vector_milvus_collection: str = ""

    @field_validator("vector_mode", mode="before")
    @classmethod
    def _strip_vector_mode(cls, value: Any) -> Any:
        """`VECTOR_MODE= auto`（复制带空格）是经典脚枪：Literal 校验会直接拒，
        错误信息又只有「not one of ...」——先剥空白，让「写对了但带了空格」能启动。"""
        return value.strip() if isinstance(value, str) else value

    # --- r102 实时推送（SSE）-------------------------------------------------
    #: 任务进度流的服务端轮询间隔（秒）：推送是「有变化才发」，但底层仍要查库。
    jobs_stream_poll_s: float = 0.8
    #: 心跳间隔（秒）：经代理/负载均衡时保活，前端据此判断连接还活着。
    jobs_stream_heartbeat_s: int = 15
    #: 单条流的最长存活时长（秒）：任务僵死时不让连接永久占着。
    jobs_stream_max_s: int = 3600

    # --- r98 数据层：PostgreSQL + Redis ---------------------------------------
    #: 数据层运行模式（r113 起）。三档语义互斥，都不改变默认档行为：
    #: - `auto`（默认）：PG 优先；PG 不可达时由**完整副本**接管。副本必须由 PG 同步
    #:   生成（`_sync_state.complete='1'`），没有副本就是可重试 503，绝不用空库兜底。
    #: - `sqlite`：单机模式 —— 完全不碰 PG，SQLite 自己就是权威主库。用于没有任何外部
    #:   依赖的环境（本地试用、单机部署、CI）：启动即建表写种子，离线重放日志也随之关闭
    #:   （没有 PG 可回放，记了只会无限增长）。
    #: - `postgres`：强制 PG，连不上按故障处理并持续重试，不降级到单机。
    #: `auto` 之外的自动降级只在「SQLite 文件不存在」时发生 —— 没有任何数据可丢，
    #: 才允许新建单机库；已有副本但缺 complete 标记仍拒绝接管（保护半同步数据）。
    db_mode: Literal["auto", "postgres", "sqlite"] = "auto"
    #: PostgreSQL 权威主库连接串；正常时逐笔维护 SQLite 完整副本，故障时副本接管读写。
    database_url: str = "postgresql://postgres:postgres@127.0.0.1:5432/sc_app"
    #: 连接池上下限与取连接超时（秒）。上限按「单副本 × 数据库 max_connections」估算，
    #: 多副本时每副本都开这么多，总和不能超过 PG 的 `max_connections`。
    db_pool_min_size: int = 1
    db_pool_max_size: int = 10
    db_pool_timeout_s: float = 10.0
    #: 数据库启动恢复的重试间隔（秒）；进程先起来，恢复后自动补 DDL / 种子。
    db_recovery_interval_s: float = 2.0
    #: 前台请求获取连接的短等待（秒）；不得用后台建表的长等待阻塞 HTTP 工作线程。
    db_request_timeout_s: float = 0.25
    #: 持久化 SQLite 热副本；仅允许单进程后端写入，PG 恢复后重放离线日志。
    sqlite_path: str = "data/app-fallback.db"
    #: 是否维护 SQLite 兜底副本（默认 true，独立部署的单机 / 容灾行为零变化）。
    #: 融合部署里 PostgreSQL 与 NexusFlow 共用，再写一份本地 SQLite 只会产生第二份
    #: 可漂移的业务数据：置 false 后不建副本、不镜像写、不重放离线日志，`/health`
    #: 报 `db_replica=na`，且 `DB_MODE=auto` 也不再降级到 SQLite（PG 不可达按故障重试）。
    db_replica_enabled: bool = True
    #: `DB_MODE=auto` 下允许**自动**新建单机库前的 PostgreSQL 宽限期（秒）。
    #:
    #: 自动降级只在这三个条件同时成立时发生：进程首次启动从未连上过 PG、SQLite 里没有
    #: 任何既有数据、且已经等过这个宽限期。宽限期的作用是把两类场景分开 ——
    #: 「容器编排里 PG 比 backend 晚几秒就绪 / PG 正在重启」等得到，不该被误判成单机；
    #: 「这个环境压根没有 PG」等不到，才允许新建单机库。设为 0 = 不等（仅测试/演示）。
    db_standalone_grace_s: float = 15.0
    #: 进程内缓存容量上限，超限按 LRU 淘汰；会话仍受自身 expires_at 约束。
    memory_cache_max_entries: int = 2048
    #: Redis 连接串；留空 = 进程内缓存（限流窗口与全局熔断另有各自的本地实现）。
    #: 生产档留空会在启动时被拦下（见 `production_blockers`），避免多副本各自计数。
    redis_url: str = ""
    #: 各类 Redis key 的统一前缀：同库多环境（dev/staging/prod）共用实例时避免互相踩。
    redis_prefix: str = "sc"
    #: 会话缓存 TTL（秒）。只缓存「token 摘要 → user_id」这一条判定，登出/改密即时删 key。
    session_cache_ttl_s: int = 60
    #: 业务读缓存 TTL（秒）：报告 / 画像这类「写少读多」的整份产物；0 = 关闭读缓存。
    read_cache_ttl_s: int = 30
    #: 分布式锁的持有时长与获取等待（秒）：后台任务防多副本重复执行的兜底。
    lock_ttl_s: int = 900
    lock_wait_s: float = 5.0

    max_upload_mb: int = 10
    cors_origins: str = "http://127.0.0.1:5173,http://localhost:5173"

    # --- epic/blend 阶段 1：NexusFlow 融合开关（默认关闭，单机行为零变化）--------
    #: 总开关。false（默认）时不初始化任何 NexusFlow 客户端、不建立外网连接，
    #: 全部走现有本地实现与 FakeAI；只有显式开启才会做下面的启动校验。
    #: NexusFlow is a hard dependency in Ascent. This field is test-only input;
    #: every deployment must keep it true.
    nexusflow_enabled: bool = True
    #: Unit-fixture-only escape hatch. Deployments must never set this.
    legacy_test_runtime: bool = False
    #: 内网 gateway 地址，仅服务端使用（浏览器永远不直连）。
    nexusflow_base_url: str = "http://nexusflow-gateway:8080"
    #: `/admin/engine/` 的 Nginx 上游（阶段 5 才会真正接上）。
    nexusflow_web_upstream: str = "http://nexusflow-web:80"
    #: 仅开发/测试使用的旧 HS256 共享密钥。生产融合态拒绝该路径。
    jwt_secret: str = ""
    #: 生产验签公钥集（JSON: {"keys":[{"kid","pem"}]}）。业务侧不持有私钥。
    jwt_public_keys_file: str = ""
    #: 验签算法。生产融合态固定 RS256。
    jwt_alg: str = "RS256"
    #: 时钟偏移容忍（秒）。
    jwt_leeway_s: int = 30
    #: 迁移窗口认证模式：local（现状）/ dual（JWT 优先、回退本地会话）/ jwt（只认 JWT）。
    auth_mode: Literal["local", "dual", "jwt"] = "jwt"
    #: 普通请求超时（秒）。
    nexusflow_timeout_s: float = 30.0
    #: SSE / 长任务超时（秒），与现有 Nginx 读超时同档。
    nexusflow_stream_timeout_s: float = 1300.0
    #: 融合模式下的模型名（透传给 NexusFlow llm-gateway，由其主路由决定实际上游）。
    nexusflow_ai_model: str = "deepseek-chat"
    #: 跃迁诊断工作流的定义 ID；留空时 `/api/leap-archive/diagnose` 只返回未配置提示。
    nexusflow_leap_workflow_id: str = ""
    #: 系统级调用（知识库同步 / 沙箱 / 工作流）的服务令牌（可选）。
    nexusflow_service_token: str = ""
    #: NexusFlow `task.completed` Webhook 的 HMAC-SHA256 共享密钥；留空 = 不接收事件。
    nexusflow_webhook_secret: str = ""

    @field_validator("auth_mode", mode="before")
    @classmethod
    def _strip_auth_mode(cls, value: Any) -> Any:
        """`AUTH_MODE= jwt `（复制带空格）不该因为空白被判成闭集外。"""
        return value.strip() if isinstance(value, str) else value

    @model_validator(mode="after")
    def _reject_conflicting_db_modes(self) -> "Settings":
        """单机模式本身就是「SQLite 即权威库」，与「禁用副本」互斥，不能静默取其一。"""
        if not self.nexusflow_enabled and not self.legacy_test_runtime:
            raise ValueError(
                "NEXUSFLOW_ENABLED=false is unsupported; LEGACY_TEST_RUNTIME is "
                "allowed only inside isolated unit fixtures"
            )
        if not self.db_replica_enabled and self.is_sqlite_mode:
            raise ValueError(
                "DB_MODE=sqlite 与 DB_REPLICA_ENABLED=false 互斥："
                "单机模式以 SQLite 为权威库，不存在可禁用的兜底副本"
            )
        return self

    # --- r97 公网部署：运行环境 + 启动期安全校验 ------------------------------
    #: `development`（默认）| `production`。生产档启用启动前的安全校验（见下方两个方法）：
    #: 只校验「配置组合本身不安全」，不改任何既有默认值——本机与测试用默认档行为零变化。
    app_env: str = "development"

    # --- r23 登录 / 多用户 / 用户自带 AI Key ---------------------------------
    #: 会话 Cookie 是否带 `Secure`：开发走 http 时必须 false，生产 https 置 true。
    cookie_secure: bool = False
    #: 会话有效期（天）。
    session_days: int = 30
    #: 加密用户 API Key 的主密钥（`openssl rand -hex 32`）。为空时禁止保存用户 Key。
    secret_key: str = ""
    #: 内置（shared）Key 每用户每日 AI 调用上限。
    shared_ai_daily_limit: int = 20
    #: 同一邮箱在窗口期内允许的登录失败次数；达到后锁定 `login_lockout_minutes`。
    #: 0 = 关闭限流（仅供排障，生产不建议关）。
    login_max_failures: int = 5
    #: 登录失败窗口 / 锁定时长（分钟）。
    login_lockout_minutes: int = 15

    # --- r70 应用层防护：按 IP 限流 + 熔断 ------------------------------------
    #: 限流总开关（排障可关；生产不建议关）。
    rate_limit_enabled: bool = True
    #: 滑动窗口长度（秒）：窗口内同一 IP 的请求数超过分档上限即 429。
    rate_limit_window_s: int = 60
    #: 登录接口每 IP 每窗口上限：暴力破解与 scrypt 计算放大 DoS 都从这里进，单独收紧。
    rate_limit_auth_per_window: int = 10
    #: 其余接口每 IP 每窗口上限（前端轮询后台任务约 30 次/分钟，留足余量）。
    rate_limit_api_per_window: int = 120
    #: 熔断总开关。
    breaker_enabled: bool = True
    #: 同时在飞请求上限：超过即 503，保护单进程 uvicorn 与下游连接池（r98 起是 PG 连接池）。
    breaker_max_inflight: int = 32
    #: 熔断判定窗口（秒）与窗口内最少样本数（样本不足不判，避免低流量误开）。
    breaker_window_s: int = 60
    breaker_min_requests: int = 20
    #: 窗口内 5xx 占比达到该阈值即打开熔断。
    breaker_error_ratio: float = 0.5
    #: 熔断打开时长（秒）：到点放行一个探针，成功即恢复，失败立即再开。
    breaker_open_s: int = 30

    # --- 熟练度与近卷去重（r6，可环境变量覆盖） ------------------------------
    #: 熟练度滑动窗口天数：`answered_at >= now - window` 内的作答才算数（含边界）。
    proficiency_window_days: int = 30
    #: 窗口内答对多少次即判为「熟练」（且最近一次必须答对，答错立即回流）。
    proficiency_correct_threshold: int = 2
    #: 组卷时排除最近 N 卷已出过的题（不足时由 6 层阶梯兜底，绝不因此 400）。
    recent_paper_exclude: int = 3

    # --- r67 技术雷达（先锋 / 国子监） ----------------------------------------
    #: 离线模式：不访问任何上游，只读 `seed/radar_samples.json`（AC-1 的零成本出口）。
    radar_offline: bool = False
    #: 采集跳过 TLS 证书校验：仅供企业代理 / 自签证书的内网环境**临时**排障，默认关。
    #: 打开后上游内容可被中间人篡改（会进题库与国子监生成），内网问题处理完应立刻关回。
    radar_insecure_tls: bool = False
    #: r145 内网 CA：指向 PEM 证书文件（企业根证书 / TLS 代理证书），采集链路用它做校验。
    #: 优先级低于 `RADAR_INSECURE_TLS`（后者为 false 时才生效）；文件不存在会 WARNING 并回退系统信任库。
    radar_ca_bundle: str = ""
    #: 调度口径：`inapp` = 应用内 asyncio 循环（单进程 uvicorn）；`off` = 只允许手动采集。
    radar_schedule: str = "inapp"
    #: 应用内调度的采集时刻（逗号分隔 HH:MM，+08:00）。跨日空窗接受，用手动采集弥补。
    radar_slots: str = "08:00,12:00,18:00"
    #: 单源超时（秒）：实测 2.6–10.5s，取 8s 让慢源不进下一轮。
    radar_fetch_timeout_s: float = 8.0
    #: 单源读字节上限（流式读，超限截断并标记）：OpenAI Blog RSS 实测 836KB。
    radar_fetch_max_bytes: int = 2_000_000
    #: 一轮最多评估多少条技术（防止一次采集把库撑爆）。
    radar_run_max_techs: int = 40
    #: GitHub 检索的最低 star 门槛（噪声过滤，不是质量判断）。
    radar_min_stars: int = 100
    #: 每轮最多几条走模型评估（其余走规则评估，成本闸门）。
    radar_max_assess_per_round: int = 3
    #: 评估专用超时（秒）：输出是小 JSON，不跟全局 600s 一起等。
    radar_assess_timeout_s: float = 60.0
    #: 生成任务级硬上限（秒）：章节 + 题目 + 答案自检三次调用。
    radar_gen_timeout_s: float = 300.0
    #: 单次生成最多保留几道样例题（自检不通过的会被丢弃，不占这个额度）。
    radar_gen_max_questions: int = 5
    #: 读路径惰性清扫阈值（分钟）：running 超过该时长按 failed 落库（AC-4）。
    radar_job_stale_minutes: int = 15
    #: 摘要翻译超时（秒）：一批 20 条小 JSON，比评估略长即可。
    radar_translate_timeout_s: float = 45.0
    #: 一次请求最多翻多少条摘要（控制单次 token；未翻完的界面可再点一次）。
    radar_translate_batch: int = 20
    #: GitHub Search API token（未认证配额低且易 403；留空退化为「无 token 检索」）。
    github_token: str = ""
    #: 采集后是否自动为「必学」项生成样例（默认关：每条都要烧模型配额）。
    radar_auto_generate: bool = False
    #: r146 走势线最多画几个快照点（仓库尾部取最近 N 条；太多点挤进 64px 小图看不出形状）。
    #: 阈值只住 config 的门禁口径：服务层不得写 30 字面量（与熟练度窗口同一守卫）。
    radar_trend_max_points: int = 30

    def resolve_ai(self) -> AiRuntime:
        """唯一解析出口：把 env 收敛成一个 `AiRuntime`，**永不 raise**（配置错置 `ready=False`）。"""
        provider = self.ai_provider.strip()
        if not provider:
            return self._resolve_legacy()
        fields = _PROFILE_FIELDS.get(provider)
        if fields is None:
            allowed = " / ".join(AI_PROVIDER_NAMES)
            return AiRuntime(
                provider=provider,
                base_url="",
                model="",
                json_mode=DEFAULT_JSON_MODE,
                timeout_s=self.ai_timeout_s,
                max_retries=self.ai_max_retries,
                ready=False,
                reason=f"AI_PROVIDER 未识别，可用 {allowed}",
            )
        base_url_field, model_field, key_field, json_mode_field, timeout_field = fields
        base_url = str(getattr(self, base_url_field)).strip()
        model = str(getattr(self, model_field)).strip()
        api_key = str(getattr(self, key_field)).strip()  # 具名档：绝不回落全局 Key
        json_mode, mode_error = _resolve_json_mode(
            str(getattr(self, json_mode_field)).strip() or self.ai_json_mode
        )
        profile_timeout = float(getattr(self, timeout_field))
        timeout_s = profile_timeout if profile_timeout > 0 else self.ai_timeout_s
        runtime = AiRuntime(
            provider=provider,
            base_url=base_url,
            model=model,
            api_key=api_key,
            json_mode=json_mode,
            timeout_s=timeout_s,
            max_retries=self.ai_max_retries,
        )
        missing = [
            name.upper() for name, value in ((base_url_field, base_url), (model_field, model))
            if not value
        ]
        if provider in KEY_REQUIRED_PROVIDERS and not api_key:
            missing.append(key_field.upper())
        if missing:
            detail = "、".join(missing)
            return replace(
                runtime,
                reason=f"AI_PROVIDER={provider} 未配置完整：缺少 {detail}，请检查 backend/.env",
            )
        if mode_error:
            return replace(runtime, reason=mode_error)
        return replace(runtime, ready=True)

    def resolve_vision(self) -> AiRuntime:
        """图片识别（视觉）唯一解析出口：`AI_VISION_MODEL` 非空且主档就绪才算开通。

        端点 / Key / 超时留空一律**继承主档**，因此 DeepSeek 用户只需填一个模型名；
        `json_mode` 固定 `none` —— 转写结果是纯文本，不能带 `response_format`。
        同样**永不 raise**：未开通只置 `ready=False` + 中文 `reason`，由出网口转 503。
        """
        main = self.resolve_ai()
        model = self.ai_vision_model.strip()
        if not model:
            return AiRuntime(
                provider="vision",
                base_url="",
                model="",
                json_mode="none",
                timeout_s=main.timeout_s,
                max_retries=main.max_retries,
                reason=VISION_UNCONFIGURED_REASON,
            )
        if not main.ready:
            # 主档没配好时，视觉档也不可能出网：透传主档的中文原因（仍是同一套错误码）。
            return AiRuntime(
                provider="vision",
                base_url="",
                model=model,
                json_mode="none",
                timeout_s=main.timeout_s,
                max_retries=main.max_retries,
                reason=main.reason,
            )
        vision_timeout = float(self.ai_vision_timeout_s)
        return AiRuntime(
            provider="vision",
            base_url=self.ai_vision_base_url.strip() or main.base_url,
            model=model,
            api_key=self.ai_vision_api_key.strip() or main.api_key,
            json_mode="none",
            timeout_s=vision_timeout if vision_timeout > 0 else main.timeout_s,
            max_retries=main.max_retries,
            ready=True,
        )

    def _resolve_legacy(self) -> AiRuntime:
        """`AI_PROVIDER` 为空：直读全局四项，与 r8 逐字一致（ready 仍是「Key 非空」）。"""
        base_url = self.ai_base_url.strip()
        model = self.ai_model.strip()
        api_key = self.ai_api_key.strip()
        json_mode, mode_error = _resolve_json_mode(self.ai_json_mode)
        runtime = AiRuntime(
            provider=LEGACY_PROVIDER,
            base_url=base_url,
            model=model,
            api_key=api_key,
            json_mode=json_mode,
            timeout_s=self.ai_timeout_s,
            max_retries=self.ai_max_retries,
        )
        if mode_error:
            return replace(runtime, reason=mode_error)
        if not api_key:
            return replace(
                runtime,
                reason="AI 服务尚未配置（服务端缺少 AI_API_KEY），请配置 backend/.env 后重启服务",
            )
        if not base_url or not model:
            # 显式把全局端点 / 模型置空是运维错误：提前说清楚，不让请求打到 "/chat/completions"。
            return replace(runtime, reason="AI_BASE_URL / AI_MODEL 未配置，请检查 backend/.env")
        return replace(runtime, ready=True)

    @property
    def ai_configured(self) -> bool:
        """旧语义的保留入口：`resolve_ai().ready` 的**唯一**委托（不留第二处就绪判定）。"""
        return self.resolve_ai().ready

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    # --- r97 公网部署：启动期安全校验 ------------------------------------------
    #
    # 分两档，语义刻意不同：
    #   blockers = 「配置组合本身会让公网部署失去一条安全边界」→ 拒绝启动（fail fast）；
    #   warnings = 「能跑，但某项加固被关掉了」→ 只记日志，不拦人（排障时关限流是合理操作）。
    # 只在 `APP_ENV=production` 时生效，开发与测试档零变化。

    @property
    def is_production(self) -> bool:
        return self.app_env.strip().lower() in ("production", "prod")

    @property
    def is_sqlite_mode(self) -> bool:
        """单机模式：SQLite 是权威主库，完全不碰 PostgreSQL。

        唯一判据（不要在别处再写一遍字符串比较）：大小写 / 前后空白都归一。
        """
        return str(self.db_mode or "").strip().lower() == "sqlite"

    def nexusflow_blockers(self) -> list[str]:
        """融合开关开启时必须满足的配置条件（与 APP_ENV 无关，默认关闭时恒为空）。

        只在 `NEXUSFLOW_ENABLED=true` 时生效：开关关闭意味着所有 NexusFlow 调用都不会发生，
        此时缺密钥 / 地址写错都不该拦住单机启动（阶段 1 的硬门禁是「默认关闭零影响」）。
        """
        if not self.nexusflow_enabled:
            return []
        problems: list[str] = []
        if self.is_production and not self.jwt_public_keys_file.strip():
            problems.append(
                "生产融合态必须配置 JWT_PUBLIC_KEYS_FILE（RS256 公钥集；业务侧不持有私钥）"
            )
        if (
            not self.is_production
            and not self.jwt_public_keys_file.strip()
            and not self.jwt_secret.strip()
        ):
            problems.append(
                "开发/测试融合态需要 JWT_SECRET（生产态改用 JWT_PUBLIC_KEYS_FILE）"
            )
        if self.is_production and self.jwt_alg.strip().upper() != "RS256":
            problems.append("生产融合态的 JWT_ALG 必须为 RS256")
        if self.is_production and self.jwt_secret.strip():
            problems.append("生产融合态禁止 JWT_SECRET；共享 HS256 密钥不得进入业务服务")
        if self.auth_mode != "jwt":
            problems.append("AUTH_MODE must be jwt in fused Ascent")
        if self.db_replica_enabled or self.is_sqlite_mode:
            problems.append(
                "fused Ascent requires PostgreSQL with DB_REPLICA_ENABLED=false"
            )
        if self.rag_seed_tutorials or self.rag_seed_questions:
            problems.append(
                "RAG_SEED_TUTORIALS and RAG_SEED_QUESTIONS must be false; "
                "NexusFlow owns indexing"
            )
        if str(self.vector_mode).strip().lower() != "nexusflow":
            problems.append(
                "legacy vector backends are unsupported; use NexusFlow/Qdrant"
            )
        base_url = self.nexusflow_base_url.strip()
        parsed = urlparse(base_url) if base_url else None
        if parsed is None or parsed.scheme not in ("http", "https") or not parsed.netloc:
            problems.append(
                "NEXUSFLOW_ENABLED=true 时 NEXUSFLOW_BASE_URL 必须是合法的 http(s) 地址"
            )
        return problems

    def production_blockers(self) -> list[str]:
        """生产档下必须修掉才能启动的配置问题（中文，直接进启动异常信息）。"""
        if not self.is_production:
            return []
        problems: list[str] = []
        if not self.nexusflow_enabled:
            problems.append("NEXUSFLOW_ENABLED must be true; only fused Ascent is supported")
        if self.legacy_test_runtime:
            problems.append("LEGACY_TEST_RUNTIME is forbidden outside isolated unit fixtures")
        if self.auth_mode != "jwt":
            problems.append("AUTH_MODE must be jwt; local and dual auth are unsupported")
        if self.is_sqlite_mode or self.db_replica_enabled:
            problems.append(
                "DB_MODE must be postgres and DB_REPLICA_ENABLED=false; "
                "fused Ascent uses shared PostgreSQL only"
            )
        if self.rag_seed_tutorials or self.rag_seed_questions:
            problems.append(
                "RAG_SEED_TUTORIALS and RAG_SEED_QUESTIONS must be false; "
                "NexusFlow owns indexing"
            )
        if str(self.vector_mode).strip().lower() != "nexusflow":
            problems.append(
                "legacy vector backends are unsupported; retrieval must use NexusFlow/Qdrant"
            )
        if not self.cookie_secure:
            problems.append(
                "COOKIE_SECURE 必须为 true（公网只走 HTTPS；http 下会话 Cookie 会被明文传输）"
            )
        origins = self.cors_origin_list
        if "*" in origins:
            problems.append(
                "CORS_ORIGINS 不能包含 *（浏览器凭据模式与通配来源互斥，且等于放开跨站请求）"
            )
        if not origins:
            problems.append(
                "CORS_ORIGINS 不能为空（同源部署也请显式写上 https://<域名>，避免来源校验失去锚点）"
            )
        if not self.redis_url.strip() and not self.is_sqlite_mode:
            problems.append(
                "REDIS_URL 不能为空（生产档必须共享限流窗口与熔断状态；"
                "否则多副本各自计数，实际放行量是配置值的 N 倍。"
                "确认单副本部署时写 `memory://` 显式接受降级）"
            )
        return problems

    def production_warnings(self) -> list[str]:
        """生产档下「能启动但不建议」的项：只记 WARNING 日志，不影响可用性。"""
        if not self.is_production:
            return []
        warnings: list[str] = []
        if any(
            origin.startswith("http://") or "localhost" in origin or "127.0.0.1" in origin
            for origin in self.cors_origin_list
        ):
            warnings.append("CORS_ORIGINS 仍含本机 / http 来源，公网部署请只留 https 正式域名")
        if not self.rate_limit_enabled:
            warnings.append("RATE_LIMIT_ENABLED=false：按 IP 限流已关闭，公网暴露将失去第一道闸")
        if not self.breaker_enabled:
            warnings.append("BREAKER_ENABLED=false：在飞请求熔断已关闭")
        if not self.secret_key.strip():
            warnings.append("SECRET_KEY 为空：用户自带 AI Key 无法加密保存（该功能对所有人不可用）")
        if not self.is_sqlite_mode and "postgres:postgres@" in self.database_url:
            warnings.append("DATABASE_URL 仍是示例口令（postgres:postgres），公网部署请换成独立口令")
        if self.is_sqlite_mode:
            # 不是拦人：单机模式是给「没有外部依赖」的环境用的合法形态，但它有硬边界 ——
            # 唯一权威库是进程本地文件，只能单进程单副本，且没有外部备份。
            warnings.append(
                "DB_MODE=sqlite：SQLite 为唯一权威主库，仅支持单进程单副本部署，"
                "请自行备份 SQLITE_PATH，并确保不会被多个实例同时挂载"
            )
        if self.redis_url.strip() == "memory://":
            warnings.append("REDIS_URL=memory://：限流 / 熔断 / 缓存均为进程内，仅限单副本部署")
        runtime = self.resolve_ai()
        if not runtime.ready:
            warnings.append(f"AI 未就绪：{runtime.reason or '未知原因'}，AI 相关功能会返回 503")
        return warnings


@lru_cache
def get_settings() -> Settings:
    return Settings()
