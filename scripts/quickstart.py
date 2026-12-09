#!/usr/bin/env python3
"""一键部署 Ascent 本地单节点融合栈。

这是 `scripts/setup-local.ps1` + `scripts/local.ps1` 的跨平台等价物，供 Linux 与
macOS 用户使用；Windows 上同样可用。行为与 PowerShell 版本保持一致：生成强随机
密钥、不覆盖已有配置、不打印任何密钥值。

用法：
    python scripts/quickstart.py                  # 源码构建 + 演示数据 + RAG 自检
    python scripts/quickstart.py --mode smoke     # 只启动并等待健康检查
    python scripts/quickstart.py --mode eval      # demo 自检 + 四组检索评测
    python scripts/quickstart.py --prebuilt       # 预构建镜像：跳过构建，首次约 3–5 分钟
    python scripts/quickstart.py --check          # 只做前置条件检查
    python scripts/quickstart.py --no-wait        # 启动后不等待健康检查
    python scripts/quickstart.py --status         # 查看状态
    python scripts/quickstart.py --down           # 停止并保留数据
    python scripts/quickstart.py --clean          # 停止并删除命名卷（破坏本地数据）

预构建模式默认从 ghcr.io 拉取镜像（公开仓库免费且无匿名限流），也可用 --registry 切到
Docker Hub 或私有仓库。命名空间与标签用 --namespace / --tag 指定。镜像由
scripts/push-images.py 发布。

前置条件：
    - Docker 与 Docker Compose v2（`docker compose` 子命令）
    - Python 3.9+ 且已安装 `cryptography`（生成 RS256 密钥用）
    - 建议 16 GiB Docker 内存和可用的 NVIDIA GPU；演示模式会启动本地 bge-m3
      嵌入与重排服务
    - demo/eval 模式需要 nexus-flow/deploy/.env 中配置真实的 OpenAI 兼容
      `RAG_LLM_*` 凭据；没有凭据时请用 smoke 模式并如实记录 RAG 验收未完成
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NEXUS = ROOT / "nexus-flow"
NEXUS_DEPLOY = NEXUS / "deploy"
NEXUS_ENV = NEXUS_DEPLOY / ".env"
NEXUS_EXAMPLE = NEXUS / ".env.production.example"
KEY_SCRIPT = NEXUS / "scripts" / "generate_jwt_keys.py"
SECRET_DIR = NEXUS_DEPLOY / "secrets"
PUBLIC_KEY_FILE = SECRET_DIR / "jwt_public_keys.json"
PRIVATE_KEY_FILE = SECRET_DIR / "jwt_signing_key.pem"
CODE_ENV = ROOT / "code-learning" / "backend" / ".env"
FUSION_ENV = ROOT / "code-learning" / "backend" / ".env.fusion"

NEXUS_COMPOSE = ["-f", str(NEXUS_DEPLOY / "docker-compose.yml")]
CODE_COMPOSE = [
    "-f", str(ROOT / "code-learning" / "docker-compose.yml"),
    "-f", str(ROOT / "code-learning" / "docker-compose.fusion.yml"),
]
# 预构建镜像覆盖层：叠加后 compose 改用镜像仓库里的镜像，跳过本地构建。
NEXUS_PREBUILT = ["-f", str(ROOT / "deploy" / "compose.prebuilt.yml")]
CODE_PREBUILT = ["-f", str(ROOT / "code-learning" / "docker-compose.prebuilt.yml")]
LOCAL_MODELS = ["--profile", "local-models"]

ENTRY_URL = "http://127.0.0.1:8080"
HEALTH_URL = f"{ENTRY_URL}/health"
GATEWAY_URL = "http://127.0.0.1:18080"
GATEWAY_HEALTH_URL = f"{GATEWAY_URL}/healthz"
DEFAULT_KID = "ascent-local-20261203"

# 模板里的占位值。只有完全等于这些值（或以 CHANGE_ME 开头）才视为"未设置"，
# 需要重新生成。不能用宽松的前缀匹配，否则以 postgres / nexusflow 开头的真实
# 密码会被误判并被覆盖。
UNSET_EXACT = {"", "admin123", "nexusflow", "postgres"}
UNSET_PREFIX = ("CHANGE_ME",)

ENV_LINE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$")


class SetupError(RuntimeError):
    """前置条件不满足或命令失败。"""


def new_secret(nbytes: int = 32) -> str:
    """生成 URL 安全的随机密钥（与 PowerShell 版 New-RandomSecret 等价）。"""
    return base64.urlsafe_b64encode(secrets.token_bytes(nbytes)).decode().rstrip("=")


def read_dotenv(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        match = ENV_LINE.match(line)
        if match:
            values[match.group(1)] = match.group(2)
    return values


def is_unset(value: str | None) -> bool:
    if value is None:
        return True
    stripped = value.strip()
    if stripped in UNSET_EXACT:
        return True
    return stripped.startswith(UNSET_PREFIX)


def set_dotenv_values(path: Path, values: dict[str, str]) -> None:
    """更新 .env 中指定键，保留其余行与顺序；缺失的键追加到末尾。"""
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    seen: set[str] = set()
    updated: list[str] = []
    for line in lines:
        match = ENV_LINE.match(line)
        if match and match.group(1) in values:
            name = match.group(1)
            seen.add(name)
            updated.append(f"{name}={values[name]}")
        else:
            updated.append(line)
    for name in sorted(values):
        if name not in seen:
            updated.append(f"{name}={values[name]}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(updated) + "\n", encoding="utf-8", newline="\n")


def run(
    cmd: list[str],
    *,
    cwd: Path = ROOT,
    capture: bool = False,
    check: bool = True,
) -> subprocess.CompletedProcess:
    print(f"  $ {' '.join(cmd)}")
    result = subprocess.run(
        cmd, check=False, cwd=cwd, text=True, capture_output=capture
    )
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise SetupError(f"命令失败（退出码 {result.returncode}）：{' '.join(cmd)}\n{detail}")
    return result


def compose(files: list[str], *args: str, capture: bool = False) -> subprocess.CompletedProcess:
    return run(
        ["docker", "compose", "--env-file", str(NEXUS_ENV), *files, *args],
        capture=capture,
    )


def check_prerequisites() -> list[str]:
    """返回缺失项列表；空列表表示满足。"""
    problems: list[str] = []

    if not shutil.which("docker"):
        problems.append("未找到 docker，请安装 Docker Engine 或 Docker Desktop。")
    else:
        probe = subprocess.run(
            ["docker", "compose", "version"],
            check=False,
            capture_output=True,
            text=True,
        )
        if probe.returncode != 0:
            problems.append("docker compose 不可用，需要 Compose v2（`docker compose` 子命令）。")
        info = subprocess.run(
            ["docker", "info", "--format", "{{.ServerVersion}}"],
            check=False,
            capture_output=True,
            text=True,
        )
        if info.returncode != 0:
            problems.append("Docker 守护进程未运行，请先启动 Docker。")

    try:
        import cryptography  # noqa: F401
    except ImportError:
        problems.append("缺少 Python 包 cryptography，请执行：pip install cryptography")

    if not NEXUS_EXAMPLE.is_file():
        problems.append(f"缺少配置模板：{NEXUS_EXAMPLE}")
    if not KEY_SCRIPT.is_file():
        problems.append(f"缺少密钥生成脚本：{KEY_SCRIPT}")
    if not NEXUS_ENV.is_file():
        # The template and generator are checked here; ensure_config creates the
        # real env after this preflight.
        pass

    return problems


def ensure_config(force: bool = False) -> None:
    """初始化本地配置：生成密钥与随机密码，不覆盖已有值，不打印密钥。"""
    if force or not NEXUS_ENV.is_file():
        shutil.copyfile(NEXUS_EXAMPLE, NEXUS_ENV)

    if force or not PRIVATE_KEY_FILE.is_file() or not PUBLIC_KEY_FILE.is_file():
        SECRET_DIR.mkdir(parents=True, exist_ok=True)
        run([sys.executable, str(KEY_SCRIPT), "--out-dir", str(SECRET_DIR), "--kid", DEFAULT_KID, "--force"])
    else:
        keys = json.loads(PUBLIC_KEY_FILE.read_text(encoding="utf-8"))
        kid = (keys.get("keys") or [{}])[0].get("kid", "")
        if not kid:
            raise SetupError(f"未在 {PUBLIC_KEY_FILE} 中找到活动 kid")

    current = read_dotenv(NEXUS_ENV)
    fusion = read_dotenv(FUSION_ENV)
    if not PUBLIC_KEY_FILE.is_file():
        raise SetupError(f"密钥生成失败：{PUBLIC_KEY_FILE} 不存在")
    kid = json.loads(PUBLIC_KEY_FILE.read_text(encoding="utf-8"))["keys"][0]["kid"]

    def pick(name: str, source: dict[str, str], generator, prefix: str = "") -> str:
        value = source.get(name)
        if is_unset(value):
            return prefix + generator()
        return value  # type: ignore[return-value]

    postgres_password = pick("POSTGRES_PASSWORD", current, lambda: new_secret(30))
    admin_password = pick("SEED_ADMIN_PASSWORD", current, lambda: new_secret(24), prefix="Ascent-")
    rabbitmq_password = pick("RABBITMQ_PASSWORD", current, lambda: new_secret(30))
    agent_token = pick("AGENT_HUB_ADMIN_TOKEN", current, lambda: new_secret(32))
    event_token = pick("WEBHOOK_EVENTS_TOKEN", current, lambda: new_secret(32))
    encryption_key = pick("WEBHOOK_ENCRYPTION_KEY", current, lambda: new_secret(32))
    speech_token = pick("SPEECH_SERVICE_TOKEN", current, lambda: new_secret(32))
    grafana_password = pick("GRAFANA_ADMIN_PASSWORD", current, lambda: new_secret(24))
    code_secret = pick("SECRET_KEY", fusion, lambda: new_secret(32))
    active_kid = current.get("JWT_ACTIVE_KID")
    if is_unset(active_kid):
        active_kid = kid

    nexus_values = {
        "APP_ENV": "prod",
        "STATE_DRIVER": "redis",
        "QUEUE_DRIVER": "rabbitmq",
        "TOKEN_BLACKLIST_DRIVER": "redis",
        "IDENTITY_DRIVER": "postgres",
        "SEED_TENANT_ID": "code_learning",
        "SEED_ADMIN_USERNAME": "admin",
        "SEED_ADMIN_PASSWORD": admin_password,
        "POSTGRES_PASSWORD": postgres_password,
        "RABBITMQ_PASSWORD": rabbitmq_password,
        "AGENT_HUB_ADMIN_TOKEN": agent_token,
        "AGENT_HUB_TOKEN": agent_token,
        "WEBHOOK_EVENTS_TOKEN": event_token,
        "WEBHOOK_ENCRYPTION_KEY": encryption_key,
        "SPEECH_SERVICE_TOKEN": speech_token,
        "WEBHOOK_ALLOW_PRIVATE": "true",
        "GRAFANA_ADMIN_PASSWORD": grafana_password,
        "GRAFANA_PG_PASSWORD": postgres_password,
        "JWT_ACTIVE_KID": active_kid,
        "JWT_PUBLIC_KEYS_HOST_FILE": "./secrets/jwt_public_keys.json",
        "JWT_SIGNING_KEY_HOST_FILE": "./secrets/jwt_signing_key.pem",
        "JWT_SECRET": "",
    }
    local_model_values = {
        "LLAMAINDEX_EMBEDDING_API_BASE": "http://local-embedding:80/v1",
        "LLAMAINDEX_EMBEDDING_API_KEY": "local-tei",
        "LLAMAINDEX_EMBEDDING_MODEL": "BAAI/bge-m3",
        "LLAMAINDEX_RERANK_URL": "http://local-rerank:80/rerank",
        "LLAMAINDEX_RERANK_MODEL": "BAAI/bge-reranker-v2-m3",
        "MEMORY_EMBEDDING_BASE_URL": "http://local-embedding:80/v1",
        "MEMORY_EMBEDDING_API_KEY": "local-tei",
        "MEMORY_EMBEDDING_MODEL": "BAAI/bge-m3",
        "MEMORY_EMBEDDING_DIM": "1024",
        "RERANK_URL": "http://local-rerank:80/rerank",
        "RERANK_PROTOCOL": "generic",
        "RERANK_MODEL": "BAAI/bge-reranker-v2-m3",
        "LLAMAINDEX_LIGHTRAG_EMBEDDING_DIM": "1024",
    }
    for name, value in local_model_values.items():
        if is_unset(current.get(name)):
            nexus_values[name] = value
    set_dotenv_values(NEXUS_ENV, nexus_values)

    set_dotenv_values(FUSION_ENV, {
        "DATABASE_URL": f"postgresql://nexusflow:{postgres_password}@postgres:5432/sc_app",
        "REDIS_URL": "redis://redis:6379/1",
        "NEXUSFLOW_ENABLED": "true",
        "AUTH_MODE": "jwt",
        "VECTOR_MODE": "nexusflow",
        "DB_REPLICA_ENABLED": "false",
        "RAG_SEED_TUTORIALS": "false",
        "RAG_SEED_QUESTIONS": "false",
        "NEXUSFLOW_BASE_URL": "http://gateway:8080",
        "NEXUSFLOW_SERVICE_TOKEN": "",
        "NEXUSFLOW_WEBHOOK_SECRET": event_token,
        "CORS_ORIGINS": "http://127.0.0.1:8080,http://localhost:8080,http://127.0.0.1:18080",
        "SECRET_KEY": code_secret,
    })

    set_dotenv_values(CODE_ENV, {
        "NEXUSFLOW_ENABLED": "true",
        "AUTH_MODE": "jwt",
        "VECTOR_MODE": "nexusflow",
        "DB_REPLICA_ENABLED": "false",
        "RAG_SEED_TUTORIALS": "false",
        "RAG_SEED_QUESTIONS": "false",
        "NEXUSFLOW_WEBHOOK_SECRET": event_token,
    })

    print("\n本地配置已就绪：")
    print(f"  NexusFlow env: {NEXUS_ENV}")
    print(f"  公钥:          {PUBLIC_KEY_FILE}")
    print(f"  融合 env:      {FUSION_ENV}")
    print("  密钥值未打印。初始管理员密码请从上述 .env 的 SEED_ADMIN_PASSWORD 读取。")


def wait_healthy(timeout: int = 900, interval: int = 10) -> bool:
    """轮询 Web 入口和 Gateway 健康检查，直到二者都返回 200。"""
    print(f"\n等待栈就绪（最长 {timeout // 60} 分钟）……")
    deadline = time.time() + timeout
    attempt = 0
    web_ready = False
    gateway_ready = False
    while time.time() < deadline:
        attempt += 1
        try:
            with urllib.request.urlopen(HEALTH_URL, timeout=5) as response:
                if response.status == 200:
                    web_ready = True
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
            pass
        try:
            with urllib.request.urlopen(GATEWAY_HEALTH_URL, timeout=5) as response:
                if response.status == 200:
                    gateway_ready = True
        except (urllib.error.URLError, TimeoutError, OSError):
            pass
        if web_ready and gateway_ready:
            print(f"  Web 入口与 Gateway 健康检查通过：{ENTRY_URL} / {GATEWAY_URL}")
            return True
        if attempt % 6 == 0:
            elapsed = int(time.time() - (deadline - timeout))
            print(f"  仍在等待（已 {elapsed}s）……首次构建可能需要 20–30 分钟")
        time.sleep(interval)
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="一键部署 Ascent 本地单节点融合栈")
    parser.add_argument(
        "--mode",
        choices=("smoke", "demo", "eval"),
        default="demo",
        help="smoke=只启动；demo=启动并加载/验证演示数据；eval=再跑四组检索评测",
    )
    parser.add_argument("--check", action="store_true", help="只检查前置条件")
    parser.add_argument("--force", action="store_true", help="强制重新生成配置与密钥")
    parser.add_argument("--no-wait", action="store_true", help="启动后不等待健康检查")
    parser.add_argument("--timeout", type=int, default=900, help="健康检查超时秒数（默认 900）")
    parser.add_argument("--status", action="store_true", help="查看栈状态")
    parser.add_argument("--down", action="store_true", help="停止并保留数据")
    parser.add_argument("--clean", action="store_true", help="停止并删除命名卷（破坏本地数据）")
    parser.add_argument(
        "--skip-local-models",
        action="store_true",
        help="不启动本地 bge-m3 嵌入/重排 profile（仅用于外部模型端点）",
    )
    parser.add_argument(
        "--skip-fault-drill",
        action="store_true",
        help="demo 自检时跳过停止/恢复 Qdrant 的失败关闭演练",
    )
    parser.add_argument(
        "--download-models",
        action="store_true",
        help="允许本地模型容器联网下载固定 revision；默认只使用 hf-cache",
    )
    parser.add_argument(
        "--prebuilt",
        action="store_true",
        help="使用预构建镜像，跳过本地构建（首次约 3–5 分钟）",
    )
    parser.add_argument(
        "--registry",
        default="ghcr.io",
        help="预构建镜像注册表（默认 ghcr.io）；留空或写 dockerhub 表示 Docker Hub",
    )
    parser.add_argument(
        "--namespace",
        default="miaogan",
        help="预构建镜像命名空间（默认 miaogan）",
    )
    parser.add_argument(
        "--tag",
        default="latest",
        help="预构建镜像标签（默认 latest）",
    )
    args = parser.parse_args(argv)

    os.environ["LOCAL_MODELS_OFFLINE"] = "false" if args.download_models else "true"
    os.environ["HITL_ENABLED"] = "true"
    os.environ["AGENT_HUB_HITL_ENABLED"] = "true"
    model_profile = [] if args.skip_local_models else LOCAL_MODELS
    nexus_files = model_profile + NEXUS_COMPOSE + (NEXUS_PREBUILT if args.prebuilt else [])
    code_files = model_profile + CODE_COMPOSE + (CODE_PREBUILT if args.prebuilt else [])
    registry = args.registry.strip().rstrip("/")
    if registry.lower() in {"dockerhub", "hub"}:
        registry = ""
    prefix = f"{registry}/{args.namespace}" if registry else args.namespace
    if args.prebuilt:
        # compose 的 ${VAR-default} 只在未设置时用默认值，这里显式写入以覆盖默认值。
        os.environ["ASCENT_IMAGE_PREFIX"] = prefix
        os.environ["ASCENT_IMAGE_TAG"] = args.tag

    problems = check_prerequisites()
    if problems:
        print("前置条件未满足：")
        for item in problems:
            print(f"  - {item}")
        return 2
    print("前置条件检查通过。")
    if args.check:
        return 0

    ensure_config(force=args.force)
    if args.mode in {"demo", "eval"}:
        configured = read_dotenv(NEXUS_ENV)
        if is_unset(configured.get("RAG_LLM_API_KEY")):
            raise SetupError(
                "demo/eval 需要真实 RAG_LLM_API_KEY；请在 nexus-flow/deploy/.env "
                "配置 OpenAI 兼容的 RAG_LLM_BASE_URL / RAG_LLM_API_KEY / "
                "RAG_LLM_MODEL，或先用 --mode smoke。"
            )

    if args.status:
        compose(nexus_files, "ps")
        compose(code_files, "ps")
        return 0
    if args.down:
        compose(code_files, "down", "--remove-orphans")
        compose(nexus_files, "down", "--remove-orphans")
        return 0
    if args.clean:
        print("即将删除本地栈及其命名卷，本地数据会被破坏。")
        compose(code_files, "down", "-v", "--remove-orphans")
        compose(nexus_files, "down", "-v", "--remove-orphans")
        return 0

    if args.prebuilt:
        print(f"\n使用预构建镜像：{prefix}/*:{args.tag}（跳过本地构建）")
        print("启动 NexusFlow 平台（13 个镜像，从镜像仓库拉取）……")
        compose(nexus_files, "up", "-d")
        print("\n启动学习者应用（2 个镜像，从镜像仓库拉取）……")
        compose(code_files, "up", "-d")
    else:
        print("\n启动 NexusFlow 平台（13 个镜像，首次构建较慢）……")
        compose(nexus_files, "up", "-d", "--build")
        print("\n启动学习者应用（2 个镜像）……")
        compose(code_files, "up", "-d", "--build")

    if args.no_wait:
        print(f"\n已启动。入口：{ENTRY_URL}")
        print("可用 `python scripts/quickstart.py --status` 查看状态。")
        return 0

    if not wait_healthy(timeout=args.timeout):
        print(f"\n在 {args.timeout}s 内未通过健康检查。")
        print("排查：python scripts/quickstart.py --status")
        print("      docker compose -f nexus-flow/deploy/docker-compose.yml logs --tail=80")
        return 1

    os.environ["NF_GATEWAY"] = GATEWAY_URL
    if args.mode in {"demo", "eval"}:
        print("\n导入幂等演示数据（知识库、文档、记忆、审批和审计）……")
        run([sys.executable, str(NEXUS / "scripts" / "seed_demo_data.py")])
        print("\n执行真实 RAG、记忆、租户隔离与失败关闭自检……")
        selfcheck_cmd = [
            sys.executable,
            str(NEXUS / "scripts" / "demo_selfcheck.py"),
            "--base-url",
            GATEWAY_URL,
        ]
        if args.skip_fault_drill:
            selfcheck_cmd.append("--skip-fault-drill")
        run(selfcheck_cmd, cwd=NEXUS)

    if args.mode == "eval":
        print("\n运行关键词、语义、混合和混合+重排四组金标评测……")
        embedding_model = read_dotenv(NEXUS_ENV).get(
            "LLAMAINDEX_EMBEDDING_MODEL", "BAAI/bge-m3"
        )
        rerank_model = read_dotenv(NEXUS_ENV).get(
            "RERANK_MODEL", "BAAI/bge-reranker-v2-m3"
        )
        for mode in ("keyword", "semantic", "hybrid", "hybrid-rerank"):
            cmd = [
                sys.executable,
                "eval/rag_eval.py",
                "--base-url",
                GATEWAY_URL,
                "--kb-name",
                "示例知识库",
                "--mode",
                mode,
                "--k",
                "5",
                "--embedding-model",
                embedding_model,
                "--rerank-model",
                rerank_model,
                "--report",
                f"eval/report-{mode}.json",
            ]
            if mode == "hybrid-rerank":
                cmd.append("--with-chat")
            run(cmd, cwd=NEXUS)

    print(f"\n部署完成。Web 入口：{ENTRY_URL}")
    print(f"Gateway API：{GATEWAY_URL}")
    print("默认用户名为 admin；初始密码见 nexus-flow/deploy/.env 的 SEED_ADMIN_PASSWORD。")
    print("本地演示账号 demo-viewer / demo-editor 的密码为 Demo@12345，仅限本机。")
    print("停止保留数据：python scripts/quickstart.py --down")
    print("停止并删除卷：python scripts/quickstart.py --clean")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SetupError as error:
        print(f"\n错误：{error}", file=sys.stderr)
        raise SystemExit(1)
    except KeyboardInterrupt:
        print("\n已中断。", file=sys.stderr)
        raise SystemExit(130)
