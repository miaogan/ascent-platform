"""管理员命令行（r23：注册不开放，账号由管理员创建）。

用法（在 `backend/` 下执行）：

    python -m app.admin_cli create-user --email a@b.com --name 小王 --mode own
    python -m app.admin_cli create-user --email a@b.com --id default   # 接管 r23 前的存量数据
    python -m app.admin_cli adopt-default --email a@b.com              # 把存量数据改挂到已有账号
    python -m app.admin_cli set-mode --email a@b.com --mode shared
    python -m app.admin_cli disable --email a@b.com      # --undo 启用
    python -m app.admin_cli reset-password --email a@b.com
    python -m app.admin_cli list
    python -m app.admin_cli doctor      # 只读自查：配置来源 / 数据层 / AI 端点策略（无副作用）
    python -m app.admin_cli rebuild-index --kind question|tutorial|all   # 重建 RAG 索引

身份迁移（epic/blend 阶段 2，临时密码 + 首登强制改密）：

    python -m app.admin_cli export-users --out users.json
    set NEXUSFLOW_ADMIN_PASSWORD=...
    python -m app.admin_cli import-users --file users.json --admin-email admin@example.com \
        --base-url http://127.0.0.1:8080 --out credentials.json

融合部署（epic/blend）：

    python -m app.admin_cli ensure-webhook --base-url http://nexusflow-gateway:8080
    python -m app.admin_cli sync-nexusflow-kb --kind all --base-url http://nexusflow-gateway:8080
    python -m app.admin_cli seed-demo-resume --email qa@example.com   # 内置体验数据（简历 + 画像）

数据收口（epic/blend 阶段 3：本地账号 id → NexusFlow 统一身份 id）：

    python -m app.admin_cli migrate-users --base-url http://nexusflow-gateway:8080   # 只演练
    python -m app.admin_cli migrate-users --base-url http://nexusflow-gateway:8080 --apply
    python -m app.admin_cli ensure-readonly-role   # 建 skillcoach_ro 只读账号
"""

import argparse
import contextlib
import json
import os
import re
import secrets
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from app.core import db, repository
from app.core.auth import hash_password, normalize_email
from app.core.context import set_current_user_id
from app.core.nf_auth import TENANT_ID as NEXUSFLOW_TENANT_ID
from app.schemas import Profile, ProfileDraft, ResumeMeta
from app.services.ai.user_ai import KEY_MODE_OWN, KEY_MODE_SHARED
from app.services.resume.parser import build_parsed

_MODES = (KEY_MODE_OWN, KEY_MODE_SHARED)

#: 内置体验数据的固定标识：重复执行只补齐缺失部分，不覆盖用户后来生成的画像。
DEMO_RESUME_ID = "demo-resume-001"
DEMO_PROFILE_ID = "demo-profile-001"
DEMO_RESUME_FILE = "陈亚壮-AI应用后端-简历.docx"
SEED_DIR = Path(__file__).resolve().parent / "seed"

#: 网关按租户 50 rps（burst 100）限流：批量同步按 20 rps 配速，并对 429 退避重试，
#: 避免全量导入时把「上传过快」误判成接口失败。
SYNC_INTERVAL_S = 0.05
SYNC_MAX_RETRIES = 3
SYNC_RETRY_SLEEP_S = 2.0

#: 会改库的子命令；跑完必须补一次副本重建，否则服务进程仍会报 `db_replica=ready`。
_MUTATING_COMMANDS = (
    "create-user",
    "adopt-default",
    "set-mode",
    "disable",
    "reset-password",
    # 内置体验数据会写 documents / profiles。
    "seed-demo-resume",
    # r140：重建索引会写 `rag_chunks` / `rag_index_state`，同样是非服务进程的旁路写入，
    # 必须补副本，否则 SQLite 模式下服务进程察觉不到、/health 仍报 ready。
    "rebuild-index",
    # 数据收口会改 users.id 与全部业务表 user_id（dry-run 不写库，main 里单独放行）。
    "migrate-users",
)


def _generate_password() -> str:
    return secrets.token_urlsafe(12)


def _fail(message: str) -> int:
    print(f"错误：{message}", file=sys.stderr)
    return 1


def _create_user(args: argparse.Namespace) -> int:
    email = normalize_email(args.email)
    if not email or "@" not in email:
        return _fail("邮箱格式不正确")
    if repository.get_user_by_email(email) is not None:
        return _fail(f"用户已存在：{email}")
    user_id = (args.id or "").strip() or uuid.uuid4().hex
    if not all(char.isalnum() or char in "-_" for char in user_id):
        return _fail("用户 id 只能包含字母、数字、连字符与下划线")
    if repository.get_user_by_id(user_id) is not None:
        return _fail(f"用户 id 已存在：{user_id}")
    password = _generate_password()
    display_name = (args.name or email.split("@")[0]).strip()
    repository.create_user(
        user_id=user_id,
        email=email,
        password_hash=hash_password(password),
        display_name=display_name,
        key_mode=args.mode,
    )
    print(f"已创建用户：{email}（{display_name}，Key 模式 {args.mode}）")
    print(f"初始密码：{password}")
    print("以上密码只显示这一次，请转交用户并提醒其登录后修改。")
    if user_id == repository.DEFAULT_USER_ID:
        print("提示：该账号 id 为 default，登录后即可看到 r23 之前的存量数据。")
    return 0


def _adopt_default(args: argparse.Namespace) -> int:
    email = normalize_email(args.email)
    user = repository.get_user_by_email(email)
    if user is None:
        return _fail(f"用户不存在：{email}")
    target = str(user["id"])
    if target == repository.DEFAULT_USER_ID:
        return _fail("该账号 id 已是 default，无需迁移")
    migrated = repository.adopt_default_data(target)
    total = sum(migrated.values())
    if total == 0:
        print("没有发现 user_id='default' 的存量数据，无需迁移。")
        return 0
    print(f"已把 {total} 行存量数据改挂到 {email}：")
    for table, count in migrated.items():
        print(f"  {table}: {count}")
    return 0


def _set_mode(args: argparse.Namespace) -> int:
    email = normalize_email(args.email)
    if repository.get_user_by_email(email) is None:
        return _fail(f"用户不存在：{email}")
    repository.update_user_key_mode(repository.get_user_by_email(email)["id"], args.mode)
    print(f"已把 {email} 的 Key 模式改为 {args.mode}")
    return 0


def _disable(args: argparse.Namespace) -> int:
    email = normalize_email(args.email)
    user = repository.get_user_by_email(email)
    if user is None:
        return _fail(f"用户不存在：{email}")
    disabled = not args.undo
    repository.set_user_disabled(str(user["id"]), disabled)
    print(f"已{'停用' if disabled else '启用'} {email}")
    return 0


def _reset_password(args: argparse.Namespace) -> int:
    email = normalize_email(args.email)
    user = repository.get_user_by_email(email)
    if user is None:
        return _fail(f"用户不存在：{email}")
    password = _generate_password()
    repository.update_user_password(str(user["id"]), hash_password(password))
    repository.delete_user_sessions(str(user["id"]))
    print(f"已重置 {email} 的密码，旧会话已全部失效。")
    print(f"新密码：{password}")
    return 0


def _list(args: argparse.Namespace) -> int:
    users = repository.list_users()
    if not users:
        print("（还没有任何用户）")
        return 0
    print(f"{'邮箱':<32} {'姓名':<12} {'模式':<8} {'角色':<8} 状态")
    for user in users:
        status = "已停用" if user["disabled"] else "正常"
        print(
            f"{user['email']:<32} {user['display_name']:<12} "
            f"{user['key_mode']:<8} {user['role']:<8} {status}"
        )
    return 0


def _doctor(_args: argparse.Namespace) -> int:
    """只读自查：打印「这套部署实际会怎么跑」，并直接回答「能不能填内网地址」。

    内网部署者手里通常没有 docker / 观测平台，也没有人帮他看日志 —— 一条命令把
    配置来源、数据层选择、AI 端点策略、缓存形态和结论打全，比让他翻五个文件快得多。

    **刻意只读**：不连库、不建库、不改任何状态。自查命令一旦有副作用，
    它给出的结论就不可信了（比如顺手创建了一个空 SQLite 库，下次启动就会走单机）。
    """
    from app.core.config import get_settings

    settings = get_settings()
    env_file = Path(str(settings.model_config.get("env_file") or ".env")).resolve()

    print("== 部署自查 ==")
    print(f"工作目录        : {Path.cwd()}")
    print(f"Python          : {sys.version.split()[0]}")
    print(f"配置文件        : {env_file}（{'存在' if env_file.exists() else '不存在'}）")
    print("  · .env 按进程工作目录解析：必须在 backend/ 下启动才能读到它")
    print(f"DB_MODE         : {settings.db_mode}")

    pg_ok = db.probe_postgresql_quiet()
    marker = db.sqlite_marker("complete")
    sqlite_path = Path(settings.sqlite_path).resolve()
    if pg_ok:
        db_line = "PostgreSQL 可达 → 优先使用 PostgreSQL"
    elif marker == "1":
        db_line = f"SQLite 已有权威库 → {sqlite_path}"
    elif db.has_sqlite_data():
        db_line = "SQLite 有数据但缺权威标记 → 启动会被拒绝（需 DB_MODE=sqlite 显式声明）"
    else:
        db_line = f"无 PostgreSQL、SQLite 为空 → 首次启动新建单机库 {sqlite_path}"
    print(f"数据层          : {db_line}")

    runtime = settings.resolve_ai()
    print(f"服务端 AI 档位  : provider={runtime.provider or '(legacy)'} model={runtime.model or '(空)'}")
    print(f"                  端点={runtime.base_url or '(空)'} 就绪={'是' if runtime.ready else '否'}")
    if not runtime.ready and runtime.reason:
        print(f"                  原因：{runtime.reason}")
    print("                  注：服务端档位填内网地址不受 SSRF 门禁限制（管理员配置视为可信）")

    try:
        from app.core import redis_cache

        redis_state = redis_cache.status()
    except Exception as exc:  # noqa: BLE001 - 自查命令不能因为探活失败就没有输出
        redis_state = f"探活失败（{type(exc).__name__}）"
    print(f"缓存层          : {redis_state}（memory = 未配置 Redis，进程内缓存）")
    radar = "离线样本（不访问上游）" if settings.radar_offline else f"会访问公网（调度={settings.radar_schedule}）"
    print(f"雷达采集        : {radar}")
    # r145：TLS 这一档要把「实际生效的档位」说清楚——内网最常见的坑是设了却没被容器读到。
    ca_bundle = settings.radar_ca_bundle.strip()
    if settings.radar_insecure_tls:
        tls_line = "跳过校验（RADAR_INSECURE_TLS=true，接受任意证书；仅排障，用完关回）"
    elif ca_bundle == "":
        tls_line = "系统信任库（内网报 certificate-verify-failed：挂企业 CA 指 RADAR_CA_BUNDLE，或临时跳过校验）"
    elif Path(ca_bundle).is_file():
        tls_line = f"指定 CA {ca_bundle}"
    else:
        tls_line = f"指定 CA {ca_bundle} —— 文件不存在，实际回退系统信任库（证书错误仍会暴露）"
    print(f"雷达 TLS        : {tls_line}")

    print()
    if settings.ai_allow_private_endpoints:
        print("结论：用户自带 AI 端点【可以】填内网地址 ✅（私网 / 环回放行；云元数据仍拒绝）")
        return 0
    print("结论：用户自带 AI 端点【不能】填内网地址 ❌（只允许公网地址）")
    print(f"      要放行：在 {env_file} 里加一行 AI_ALLOW_PRIVATE_ENDPOINTS=true，然后重启后端进程")
    if not env_file.exists():
        print("      注意：这个文件还不存在 —— env_file 路径按工作目录解析，确认启动时 cwd 是 backend/")
    print("      不想改开关：把内网模型写进服务端档位（AI_BASE_URL 或 AI_PROVIDER 对应档），")
    print("      那条通道不受 SSRF 门禁约束。")
    return 0


def _rebuild_index(args: argparse.Namespace) -> int:
    """重建 RAG 向量索引（题库 / 教程 / 全部），供无浏览器、无网的内网机器运维。

    与考工页两个按钮走同一套 `indexer` 实现（全量替换、幂等），只是换一个不需要登录
    与前端的入口；输出带 vector_mode / embedder / chunk 数，一条命令即可诊断。
    """
    from app.services.retrieval import indexer, tutorial_seed

    kind = args.kind
    try:
        if kind in ("question", "all"):
            summary = indexer.rebuild_question_index()
            print(
                f"题库索引已重建：{summary['question_chunks']} 条 chunk"
                f"（engine={summary['engine']} / vector_mode={summary['vector_mode']}，"
                f"embedder={summary['embedder']} 维度 {summary['dim']}）"
            )
        if kind in ("tutorial", "all"):
            items = tutorial_seed.load_items()
            if not items:
                print("没有教程种子：跳过教程索引（题库索引不受影响）")
            else:
                summary = indexer.ingest_tutorial_chunks(items)
                print(
                    f"教程索引已重建：{summary['tutorial_chunks']} 条 chunk"
                    f"（embedder={summary['embedder']}）"
                )
        status = indexer.index_status()
        print(
            f"当前状态：built={status['built']} vector_mode={status['vector_mode']} "
            f"vector_engine={status['vector_engine']} 共 {status['chunk_count']} 条 chunk"
        )
        if status["vector_notice"]:
            print(f"提示：{status['vector_notice']}")
        if status["notice"]:
            print(f"提示：{status['notice']}")
    except Exception as exc:  # noqa: BLE001 - CLI 要把真实原因打给人看，不能吞成静默成功
        return _fail(f"索引重建失败（{type(exc).__name__}）：{exc}")
    return 0


def _export_users(args: argparse.Namespace) -> int:
    """导出本地账号快照（**不含密码哈希**）：scrypt 无法平移到 NexusFlow 的 bcrypt。"""
    users = repository.list_users()
    payload = {
        "exported_at": datetime.now(UTC).isoformat(),
        "users": [
            {
                "legacy_user_id": user["id"],
                "email": user["email"],
                "display_name": user["display_name"],
                "role": user["role"],
                "disabled": user["disabled"],
                "created_at": user["created_at"],
            }
            for user in users
        ],
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已导出 {len(users)} 个账号到 {out}（只含身份字段，不含密码哈希）。")
    return 0


def _import_users(args: argparse.Namespace) -> int:
    """把本地账号导入 NexusFlow：一次性临时密码 + 首登强制改密。

    密码不可平移（本地 scrypt / 后厂 bcrypt），因此不复制哈希：
    - 创建账号时先给一次性随机密码；
    - 再用管理员重置接口写同一临时密码并置 `must_change_password=true`；
    - 凭据只在 `--out` 文件里落一次，终端只打印数量。
    """
    admin_password = (os.environ.get("NEXUSFLOW_ADMIN_PASSWORD") or "").strip()
    if not admin_password:
        return _fail("请先用环境变量 NEXUSFLOW_ADMIN_PASSWORD 提供管理员密码")
    source = Path(args.file)
    if not source.exists():
        return _fail(f"找不到导入文件：{source}")
    try:
        raw = json.loads(source.read_text(encoding="utf-8"))
    except ValueError as exc:
        return _fail(f"导入文件不是合法 JSON：{exc}")
    items = raw.get("users") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        return _fail("导入文件缺少 users 数组")

    base = args.base_url.rstrip("/")
    credentials: list[dict[str, str]] = []
    failures: list[str] = []
    skipped = 0
    try:
        with httpx.Client(timeout=30.0) as client:
            login = client.post(
                f"{base}/v1/auth/login",
                json={
                    "tenant_id": NEXUSFLOW_TENANT_ID,
                    "username": normalize_email(args.admin_email),
                    "password": admin_password,
                },
            )
            if login.status_code != 200:
                return _fail(f"管理员登录失败（HTTP {login.status_code}）")
            token = str((login.json() or {}).get("access_token") or "")
            if not token:
                return _fail("管理员登录响应缺少 access_token")
            headers = {"Authorization": f"Bearer {token}"}

            for item in items:
                if not isinstance(item, dict):
                    skipped += 1
                    continue
                email = normalize_email(str(item.get("email") or ""))
                if not email or "@" not in email:
                    skipped += 1
                    continue
                temporary = _generate_password()
                role = "admin" if str(item.get("role") or "") == "admin" else "student"
                created = client.post(
                    f"{base}/v1/users",
                    headers=headers,
                    json={
                        "username": email,
                        "email": email,
                        "password": temporary,
                        "roles": [role],
                    },
                )
                if created.status_code == 409:
                    # 已导入过（幂等重跑）：不重置密码，避免覆盖用户已改的密码。
                    skipped += 1
                    continue
                if created.status_code != 200:
                    failures.append(f"{email}: HTTP {created.status_code}")
                    continue
                user_id = str(((created.json() or {}).get("user") or {}).get("id") or "")
                if not user_id:
                    failures.append(f"{email}: 响应缺少 user.id")
                    continue
                # 管理员重置 = 写入临时密码并置 must_change_password=true。
                reset = client.patch(
                    f"{base}/v1/users/{user_id}",
                    headers=headers,
                    json={"password": temporary},
                )
                if reset.status_code != 200:
                    failures.append(f"{email}: 强制改密设置失败 HTTP {reset.status_code}")
                    continue
                if item.get("disabled"):
                    client.patch(
                        f"{base}/v1/users/{user_id}",
                        headers=headers,
                        json={"status": "disabled"},
                    )
                credentials.append(
                    {
                        "legacy_user_id": str(item.get("legacy_user_id") or ""),
                        "identity_user_id": user_id,
                        "email": email,
                        "temp_password": temporary,
                    }
                )
    except httpx.HTTPError as exc:
        return _fail(f"连接 NexusFlow 失败（{type(exc).__name__}）：{base}")

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(
            {
                "imported_at": datetime.now(UTC).isoformat(),
                "users": credentials,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    with contextlib.suppress(OSError):
        out.chmod(0o600)
    print(
        f"导入完成：成功 {len(credentials)}，跳过 {skipped}，失败 {len(failures)}；"
        f"临时凭据已写入 {out}（只保留这一份，请尽快转交用户）。"
    )
    for failure in failures:
        print(f"  失败：{failure}", file=sys.stderr)
    return 0 if not failures else 1


#: 网关注册回调的目标：code_learning 后端在共享网络里的服务名。
DEFAULT_WEBHOOK_TARGET = "http://backend:8000/api/webhooks/nexusflow/task-completed"
WEBHOOK_EVENTS = ("task.completed", "task.failed")


def _ensure_webhook(args: argparse.Namespace) -> int:
    """幂等创建 `task.completed` 订阅：让简历解析结果回到 code_learning。

    secret 复用 `NEXUSFLOW_WEBHOOK_SECRET`（接收端校验同一密钥）；
    已存在同一 target 的订阅时只跳过，不重置 secret，避免已部署环境突然 403。
    """
    secret = (os.environ.get("NEXUSFLOW_WEBHOOK_SECRET") or "").strip()
    if not secret:
        return _fail("请先设置 NEXUSFLOW_WEBHOOK_SECRET（与接收端同一密钥）")
    target = (
        os.environ.get("NEXUSFLOW_WEBHOOK_TARGET") or DEFAULT_WEBHOOK_TARGET
    ).strip()
    base = args.base_url.rstrip("/")
    token, error = _nexusflow_token(base, args.admin_email)
    if error:
        return _fail(error)
    headers = {"Authorization": f"Bearer {token}"}
    try:
        with httpx.Client(timeout=30.0) as client:
            listed = client.get(f"{base}/v1/webhooks", headers=headers)
            if listed.status_code != 200:
                return _fail(f"读取订阅列表失败（HTTP {listed.status_code}）")
            items = (listed.json() or {}).get("webhooks") or []
            for item in items:
                if str(item.get("target_url") or "") == target:
                    print(
                        f"订阅已存在：{item.get('name')} → {target}"
                        f"（events={item.get('events')}，id={item.get('id')}）"
                    )
                    return 0
            created = client.post(
                f"{base}/v1/webhooks",
                headers=headers,
                json={
                    "name": "code-learning-task-events",
                    "target_url": target,
                    "events": list(WEBHOOK_EVENTS),
                    "secret": secret,
                },
            )
            if created.status_code not in (200, 201):
                return _fail(f"创建订阅失败（HTTP {created.status_code}）：{created.text[:200]}")
            body = created.json() or {}
            sub = body.get("webhook") or body.get("subscription") or {}
            print(f"已创建订阅：{sub.get('id') or '(id 未返回)'} → {target}")
    except httpx.HTTPError as exc:
        return _fail(f"连接 NexusFlow 失败（{type(exc).__name__}）：{base}")
    return 0


def _tutorial_markdown(item: dict[str, Any]) -> str:
    title = str(item.get("title") or item.get("chapter_id") or "教程")
    return f"# {title}\n\n{str(item.get('content') or '').strip()}\n"


def _question_markdown(item: dict[str, Any]) -> str:
    lines = [
        f"# 题目 {item.get('id', '')}",
        "",
        f"方向：{item.get('direction', '')} / {item.get('sub_direction', '')}",
        "",
        str(item.get("prompt") or "").strip(),
        "",
    ]
    for option in item.get("options") or []:
        if isinstance(option, dict):
            lines.append(f"- {option.get('key', '')}. {option.get('text', '')}")
    answer = item.get("answer") or []
    lines.extend(
        [
            "",
            f"答案：{', '.join(str(value) for value in answer)}",
            "",
            f"解析：{str(item.get('explanation') or '').strip()}",
            "",
        ]
    )
    return "\n".join(lines)


def _nexusflow_token(base: str, admin_email: str) -> tuple[str, str]:
    """优先用服务令牌；否则用管理员账号换一个 access token。

    返回 `(token, error)`；error 为空表示成功。
    """
    service_token = (os.environ.get("NEXUSFLOW_SERVICE_TOKEN") or "").strip()
    if service_token:
        return service_token, ""
    password = (os.environ.get("NEXUSFLOW_ADMIN_PASSWORD") or "").strip()
    if not password:
        return "", "请设置 NEXUSFLOW_SERVICE_TOKEN 或 NEXUSFLOW_ADMIN_PASSWORD"
    try:
        with httpx.Client(timeout=30.0) as client:
            response = client.post(
                f"{base}/v1/auth/login",
                json={
                    "tenant_id": NEXUSFLOW_TENANT_ID,
                    "username": normalize_email(admin_email),
                    "password": password,
                },
            )
    except httpx.HTTPError as exc:
        return "", f"连接 NexusFlow 失败（{type(exc).__name__}）"
    if response.status_code != 200:
        return "", f"管理员登录失败（HTTP {response.status_code}）"
    token = str((response.json() or {}).get("access_token") or "")
    if not token:
        return "", "管理员登录响应缺少 access_token"
    return token, ""


def _load_identity_users(args: argparse.Namespace) -> tuple[list[dict[str, Any]], str]:
    """读取 NexusFlow 统一身份用户：优先离线快照，否则走管理员 API 分页拉全。"""
    if args.file:
        source = Path(args.file)
        if not source.exists():
            return [], f"找不到身份快照：{source}"
        try:
            raw = json.loads(source.read_text(encoding="utf-8"))
        except ValueError as exc:
            return [], f"身份快照不是合法 JSON：{exc}"
        items = raw.get("users") if isinstance(raw, dict) else raw
        if not isinstance(items, list):
            return [], "身份快照缺少 users 数组"
        return [item for item in items if isinstance(item, dict)], ""

    from app.core.config import get_settings

    base = (args.base_url or get_settings().nexusflow_base_url).rstrip("/")
    token, error = _nexusflow_token(base, args.admin_email)
    if error:
        return [], error
    headers = {"Authorization": f"Bearer {token}"}
    users: list[dict[str, Any]] = []
    offset = 0
    try:
        with httpx.Client(timeout=30.0) as client:
            while True:
                response = client.get(
                    f"{base}/v1/users",
                    headers=headers,
                    params={"limit": 200, "offset": offset},
                )
                if response.status_code != 200:
                    return [], f"读取统一身份用户失败（HTTP {response.status_code}）"
                body = response.json() or {}
                page = body.get("users") or []
                if not isinstance(page, list):
                    return [], "统一身份用户响应格式不正确"
                users.extend(item for item in page if isinstance(item, dict))
                offset += len(page)
                if not page or offset >= int(body.get("total") or 0):
                    break
    except httpx.HTTPError as exc:
        return [], f"连接 NexusFlow 失败（{type(exc).__name__}）"
    return users, ""


def _identity_email(item: dict[str, Any]) -> str:
    """身份行 → 归一邮箱；导入时 username 就是邮箱，故 username 也作兜底。"""
    email = normalize_email(str(item.get("email") or ""))
    if email:
        return email
    username = normalize_email(str(item.get("username") or ""))
    return username if "@" in username else ""


def _migrate_users(args: argparse.Namespace) -> int:
    """把本地账号 id 与全部业务行重写到 NexusFlow 统一身份 id（默认只演练）。

    - 匹配只认邮箱（大小写归一）；匹配不上只报告，不猜测；
    - 缺省 dry-run 打印「每张表要改多少行」，确认备份后再加 `--apply`；
    - 单账号单事务：失败即整体回滚，重跑幂等。
    """
    local_users = repository.list_users()
    if not local_users:
        print("本地没有任何账号，无需迁移。")
        return 0
    identities, error = _load_identity_users(args)
    if error:
        return _fail(error)

    by_email: dict[str, dict[str, Any]] = {}
    for item in identities:
        email = _identity_email(item)
        if not email:
            continue
        existing = by_email.get(email)
        # 同一邮箱多条身份时优先 active；都 active 则保留先出现的一条并提示。
        if existing is None or (
            str(existing.get("status") or "") != "active"
            and str(item.get("status") or "") == "active"
        ):
            by_email[email] = item

    print(f"本地账号 {len(local_users)} 个；统一身份 {len(identities)} 个"
          f"（可匹配邮箱 {len(by_email)} 个）。")
    plans: list[tuple[dict[str, Any], str, str]] = []
    unmapped: list[str] = []
    for user in local_users:
        email = normalize_email(str(user["email"]))
        identity = by_email.get(email)
        identity_id = "" if identity is None else str(
            identity.get("id") or identity.get("identity_user_id") or ""
        )
        if identity is None or not identity_id:
            unmapped.append(email)
            continue
        status = str(identity.get("status") or "")
        plans.append((user, identity_id, status))

    known = repository.list_nf_user_map()
    total_rows = 0
    for user, identity_id, status in plans:
        legacy_id = str(user["id"])
        email = str(user["email"])
        if legacy_id == identity_id:
            print(f"  已收口：{email}（{identity_id}）")
            continue
        counts = repository.count_user_rows(legacy_id)
        rows = sum(counts.values())
        total_rows += rows
        detail = ", ".join(
            f"{table}={count}" for table, count in counts.items() if count
        ) or "无业务行"
        state = "已停用" if status and status != "active" else "正常"
        recorded = known.get(legacy_id)
        note = "（台账已有记录）" if recorded else ""
        print(
            f"  待迁移：{email} {legacy_id} → {identity_id}"
            f"（身份{state}，共 {rows} 行{note}）"
        )
        print(f"            {detail}")

    for email in unmapped:
        print(f"  未匹配：{email}（NexusFlow 中找不到同邮箱身份，跳过）", file=sys.stderr)

    if not args.apply:
        print(f"dry-run：预计改写 {total_rows} 行，未写入任何数据。"
              "确认已备份主库后加 --apply 执行。")
        return 0

    print("开始写入（每账号单事务）……")
    failures = 0
    for user, identity_id, _status in plans:
        legacy_id = str(user["id"])
        email = str(user["email"])
        if legacy_id == identity_id:
            continue
        try:
            migrated = repository.rewrite_user_id(legacy_id, identity_id)
        except ValueError as exc:
            failures += 1
            print(f"  失败：{email} → {identity_id}：{exc}", file=sys.stderr)
            continue
        rows = sum(migrated.values())
        print(f"  完成：{email} {legacy_id} → {identity_id}，共改写 {rows} 行")
    if failures:
        return 1
    print("数据收口完成。下一步可验证 /api/me 的 id 已是统一身份 id，再切 AUTH_MODE=jwt。")
    return 0


def _ensure_readonly_role(args: argparse.Namespace) -> int:
    """幂等创建 / 校准 `skillcoach_ro`：业务库只读，不授予身份库任何权限。

    密码来源优先级：`--password` > `SKILLCOACH_RO_PASSWORD` > 随机生成（只打印一次）。
    已存在的角色默认**只校准权限、不改密码**；要轮换必须显式加 `--rotate-password`。
    融合 PG 里 `sc_app` 与身份库同实例但独立 database，权限仍按库隔离。
    """
    from app.core.config import get_settings

    rotate = bool(args.rotate_password)
    exists = repository.readonly_role_exists()
    need_password = (not exists) or rotate
    password = (args.password or os.environ.get("SKILLCOACH_RO_PASSWORD") or "").strip()
    generated = False
    if need_password and not password:
        password = _generate_password()
        generated = True
    database = urlparse(get_settings().database_url).path.lstrip("/") or "sc_app"
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", database):
        return _fail(f"数据库名不合法：{database}")
    try:
        repository.ensure_readonly_role(
            database=database,
            password=password if need_password else "",
            rotate_password=rotate,
        )
    except Exception as exc:  # noqa: BLE001 - CLI 要把真实原因打给人看
        return _fail(f"创建只读账号失败（{type(exc).__name__}）：{exc}")
    print("skillcoach_ro 已就绪：仅 CONNECT + 业务表 SELECT，无写权限。")
    if not exists:
        print("已创建角色，密码只在本次输出。")
    elif not rotate:
        print("角色已存在：仅校准权限，密码未变；如需轮换请加 --rotate-password")
    if generated:
        print(f"只读账号密码：{password}（只显示这一次，请立即转存）")
    print("身份库与业务库同实例但独立 database；该角色未获身份库 CONNECT。")
    return 0


def _sync_nexusflow_kb(args: argparse.Namespace) -> int:
    """把教程 / 题库同步进 NexusFlow 系统知识库。

    幂等：内容不变的文档由 ingestion 的 content_hash 去重，重复执行只会返回既有任务。
    `chapter_id` / `question_id` 写入 metadata，检索命中后前端可据此「点开即学 / 专项练习」。
    """
    from app.services.assessment import question_bank
    from app.services.retrieval import tutorial_seed

    documents: list[tuple[str, str, dict[str, str], str]] = []
    if args.kind in ("tutorial", "all"):
        for item in tutorial_seed.load_items():
            chapter_id = str(item.get("chapter_id") or "")
            section_id = str(item.get("section_id") or "")
            documents.append(
                (
                    "kb_sys_tutorials",
                    f"tutorial-{chapter_id}-{section_id}.md",
                    {
                        "source_type": "tutorial",
                        "chapter_id": chapter_id,
                        "section_id": section_id,
                        "provenance": str(item.get("provenance") or "self"),
                    },
                    _tutorial_markdown(item),
                )
            )
    if args.kind in ("question", "all"):
        for item in question_bank.load_seed():
            question_id = str(item.get("id") or "")
            documents.append(
                (
                    "kb_sys_questions",
                    f"question-{question_id}.md",
                    {
                        "source_type": "question",
                        "question_id": question_id,
                        "direction": str(item.get("direction") or ""),
                        "provenance": "self",
                    },
                    _question_markdown(item),
                )
            )

    if args.limit > 0:
        documents = documents[: args.limit]
    if args.dry_run:
        tutorials = sum(1 for doc in documents if doc[0] == "kb_sys_tutorials")
        print(f"待同步：教程 {tutorials} 条，题库 {len(documents) - tutorials} 条（dry-run，未上传）。")
        return 0
    if not documents:
        print("没有可同步的文档。")
        return 0

    base = args.base_url.rstrip("/")
    token, error = _nexusflow_token(base, args.admin_email)
    if error:
        return _fail(error)
    headers = {"Authorization": f"Bearer {token}"}
    created = duplicated = failed = 0
    try:
        with httpx.Client(timeout=60.0) as client:
            for index, (kb_id, file_name, metadata, markdown) in enumerate(documents, start=1):
                response: httpx.Response | None = None
                for attempt in range(SYNC_MAX_RETRIES + 1):
                    time.sleep(SYNC_INTERVAL_S)
                    response = client.post(
                        f"{base}/v1/files",
                        headers=headers,
                        data={"kb_id": kb_id, **metadata},
                        files={"file": (file_name, markdown.encode("utf-8"), "text/markdown")},
                    )
                    if response.status_code != 429:
                        break
                    # 429 是网关限流，不是内容错误：退避后重试，仍失败才记入 failures。
                    time.sleep(SYNC_RETRY_SLEEP_S * (attempt + 1))
                if response is None or response.status_code != 202:
                    failed += 1
                    print(
                        f"  失败：{file_name} HTTP {response.status_code if response else 'N/A'}",
                        file=sys.stderr,
                    )
                    continue
                body = response.json() or {}
                if body.get("created"):
                    created += 1
                else:
                    duplicated += 1
                if index % 50 == 0 or index == len(documents):
                    print(f"  进度：{index}/{len(documents)}")
    except httpx.HTTPError as exc:
        return _fail(f"同步中断（{type(exc).__name__}）：{base}")

    print(
        f"同步完成：新增 {created}，幂等跳过 {duplicated}，失败 {failed}"
        f"（共 {len(documents)} 条，KB=kb_sys_tutorials / kb_sys_questions）。"
    )
    return 0 if failed == 0 else 1


def _seed_demo_resume(args: argparse.Namespace) -> int:
    """把随仓库内置的示例简历与画像写入指定账号（幂等）。

    用途：全新部署 / 演示环境没有真实简历时，也能看到「画像 → 太傅」的完整链路。
    正文里的手机号与邮箱已脱敏（见 `app/seed/demo_resume.txt`），不携带真实联系方式；
    画像按同一份正文逐条给出可追溯的原文片段，不依赖模型生成。
    """
    email = normalize_email(args.email)
    user = repository.get_user_by_email(email)
    if user is None:
        return _fail(f"用户不存在：{email}")
    set_current_user_id(str(user["id"]))
    try:
        text = (SEED_DIR / "demo_resume.txt").read_text(encoding="utf-8")
        draft = ProfileDraft.model_validate(
            json.loads((SEED_DIR / "demo_profile.json").read_text(encoding="utf-8"))
        )
    except (OSError, ValueError) as exc:
        return _fail(f"内置体验数据不可用（{type(exc).__name__}），请检查 app/seed/")
    parsed = build_parsed(text)

    created_doc = created_profile = False
    if repository.get_document(DEMO_RESUME_ID) is None:
        repository.insert_document(
            ResumeMeta(
                resume_id=DEMO_RESUME_ID,
                file_name=DEMO_RESUME_FILE,
                chars=parsed.chars,
                sections=parsed.sections,
                source_type="docx",
            ),
            text,
            mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
        created_doc = True
    if repository.get_profile(DEMO_PROFILE_ID) is None:
        repository.insert_profile(
            Profile(
                id=DEMO_PROFILE_ID,
                resume_id=DEMO_RESUME_ID,
                updated_at=datetime.now(UTC).isoformat(),
                **draft.model_dump(),
            )
        )
        created_profile = True
    if not created_doc and not created_profile:
        print(f"体验数据已存在，无需重复写入：{email}")
        return 0
    print(f"已写入内置体验数据到 {email}：")
    print(
        f"  简历：{DEMO_RESUME_FILE}（{parsed.chars} 字 / {parsed.sections} 个章节）"
        f"{' 新增' if created_doc else ' 已存在'}"
    )
    print(
        f"  画像：{len(draft.skills)} 项技能 / {len(draft.projects)} 个项目"
        f"{' 新增' if created_profile else ' 已存在'}"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="产品管理员命令（r23）")
    sub = parser.add_subparsers(dest="command", required=True)

    create = sub.add_parser("create-user", help="创建账号并打印初始密码")
    create.add_argument("--email", required=True)
    create.add_argument("--name", default="")
    create.add_argument("--mode", choices=_MODES, default=KEY_MODE_OWN)
    create.add_argument("--id", default="", help="指定用户 id（如 default：接管存量数据）")
    create.set_defaults(func=_create_user)

    adopt = sub.add_parser("adopt-default", help="把 user_id='default' 的存量数据改挂到已有账号")
    adopt.add_argument("--email", required=True)
    adopt.set_defaults(func=_adopt_default)

    mode = sub.add_parser("set-mode", help="切换 own / shared Key 模式")
    mode.add_argument("--email", required=True)
    mode.add_argument("--mode", choices=_MODES, required=True)
    mode.set_defaults(func=_set_mode)

    disable = sub.add_parser("disable", help="停用账号（--undo 恢复）")
    disable.add_argument("--email", required=True)
    disable.add_argument("--undo", action="store_true")
    disable.set_defaults(func=_disable)

    reset = sub.add_parser("reset-password", help="重置密码并使其旧会话失效")
    reset.add_argument("--email", required=True)
    reset.set_defaults(func=_reset_password)

    listing = sub.add_parser("list", help="列出全部用户")
    listing.set_defaults(func=_list)

    # 只读自查：不建库、不写库，因此**不走** `_prepare_database()`（那会 bootstrap 并可能建库）。
    doctor = sub.add_parser("doctor", help="只读自查：配置来源 / 数据层 / AI 端点策略")
    doctor.set_defaults(func=_doctor)

    rebuild = sub.add_parser("rebuild-index", help="重建 RAG 向量索引（全量替换、幂等）")
    rebuild.add_argument(
        "--kind",
        choices=("question", "tutorial", "all"),
        default="all",
        help="重建范围：题库 / 教程 / 全部（默认 all）",
    )
    rebuild.set_defaults(func=_rebuild_index)

    export = sub.add_parser("export-users", help="导出本地账号快照（不含密码哈希）")
    export.add_argument("--out", required=True, help="输出 JSON 路径")
    export.set_defaults(func=_export_users)

    imports = sub.add_parser("import-users", help="把本地账号导入 NexusFlow（临时密码 + 强制改密）")
    imports.add_argument("--file", required=True, help="export-users 产出的 JSON")
    imports.add_argument("--admin-email", required=True, help="NexusFlow 管理员登录名")
    imports.add_argument("--base-url", default="http://127.0.0.1:8080", help="NexusFlow gateway 地址")
    imports.add_argument("--out", required=True, help="临时凭据输出 JSON 路径")
    imports.set_defaults(func=_import_users)

    sync = sub.add_parser(
        "sync-nexusflow-kb", help="把教程 / 题库同步进 NexusFlow 系统知识库（幂等）"
    )
    sync.add_argument(
        "--kind",
        choices=("question", "tutorial", "all"),
        default="all",
        help="同步范围（默认 all）",
    )
    sync.add_argument("--base-url", default="http://127.0.0.1:8080", help="NexusFlow gateway 地址")
    sync.add_argument("--admin-email", default="admin", help="NexusFlow 管理员登录名")
    sync.add_argument("--limit", type=int, default=0, help="只同步前 N 条（调试用，0=全部）")
    sync.add_argument("--dry-run", action="store_true", help="只统计数量，不上传")
    sync.set_defaults(func=_sync_nexusflow_kb)

    hook = sub.add_parser(
        "ensure-webhook", help="幂等创建 task.completed 订阅（简历解析结果回流）"
    )
    hook.add_argument("--base-url", default="http://127.0.0.1:8080", help="NexusFlow gateway 地址")
    hook.add_argument("--admin-email", default="admin", help="NexusFlow 管理员登录名")
    hook.set_defaults(func=_ensure_webhook)

    demo = sub.add_parser(
        "seed-demo-resume", help="写入内置体验数据（示例简历 + 画像，幂等）"
    )
    demo.add_argument("--email", required=True, help="接收体验数据的账号邮箱")
    demo.set_defaults(func=_seed_demo_resume)

    migrate = sub.add_parser(
        "migrate-users", help="把本地账号 id 与业务行重写到 NexusFlow 统一身份 id"
    )
    migrate.add_argument("--apply", action="store_true", help="真正写入（缺省只演练）")
    migrate.add_argument("--file", default="", help="离线身份快照 JSON（缺省调 NexusFlow API）")
    migrate.add_argument("--admin-email", default="admin", help="NexusFlow 管理员登录名")
    migrate.add_argument(
        "--base-url", default="", help="NexusFlow gateway 地址（缺省取 NEXUSFLOW_BASE_URL）"
    )
    migrate.set_defaults(func=_migrate_users)

    ro = sub.add_parser("ensure-readonly-role", help="创建 skillcoach_ro 只读账号（幂等）")
    ro.add_argument(
        "--password",
        default="",
        help="只读账号密码；缺省读 SKILLCOACH_RO_PASSWORD，再缺省随机生成",
    )
    ro.add_argument(
        "--rotate-password",
        action="store_true",
        help="角色已存在时也轮换密码（缺省只校准权限）",
    )
    ro.set_defaults(func=_ensure_readonly_role)

    args = parser.parse_args(argv)
    # import-users / sync-nexusflow-kb 只访问 NexusFlow，不需要本地库；
    # 其余命令都要先接上权威库。
    if args.command not in (
        "doctor",
        "import-users",
        "sync-nexusflow-kb",
        "ensure-webhook",
    ):
        _prepare_database()
    code = args.func(args)
    if (
        code == 0
        and args.command in _MUTATING_COMMANDS
        # migrate-users 缺省是 dry-run：没写库就不必重建副本。
        and (args.command != "migrate-users" or args.apply)
    ):
        _sync_replica()
    return code


def _prepare_database() -> None:
    """把 CLI 这个**独立进程**接到正确的权威库上，再执行业务命令。

    直接复用 `db.bootstrap()` —— 与后端服务启动是**同一套判定**：优先 PostgreSQL，
    不可用则接管 SQLite（完整副本 / 单机库），空库则新建单机库。这里不再自己判断一次，
    否则「服务起来了、建号却连不上库」这种割裂会反复出现。
    """
    db.bootstrap()


def _sync_replica() -> None:
    """独立进程写过主库后补齐兜底副本。

    这是单进程约束下唯一诚实的做法：服务进程察觉不到别处的写入，副本会不会落后
    只能由写入方负责。失败不算命令失败——PG 已经是事实源，下一次后端恢复会整库重建。
    """
    if db.is_standalone() or not db.replica_enabled():
        # 单机模式下 SQLite 本身就是权威库；副本关闭时根本没有拷贝对象。
        # 两种情况都不该打印「已同步 0 张表」让人以为同步出了问题。
        return
    try:
        counts = db.refresh_replica()
    except Exception as exc:  # noqa: BLE001 - 副本同步失败不该把已完成的写库翻成失败
        print(
            f"警告：兜底副本同步失败（{type(exc).__name__}），"
            "`/health` 可能仍显示 db_replica=ready；重启后端会整库重建",
            file=sys.stderr,
        )
        return
    print(f"兜底副本已同步：{len(counts)} 张表、{sum(counts.values())} 行")


if __name__ == "__main__":
    raise SystemExit(main())
