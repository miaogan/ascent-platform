"""API 契约模型（pydantic v2）。前端镜像见 frontend/src/api/types.ts，改字段必须两侧同步。"""

from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from app.core.config import JsonMode

Severity = Literal["high", "medium", "low"]
CourseLevel = Literal["入门", "进阶"]
RunKind = Literal["interview", "exam"]
QuestionKind = Literal["technical", "project", "challenge"]
ExperienceBand = Literal["应届", "1-3年", "3-5年", "5-10年", "10年以上"]
InterviewMarket = Literal["国内", "北美", "欧洲", "其他"]
CompanySize = Literal["大厂", "中型", "初创"]
#: 题型闭集（r11 扩 `judge` 判断题）：单一出处是 `services/rules.py:OBJECTIVE_KINDS` →
#: `QUESTION_KINDS`（由本 Literal 派生），改一处必须改两处。
ExamKind = Literal["single", "multiple", "judge", "text", "code"]
#: 题目难度三档（r6：`basic` / `intermediate` / `challenge`）。闭集单一出处在
#: `services/rules.py:DIFFICULTIES` —— 那份元组与本 Literal 逐字对齐，改一处必须改两处。
ExamDifficulty = Literal["basic", "intermediate", "challenge"]
#: 题目必备度三档（r6）：必备 / 进阶 / 加分项。闭集单一出处在
#: `services/rules.py:ESSENTIALITIES`，语义见 `rules.essentiality_of()`。
QuestionEssentiality = Literal["must_know", "advanced", "nice_to_know"]
#: 能力项状态：`active` 参与出题/诊断，`historical` 只留在画像里做记忆（消失项不删，r3 AC-6）。
SkillStatus = Literal["active", "historical"]
#: 时间线事件类型：面试 / 笔试 / 简历上传（各写 1 条，r3 AC-1）。
TimelineType = Literal["interview", "exam", "resume"]
#: 润色建议所属段落（与简历正文的自然段落一一对应）。
PolishSection = Literal["project", "experience", "education", "summary"]

# --- r11 题库语言维度与练习闭集（镜像 `services/rules.py`，逐字对齐）--------
#: 题干语言闭集。**`""` 是闭集成员**（通用 / 算法题），不是「全部」——
#: 筛选里的「全部」是 `rules.FILTER_ANY`（字面量 `"all"`），两条语义不得混用。
QuestionLanguage = Literal["", "python", "java", "go", "html", "css", "js", "ts", "vue3", "react"]
#: 练习语言筛选 = 闭集成员 + 「全部」（`"all"` 与 `""` 并列，故类型上必须并存）。
PracticeLanguageFilter = Literal[
    "all", "", "python", "java", "go", "html", "css", "js", "ts", "vue3", "react"
]
#: 练习方向筛选：闭集只此一份（`rules.DIRECTIONS`），**刻意不在 schemas.py 复写方向字面量** ——
#: 既有门禁 `test_direction_literals_not_duplicated` 把 `schemas.py` 算在 r6 改动面内，
#: 再写一份方向字面量就是第二份闭集。这里用 `Annotated` 校验器，越界值在模型层被拒，
#: FastAPI 仍统一映射 422 `VALIDATION_ERROR`（错误矩阵不变）。
def _check_direction_filter(value: str) -> str:
    """方向筛选闭集校验（`rules.DIRECTIONS` + `rules.FILTER_ANY`）。

    延迟导入是刻意的：`rules` 反向上依赖本模块（`ExamKind` / `InterviewSettings`），
    模块级导入会成环；校验器在请求到达时才执行，那时两个模块都已就绪。
    """
    from app.services.report import rules

    if value != rules.FILTER_ANY and value not in rules.DIRECTIONS:
        raise ValueError("direction 越出闭集")
    return value


PracticeDirectionFilter = Annotated[str, AfterValidator(_check_direction_filter)]
#: 练习难度筛选 = 三档（`rules.DIFFICULTIES`）+ 「全部」。
PracticeDifficultyFilter = Literal["all", "basic", "intermediate", "challenge"]
#: 练习必备度筛选 = 三档（`rules.ESSENTIALITIES`）+ 「全部」。
PracticeEssentialityFilter = Literal["all", "must_know", "advanced", "nice_to_know"]
#: 练习范围闭集（`rules.PRACTICE_SCOPES`）：全部 / 未做过 / 最近一次答错。
PracticeScope = Literal["all", "unseen", "wrong"]
#: 练习题量闭集（`rules.PRACTICE_LIMITS`，`0` = 全部命中）。
PracticeLimit = Literal[10, 20, 0]
#: 练习二级方向筛选（r50）：空串 = 不聚焦。闭集来自 `rules.SUBDIRECTIONS`，
#: 与 r46 笔试同口径 —— 越界脏值由服务层**静默忽略**，不在模型层造第二套 422。
PracticeSubDirectionFilter = str


class HealthResponse(BaseModel):
    """探活响应（`/health`，契约面）。

    r9 追加的三个字段是**运维白名单**：只暴露「当前解析成哪套端点/模型/JSON 模式」，
    永远不包含 `api_key` 的任何片段（key 只在 `AiRuntime` 里，且带 `repr=False`）。
    三个值由 `Settings.resolve_ai()` 一次解析给出，故 `ai_configured` 与它们同源，
    不会出现「说已配置、却报了 legacy」的两套就绪语义。
    """

    status: str
    version: str
    ai_configured: bool
    db: str
    #: 运行时依赖：starting（首次初始化）/ up / degraded；进程探活不因此返回非 200。
    db_status: str = "up"
    #: Redis：up / degraded（配置了但故障）/ memory（显式或未配置进程内模式）。
    redis_status: str = "memory"
    #: 故障兜底副本状态（r113 起补齐 `na`，与注释承诺一致）：
    #: - `ready`：完整副本在，可随时接管；
    #: - `stale`：主库健康但副本坏了 / 需重建（**失去兜底**）；
    #: - `na`：根本没有「副本」这个概念 —— 单机模式（`DB_MODE=sqlite`）下 SQLite 就是
    #:   权威主库本身，或融合部署显式关闭副本（`DB_REPLICA_ENABLED=false`）；此时
    #:   `db=sqlite`/`postgresql` + `db_status=up` + `status=ok` 都是**正常形态**。
    #: `db=postgresql` + `db_status=up` + `db_replica=stale` 表示业务正常但暂时失去兜底。
    db_replica: str = "stale"
    #: r105：本地 embedding 探活（up / down / na）。`na` = 未启用本地 embedder（哈希档）；
    #: 探活带 60s 缓存与 1.5s 超时，绝不拖慢 /health；失败只降级不熔断。
    rag_embedder: str = "na"
    ai_provider: str
    ai_model: str
    ai_json_mode: str


class ResumeMeta(BaseModel):
    resume_id: str
    file_name: str
    chars: int
    sections: int
    #: r41：来源类型；存量文档响应默认 `pdf`，旧客户端不受影响。
    source_type: Literal["pdf", "docx", "txt", "image"] = "pdf"
    #: 仅 `source_type=image` 时大于 1（同一次上传的多张照片拼成一份简历）。
    image_count: int = 1


class ResumeIndexStatus(BaseModel):
    """简历在 NexusFlow 个人知识库的解析/入库状态。

    `status_source=webhook` 表示已收到 `task.completed`（终态权威）；`poll` 是
    未收到事件时的 `/v1/tasks/:id` 兜底；`not_synced` 表示还没同步到后厂。
    """

    synced: bool = False
    task_id: str = ""
    kb_id: str = ""
    status: Literal["not_synced", "queued", "processing", "succeeded", "failed"] = "not_synced"
    error: str = ""
    status_source: Literal["webhook", "poll", "none"] = "none"
    updated_at: str = ""


class Evidence(BaseModel):
    """一条可溯源证据：`quote` 逐字来自其来源简历正文（旧→新累积，r3 §2.2）。

    `resume_id` / `file_name` / `captured_at` 有缺省值，是为了让存量 payload（以及
    `verify_quotes` 这类只关心片段的调用方）可以只传 `quote` 构造。
    """

    quote: str = Field(min_length=1, description="简历原文片段，逐字来自其来源简历正文")
    resume_id: str = Field(default="", description="来源 documents.id（存量行留空）")
    file_name: str = Field(default="", description="来源文件名，用于「来源 · xxx.pdf」")
    captured_at: str = Field(default="", description="来源简历抓取时间（ISO UTC）")


def _backfill_evidence(entry: Any) -> Any:
    """存量 payload 兼容回填（`model_validator(mode="after")` 的两个条目模型共用）。

    1. `source_quotes` 为空 → 用单条 `source_quote` 补齐（老行读出来就是一条证据）；
    2. 维持不变式「`source_quote` ≡ `source_quotes[0].quote`」（前端单条溯源展示的稳定入口）。

    只在「证据链为空」时补齐、不重排已有条目：跨请求累积顺序（旧→新）因此由写入方独占。
    """
    quotes = list(entry.source_quotes or [])
    if not quotes and entry.source_quote:
        quotes = [Evidence(quote=entry.source_quote)]
    if quotes:
        entry.source_quotes = quotes
        entry.source_quote = quotes[0].quote
    return entry


class ProfileSkill(BaseModel):
    name: str
    source_quote: str = Field(min_length=1, description="简历原文片段（≤200 字），用于溯源")
    source_quotes: list[Evidence] = Field(
        default_factory=list, description="证据链（旧→新）；存量行读回时由 source_quote 回填"
    )
    status: SkillStatus = Field(default="active", description="historical = 已消失，仅留记忆")

    _normalize_evidence = model_validator(mode="after")(_backfill_evidence)


class ProfileProject(BaseModel):
    """项目条目。`role` / `period` 可空（r8）：提示词明确允许模型对「无法判断」给 `null`，
    契约必须接受同一语义，否则真实模型下画像生成必 502；`None` 表示「简历没写」，
    与用户编辑清空（落库前归一为 `None`）同解，渲染侧统一吞掉，不出现 `null` / 悬空分隔符。
    """

    name: str
    role: str | None = None
    period: str | None = None
    bullets: list[str] = Field(default_factory=list, description="缺省 []；模型偶尔给 null")
    source_quote: str = Field(min_length=1)
    source_quotes: list[Evidence] = Field(
        default_factory=list, description="证据链（旧→新）；存量行读回时由 source_quote 回填"
    )
    status: SkillStatus = Field(default="active", description="historical = 已消失，仅留记忆")

    _normalize_evidence = model_validator(mode="after")(_backfill_evidence)

    @field_validator("bullets", mode="before")
    @classmethod
    def _null_bullets(cls, value: Any) -> Any:
        """模型对「无要点」既可能给 []、也可能给 null；两者都归一为 []。

        只动列表形状的缺省，不碰元素校验（`:memory:` 去重、`min_length` 照旧）。
        """
        return [] if value is None else value


#: 提示词允许给 `null` 表示「这一维没写」的三个维度（r8）；键缺失与显式 null 同解。
_NULL_LIST_FIELDS = ("skills", "tech_stack", "projects")


class ProfileDraft(BaseModel):
    """模型直接产出的 5 维度草稿（无 id / 时间戳），落库前由 Profile 组装。

    `Profile` 继承本模型 ⇒ 一个 before-validator 同时覆盖「模型草稿 / 响应落地 / 存量读回」
    三条路径；`ProfilePatch` 不继承，其顶层 `None` 仍是「不改这一维」，两套语义不混。
    """

    model_config = ConfigDict(extra="ignore")

    skills: list[ProfileSkill]
    tech_stack: list[str]
    years_experience: float | None = None
    projects: list[ProfileProject]
    target_role: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _normalize_null_lists(cls, data: Any) -> Any:
        """提示词第 3 条允许整个维度给 null；键缺失与显式 null 一视同仁 → []。

        只动「列表形状的缺省」，不碰元素校验：`name` / `source_quote` 仍必填非空，
        因此「AI 编造内容」仍会在元素级 ValidationError 处被拦。
        """
        if not isinstance(data, dict):
            return data
        patch = {name: [] for name in _NULL_LIST_FIELDS if data.get(name) is None}
        return {**data, **patch} if patch else data


class Profile(ProfileDraft):
    id: str
    resume_id: str
    updated_at: str


class ResumeVersionSummary(BaseModel):
    """简历版本摘要（r60 版本对比）：上传的展示元信息 + 该版本最近一次测评成绩。

    `interview_avg` / `exam_total` 与历史页同源（`services.interview.history.score_of`），
    页面零换算；`judged_count` 是该版本下已完成测评的场数（含面试与笔试）。
    """

    resume_id: str
    file_name: str
    source_type: Literal["pdf", "docx", "txt", "image"] = "pdf"
    chars: int
    sections: int
    created_at: str
    has_profile: bool = Field(default=False, description="该版本是否已生成过画像")
    interview_avg: float | None = Field(default=None, description="最近一场已完成面试的均分 /10")
    exam_total: float | None = Field(default=None, description="最近一场已完成笔试的卷面总分 /100")
    judged_count: int = Field(default=0, description="该版本下已完成的测评场数")


class ResumeVersionDetail(ResumeVersionSummary):
    """单份简历版本详情：摘要 + 画像（未生成画像时 `profile=None`）。"""

    profile: Profile | None = Field(default=None, description="该版本最近一次生成的画像")


class ProfilePatch(BaseModel):
    model_config = ConfigDict(extra="ignore")

    skills: list[ProfileSkill] | None = None
    tech_stack: list[str] | None = None
    years_experience: float | None = None
    projects: list[ProfileProject] | None = None
    target_role: str | None = None


class InterviewSettings(BaseModel):
    """本场面试的设定：r5 四项 + r44 方向聚焦 + r111 岗位缺口，落 runs.payload.settings。

    `direction` / `sub_direction` 空串 = 不限（老 payload 缺这两键时按空串补，四项解析口径不变）；
    `focus_gaps` 是本次 JD 对位带过来的最多 3 个缺口技能，只影响本场出题，永不写回画像。
    取值闭集由 `services.report.rules` 校验，不在本模块重复字面量。
    """

    target_role: str = Field(default="通用软件工程师", min_length=1)
    years_experience: ExperienceBand = "1-3年"
    market: InterviewMarket = "国内"
    company_size: CompanySize = "中型"
    direction: str = ""
    sub_direction: str = ""
    focus_gaps: list[str] = Field(default_factory=list, max_length=3)


class InterviewSettingsPatch(BaseModel):
    """开局请求里的设定补丁：四项 + 可选方向 + 岗位缺口，缺省由服务端补全。"""

    target_role: str | None = None
    years_experience: ExperienceBand | None = None
    market: InterviewMarket | None = None
    company_size: CompanySize | None = None
    #: 取值见 rules.DIRECTIONS / rules.SUBDIRECTIONS；空 = 不限。
    direction: str | None = None
    sub_direction: str | None = None
    #: 最多 3 项；服务端再逐条去空白 / 去重 / 截断，超限直接忽略而不是报错。
    focus_gaps: list[str] | None = Field(default=None, max_length=5)


class InterviewCreateRequest(BaseModel):
    """面试出题请求体。profile_id 必须走 body，裸函数签名会被 FastAPI 当 query。"""

    profile_id: str
    settings: InterviewSettingsPatch | None = None


class InterviewQuestion(BaseModel):
    id: str
    kind: QuestionKind
    prompt: str
    hint: str
    parent_id: str | None = Field(default=None, description="追问：父题 id；正题为 None")


class InterviewRun(BaseModel):
    """开局响应：只投放第 1 条发言（计划正文在 payload.plan，不随响应外泄）。"""

    run_id: str
    settings: InterviewSettings
    question: InterviewQuestion
    total: int


class InterviewSessionQuestion(BaseModel):
    """会话回溯用的单条发言（题目 + 该题的答案/分数/点评，未答为 None）。"""

    id: str
    kind: QuestionKind
    prompt: str
    hint: str
    parent_id: str | None = None
    answer: str | None = None
    score: float | None = Field(default=None, ge=0, le=10)
    comment: str | None = None


class InterviewSession(BaseModel):
    """GET /api/interviews/{run_id}：刷新/重进后的完整会话镜像。"""

    run_id: str
    status: str
    settings: InterviewSettings | None = None
    questions: list[InterviewSessionQuestion] = Field(default_factory=list)
    answered_count: int
    total: int
    current_id: str | None = None
    interview_avg: float | None = None


class InterviewSessionSummary(BaseModel):
    """GET /api/interviews：历史面试列表的一行（在途场次也列出，方便回去接着答）。"""

    run_id: str
    status: str
    created_at: str
    settings: InterviewSettings | None = None
    total: int
    answered_count: int
    interview_avg: float | None = None


class AnswerRequest(BaseModel):
    question_id: str
    answer: str


class ScoreResult(BaseModel):
    score: float = Field(ge=0, le=10)
    comment: str


class InterviewTurn(ScoreResult):
    """单轮响应：本轮评分 + 下一条发言（ScoreResult 超集，score/comment 原样保留）。"""

    next_question: InterviewQuestion | None = None
    run_status: str
    answered_count: int
    total: int
    interview_avg: float | None = None


class ExamOption(BaseModel):
    key: str
    text: str


class ExamCreateRequest(BaseModel):
    """笔试组卷请求体。

    全部筛选字段可选：不传时走默认阶梯（画像相关度 + 6 层兜底）。
    传入时在候选池先做硬过滤，再走阶梯；若所选方向/难度凑不出结构达标的卷，
    整轮仍以 400 出口（与 AC-8 一致）。
    """

    profile_id: str
    #: 指定方向（取值见 rules.DIRECTIONS），支持多选；None / 空列表 = 不过滤（按画像智能组卷）。
    direction: list[str] | None = None
    #: 指定二级方向（如 "python" / "react" / "动态规划"，取值见 rules.SUBDIRECTIONS[direction]）。
    #: 支持多选；None = 不过滤。不传一级方向时按子方向自动补归属方向（多选取并集）。
    sub_direction: list[str] | None = None
    #: 指定难度档（如 ["basic"] 或 ["basic", "intermediate"]）。None = 不过滤。
    difficulty: str | list[str] | None = None
    #: 目标题量。None = 默认 10–12。至少 10，低于会被结构闸门拒掉。
    question_count: int | None = None

    @field_validator("direction", "sub_direction", "difficulty", mode="before")
    @classmethod
    def _single_to_list(cls, value: Any) -> Any:
        """兼容旧的单值载荷：`"basic"` 归一成 `["basic"]`（多选是本轮唯一新形态）。"""
        return [value] if isinstance(value, str) else value


class ExamQuestion(BaseModel):
    id: str
    kind: ExamKind
    direction: str
    prompt: str
    options: list[ExamOption]
    #: 代码题（`kind == "code"`）的运行语言与初始模板；客观题 / 简答题恒为 `python` / `""`。
    runtime: Literal["python", "node"] = "python"
    code_template: str = ""
    #: 公开示例用例（只暴露第一条，供「运行示例」使用；其余用例仍只在服务端判分时使用）。
    sample_input_json: str = ""
    sample_expected_stdout: str = ""


class ExamRun(BaseModel):
    run_id: str
    questions: list[ExamQuestion]
    #: 本次**净过滤**掉的熟练题数 = `|熟练 ∩ 可用| − |熟练 ∩ 本卷|`（r6 AC-12）。
    #: 恒 `>= 0`；声明必填但给默认 0，旧客户端/旧 payload 不会因缺字段而炸；服务端恒显式赋值。
    filtered_count: int = 0
    #: r43：本卷里**已熟练但被兜底放回**的题数（= `|熟练 ∩ 本卷|`），用于「另有 N 道因保持卷面结构被重新纳入」。
    #: 旧客户端兼容默认 0；不从 payload 读（出卷响应专属字段）。
    reintroduced_count: int = 0
    #: r46：实际生效的子方向（闭集内取值）；未指定或闭集外脏参数时为空串（= 未聚焦）。
    sub_direction: str = ""
    #: r46：本卷中**不属于所选子方向**、因该子方向题量不足而补齐的题数（0 = 全部命中）。
    sub_direction_backfill: int = 0


class ExamAnswers(BaseModel):
    answers: dict[str, list[str] | str]


class ExamCodeCaseResult(BaseModel):
    """代码题单条用例的判分事实（考试结果复核用；不及格时才展示细节）。"""

    index: int
    ok: bool = False
    expected: str = ""
    actual: str = ""
    stderr: str = ""
    error: str = ""


class PerQuestionResult(BaseModel):
    question_id: str
    correct: bool | None
    your_answer: list[str] | str | None
    correct_answer: list[str] | str | None
    #: 代码题逐用例结果；客观题 / 简答题恒为空列表。
    cases: list[ExamCodeCaseResult] = Field(default_factory=list)


class ExamResult(BaseModel):
    total: float
    correct_count: int
    objective_total: int
    #: 代码题判分：`code_total` 为本卷代码题数（0 表示无代码题），`code_passed` 为全部用例通过的道数。
    code_total: int = 0
    code_passed: int = 0
    elapsed_s: float
    per_question: list[PerQuestionResult]


# --- r11 练习四端点契约（/api/practice/paper|answer|stats|wrong-book）--------
# 与 `frontend/src/api/types.ts` 逐字镜像（字段名 snake_case，零转换）：任一侧改名即
# `tests/test_r11_contract.py` 转红。判分/事件表复用笔试那一份（`question_attempts`）。


class PracticePaperRequest(BaseModel):
    """练习组卷请求体（`POST /api/practice/paper`，闭集越界由 FastAPI 统一映射 422）。

    筛选维度均为**多选**：数组里出现 `"all"`（或空数组）即「全部」；
    单选旧值（如 `"python"`）由服务层归一成单元素集合，行为与原来一致。
    """

    language: list[PracticeLanguageFilter] = Field(default_factory=lambda: ["all"])
    direction: list[PracticeDirectionFilter] = Field(default_factory=lambda: ["all"])
    difficulty: list[PracticeDifficultyFilter] = Field(default_factory=lambda: ["all"])
    essentiality: list[PracticeEssentialityFilter] = Field(default_factory=lambda: ["all"])
    scope: list[PracticeScope] = Field(default_factory=lambda: ["all"])
    limit: PracticeLimit = 10
    #: r50：二级方向聚焦（多选）；与 `direction` 冲突的子方向按笔试 r46 口径归一。
    sub_direction: list[PracticeSubDirectionFilter] = Field(default_factory=list)

    @field_validator(
        "language",
        "direction",
        "difficulty",
        "essentiality",
        "scope",
        "sub_direction",
        mode="before",
    )
    @classmethod
    def _single_to_list(cls, value: Any) -> Any:
        """兼容单选载荷：`"python"` 归一成 `["python"]`（多选是本轮唯一新形态）。"""
        return [value] if isinstance(value, str) else value


class PracticeQuestion(BaseModel):
    """练习题单里的一道题：**不含** `answer`（答案只在判分响应里回显）。"""

    id: str
    kind: ExamKind
    language: str
    direction: str
    difficulty: str
    essentiality: str
    prompt: str
    options: list[ExamOption]
    #: 代码题（`kind == "code"`）的运行语言与初始模板；客观题恒为 `python` / `""`。
    #: 测试用例不进题单（那是判分依据），只在 `/api/practice/code` 服务端使用；
    #: `sample_*` 是唯一公开的第一条示例，供前端「运行示例」。
    runtime: Literal["python", "node"] = "python"
    code_template: str = ""
    sample_input_json: str = ""
    sample_expected_stdout: str = ""


class PracticePaper(BaseModel):
    """练习题单（`POST /api/practice/paper`）：空结果也 200，靠 `notice` 说中文原因。"""

    session_id: str
    questions: list[PracticeQuestion]
    #: 全部筛选后的命中总数（不受 `limit` 截断），与 `/stats` 的 `hit` 同源同值。
    hit_count: int
    #: 空 / 截断 / 题库未就绪的中文提示（正常满额时为空串）。
    notice: str = ""
    #: r50：实际生效的二级方向（闭集内取值）；未聚焦或脏参数归一后为空串。
    sub_direction: str = ""
    #: r50：本份题单里**不属于所选二级方向**、因聚焦池题量不足而补齐的题数（0 = 全命中）。
    sub_direction_backfill: int = 0
    #: r52：本次被熟练度过滤跳过的题数（与笔试同一份 30 天 / 答对 2 次判定；0 = 未过滤）。
    filtered_count: int = 0


class PracticeAnswerRequest(BaseModel):
    """单题判定请求（`POST /api/practice/answer`）；`answer` 空由服务端 400 兜底。"""

    session_id: str
    question_id: str
    answer: list[str] | str | None = None


class PracticeAnswerResult(BaseModel):
    """单题判定结果：判分只走 `exam.grade_objective()`，这里只做数据搬运。"""

    question_id: str
    correct: bool
    correct_answer: list[str] | str | None = None
    #: 解析恒 `str`（库内为空时也返回空串，前端显示「本题暂无解析」降级文案）。
    explanation: str = ""


class PracticeCodeAnswerRequest(BaseModel):
    """代码题提交（`POST /api/practice/code`）：在 NexusFlow 沙箱里按题库用例判分。"""

    session_id: str
    question_id: str
    code: str = Field(min_length=1, max_length=20000)


class PracticeCodeCaseResult(BaseModel):
    """单条用例结果（与沙箱判分响应对齐；`expected` 只在失败时供前端解释）。"""

    index: int
    ok: bool = False
    actual: str = ""
    expected: str = ""
    stderr: str = ""
    error: str = ""


class PracticeCodeAnswerResult(BaseModel):
    """代码题判分结果：全部用例通过才算答对（不设部分分）。"""

    question_id: str
    correct: bool
    passed: int = 0
    total: int = 0
    score: int = 0
    cases: list[PracticeCodeCaseResult] = Field(default_factory=list)
    explanation: str = ""


class PracticeStats(BaseModel):
    """练习统计（`GET /api/practice/stats`）：`hit` 是当前筛选命中数。"""

    total: int
    practiced: int
    wrong_total: int
    hit: int


class CodeSubmissionItem(BaseModel):
    """一次代码提交（练习 / 笔试正式判分）；`code` 是用户当时提交的完整代码。"""

    id: str
    question_id: str
    run_id: str
    #: `practice` | `exam`
    source: str
    runtime: str
    code: str
    passed: int
    total: int
    correct: bool
    created_at: str
    #: 题面快照（左连 questions；题目下线时退化为空串）。
    prompt: str = ""
    direction: str = ""
    difficulty: str = ""
    kind: str = "code"


class CodeSubmissionList(BaseModel):
    """代码提交历史（按时间倒序分页）。"""

    items: list[CodeSubmissionItem] = Field(default_factory=list)
    total: int = 0


class PracticeWrongItem(BaseModel):
    """错题本一行：最近一次作答为错误的题。"""

    question_id: str
    prompt: str
    #: 题型（`single` / `multiple` / `judge`）：前端据此决定是否按多选展示。
    kind: str = ""
    #: 选项原文（只读回显）。
    options: list[ExamOption] = Field(default_factory=list)
    #: 正确选项键（`["A"]` / `["A","C"]`）：展开时高亮。
    correct_answer: list[str] | str | None = None
    #: 逐题解析；题库保证非空 ≥10 字，模型生成的题已过自检。
    explanation: str = ""
    language: str
    direction: str
    difficulty: str
    #: 代码题的运行语言与初始模板；客观题恒为 `python` / `""`（展开态据此渲染）。
    runtime: Literal["python", "node"] = "python"
    code_template: str = ""
    #: 最近一次答错时间（UTC ISO8601），前端格式化为 `MM-dd HH:mm`。
    last_wrong_at: str
    wrong_count: int


class PracticeWrongBook(BaseModel):
    """错题本（`GET /api/practice/wrong-book`）：空列表也是 200。"""

    items: list[PracticeWrongItem]
    total: int


class EvalModelStat(BaseModel):
    """r51 看板：单个模型的聚合行。"""

    total: int
    success_rate: float
    p95_ms: int


class EvalTrendPoint(BaseModel):
    """r51 看板：按 UTC 日期聚合的一天。"""

    day: str
    total: int
    success_rate: float


class EvalSummary(BaseModel):
    """r51 模型调用质量看板（GET /api/eval/summary）：按当前用户聚合，零 AI、零 Key 回传。"""

    window_days: int
    total: int
    success_rate: float
    p50_ms: int
    p95_ms: int
    by_kind: dict[str, int]
    by_model: dict[str, EvalModelStat]
    trend: list[EvalTrendPoint]
    notice: str = ""


class TokenUsageModelStat(BaseModel):
    """r156 token 看板：单个模型的用量与首包分位。"""

    calls: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    ttft_samples: int
    ttft_p50_ms: int
    ttft_p95_ms: int


class TokenUsageTrendPoint(BaseModel):
    """r156 token 看板：按 UTC 日期聚合的一天。"""

    day: str
    calls: int
    total_tokens: int
    ttft_samples: int
    ttft_p50_ms: int


class TokenUsageSummary(BaseModel):
    """r156 token 与 TTFT 看板（GET /api/eval/token-usage）。

    TTFT 只统计成功且 `first_ms >= 0` 的流式调用；token 总量覆盖窗口内所有调用。
    """

    window_days: int
    total_calls: int
    success_calls: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    avg_tokens_per_call: float
    ttft_samples: int
    ttft_p50_ms: int
    ttft_p95_ms: int
    ttft_p99_ms: int
    by_model: dict[str, TokenUsageModelStat]
    trend: list[TokenUsageTrendPoint]
    notice: str = ""


class QuestionSearchRequest(BaseModel):
    """r51 题目检索请求：方向 / 子方向是闭集外一律静默忽略的可选过滤。"""

    query: str = ""
    #: 方向多选：闭集外取值由路由静默丢弃，空列表 = 不过滤。
    direction: list[str] = Field(default_factory=list)
    sub_direction: str = ""
    #: 每页条数（沿用旧字段名，默认 5）。
    limit: int = 5
    #: 页码，从 1 起；`total` 是命中总数，前端据此算总页数。
    page: int = 1

    @field_validator("direction", mode="before")
    @classmethod
    def _single_to_list(cls, value: Any) -> Any:
        """兼容单选载荷：单个字符串归一成单元素列表（多选是本轮唯一新形态）。"""
        return [value] if isinstance(value, str) else value


class QuestionSearchItem(BaseModel):
    """题目检索命中行：**不含 answer**，与练习 / 笔试的答案口径一致。"""

    question_id: str
    prompt: str
    direction: str
    sub_direction: str = ""
    score: float = 0.0


class QuestionSearchResponse(BaseModel):
    """r51 题目检索结果：mode = fts5 | like（降级），notice 说明降级原因。"""

    items: list[QuestionSearchItem]
    total: int
    mode: str
    notice: str = ""


class LearnChapterProgress(BaseModel):
    """单个教程章节的已读状态（r61 上云：与前端 localStorage 结构逐字同构）。

    r151 听模式追加三列：`heard` 与 `seen` 并列（听过 ≠ 读过，不进阅读口径），
    `listen_section_id` + `listen_position_ms` 是断点（该章听到哪一节的哪个毫秒）。
    """

    seen: list[str] = Field(default_factory=list, description="已读小节 id（章节内唯一）")
    last_section_id: str | None = Field(default=None, description="该章读到的小节 id")
    updated_at: int = Field(default=0, description="毫秒时间戳，仅用于跨设备合并取新")
    heard: list[str] = Field(default_factory=list, description="已听完的小节 id（听模式，与 seen 并列）")
    listen_section_id: str | None = Field(default=None, description="听模式断点小节 id")
    listen_position_ms: int = Field(default=0, description="听模式断点位置（节内毫秒）；服务层夹到非负")


class LearnProgress(BaseModel):
    """整份阅读进度：`last_chapter_id` 是「继续学习」入口，`chapters` 按章节 id 索引。"""

    last_chapter_id: str | None = None
    chapters: dict[str, LearnChapterProgress] = Field(default_factory=dict)


class PlanStatePayload(BaseModel):
    """7 天计划打卡状态：`daily_minutes` 是时长偏好，`done` 只记「做完」。

    `started_on`（r95）是计划起始日：用户本机日历日 `YYYY-MM-DD`，空串＝还没开始计时。
    它让「Day N」与真实日期对上，从而能回答「今天该做哪天 / 落后几天 / 该顺延了」。
    """

    daily_minutes: Literal[15, 30, 60] = 30
    done: dict[str, bool] = Field(default_factory=dict, description="task_id → 是否已打卡")
    started_on: str = Field(default="", description="计划起始日 YYYY-MM-DD；空串＝未开始")


class PlanState(PlanStatePayload):
    """读回的计划状态：`updated_at` 空串表示该报告还没有任何打卡记录（前端据此决定是否回推本地）。"""

    report_id: str
    updated_at: str = ""


class Course(BaseModel):
    id: str
    title: str
    direction: str
    level: CourseLevel
    url: str | None = None
    why: str


class Shortfall(BaseModel):
    name: str
    severity: Severity
    evidence: str = Field(description="题目 id + 得分，如「Q3 · 4/10」")
    diagnosis: str
    actions: list[str]
    courses: list[Course]
    question_ref: str | None = Field(
        default=None,
        description="证据来源的原始题目 id（如 fe-q1 / iq-3），供报告页溯源",
    )


# --- 诊断报告三块补强（r7 AC-13：全部可选、带默认值，旧 payload 直接反序列化）--------
#
# 三块语义（**必须照此实现**，`None` 与 `[]` 在页面/`.md` 上是两套文案）：
# - `None`  = 旧报告，字段从未落库 → 「旧报告不含该区块，重新生成可补全」
# - `[]`    = 新报告但本块无内容 → 各块自己的中文空态（文案见 `services/coach_copy.py`）
# - 非空    = 正常渲染
# 前端**禁止** `?? []` 兜底（会把旧报告误报成「没有计分题」），三态判定集中在 `lib/coach.ts`。


class WeaknessSample(BaseModel):
    """薄弱分组里的单条证据：题目 id + 得分，与短板主轴同一口径。"""

    question_id: str
    score: float
    evidence: str = Field(description="如「Q3 · 4/10」，由 `markdown.format_score` 生成")


class WeaknessItem(BaseModel):
    """知识薄弱地图的一条：方向 × 难度 × 必备级别 的分组聚合结果（只投影、不重算）。"""

    key: str = Field(description="分组键 `方向|难度,|必备度,`，前端 React key 与 AI 合并键")
    point: str = Field(description="展示名，来自 `diagnosis._bucket_name`（与主轴同口径）")
    direction: str = Field(default="", description="组内题目的方向；无标签组为空串")
    #: r49 纯附加字段：组内题目出现最多的合法二级方向。不进分组 key、不改条数与排序，
    #: 缺省 "" 让旧报告反序列化零改动；前端学习计划据此优先选同子方向的教程章。
    sub_direction: str = Field(default="", description="组内题目众数二级方向；无标签组为空串")
    wrong: int = Field(description="低于 `rules.SEVERITY_MEDIUM_BELOW` 的题数")
    total: int
    rate: float = Field(description="错误率 = round(wrong/total, 3)，服务端算好")
    avg: float = Field(description="组内均分，round(...,1)")
    difficulty: list[str] = Field(default_factory=list, description="⊆ rules.DIFFICULTIES；无标签为 []")
    essentiality: list[str] = Field(default_factory=list, description="⊆ rules.ESSENTIALITIES；无标签为 []")
    samples: list[WeaknessSample] = Field(default_factory=list, description="1..3 条，按得分升序")
    summary: str = Field(description="一句话薄弱描述（模板文案，AI 可替换）")


class ResumePointer(BaseModel):
    """简历改进要点的一条：锚点是简历正文里的**逐字**切片，点跳 `/polish` 靠它定位。"""

    section: PolishSection
    location: str = Field(description="如「项目经历 · 第 12 行」，由服务端算出的 start 推出")
    anchor_text: str = Field(description="正文逐字切片（≤40 字），无改写、无归一化")
    issue: str = Field(description="一句话问题，≤60 字")
    focus_key: str = Field(description="定位键；当前语义即「与 anchor_text 逐字相等」")


class RoleModelRef(BaseModel):
    """命中的内置岗位能力模型（`model=None` 表示未命中，走降级文案）。"""

    level: str = Field(description="初级 / 中级 / 高级 / 专家")
    label: str = Field(description="如「前端工程师 · 中级」")
    direction: str | None = Field(
        default=None, description="岗位方向（如「前端」），与课程 / 题库的 direction 同一闭集"
    )


class RoleFitItem(BaseModel):
    """竞争力差距表的一行：要求 / 当前 / 差距全部可复算，AI 不参与数值。"""

    name: str
    required: int = Field(description="模型要求档位，1..4")
    user_level: int = Field(description="画像档位，0..4（规则见 `services/role_fit.py`）")
    gap: int = Field(description="max(0, required-user_level)")
    must: bool = Field(description="是否该级模型的必备技能（排序与缺失清单都用它）")


class RoleFit(BaseModel):
    """市场竞争力对标：目标岗位 + 来源 + 差距表 + 缺失必备 + 先补 1/2/3。"""

    target_role: str | None = None
    role_source: Literal["interview", "profile"] | None = Field(
        default=None, description="目标岗位来源优先级：本次面试设定 > 简历画像（AC-9）"
    )
    role_source_label: str | None = Field(default=None, description="「本次面试设定」/「简历画像」")
    model: RoleModelRef | None = Field(default=None, description="None ⇒ 无匹配模型（AC-10）")
    items: list[RoleFitItem] = Field(default_factory=list)
    missing_must: list[str] = Field(default_factory=list, description="gap>0 的必备技能（缺 ⇔ 未达标）")
    first_fix: list[str] = Field(default_factory=list, description="前 3 个 gap>0 的 name，顺序即优先级")
    conclusion: str | None = Field(default=None, description="一句话结论（AI 可替换）")
    notice: str | None = Field(default=None, description="降级原因文案（服务端定，前端只渲染）")


class ReportGenerateRequest(BaseModel):
    """报告生成请求体：run_ids 缺省时由服务端取最近面试 + 最近笔试各一次。"""

    run_ids: list[str] | None = None


class Report(BaseModel):
    id: str
    run_ids: list[str] = Field(default_factory=list, description="本报告引用的测评 run id")
    interview_avg: float | None = None
    exam_total: float | None = None
    shortfalls: list[Shortfall]
    generated_at: str
    interview_settings: InterviewSettings | None = Field(
        default=None, description="报告引用面试的设定；无面试或旧 run 时为 None"
    )
    # --- r7 三块补强（全部可选：旧报告 payload 里没有这些键，反序列化即 None）----------
    weakness_map: list[WeaknessItem] | None = Field(
        default=None, description="知识薄弱地图；None=旧报告，[]=本次无已计分题"
    )
    resume_pointers: list[ResumePointer] | None = Field(
        default=None, description="简历改进要点；None=旧报告，[]=无正文或 AI 降级（原因见 notice）"
    )
    resume_pointers_notice: str | None = Field(
        default=None, description="resume_pointers 为空时的中文原因；非空数组时为 None"
    )
    role_fit: RoleFit | None = Field(default=None, description="市场竞争力对标；None=旧报告")


class RunSummary(BaseModel):
    id: str
    kind: RunKind
    score: float | None = None
    shortfall_count: int | None = None
    created_at: str
    interview_settings: InterviewSettings | None = Field(
        default=None, description="面试 run 的设定；笔试与旧 run 为 None"
    )
    #: 分页后「上一同类」可能落在上一页，故对比上下文由**服务端**给出（前端零扫描）。
    prev_score: float | None = Field(default=None, description="上一条同类型记录的分数；无则 None")
    has_prev: bool = Field(default=False, description="是否存在上一条同类型记录（区分「暂无对比」与「未计分」）")


class HistoryList(BaseModel):
    """历史分页结果：`items` 是本页条目，`total` 是命中总数（与列表同一过滤口径）。"""

    items: list[RunSummary] = Field(default_factory=list)
    total: int = 0
    #: 面试 / 笔试各自的历史总数（页面筛选标签的统计口径，不受当前页与当前筛选影响）。
    interview_total: int = 0
    exam_total: int = 0


class ActivityDays(BaseModel):
    """r138 活跃日：按用户当前时区折算并去重的 `YYYY-MM-DD`，新→旧。

    `total` 是去重后总天数（`days` 可能被 `limit` 截断）；`tz_offset` 回显浏览器给的
    分钟偏移（UTC+8 = -480），便于前端复核口径。
    """

    days: list[str] = Field(default_factory=list)
    total: int = 0
    tz_offset: int = 0


# --- 成长时间线（r3 AC-1 / AC-2 / AC-5）---------------------------------------


class TimelineMetrics(BaseModel):
    """事件的指标快照：写入那一刻定格，重算报告不会让历史分数漂移（AC-2）。"""

    interview_avg: float | None = Field(default=None, description="与 history.score_of 同源")
    exam_total: float | None = Field(default=None, description="与 ExamResult.total 同源")
    shortfall_count: int | None = Field(default=None, description="len(build_shortfalls([run]))")
    skill_added: int = Field(default=0, description="resume 事件：新增能力项数")
    skill_removed: int = Field(default=0, description="resume 事件：转历史的能力项数")


class TimelineComparison(BaseModel):
    """与同类型上一条事件的对比：**服务端算好**，前端零减法（AC-5）。"""

    prev_event_id: str
    prev_occurred_at: str
    metric: str = Field(description="interview_avg 或 exam_total")
    prev_value: float
    current_value: float
    delta: float = Field(description="round(current - prev, 1)")
    repeated_shortfalls: list[str] = Field(
        default_factory=list, description="两次都在 = 复现/持续"
    )
    disappeared_shortfalls: list[str] = Field(
        default_factory=list, description="上次有、本次无"
    )


class TimelineEvent(BaseModel):
    id: str
    type: TimelineType
    ref_id: str
    occurred_at: str
    key_metrics: TimelineMetrics
    shortfall_names: list[str] = Field(default_factory=list)
    added_shortfalls: list[str] = Field(
        default_factory=list, description="本次有、上次无（无上次则 = 全部）"
    )
    removed_shortfalls: list[str] = Field(default_factory=list, description="上次有、本次无")
    summary: str = Field(description="中文一句话，由服务端组装")
    duplicate: bool = Field(
        default=False, description="同一份简历重复上传仍记事件（时间线不丢一次成长）"
    )
    comparison: TimelineComparison | None = None


# --- 画像合并（r3 AC-6）------------------------------------------------------


class ProfileMergeSummary(BaseModel):
    """一次合并的净变化：随响应一次性返回，不写进 `profiles.payload`。"""

    added: int = Field(default=0, description="新增能力项（技能）")
    historical: int = Field(default=0, description="本次转为历史的能力项")
    evidence_added: int = Field(default=0, description="证据净增条数")
    duplicate: bool = Field(default=False, description="与当前画像来源是同一份简历")


class ProfileWithMerge(Profile):
    """`POST /api/resumes/{id}/profile` 响应：画像 + 本次合并摘要（AC-6/7）。"""

    merge_summary: ProfileMergeSummary | None = None


class ResumeJobStarted(BaseModel):
    """`POST /api/resumes/images/async` 响应：识别任务已受理，凭 `job_id` 轮询（r42）。"""

    job_id: str
    status: str = "running"


class ResumeJobStatus(BaseModel):
    """`GET /api/resume-jobs/{job_id}` 响应：图片识别任务状态 + 终态 ResumeMeta（r42）。

    `completed` 时 `result` 是已入库简历的 `ResumeMeta`；`failed` 时 `error` 是可直接展示的中文原因。
    """

    job_id: str
    file_name: str
    image_count: int
    status: str
    error: str
    result: ResumeMeta | None = None
    created_at: str


class ProfileJobStarted(BaseModel):
    """`POST /api/resumes/{id}/profile/async` 响应：任务已受理，凭 `job_id` 轮询（r30）。"""

    job_id: str
    status: str = "running"


class ProfileJobStatus(BaseModel):
    """`GET /api/profile-jobs/{job_id}` 响应：任务状态 + 终态结果（r30）。

    `completed` 时 `result` 是完整 `ProfileWithMerge`（含一次性 `merge_summary`，
    后台完成也不丢「本次合并」摘要）；`failed` 时 `error` 是可直接展示的中文原因。
    """

    job_id: str
    document_id: str
    file_name: str
    chars: int
    sections: int
    status: str  # running | completed | failed
    error: str = ""
    result: ProfileWithMerge | None = None
    created_at: str


# --- 简历润色（r3 AC-8 ~ AC-13）----------------------------------------------


class PolishSuggestion(BaseModel):
    id: str
    section: PolishSection
    original_text: str = Field(description="与简历正文逐字相等（字节级）")
    suggested_text: str = Field(description="已过反幻觉校验；缺数值处含〈待补充〉")
    reason: str
    target_role: str | None = None
    flags: list[str] = Field(
        default_factory=list, description="numeric_added / proper_noun_added 等降级原因"
    )
    start: int = Field(default=0, description="原句在正文中的起始偏移（服务端算，前端切片预览用）")
    end: int = Field(default=0, description="原句结束偏移（半开区间，与 start 成对）")


class PolishUserFact(BaseModel):
    """镜试缺项补写（r131）：候选人亲口补充的事实。

    润色提示词会把它标注为「候选人补充」并允许织入建议——反幻觉门禁只拦
    AI 自行发明的内容；`text` 里逐字出现的数字 / 专名在校验时放行。
    """

    text: str = Field(min_length=2, max_length=500, description="补写的事实原文")
    section: PolishSection | None = Field(
        default=None, description="归属部分；空 = 交给模型按内容自判"
    )


class PolishRequest(BaseModel):
    target_role: str | None = Field(
        default=None, description="临时目标岗位：只用于本次调用，不写库（AC-12）"
    )
    user_facts: list[PolishUserFact] = Field(
        default_factory=list,
        max_length=6,
        description="候选人亲口补充的事实（r131 镜试缺项回灌）；空 = 纯润色，行为不变",
    )


class PolishSaveVersionRequest(BaseModel):
    """修文成稿存为简历新版本（r131）：成稿 markdown 原样入库为新 `documents` 行。"""

    markdown: str = Field(min_length=50, max_length=100_000, description="`/polish/full` 返回的成稿")
    file_name: str | None = Field(
        default=None, min_length=1, max_length=120, description="自定义版本名；空 = 服务端按时间生成"
    )


class PolishSaveVersionResponse(BaseModel):
    resume_id: str = Field(description="新版本 id（documents.id），可直接触发画像异步任务")
    chars: int
    sections: int = Field(default=1, description="成稿为整篇 markdown，固定 1")


class PolishResponse(BaseModel):
    polish_id: str = Field(description="本次建议集的一次性句柄，供 `/polish/full` 复用同一次结果")
    resume_id: str
    target_role: str | None = None
    resume_text: str = Field(
        description=(
            "简历正文，与 `documents.text` 逐字相等（字节级）；「原版」Tab 的唯一真源"
            "（成稿只取 `/polish/full` 的 markdown，本字段不参与拼装）"
        )
    )
    file_name: str = Field(
        default="", description="来源文件名（`documents.file_name`），导出命名用；存量数据可能为空串"
    )
    suggestions: list[PolishSuggestion]
    dropped_count: int = Field(default=0, description="未通过事实校验被整条剔除的条数")
    insufficient_reason: str | None = Field(default=None, description="条目不足时的中文说明")


class PolishFullRequest(BaseModel):
    polish_id: str | None = None
    target_role: str | None = None
    suggestion_ids: list[str] | None = Field(default=None, description="None = 全部采纳")


class PolishFullResponse(BaseModel):
    id: str
    markdown: str = Field(description="成稿唯一真源：导出/复制只取这份文本，前端零变换")
    dropped_count: int = 0
    regenerated: bool = Field(default=False, description="True = 缓存失效后重跑了一套建议")


class ErrorBody(BaseModel):
    code: str
    message: str
    retryable: bool


# --- r23 登录 / 用户 / 自带 AI Key --------------------------------------------

#: 用户 Key 的来源模式：`own` = 自己填 Key；`shared` = 管理员同意的内置 Key。
KeyMode = Literal["own", "shared"]
#: 当前用户可用的 AI 能力：`full` 全开 / `light` 仅轻量 / `none` 不可用。
AiCapability = Literal["full", "light", "none"]


class LoginRequest(BaseModel):
    email: str
    password: str = Field(min_length=1)


class MeResponse(BaseModel):
    """当前用户 + AI 状态；`ai_masked_key` 只含后 4 位，绝不含明文。"""

    id: str
    email: str
    display_name: str
    role: str
    #: 当前统一身份令牌中的有效权限；入口显隐只认这里，不读迁移期本地角色。
    permissions: list[str] = Field(default_factory=list)
    is_admin: bool = False
    key_mode: KeyMode
    ai_capability: AiCapability
    ai_base_url: str = ""
    ai_model: str = ""
    ai_json_mode: str = "json_object"
    ai_masked_key: str = ""
    ai_updated_at: str = ""
    #: 内置 Key 今日已用 / 每日上限；非 `shared` 恒 0（上限 0 表示不限次数）。
    ai_quota_used: int = 0
    ai_quota_limit: int = 0
    #: 融合部署：模型配置 / Key / 用量由 NexusFlow 平台统一提供，设置页据此隐藏本地 AI 表单。
    nexusflow_enabled: bool = False


class AiSettingsRequest(BaseModel):
    """保存自带 Key：`api_key` 缺省（空）表示「沿用已保存的 Key」。"""

    base_url: str
    model: str
    api_key: str = ""
    json_mode: JsonMode = "json_object"


class AiTestRequest(BaseModel):
    """测试连接：字段全可选，缺省用已保存的配置。"""

    base_url: str = ""
    model: str = ""
    api_key: str = ""
    json_mode: JsonMode = "json_object"


class AiTestResult(BaseModel):
    ok: bool
    message: str


class PasswordChangeRequest(BaseModel):
    old_password: str = Field(min_length=1)
    new_password: str = Field(min_length=1)


# --- r65 AI 学习教练（检索增强 + 引用白名单） ---------------------------------
#
# 材料由前端组装（教程正文只在 `frontend/src/lib/tutorials.ts`，后端没有语料），
# 因此这里同时是「上传上下文」与「引用白名单」的契约：`href` 必须逐字出现，
# 模型给的 href 命中不了允许集合 → 该条建议直接丢弃并计入 `dropped_citations`。


class CoachMaterial(BaseModel):
    """一条站内材料：`href` 是后续引用校验的唯一凭据。"""

    title: str = ""
    href: str = ""
    direction: str = ""
    sub_direction: str = ""
    level: str = ""
    detail: str = ""


class CoachAdviceRequest(BaseModel):
    materials: list[CoachMaterial] = Field(default_factory=list)
    focus: str = Field(default="", description="本次聚焦的方向 / 岗位，空串表示由模型自行收窄")
    goal: str = Field(default="", description="用户本次想解决的问题，空串表示按薄弱方向默认目标")


class CoachAction(BaseModel):
    """一条可执行动作：`href` 已通过白名单校验，前端可直接跳转。"""

    label: str
    href: str
    why: str = ""
    minutes: int = 30


class CoachBlock(BaseModel):
    title: str
    reason: str = ""
    actions: list[CoachAction] = Field(default_factory=list)


class CoachAdvice(BaseModel):
    summary: str = ""
    blocks: list[CoachBlock] = Field(default_factory=list)
    #: 通过清洗后真正交给模型的材料条数（0 表示未调用模型）。
    materials_used: int = 0
    #: 因 href 不在白名单被丢弃的动作条数（幻觉引用计数器）。
    dropped_citations: int = 0
    #: 空材料 / 全部引用不可核对时的中文说明；正常出建议时为空串。
    notice: str = ""


# --- r67 技术雷达（先锋 / 国子监） --------------------------------------------
#
# 技术清单 / 快照 / 评估是全局知识；只有生成任务 `radar_jobs` 按账号隔离。
# `tech_slug` 形如 `github:owner/repo`，含 `/` 与 `:`，故**一律走 body 传参**，
# 不做路径参数端点（生成入口 `POST /api/radar/generate`）。


class RadarSourceStatus(BaseModel):
    """单个采集源的本轮结果：`ok` / `degraded` / `offline`（形状同 `sources.fetch_all`）。"""

    source_key: str
    status: str = "ok"
    items: int = 0
    latency_ms: int = 0
    message: str = ""


class RadarRunRequest(BaseModel):
    """指定本轮采集范围：`direction` 走站内方向闭集，`repo` 接受 GitHub 链接或 `owner/repo`。

    两者都留空时就是原有的全源默认轮次；都填时以仓库为准（只采该仓库）。
    """

    direction: str = ""
    repo: str = ""


class RadarRunSummary(BaseModel):
    """一轮采集的结果摘要（`/runs/latest` 也返回它）。"""

    run_id: int = 0
    trigger: str = ""
    started_at: str = ""
    finished_at: str = ""
    degraded: bool = False
    techs_seen: int = 0
    sources: list[RadarSourceStatus] = Field(default_factory=list)
    notice: str = ""


class RadarTechItem(BaseModel):
    """先锋页一条技术：最新评估 + 最新快照 + 当前账号在该技术上的任务。"""

    tech_slug: str
    name: str
    direction: str
    sub_direction: str = ""
    source_key: str = ""
    url: str = ""
    summary: str = ""
    #: 中文摘要：采集时用 light 模型翻译并落库；空串表示尚未翻译（界面回退显示英文原文）。
    summary_zh: str = ""
    verdict: str = "skip"
    verdict_label: str = ""
    relevance: int = 1
    adoption: int = 1
    maturity: int = 1
    effort: int = 1
    reasons: list[str] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)
    rule_based: bool = False
    assessed_at: str = ""
    stars: int = 0
    star_delta_7d: int = 0
    suspect: bool = False
    job_id: str = ""


class RadarTechList(BaseModel):
    items: list[RadarTechItem] = Field(default_factory=list)
    total: int = 0
    #: 各结论的条目数（**不受结论筛选影响**，只受方向筛选影响）：给筛选 chip 与摘要行用。
    #: 键固定为 `rules.VERDICTS` 四档，缺档补 0，前端不必判空。
    counts: dict[str, int] = Field(default_factory=dict)
    #: 本轮采集的概括说明（离线 / 降级 / 丢弃引用等），空串表示无特别情况。
    notice: str = ""


class RadarTrendPoint(BaseModel):
    """一个快照点：时间 + star 数（时间正序）。"""

    taken_at: str
    stars: int


class RadarTrendList(BaseModel):
    """star 快照序列（r146）：`tech_slug → 时间正序的点列`；没快照的 slug 不出现。"""

    trends: dict[str, list[RadarTrendPoint]] = Field(default_factory=dict)


class RadarWeeklyDirection(BaseModel):
    """近 7 天新增条目的方向分布（Top 5）。"""

    direction: str
    count: int


class RadarWeekly(BaseModel):
    """先锋周报卡（r146）：滚动 7 天窗口，不是自然周——跨周聚合对单人仓库更稳。"""

    new_techs: int = 0
    prev_new_techs: int = 0
    rounds: int = 0
    directions: list[RadarWeeklyDirection] = Field(default_factory=list)


class RadarWatchlistState(BaseModel):
    """当前账号的学习清单（r146）：tech_slug 列表，按收藏时间倒序。"""

    slugs: list[str] = Field(default_factory=list)


class RadarWatchlistMutation(BaseModel):
    """收藏 / 取消收藏的回执：幂等操作如实报告有没有发生变更。"""

    added: bool = False
    removed: bool = False


class RadarWatchlistRequest(BaseModel):
    tech_slug: str


class RadarTranslateRequest(BaseModel):
    """按需补翻英文摘要：一次最多翻多少条（默认 20，上限 50）。"""

    limit: int = Field(default=20, ge=1, le=50)


class RadarTranslateResult(BaseModel):
    """补翻结果：实际翻成几条 + 还剩多少条待翻（剩余 > 0 时界面可再点一次）。"""

    translated: int = 0
    remaining: int = 0
    notice: str = ""


class RadarManualRequest(BaseModel):
    """手工录入一条技术线索：GitHub 仓库链接会补一次公开元数据，其余直接进清单。"""

    name: str = Field(min_length=1)
    url: str = ""
    summary: str = ""
    direction: str = ""
    sub_direction: str = ""


class RadarGenerateRequest(BaseModel):
    tech_slug: str = Field(min_length=1)


class RadarJobAccepted(BaseModel):
    """生成入口响应：`reused=True` 表示命中在途任务，未重复烧 token（AC-3）。"""

    job_id: str
    tech_slug: str
    status: str = "queued"
    reused: bool = False


class RadarChapterSection(BaseModel):
    id: str
    title: str
    body: str
    bullets: list[str] = Field(default_factory=list)


class RadarChapterDraft(BaseModel):
    """章节草稿：`id` 一律 `radar-` 前缀（不占用官方 40 章的 id 命名空间）。"""

    id: str
    title: str
    direction: str = ""
    sub_direction: str = ""
    level: str = "intermediate"
    summary: str = ""
    sections: list[RadarChapterSection] = Field(default_factory=list)


class RadarQuestionOption(BaseModel):
    key: str
    text: str


class RadarQuestionSample(BaseModel):
    id: str
    direction: str = ""
    sub_direction: str = ""
    kind: str
    difficulty: str
    essentiality: str = "advanced"
    prompt: str
    options: list[RadarQuestionOption] = Field(default_factory=list)
    answer: list[str] = Field(default_factory=list)
    language: str = ""
    explanation: str = ""


class RadarJobItem(BaseModel):
    """国子监一条任务：进度 + 草稿 + 自检丢弃计数。

    `status` ∈ `queued` / `running` / `succeeded` / `adopted` / `discarded` / `failed`；
    `adopted` 与 `discarded` 是互斥终态（AC-8）。
    """

    job_id: str
    tech_slug: str
    tech_name: str = ""
    status: str = "queued"
    stage: str = "chapter"
    progress: int = 0
    chapter: RadarChapterDraft | None = None
    questions: list[RadarQuestionSample] = Field(default_factory=list)
    discarded_count: int = 0
    #: 丢弃原因计数（`options` / `answer` / `prompt` / `explanation` / `duplicate`）。
    discarded_reasons: dict[str, int] = Field(default_factory=dict)
    error_message: str = ""
    trigger: str = "manual"
    created_at: str = ""
    updated_at: str = ""


class RadarJobList(BaseModel):
    items: list[RadarJobItem] = Field(default_factory=list)
    total: int = 0


# --- r77 太傅对话（只读站内档案的问答） ---------------------------------------
#
# 会话是**单线程**：一个账号一条对话流，不建 session 表（PRD 明确不做多线程）。
# `citations` 只会是服务端白名单校验后的站内路由，前端可直接渲染为链接。


class TaifuDetailRef(BaseModel):
    """r82：本轮**真的读到了**哪一条明细（界面据此显示「已读取：…」）。

    `None`（不是空对象）= 没传焦点、焦点越界、或该条数据不存在 —— 三种情况界面一律不提示，
    因为对用户来说它们是同一件事：这次没有额外读料。
    """

    kind: str = ""
    label: str = ""
    href: str = ""


class TaifuCitation(BaseModel):
    """一条可核对的站内出处：`href` 必然来自档案摘要里真实存在的段。"""

    label: str = ""
    href: str


class TaifuFocus(BaseModel):
    """r82 页面带来的焦点：用户「点了哪一条」，服务端据此再取一次料。

    `kind` 故意是 `str` 而不是 `Literal`：非法值必须**等同于没传**（AC-1），
    走原有摘要问答而不是 422 把用户挡在门外。闭集校验在 `policy.sanitize_focus()`，
    与 `sanitize_page()` 同一手法。三个字段按 kind 各用其一，其余忽略。
    """

    kind: str = Field(default="", description="weakness | attempt | resume；其余一律忽略")
    index: int = Field(default=0, description="weakness：报告里第 N 组（1 起）")
    question_id: str = Field(default="", description="attempt：题目 id")
    anchor: str = Field(default="", description="resume：简历正文里的逐字原句")


class TaifuMessage(BaseModel):
    id: str
    role: Literal["user", "assistant"]
    content: str
    citations: list[TaifuCitation] = Field(default_factory=list)
    created_at: str


class TaifuThread(BaseModel):
    messages: list[TaifuMessage] = Field(default_factory=list)


class TaifuChatRequest(BaseModel):
    #: 不设 `max_length`：超长问句按 PRD AC-4 **截断后回答**（`policy.sanitize_question` 取前 200 字），
    #: 而不是 422 把用户挡在门外 —— 粘贴一大段背景再提问是真实用法。
    question: str = Field(default="", description="用户这一轮的问题")
    #: 当前页面的 pathname（前端原样传）：服务端按闭集白名单归一，只用于消解指代，
    #: 不进引用白名单，也不会被当作「依据」。
    page: str = Field(default="", description="当前页面路径，如 /report")
    #: r82：页面带来的焦点（哪一条）。缺省 / 非法一律按「没传」处理，行为与 r81 完全一致。
    focus: TaifuFocus | None = Field(default=None, description="从页面点过来的那一条")


class TaifuReply(BaseModel):
    reply: str = ""
    citations: list[TaifuCitation] = Field(default_factory=list)
    #: 本次真正读到的档案段数（0 表示没有可用记录、未调用模型）。
    materials_used: int = 0
    #: 模型给出但不在白名单、被丢弃的引用条数（幻觉计数器）。
    dropped_citations: int = 0
    #: 本轮提示词是否带了线程摘要（r80）：可观测标记，界面不展示。
    summary_used: bool = False
    #: 本轮提示词带了几条长期记忆（r81）。
    memories_used: int = 0
    #: 本轮新记住几条（r81）：界面据此提示「已记住 N 条，可在记忆里查看或删除」。
    memories_added: int = 0
    #: r82：本轮读到的明细（没读到为 `None`）。
    detail: TaifuDetailRef | None = None
    #: 空档案 / 空回答 / 空问句时的中文说明；正常回答时为空串。
    notice: str = ""
    created_at: str = ""


class TaifuMemoryItem(BaseModel):
    """一条长期记忆：用户口头说过、档案里没有的稳定事实或偏好（≤80 字）。"""

    id: str
    content: str
    created_at: str


class TaifuMemories(BaseModel):
    items: list[TaifuMemoryItem] = Field(default_factory=list)


class TaifuMemoryResult(BaseModel):
    """删除长期记忆的结果：`deleted` 为 0 表示 id 不存在或不属于本账号。"""

    deleted: int = 0


class TaifuClearResult(BaseModel):
    deleted: int = 0


# --- r100 RAG 检索域（embedding 索引 + 混合检索 + 有引用的生成 + 自动评审）--------

#: 检索模式闭集：单一出处是 `services/retrieval/hybrid.py:RAG_SEARCH_MODES`。
RagSearchMode = Literal["keyword", "semantic", "hybrid"]

#: chunk 来源闭集：`question` = 题库（服务端自有语料），`tutorial` = 教程小节
#: （正文在前端 `content/tutorials/`，经 /api/rag/ingest 整份推送）。
RagChunkKind = Literal["question", "tutorial"]


class RagStatus(BaseModel):
    """RAG 索引快照：embedder / 引擎形态 / chunk 计数 / 是否需要重建。

    r140：`vector_mode` / `vector_engine` / `vector_notice` 是派生索引（faiss 文件 /
    Milvus collection）的独立健康口径。旧的 `built` 只看 `rag_state` 或 chunk 计数，
    faiss 文件缺失时仍会报「已构建」，与检索页 notice 自相矛盾——这三个字段让前端能
    如实展示「元数据齐了、派生索引没跟上」。
    """

    built: bool
    embedder: str = ""
    dim: int = 0
    engine: str = ""
    chunk_count: int = 0
    question_chunks: int = 0
    tutorial_chunks: int = 0
    built_at: str = ""
    stale: bool = False
    embedder_kind: str = ""
    notice: str = ""
    vector_mode: str = ""
    vector_engine: str = ""
    vector_notice: str = ""


class RagRebuildResult(RagStatus):
    """重建 / 摄取的结果：在状态快照上多带本次写入条数。"""

    written: int = 0


class RagIngestBlock(BaseModel):
    """教程里的一个结构化 block（r103）：后端按 kind 选切分器，前端只传结构不切分。

    与 `frontend/src/lib/tutorialTypes.ts` 的 `TutorialBlock` 一一对应；
    所有字段可选，按 kind 取用（text/note 用 text，list 用 items，table 用 headers+rows，
    code 用 code+caption）——用一个扁平模型而不是五个子类，避免前端多一层判别。
    """

    kind: Literal["text", "list", "table", "note", "code"]
    text: str = Field(default="", max_length=4000)
    title: str = Field(default="", max_length=200)
    items: list[str] = Field(default_factory=list, max_length=60)
    headers: list[str] = Field(default_factory=list, max_length=12)
    rows: list[list[str]] = Field(default_factory=list, max_length=200)
    code: str = Field(default="", max_length=6000)
    caption: str = Field(default="", max_length=200)


class RagIngestItem(BaseModel):
    """一条教程小节：`chapter_id` + `section_id` 是幂等锚点，`content` 为小节正文。

    r103：可选 `blocks`（结构化 block）——给了就按 block 类型切分子片（代码按行、
    表格带表头、正文按句子），不给则退回「整段一个 chunk」的旧口径（向后兼容）。
    """

    chapter_id: str = Field(min_length=1, max_length=64)
    section_id: str = Field(default="", max_length=64)
    title: str = Field(default="", max_length=200)
    content: str = Field(min_length=1, max_length=8000)
    blocks: list[RagIngestBlock] = Field(default_factory=list, max_length=60)


class RagIngestRequest(BaseModel):
    """整份推送：教程语料只在前端，这里收到的必须是全量（整份替换语义）。"""

    items: list[RagIngestItem] = Field(min_length=1, max_length=2000)


class RagChunkItem(BaseModel):
    """检索命中行：`snippet` 是正文前 160 字符。

    `score` 是**本次结果真实排序依据的分数**，量纲随模式与精排状态：
    keyword 恒 1.0 / semantic 余弦 / hybrid RRF 分；精排生效时为精排相关性分（0~1）。
    不同模式之间不可互比，只用于同一次结果内解释排序。
    """

    chunk_id: str
    kind: RagChunkKind
    ref_id: str
    section_id: str = ""
    title: str = ""
    content: str = ""
    snippet: str = ""
    score: float = 0.0


class RagSearchRequest(BaseModel):
    query: str = Field(default="", max_length=200)
    mode: RagSearchMode = "hybrid"
    limit: int = Field(default=5, ge=1, le=20)
    #: kind 过滤（闭集外取值静默丢弃，空列表 = 不过滤）。
    kinds: list[RagChunkKind] = Field(default_factory=list)


class RagSearchResponse(BaseModel):
    """`engine` 如实报告检索引擎：`pgvector`（索引内余弦）/ `python-cosine`
    （无扩展降级）/ `sql-ilike`（关键词腿）。`reranked`（r119）：本次结果
    是否经过了交叉编码器精排（未配置 `AI_RERANK_BASE_URL` 或精排失败时为 False）。"""

    items: list[RagChunkItem] = Field(default_factory=list)
    total: int = 0
    mode: str
    engine: str = ""
    reranked: bool = False
    notice: str = ""
    #: 融合模式下后厂的检索 trace；反馈回写 `/v1/feedback` 时作为幂等键。
    trace_id: str = ""


class RagAnswerDraft(BaseModel):
    """生成草稿（模型输出契约）：citations 引用白名单由服务层校验后回填 chunk_id。"""

    answer: str = Field(min_length=1, max_length=4000)
    citations: list[str] = Field(default_factory=list, max_length=10)
    dropped_citations: int = 0


class RagAnswerRequest(BaseModel):
    query: str = Field(min_length=1, max_length=200)
    mode: RagSearchMode = "hybrid"
    top_k: int = Field(default=5, ge=1, le=5)


class RagAnswerResponse(BaseModel):
    """检索增强生成结果：`citations` 只含白名单内的 chunk（越界引用被丢弃并计数）。"""

    answer: str
    citations: list[RagChunkItem] = Field(default_factory=list)
    retrieved_count: int = 0
    dropped_citations: int = 0
    mode: str = "hybrid"
    engine: str = ""
    #: 融合模式下的后厂生成 trace；反馈回写时作为幂等键。
    trace_id: str = ""
    notice: str = ""


class RagJudgeDraft(BaseModel):
    """LLM-as-judge 输出契约：忠实度（引用支撑）/ 相关性（切题与信息量），0-10。"""

    faithfulness: int = Field(ge=0, le=10)
    relevance: int = Field(ge=0, le=10)
    issues: list[str] = Field(default_factory=list, max_length=10)


class EvidenceSummary(BaseModel):
    """r100 工程证据中心：数据规模（按账号隔离的业务行数 + 共享题库）与 RAG 索引状态。

    只聚合**真实落库的行数**（零 AI、零 Key），不做任何模型质量评分；
    静态工程档案（架构数字 / 门禁清单）在前端 `content/engineeringArchive.ts` 单点维护。
    """

    data_scale: dict[str, int]
    tables: int
    rag: RagStatus


# --- r100 B4 教练 Agent 编排（规划 → 工具 → 反思 → 有引用结论）----------------------

class CoachPlanStep(BaseModel):
    """计划中的一步：工具名 + 中文理由 + 参数（键值都是短字符串）。"""

    tool: str = Field(max_length=40)
    reason: str = Field(default="", max_length=120)
    args: dict[str, str] = Field(default_factory=dict)


class CoachPlanDraft(BaseModel):
    """规划器输出契约：目标复述 + 不超过 3 步的计划（超出由服务层截断）。"""

    goal: str = Field(default="", max_length=200)
    steps: list[CoachPlanStep] = Field(default_factory=list, max_length=3)


class CoachReflectDraft(BaseModel):
    """反思器输出契约：材料是否足够 + 缺什么 + 需要补的执行步（最多 2 步）。"""

    sufficient: bool
    missing: list[str] = Field(default_factory=list, max_length=5)
    extra_steps: list[CoachPlanStep] = Field(default_factory=list, max_length=2)


class CoachBriefDraft(BaseModel):
    """结论契约：回答 + 引用（只认工具结果回填的 ref 令牌，如 t1 / q2 / w1）+ 行动项。"""

    answer: str = Field(min_length=1, max_length=4000)
    citations: list[str] = Field(default_factory=list, max_length=8)
    actions: list[str] = Field(default_factory=list, max_length=5)


class CoachCitation(BaseModel):
    """白名单内的引用：ref 令牌已解析成可点的标题与站内路径。"""

    ref: str
    title: str
    href: str
    kind: str


class CoachAgentRequest(BaseModel):
    """一次编排请求：问句必填，`goal` 是可选的目标岗位 / 时间约束（进规划器提示词）。"""

    question: str = Field(min_length=1, max_length=200)
    goal: str = Field(default="", max_length=120)


class CoachAgentRun(BaseModel):
    """一次编排的结果与审计轨迹：`steps` 逐节点记录（plan / tool / reflect / final）。"""

    id: str
    question: str
    goal: str = ""
    status: str = "completed"
    steps: list[dict[str, Any]] = Field(default_factory=list)
    answer: str = ""
    citations: list[CoachCitation] = Field(default_factory=list)
    dropped_citations: int = 0
    notice: str = ""
    created_at: str = ""


# --- r125 镜试（反向面试）：只评题与复盘，不进入 interview/exam 计分链路 ---------------


class MirrorEvidence(BaseModel):
    """一条已校验的简历证据：观点可归纳，quote 必须能在原简历中连续命中。"""

    claim: str = Field(min_length=1, max_length=240)
    quote: str = Field(min_length=1, max_length=360)


class MirrorSuggestion(BaseModel):
    """AI 推荐的一道自问；quote 没通过原文闸门时整条不推荐。"""

    question: str = Field(min_length=1, max_length=300)
    rationale: str = Field(min_length=1, max_length=240)
    quote: str = Field(min_length=1, max_length=360)


class MirrorSuggestionsRequest(BaseModel):
    resume_id: str = Field(min_length=1, max_length=100)
    count: int = Field(default=4, ge=2, le=6)


class MirrorSuggestions(BaseModel):
    resume_id: str
    items: list[MirrorSuggestion] = Field(default_factory=list)
    dropped_count: int = Field(default=0, ge=0)


class MirrorAskRequest(BaseModel):
    """一次自问复盘：question 为 None/空白时让模型依据简历出题。"""

    resume_id: str = Field(min_length=1, max_length=100)
    question: str | None = Field(default=None, max_length=1000)


class MirrorAssessment(BaseModel):
    """题目质量评价：这是面试设计建议，不是对候选人作答的分数。"""

    level: Literal["基础", "合格", "优秀"]
    strengths: list[str] = Field(default_factory=list, max_length=4)
    improvements: list[str] = Field(default_factory=list, max_length=4)


class MirrorCard(BaseModel):
    """一条完整复盘。缺失信息用问题表达，不能由 AI 代填项目、指标或职责。"""

    id: str
    resume_id: str
    file_name: str
    question: str
    answer: str
    rationale: list[str] = Field(default_factory=list)
    assessment: MirrorAssessment
    follow_ups: list[str] = Field(default_factory=list)
    evidence: list[MirrorEvidence] = Field(default_factory=list)
    missing_info: list[str] = Field(default_factory=list)
    #: 字段名用 `origin` 而非 `source`：r12 工程门禁钉住「`source` 只住在库里」，
    #: 契约里同名字段一律不让过，镜试沿用该纪律。
    origin: Literal["custom", "recommended"]
    dropped_evidence_count: int = Field(default=0, ge=0)
    answer_sanitized: bool = False
    created_at: str


class MirrorCardList(BaseModel):
    items: list[MirrorCard] = Field(default_factory=list)


#: r129 清空 / 移出类操作的统一回执：告诉前端实际删了几条（0 也如实返回）。
class ClearResult(BaseModel):
    deleted: int = 0


# --- r103 召回反馈（点赞 / 点踩）：用户参与召回质量提升 --------------------------

#: 反馈类型闭集：只有 赞 / 踩 两种态度（不引入 1-5 星，避免「中间态不作为」）。
RagFeedbackVerdict = Literal["up", "down"]

#: 反馈来源：检索页 / 带引用回答 / 教练 Agent 的引用（用于区分场景做归因）。
RagFeedbackSurface = Literal["search", "answer", "coach"]


class RagFeedbackRequest(BaseModel):
    """一条反馈：同一用户同一查询对同一 chunk 只保留最新一票（换票即覆盖）。"""

    query: str = Field(min_length=1, max_length=200)
    chunk_id: str = Field(min_length=1, max_length=200)
    verdict: RagFeedbackVerdict
    surface: RagFeedbackSurface = "search"
    #: 融合模式下后厂检索 / 生成返回的 trace；有值时同时回写 `/v1/feedback`。
    trace_id: str = Field(default="", max_length=200)


class RagFeedbackResult(BaseModel):
    """投票后的该 chunk 票数（全局聚合，便于界面显示「已有 N 人认为有用」）。"""

    chunk_id: str
    up: int = 0
    down: int = 0
    net: int = 0


class RagFeedbackTopItem(BaseModel):
    chunk_id: str
    title: str = ""
    #: 正文前缀：题目 chunk 的 title 是方向标签，只有 snippet 才看得出「踩的是哪道题」。
    snippet: str = ""
    kind: str = ""
    ups: int = 0
    downs: int = 0


class RagFeedbackSummary(BaseModel):
    """反馈看板：全站票数与「被踩最多」的 chunk（评测挖掘入口）。"""

    up: int = 0
    down: int = 0
    net: int = 0
    queries: int = 0
    top_downvoted: list[RagFeedbackTopItem] = Field(default_factory=list)


# --- r108 跃迁档案看板（服务端聚合，零 AI / 零新表 / 零重算）------------------------


class LeapRoleGap(BaseModel):
    """目标岗位差距块：直接复用最新报告的 `role_fit`，服务端不重算数值。"""

    role_fit: RoleFit | None = Field(
        default=None, description="最近一份报告的岗位差距；未生成报告时为 None"
    )
    notice: str | None = Field(
        default=None, description="无报告 / 无目标岗位时的中文指引（服务端单点产出）"
    )


class LeapEngineeringItem(BaseModel):
    """画像里的一条项目工程证据：只取真实存在的 bullets 与溯源条数。"""

    name: str
    role: str | None = None
    period: str | None = None
    bullets: list[str] = Field(default_factory=list)
    evidence_count: int = Field(default=0, description="source_quotes 条数（historical 项也如实展示）")
    status: str = "active"


class LeapEngineering(BaseModel):
    """项目工程证据块：项目逐条 + 落库规模事实 + RAG / 技术雷达状态。"""

    projects: list[LeapEngineeringItem] = Field(default_factory=list)
    data_scale: dict[str, int] = Field(default_factory=dict)
    tables: int = 0
    rag: RagStatus | None = None
    radar_techs_seen: int = 0
    radar_finished_at: str = ""
    notice: str | None = None


class LeapExpressionStructure(BaseModel):
    """面试表达的四要素文本自检（纯启发式，不构成评分或能力结论）。"""

    has_problem: bool = False
    has_solution: bool = False
    has_metric: bool = False
    has_pitfall: bool = False
    hit_count: int = 0
    hint: str = Field(default="", description="中文指引，明确「自检非评分」且不虚构")


class LeapExpressionItem(BaseModel):
    """一条已作答的面试表达：分数 / 点评直接取当场写入的值，读取侧零二次统计。"""

    run_id: str
    question_id: str
    prompt: str
    answer: str
    score: float | None = None
    comment: str | None = None
    structure: LeapExpressionStructure = Field(default_factory=LeapExpressionStructure)
    # r111：本场从 JD 带进来的缺口词及回答里的关键词命中；只是文本对照，不是掌握度结论。
    focus_gaps: list[str] = Field(default_factory=list)
    gap_hits: list[str] = Field(default_factory=list)
    gap_misses: list[str] = Field(default_factory=list)


class LeapExpression(BaseModel):
    """面试表达块：最近若干场面试里已作答的发言，最多 MAX_EXPRESSION_ITEMS 条。"""

    items: list[LeapExpressionItem] = Field(default_factory=list)
    notice: str | None = None


class LeapArchive(BaseModel):
    """跃迁档案：目标岗位差距 + 项目工程证据 + 面试表达，三块同源一次返回。"""

    role_gap: LeapRoleGap = Field(default_factory=LeapRoleGap)
    engineering: LeapEngineering = Field(default_factory=LeapEngineering)
    expression: LeapExpression = Field(default_factory=LeapExpression)
    generated_at: str = ""


class LeapDiagnosis(BaseModel):
    """跃迁诊断工作流的产出：`text` 为诊断正文；未配置时只给 `notice`，不报错。"""

    text: str = ""
    run_id: str = ""
    notice: str | None = None


# --- epic/blend 代码沙箱（刷题执行）-------------------------------------------


class SandboxRunRequest(BaseModel):
    """一次代码执行：运行语言 / 代码 / 沙箱内输入文件 / 超时。"""

    runtime: Literal["python", "node"] = "python"
    code: str = Field(min_length=1, max_length=20000)
    #: 写入沙箱内 `/tmp/input.json`（沙箱没有 stdin）；代码自行读这个文件。
    input_json: str = Field(default="", max_length=8000)
    timeout_s: int = Field(default=20, ge=1, le=60)


class SandboxRunResult(BaseModel):
    """沙箱执行结果：只回运行事实，不评分。"""

    success: bool = False
    stdout: str = ""
    stderr: str = ""
    output_json: str = ""
    sandbox_id: str = ""
    error: str = ""
    notice: str | None = None


class SandboxCase(BaseModel):
    """一条判分用例：程序读取 `/tmp/input.json`，标准输出与期望逐行比对。"""

    input_json: str = Field(default="", max_length=4000)
    expected_stdout: str = Field(default="", max_length=4000)


class SandboxJudgeRequest(BaseModel):
    """按用例判分：逐条在沙箱里运行同一份代码。"""

    runtime: Literal["python", "node"] = "python"
    code: str = Field(min_length=1, max_length=20000)
    cases: list[SandboxCase] = Field(min_length=1, max_length=8)
    #: 单条用例的超时；整轮是串行执行，最多 8 条。
    timeout_s: int = Field(default=10, ge=1, le=30)


class SandboxCaseResult(BaseModel):
    """单条用例结果：`actual` 是实际标准输出（已做行尾空白归一）。"""

    index: int
    ok: bool = False
    expected: str = ""
    actual: str = ""
    stderr: str = ""
    error: str = ""


class SandboxJudgeResult(BaseModel):
    """判分汇总：`score` 为通过率百分数（0–100），不做加权。"""

    passed: int = 0
    total: int = 0
    score: int = 0
    cases: list[SandboxCaseResult] = Field(default_factory=list)
    notice: str | None = None


# --- r110 JD 岗位对位（零 AI 关键词匹配 / 确定性证据清单）----------------------


class JdMatchRequest(BaseModel):
    """一次 JD 对位的输入：正文必填，目标岗位可显式覆盖自动识别。"""

    jd_text: str = Field(min_length=1, max_length=12000)
    target_role: str | None = Field(default=None, max_length=40)


class JdKbEvidenceItem(BaseModel):
    """NexusFlow 系统库命中的学习材料：教程可「点开即学」，题目可「专项练习」。"""

    chunk_id: str = ""
    kind: Literal["tutorial", "question"]
    ref_id: str = ""
    section_id: str = ""
    direction: str = ""
    title: str = ""
    snippet: str = ""
    score: float = 0.0


class JdKeywordItem(BaseModel):
    """JD 里检出的一个技术信号：命中短语 + JD 原句 + 画像里可复算的证据条数。"""

    name: str
    matched_alias: str
    source_quote: str
    user_level: int = Field(ge=0, le=4)
    evidence_count: int = 0
    evidence: list[str] = Field(default_factory=list)
    status: Literal["evidence", "mentioned", "missing"]
    role_required: bool = False
    #: 融合模式下按技术词从系统知识库召回的学习材料（未启用时为空）。
    kb_evidence: list[JdKbEvidenceItem] = Field(default_factory=list)


class JdGapItem(BaseModel):
    """一条缺口：要么 JD 提到但画像没证据，要么目标岗位模型要求但 JD 未直接写。"""

    name: str
    origin: Literal["jd", "role_model"]
    reason: str
    source_quote: str = ""


class JdInterviewPreset(BaseModel):
    """一键带进召对的配置：岗位 / 方向 / 子方向 + 最多 3 个缺口，其余设置在面试页决定。"""

    target_role: str
    direction: str = ""
    sub_direction: str = ""
    focus_gaps: list[str] = Field(default_factory=list, max_length=3)
    reason: str = ""


class JdMatchResult(BaseModel):
    """岗位对位结果：证据清单 + 缺口 + 可直接用于面试页的预设，不产出百分比分数。"""

    target_role: str | None = None
    role_fit: RoleFit | None = None
    keywords: list[JdKeywordItem] = Field(default_factory=list)
    gaps: list[JdGapItem] = Field(default_factory=list)
    preset: JdInterviewPreset | None = None
    notice: str | None = None
    source_chars: int = 0
    matched_count: int = 0
    missing_count: int = 0
    generated_at: str = ""
