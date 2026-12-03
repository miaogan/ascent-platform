"""零网络测试基座：共享 PostgreSQL 测试库 + FakeAI 替身（TECHNICAL §6.1）。

约定：
- `_prepare_database`（会话级）建库建表，`tmp_db`（用例级）`TRUNCATE` 清数据；
  用例之间互不污染，且不需要每例重建 27 张表。
- 测试库 DSN 由 `TEST_DATABASE_URL` 控制，默认指向本地 compose 的 PG 实例；
  SQLite 降级副本落在会话级临时目录，不接触开发数据；每例前后恢复活动后端和
  运行状态，故障场景另用不存在的副本文件验证拒绝空库接管。
- 所有 AI 调用走 `FakeAI`（服务层 `client=` 注入）或 `patch_ai`（类级补丁，覆盖
  「路由层不注入 client」的真实链路），因此整轮测试**不产生任何外网请求**。
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.core import db, redis_cache, repository
from app.core.auth import COOKIE_NAME, hash_password, new_session_token, session_expiry
from app.core.config import get_settings
from app.core.db import activate_postgresql, close_pool, connection, init_db, reset_runtime
from app.main import app
from app.schemas import Evidence, Profile, ProfileProject, ProfileSkill, SkillStatus
from app.services import rate_limit
from app.services.ai import user_ai
from app.services.ai.ai import AIClient, reset_ai_pool

SEED_PATH = Path(__file__).resolve().parent.parent / "app" / "seed" / "questions.json"

#: 测试库 DSN：优先 `TEST_DATABASE_URL`；否则按端口自动选择：
#:   5433 = 单机 compose 的 postgres；15432 = 融合部署 NexusFlow 的 postgres。
#: 两个端口都不可达时落回 5433，由 `_ensure_database_exists` 给出可操作错误。
def _default_test_dsn() -> str:
    explicit = os.environ.get("TEST_DATABASE_URL")
    if explicit:
        return explicit
    candidates = (
        "postgresql://postgres:postgres@127.0.0.1:5433/sc_test",
        "postgresql://nexusflow:nexusflow@127.0.0.1:15432/sc_test",
    )
    for dsn in candidates:
        parsed = urlparse(dsn)
        try:
            with socket.create_connection((parsed.hostname or "127.0.0.1", parsed.port or 5432), timeout=0.5):
                return dsn
        except OSError:
            continue
    return candidates[0]


TEST_DSN = _default_test_dsn()

#: 与主测试库同实例的空库：只有 schema、没有任何表，供「未初始化」路径用例使用。
EMPTY_DSN = TEST_DSN.rsplit("/", 1)[0] + "/sc_test_empty"

#: 存量升级专用库：用例要按旧版 DDL 重建表，不能动主测试库的结构。
LEGACY_DSN = TEST_DSN.rsplit("/", 1)[0] + "/sc_test_legacy"

#: 种子数据专用库：题库导入 1164 行是整个测试套里最贵的单步，按模块共用一次。
SEED_DSN = TEST_DSN.rsplit("/", 1)[0] + "/sc_test_seed"

#: 供画像 / 报告用例共用的简历正文：每一段都可被 `source_quote` 原样命中。
RESUME_TEXT = (
    "教育经历\n2019-2023 计算机科学与技术 本科\n"
    "工作经历\n2023-2026 前端开发工程师，负责组件库与构建提速\n"
    "项目经历\n数据看板项目：主导表格虚拟滚动与缓存策略\n"
    "技能\nReact TypeScript Python SQLite"
)

#: 第二份**差异化**简历（r3 增量合并用）：保留 React（小写变体，考归一判同），
#: 去掉 SQLite（考「消失项转历史」），新增 Go / Kubernetes（考「新增项」）。
SECOND_RESUME_TEXT = """
教育经历
2019-2023 计算机科学与技术 本科
工作经历
2023-2026 前端开发工程师，负责组件库与构建提速
项目经历
数据看板项目：主导表格虚拟滚动与缓存策略
服务端项目：用 Go 实现导出服务
技能
react TypeScript Python Go Kubernetes
""".strip()

#: 与 `SECOND_RESUME_TEXT` 逐条对应、可逐字溯源的画像草稿（第二次上传用）。
SECOND_DRAFT_PAYLOAD: dict[str, Any] = {
    "skills": [
        {"name": "React", "source_quote": "react TypeScript Python Go Kubernetes"},
        {"name": "Go", "source_quote": "react TypeScript Python Go Kubernetes"},
        {"name": "Kubernetes", "source_quote": "react TypeScript Python Go Kubernetes"},
    ],
    "tech_stack": ["React", "TypeScript", "Go", "Kubernetes"],
    "years_experience": 3.5,
    "projects": [
        {
            "name": "数据看板",
            "role": "前端主力",
            "period": "2025-2026",
            "bullets": ["表格虚拟滚动", "查询结果缓存"],
            "source_quote": "数据看板项目：主导表格虚拟滚动与缓存策略",
        },
        {
            "name": "导出服务",
            "role": "服务端开发",
            "period": "2026",
            "bullets": ["批量导出"],
            "source_quote": "服务端项目：用 Go 实现导出服务",
        },
    ],
    "target_role": "后端开发工程师",
}

#: 与 `RESUME_TEXT` 逐条对应的画像草稿（模型原始产出的 5 维度）。
DRAFT_PAYLOAD: dict[str, Any] = {
    "skills": [
        {"name": "React", "source_quote": "React TypeScript Python SQLite"},
        {"name": "TypeScript", "source_quote": "React TypeScript Python SQLite"},
    ],
    "tech_stack": ["React", "TypeScript", "Python", "SQLite"],
    "years_experience": 3.0,
    "projects": [
        {
            "name": "数据看板",
            "role": "前端主力",
            "period": "2025-2026",
            "bullets": ["表格虚拟滚动", "查询结果缓存"],
            "source_quote": "数据看板项目：主导表格虚拟滚动与缓存策略",
        }
    ],
    "target_role": "前端开发工程师",
}

Responder = Callable[[type[Any], str], dict[str, Any]]

#: 润色建议模板：`original_text` 逐字取自 `RESUME_TEXT`（反幻觉校验的真实输入口径）。
#: 五条覆盖 4 个 section；第 3 条与第 2 条区间重叠，是 `compose_full` 去重的天然用例。
POLISH_CASES: tuple[dict[str, Any], ...] = (
    {
        "section": "experience",
        "original_text": "2023-2026 前端开发工程师，负责组件库与构建提速",
        "suggested_text": "2023-2026 前端开发工程师，主导组件库建设与构建流程提速",
        "reason": "把「负责」改成「主导」，让职责与影响力可读",
    },
    {
        "section": "project",
        "original_text": "数据看板项目：主导表格虚拟滚动与缓存策略",
        "suggested_text": "数据看板项目：主导大表格虚拟滚动与查询结果缓存，降低渲染开销",
        "reason": "补充技术场景与收益，避免只有名词堆叠",
    },
    {
        "section": "project",
        "original_text": "表格虚拟滚动",
        "suggested_text": "大表格虚拟滚动",
        "reason": "同一区间的更短表述（与上一条重叠，成稿只取一条）",
    },
    {
        "section": "education",
        "original_text": "2019-2023 计算机科学与技术 本科",
        "suggested_text": "2019-2023 计算机科学与技术 本科，专业课程与工程实践并重",
        "reason": "教育背景补一句侧重，信息量更足",
    },
    {
        "section": "summary",
        "original_text": "React TypeScript Python SQLite",
        "suggested_text": "React TypeScript Python SQLite（按目标岗位顺序排列）",
        "reason": "技能清单按岗位优先级排序，便于快速匹配",
    },
)

#: 反幻觉用例的「伪输出」：新增数字（8000 万）与新增专名（GMV）都必须被拦下。
HALLUCINATED_CASE: dict[str, Any] = {
    "section": "project",
    "original_text": "数据看板项目：主导表格虚拟滚动与缓存策略",
    "suggested_text": "数据看板项目：2023 年 GMV 8000 万，主导表格虚拟滚动与缓存策略",
    "reason": "补充业务结果（这条应当被降级为〈待补充〉或整条丢弃）",
}


def polish_payload(*, hallucinated: bool = False) -> dict[str, Any]:
    """润色草稿响应的模板（服务层 `_SuggestDraft` 的**超集**：多余的键被 pydantic
    默认的 `extra="ignore"` 忽略，因此**不绑定**模型的确切字段名）。

    用法：`patch_ai(lambda *_: polish_payload())` 或 `FakeAI(responder=...)`，零网络。
    `hallucinated=True` 时追加 `HALLUCINATED_CASE`，覆盖 AC-9 的降级 / 丢弃路径。
    """
    cases = [*POLISH_CASES, *([HALLUCINATED_CASE] if hallucinated else [])]
    return {
        "suggestions": [
            {
                **case,
                "id": f"ps-{index}",
                "target_role": None,
                "flags": [],
                "start": 0,
                "end": 0,
            }
            for index, case in enumerate(cases, start=1)
        ],
        "dropped_count": 0,
    }


#: 测试期一律置空的 AI 环境变量（字符串类型）。行为口径见 TECHNICAL §3.1：
#: `AI_PROVIDER` 空＝legacy、`AI_JSON_MODE` 空＝闭集缺省、各档端点/模型/Key 空＝未配置。
#: **只碰字符串字段**——数值型档位（`*_TIMEOUT_S`）绝不能 `setenv("")`：空串进 `float`
#: 字段会在 `Settings()` 构造期抛校验错，连带 `lru_cache` 与整批用例崩；需要改就用 0＝继承全局。
_NEUTRAL_AI_ENV: dict[str, str] = {
    "AI_PROVIDER": "",
    "AI_JSON_MODE": "",
    "AI_API_KEY": "",
    "AI_DEEPSEEK_BASE_URL": "",
    "AI_DEEPSEEK_MODEL": "",
    "AI_DEEPSEEK_API_KEY": "",
    "AI_DEEPSEEK_JSON_MODE": "",
    "AI_LMSTUDIO_BASE_URL": "",
    "AI_LMSTUDIO_MODEL": "",
    "AI_LMSTUDIO_API_KEY": "",
    "AI_LMSTUDIO_JSON_MODE": "",
    # r41 视觉档：留空 = 图片入口未开通（与宿主 .env 的 deepseek-flash 解耦）。
    "AI_VISION_MODEL": "",
    "AI_VISION_BASE_URL": "",
    "AI_VISION_API_KEY": "",
    # r100 embedding 档：留空 = 离线 HashingEmbedder（确定性、零网络、CI 可复跑）。
    # 不置空的话，宿主 .env 里配了远端 embedding 会让测试真的出网。
    "AI_EMBED_MODEL": "",
    "AI_EMBED_BASE_URL": "",
    "AI_EMBED_API_KEY": "",
    # r105：启动时的教程种子摄取会与用例里的 chunk 计数断言抢写（后台任务在用例中途插行），
    # 测试里一律关闭；`ensure_tutorials_indexed()` 由专门用例直接调用。
    "RAG_SEED_TUTORIALS": "false",
    # r140：题库向量自动补建同理会与用例造数/计数断言抢写；由 r140 专门用例直接调用。
    "RAG_SEED_QUESTIONS": "false",
    # r115：内网放行开关会把「私网端点」从拒绝变成接受（`test_r99_ssrf_guard.py` 断言的是
    # 默认公网档），宿主 `.env` 一旦打开它，整批 SSRF 用例就会红在「本该拒绝却放行」上。
    "AI_ALLOW_PRIVATE_ENDPOINTS": "false",
}


@pytest.fixture(scope="session", autouse=True)
def _prepare_database() -> Iterator[None]:
    """整个会话只建一次库与表；每个用例靠 `tmp_db` 清数据（TRUNCATE）互相隔离。

    r98 起数据库只有 PostgreSQL 一种形态，「每例一个临时 SQLite 文件」随之取消：
    建 27 张表的开销不再摊到每个用例上（DROP+CREATE 每次约 80ms，乘 1700 例就是两分钟），
    换成一次建表 + 每例 `TRUNCATE … RESTART IDENTITY CASCADE`（约 5ms）。

    `DATABASE_URL` 直接写 `os.environ` 而不是 `monkeypatch`：它是会话级 fixture，
    要覆盖本机 `backend/.env` 里的开发库地址，避免测试写进开发者自己的数据。
    """
    _ensure_database_exists(TEST_DSN)
    os.environ["DATABASE_URL"] = TEST_DSN
    # epic/blend：融合开关与认证模式的会话级基线。放在会话 fixture 而不是
    # 每例的 `_NEUTRAL_AI_ENV`，否则会覆盖模块内用例自己 monkeypatch 的
    # JWT_SECRET / Webhook 密钥（monkeypatch 在用例结束后才还原）。
    os.environ["NEXUSFLOW_ENABLED"] = "false"
    os.environ["LEGACY_TEST_RUNTIME"] = "true"
    os.environ["DB_REPLICA_ENABLED"] = "true"
    os.environ["AUTH_MODE"] = "local"
    # Legacy unit fixtures exercise the isolated local indexing algorithms.
    # These are test-only and cannot start a deployment because production and
    # fused startup guards reject this configuration.
    os.environ["VECTOR_MODE"] = "auto"
    os.environ["JWT_SECRET"] = ""
    os.environ["NEXUSFLOW_WEBHOOK_SECRET"] = ""
    with tempfile.TemporaryDirectory(prefix="skillcoach-test-replica-") as replica_dir:
        os.environ["SQLITE_PATH"] = str(Path(replica_dir) / "fallback.db")
        get_settings.cache_clear()
        close_pool()
        reset_runtime()
        init_db()
        close_pool()
        try:
            yield
        finally:
            close_pool()
            get_settings.cache_clear()


def _ensure_database_exists(dsn: str) -> None:
    """连不上目标库时给出可操作的中文提示；库不存在则自动创建。

    测试基座依赖一个真实 PG 实例（见 `docs/teamflow/20261108-r98-redis-pg/DEPLOY.md`）。
    这里不静默跳过——「数据库没起」被当成「测试通过」是最坏的失败模式。
    """
    parsed = urlparse(dsn)
    name = parsed.path.lstrip("/")
    admin_dsn = parsed._replace(path="/postgres").geturl()
    try:
        with psycopg.connect(admin_dsn, autocommit=True, connect_timeout=5) as conn:
            found = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
            if not found:
                conn.execute(f'CREATE DATABASE "{name}"')
    except psycopg.OperationalError as exc:
        raise RuntimeError(
            f"测试需要 PostgreSQL，但连不上 {admin_dsn}（{type(exc).__name__}）。\n"
            "请先启动：docker compose up -d postgres\n"
            "或用 TEST_DATABASE_URL 指向一个可用实例。"
        ) from exc


def _truncate_all() -> None:
    """清空所有业务表并重置自增序列；`CASCADE` 兜住外键顺序，`RESTART IDENTITY` 让
    依赖「第一条 id = 1」的用例（雷达 runs）每次从同一起点开始。
    """
    with connection() as conn:
        rows = conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
        ).fetchall()
        names = [str(row["tablename"]) for row in rows]
        if names:
            listed = ", ".join(f'"{name}"' for name in names)
            conn.execute(f"TRUNCATE {listed} RESTART IDENTITY CASCADE")


@pytest.fixture(autouse=True)
def _isolate_ai_pool() -> Iterator[None]:
    """AI 出网口已池化：用例之间清空连接池，避免打补丁的假客户端跨用例串用。

    httpx 连接池按事件循环分桶，而用例里的 `asyncio.run` 每次都是一个新 loop；
    不清空的话，上一个用例创建假客户端会滞留在池里，导致后一个用例「没有出网记录」。
    """
    reset_ai_pool()
    yield
    reset_ai_pool()


@pytest.fixture(autouse=True)
def _isolate_redis(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """默认把 Redis 关掉（`memory://`），用例互不串味，也不依赖本机是否跑着 Redis。

    限流窗口 / 会话缓存 / 读缓存都会跨用例残留（同一个 IP、同一个测试账号），
    不隔离的话「上一个用例把额度用完」会让下一个用例莫名 429。Redis 自身的集成行为
    由 `test_r98_redis.py` 显式打开并 `reset_client()` 后验证。
    """
    monkeypatch.setenv("REDIS_URL", "memory://")
    get_settings.cache_clear()
    redis_cache.reset_client()
    yield
    redis_cache.reset_client()
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def _isolate_protection(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """用例默认关闭 r70 的应用层防护，并清空跨用例残留的窗口 / 熔断状态。

    整套用例共用同一个来源 IP（TestClient 的 `testclient`），若默认开启，无关用例会彼此
    消耗窗口额度、偶发 429/503。限流 / 熔断自身的行为由 `test_ip_rate_limit.py` 显式开启后验证。
    """
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "false")
    monkeypatch.setenv("BREAKER_ENABLED", "false")
    rate_limit.reset_all()
    get_settings.cache_clear()
    yield
    rate_limit.reset_all()
    get_settings.cache_clear()


@pytest.fixture()
def neutral_ai_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """把 AI 相关环境变量清成「未配置」，让用例与本机 `backend/.env` 解耦（r9 单一出口）。

    r8 及之前，环境中性化散落两处（`tmp_db` 只清 `AI_API_KEY`、`test_resume_hints._no_ai_key`
    再清一次），r9 每多一个 `AI_*` 变量就要改 N 处，漏一处即「宿主 `.env` 一设就集体变红」。
    置空后必须 `cache_clear()`（`get_settings` 是 `@lru_cache`），teardown 再清一次避免串味。
    """
    for name, value in _NEUTRAL_AI_ENV.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()
    try:
        yield
    finally:
        get_settings.cache_clear()


@pytest.fixture(autouse=True)
def _isolate_database_runtime() -> Iterator[None]:
    """所有用例都从 PostgreSQL 正常态开始，即使前一例没有请求 tmp_db。

    故障测试会切换全局活动后端；只清理 `tmp_db` 不够，未使用该 fixture 的用例
    同样必须把 ready/mode/连接池恢复，不能让下一例在 SQLite 上跑 PG 清库逻辑。
    """
    close_pool()
    reset_runtime()
    activate_postgresql()
    try:
        yield
    finally:
        close_pool()
        reset_runtime()
        activate_postgresql()


@pytest.fixture()
def tmp_db(monkeypatch: pytest.MonkeyPatch, neutral_ai_env: None) -> Iterator[str]:
    """清空测试库后交给用例；返回 DSN（需要自己连库的用例用它）。

    `neutral_ai_env` 是显式依赖：任何拿到 `tmp_db`（或 `client`）的用例都自动获得环境中性化。
    """
    _truncate_all()
    # TRUNCATE 是测试基座的特殊维护操作，不属于业务 DML 镜像协议；清库后显式
    # 重建副本，避免上一例的业务行在下一例切 SQLite 时复活。
    db.sync_sqlite_from_pg()
    try:
        yield TEST_DSN
    finally:
        # 故障用例可能在 lifespan 退出前取消恢复任务，不能让恢复中状态串到下一例。
        close_pool()
        reset_runtime()
        activate_postgresql()


@pytest.fixture()
def empty_db(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """指向一个「连得上但一张表都没有」的库，用于验证「数据库未初始化」路径。

    r98 之前这个场景靠「SQLite 文件不存在 / 0 字节」表达；PG 下没有库文件，
    等价物是「schema 空」——所以这里把 public schema 整个重建一遍。
    """
    yield from _fresh_database(monkeypatch, EMPTY_DSN)


@pytest.fixture()
def legacy_db_dsn(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """一个可以随便 DROP / 重建的独立库，供「存量库升级」类用例按旧版 DDL 造表。"""
    yield from _fresh_database(monkeypatch, LEGACY_DSN)


def _fresh_database(monkeypatch: pytest.MonkeyPatch, dsn: str) -> Iterator[str]:
    """重建目标库的 public schema 并把 `DATABASE_URL` 指过去；退出时还原连接池。"""
    _ensure_database_exists(dsn)
    _reset_schema(dsn)
    monkeypatch.setenv("DATABASE_URL", dsn)
    get_settings.cache_clear()
    close_pool()
    reset_runtime()
    activate_postgresql()
    try:
        yield dsn
    finally:
        close_pool()
        reset_runtime()
        activate_postgresql()
        get_settings.cache_clear()


def _reset_schema(dsn: str) -> None:
    """把库清成「有 schema、无表」的初始态（`DROP SCHEMA … CASCADE` 比逐表 DROP 稳）。"""
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")


@pytest.fixture(scope="module")
def seeded_db() -> Iterator[str]:
    """整模块共用一个已灌种的库：1164 题只导入一次，用例之间只读。

    导入题库是这一层最贵的单步（逐条 `ON CONFLICT` 量级），按模块复用把它的成本从
    「每例一次」降到「每文件一次」。唯一写用例自己恢复现场（见 `test_seed_roundtrip`）。
    """
    _ensure_database_exists(SEED_DSN)
    _reset_schema(SEED_DSN)
    previous = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = SEED_DSN
    get_settings.cache_clear()
    close_pool()
    try:
        init_db()
        from app.services.assessment import question_bank

        question_bank.ensure_seeded()
        yield SEED_DSN
    finally:
        if previous is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = previous
        get_settings.cache_clear()
        close_pool()


#: 测试登录用户：固定 id = `DEFAULT_USER_ID`，让「服务层无认证上下文时写入的默认归属」
#: 与路由层登录用户一致（用例里绕过 repository 的直接 SQL 插入同样归它所有）。
TEST_USER_ID = "default"
TEST_USER_EMAIL = "member@example.com"
TEST_USER_PASSWORD = "test-password-123"
TEST_USER_KEY = "sk-test-not-a-real-secret"
TEST_SECRET_KEY = "test-secret-key-for-r23"


@pytest.fixture()
def auth_user(tmp_db: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """建一个「own 模式 + 已存 Key」的登录用户：路由用例无需自己处理 AI 闸门。"""
    monkeypatch.setenv("SECRET_KEY", TEST_SECRET_KEY)
    get_settings.cache_clear()
    repository.create_user(
        user_id=TEST_USER_ID,
        email=TEST_USER_EMAIL,
        password_hash=hash_password(TEST_USER_PASSWORD),
        display_name="测试用户",
        role="member",
        key_mode="own",
    )
    repository.update_user_ai(
        TEST_USER_ID,
        base_url="https://api.example.test/v1",
        model="test-model",
        api_key_enc=user_ai.encrypt_key(TEST_USER_KEY),
        json_mode="json_object",
        updated_at="2026-11-03T00:00:00+00:00",
    )
    user = repository.get_user_by_id(TEST_USER_ID)
    assert user is not None
    return user


@pytest.fixture()
def client(tmp_db: Path, auth_user: dict[str, Any]) -> Iterator[TestClient]:
    """与生产同一份 `app`（含 lifespan），数据库是临时的，且已带上登录会话 Cookie。"""
    raw, digest = new_session_token()
    repository.create_session(
        token_hash=digest, user_id=TEST_USER_ID, expires_at=session_expiry()
    )
    with TestClient(app) as test_client:
        test_client.cookies.set(COOKIE_NAME, raw)
        yield test_client


@pytest.fixture()
def resume_text() -> str:
    return RESUME_TEXT


@pytest.fixture()
def second_resume_text() -> str:
    """第二份差异化简历正文（与 `resume_text` 形成「同技能 / 消失项 / 新增项」对照）。"""
    return SECOND_RESUME_TEXT


@pytest.fixture()
def second_draft_payload() -> dict[str, Any]:
    return json.loads(json.dumps(SECOND_DRAFT_PAYLOAD, ensure_ascii=False))


@pytest.fixture()
def draft_payload() -> dict[str, Any]:
    """画像草稿的深拷贝：用例改写它不影响其他用例。"""
    return json.loads(json.dumps(DRAFT_PAYLOAD, ensure_ascii=False))


@pytest.fixture()
def profile_factory(resume_text: str) -> Callable[..., Profile]:
    """造一份可溯源的 Profile（可直接走 repository 落库）。

    默认 `with_evidence=True`：r3 起每个能力项天生带一条 `Evidence`（`resume_id` /
    `file_name` / `captured_at` 指向本画像的来源），这是「证据链熬过 DB 往返」的基座。
    要造**存量（r1）画像**——只有 `source_quote`、没有证据链——显式传 `with_evidence=False`；
    `status="historical"` 可直接造「已消失的能力项」。
    """

    def _make(
        profile_id: str = "prof-1",
        resume_id: str = "res-1",
        *,
        tech_stack: list[str] | None = None,
        target_role: str = "前端开发工程师",
        status: SkillStatus = "active",
        with_evidence: bool = True,
        file_name: str = "简历.txt",
        captured_at: str = "2026-10-31T05:00:00+00:00",
    ) -> Profile:
        def _evidence(quote: str) -> list[Evidence]:
            if not with_evidence:
                return []
            return [
                Evidence(
                    quote=quote,
                    resume_id=resume_id,
                    file_name=file_name,
                    captured_at=captured_at,
                )
            ]

        return Profile(
            id=profile_id,
            resume_id=resume_id,
            updated_at="2026-10-31T05:00:00+00:00",
            skills=[
                ProfileSkill(
                    name="React",
                    source_quote="React TypeScript Python SQLite",
                    source_quotes=_evidence("React TypeScript Python SQLite"),
                    status=status,
                ),
                ProfileSkill(
                    name="Python",
                    source_quote="React TypeScript Python SQLite",
                    source_quotes=_evidence("React TypeScript Python SQLite"),
                    status=status,
                ),
            ],
            tech_stack=tech_stack or ["React", "TypeScript", "Python", "SQLite"],
            years_experience=3.0,
            projects=[
                ProfileProject(
                    name="数据看板",
                    role="前端主力",
                    period="2025-2026",
                    bullets=["表格虚拟滚动"],
                    source_quote="数据看板项目：主导表格虚拟滚动与缓存策略",
                    source_quotes=_evidence("数据看板项目：主导表格虚拟滚动与缓存策略"),
                    status=status,
                )
            ],
            target_role=target_role,
        )

    return _make


@pytest.fixture()
def seed_questions() -> list[dict[str, Any]]:
    """静态题库原文（含仅服务端可见的 `answer` / `difficulty`）。"""
    payload = json.loads(SEED_PATH.read_text(encoding="utf-8"))
    assert isinstance(payload, list) and payload, "题库必须是题目数组"
    return payload


class FakeAI:
    """零网络 AI 替身：按调用方传入的 `model_cls` 校验预置 payload 并返回模型实例。

    保留真实 `AIClient` 的口径 —— 预置 payload 仍要过目标模型的校验，
    因此「分数越界」「缺 source_quote」这类契约用例能照常被 schema 拦下。
    """

    def __init__(self, responder: Responder | None = None) -> None:
        self.responder = responder
        self.calls: list[tuple[str, str, float | None]] = []

    async def complete_model(
        self,
        system: str,
        user: str,
        model_cls: type[Any],
        *,
        timeout_s: float | None = None,
        retry_unavailable: bool = False,
    ) -> Any:
        self.calls.append((system, user, timeout_s))
        if self.responder is None:
            raise AssertionError("FakeAI 未配置 responder：用例必须注入预置响应")
        return model_cls.model_validate(self.responder(model_cls, user))


@pytest.fixture()
def fake_ai() -> FakeAI:
    return FakeAI()


@pytest.fixture()
def polish_responder() -> Responder:
    """润色链路的零网络 responder 模板（现成的 `Responder`，可直接给 `FakeAI` / `patch_ai`）。

    断言口径：五条建议的 `original_text` 都能在 `RESUME_TEXT` 里逐字命中；
    需要反幻觉用例时改用自己的 responder 并复用 `polish_payload(hallucinated=True)`。
    """

    def _responder(_model_cls: type[Any], _user: str) -> dict[str, Any]:
        return polish_payload()

    return _responder


@pytest.fixture()
def patch_ai(monkeypatch: pytest.MonkeyPatch) -> Callable[[Responder], None]:
    """类级打补丁：路由层未注入 `client` 时也会命中 FakeAI（端到端用例零网络）。

    r83 起太傅走流式，所以同一个 responder 要同时喂两个出口：
    - `complete_model`：结构化补全（摘要、画像等），返回值直接过 `model_cls` 校验；
    - `stream_chat`：正文流。第一轮若 responder 给了 `memories` / `tool_calls`，**只发工具调用**，
      从第二轮起才发正文 —— 这样「模型先读料再回答」和真实链路同形，也能让图走一次 tools 节点。
    """

    def _install(responder: Responder) -> None:
        async def fake_complete_model(
            self: AIClient,
            system: str,
            user: str,
            model_cls: type[Any],
            *,
            timeout_s: float | None = None,
            retry_unavailable: bool = False,
        ) -> Any:
            return model_cls.model_validate(responder(model_cls, user))

        calls = {"round": 0}

        async def fake_stream_chat(
            self: AIClient,
            system: str,
            messages: list[dict[str, Any]],
            *,
            tools: list[dict[str, Any]] | None = None,
            timeout_s: float | None = None,
        ) -> Any:
            calls["round"] += 1
            payload = responder(None, _last_user_text(messages))
            pending = _tool_calls_of(payload)
            if calls["round"] == 1 and pending:
                for index, call in enumerate(pending):
                    yield {
                        "kind": "tool_call",
                        "index": index,
                        "id": call["id"],
                        "name": call["name"],
                        "arguments": json.dumps(call["arguments"], ensure_ascii=False),
                    }
                yield {"kind": "done", "finish_reason": "tool_calls"}
                return
            text = str(payload.get("reply") or "")
            if text:
                yield {"kind": "text", "text": text}
            yield {"kind": "done", "finish_reason": "stop"}

        monkeypatch.setattr(AIClient, "complete_model", fake_complete_model)
        monkeypatch.setattr(AIClient, "stream_chat", fake_stream_chat)

    return _install


def _last_user_text(messages: list[dict[str, Any]]) -> str:
    for item in reversed(messages):
        if item.get("role") == "user":
            return str(item.get("content") or "")
    return ""


def _tool_calls_of(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """responder 的返回 → 工具调用。`memories` 按 r83 的新语义转成 `remember` 调用。"""
    calls: list[dict[str, Any]] = []
    for index, content in enumerate(payload.get("memories") or []):
        calls.append(
            {
                "id": f"call_mem_{index}",
                "name": "remember",
                "arguments": {"content": str(content)},
            }
        )
    for index, call in enumerate(payload.get("tool_calls") or []):
        calls.append(
            {
                "id": str(call.get("id") or f"call_{index}"),
                "name": str(call["name"]),
                "arguments": call.get("arguments") or {},
            }
        )
    return calls


@pytest.fixture()
def ai_outage(monkeypatch: pytest.MonkeyPatch, tmp_db: Path) -> None:
    """把 AI 出网口整体打成 500：验证降级与错误 envelope 形状（AC-8 的反面用例）。

    两个前置：① `AI_API_KEY` 必须非空，否则 `complete_model` 在「未配置」分支就短路 503，
    根本走不到被补丁的 httpx 500 分支；② 依赖 `tmp_db` 保证本 fixture 在它之后执行
    （`tmp_db` 会把 key 置空），且 `get_settings` 是 `@lru_cache`，改完 env 必须清缓存，
    否则 lifespan 启动时那次读到的空 key 会一直沿用。
    """
    monkeypatch.setenv("AI_API_KEY", "test-key-not-a-real-secret")
    get_settings.cache_clear()

    class _Response:
        status_code = 500

        def json(self) -> dict[str, Any]:  # pragma: no cover - 500 分支不解析内容
            return {}

    class _Client:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _Client:
            return self

        async def __aexit__(self, *_exc: Any) -> None:
            return None

        async def aclose(self) -> None:
            """池化客户端的关停钩子（lifespan 退出时会调用）。"""
            return None

        async def post(self, *_args: Any, **_kwargs: Any) -> _Response:
            return _Response()

    monkeypatch.setattr("app.services.ai.ai.httpx.AsyncClient", _Client)


@pytest.fixture()
def assert_chinese() -> Callable[[str], None]:
    """错误 message 必须是中文（AGENTS §4 错误形态约定）。"""

    def _assert(text: str) -> None:
        assert any("\u4e00" <= char <= "\u9fff" for char in text), f"提示必须是中文：{text}"

    return _assert


def drive_session(
    run: Any,
    client: Any = None,
    *,
    answer: str = "补充说明",
    rounds: int = 40,
    on_turn: Callable[[Any], None] | None = None,
) -> list[Any]:
    """把一场面试按 r5 契约推进到结束（一次只投放一条发言），返回每轮的 `InterviewTurn`。

    r5 起 `InterviewRun` 只带第 1 条发言（`run.question`），后续发言从上一轮的 `next_question`
    取；**不能**再像 r1 那样遍历 `run.questions`（那个字段已随破坏性契约移除）。
    重放已答旧题会被服务端拒绝（QA D-2），所以这里只按 `current_id` 单向推进。
    `on_turn` 给需要在「每一轮之后」断言的用例留钩子（例如时间线不得提前写事件）。
    """
    from app.services.interview import interview as interview_service

    turns: list[Any] = []
    question_id = run.question.id
    while question_id is not None and len(turns) < rounds:
        turn = asyncio.run(
            interview_service.score_answer(run.run_id, question_id, answer, client=client)
        )
        turns.append(turn)
        if on_turn is not None:
            on_turn(turn)
        question_id = turn.next_question.id if turn.next_question is not None else None
    return turns

