#!/usr/bin/env python3
"""把本地已构建的 Ascent 镜像打标签并推送到容器镜像仓库。

仓库默认从源码构建镜像。本脚本用于把已构建好的镜像发布到镜像仓库，让其他人可以
直接拉取，省掉首次 20–30 分钟的构建时间。

只推送单节点栈实际需要的 15 个镜像；GPU 语音镜像（faster-whisper、kokoro-tts）
体积巨大且属于可选的本地语音能力，默认排除。

支持两个注册表：
    - GitHub Container Registry：加 --registry ghcr，路径为 ghcr.io/<namespace>/<image>
    - Docker Hub：默认（留空或 --registry dockerhub），路径为 <namespace>/<image>

关于 ghcr.io：公开仓库的存储与流量免费且无限制，比 Docker Hub 的匿名限流更适合
公开分发，所以预构建部署默认从 ghcr.io 拉取。

关于路径与可见性（重要）：
    - 命令行推送的包默认 private 且不关联仓库，即使标签里的命名空间与仓库同名。
    - 包可见性没有 REST/GraphQL 接口，只能在网页手工改，且改公开不可逆。
    - 因此首次发布必须由 .github/workflows/publish-images.yml 用 GITHUB_TOKEN
      建立包（自动关联仓库且默认公开），本脚本再用 --repo-path 推真实镜像覆盖。
    - 用户级路径（不带 --repo-path）推上去的包是 private，外部用户无法拉取。

用法：
    python scripts/push-images.py --namespace miaogan --registry ghcr --repo-path ascent-platform
    python scripts/push-images.py --namespace miaogan
    python scripts/push-images.py --namespace miaogan --registry ghcr --repo-path ascent-platform --tag v0.2.0
    python scripts/push-images.py --namespace miaogan --registry ghcr --repo-path ascent-platform --dry-run
    python scripts/push-images.py --namespace miaogan --registry ghcr --repo-path ascent-platform --only gateway,web
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys

# compose 期望的本地镜像名 -> 发布后的仓库名。
#
# nexus-flow 的服务大多没有显式 image 名，compose 会用「项目名-服务名」生成本地镜像
# （项目名来自目录 nexus-flow）。agent-hub 显式指定了 nexusflow/agent-hub:local。
# code-learning 的服务同理，项目名为 ascent-single。
NEXUS_IMAGES = {
    "gateway": "nexusflow-gateway",
    "llm-gateway": "nexusflow-llm-gateway",
    "auth-service": "nexusflow-auth-service",
    "user-service": "nexusflow-user-service",
    "ingestion": "nexusflow-ingestion",
    "processing-worker": "nexusflow-processing-worker",
    "sandbox-execution": "nexusflow-sandbox-execution",
    "query-service": "nexusflow-query-service",
    "workflow-engine": "nexusflow-workflow-engine",
    "speech-service": "nexusflow-speech-service",
    "llamaindex": "nexusflow-llamaindex",
    "web": "nexusflow-web",
}
CODE_IMAGES = {
    "backend": "ascent-single-backend",
    "frontend": "ascent-single-frontend",
}
# agent-hub 的本地镜像名与上述规则不同，单独映射；发布名统一到 nexusflow-agent-hub。
LOCAL_OVERRIDES = {"agent-hub": "nexusflow/agent-hub:local"}
REMOTE_OVERRIDES = {"agent-hub": "nexusflow-agent-hub"}

# 可选的 GPU 语音镜像：体积 34–36 GB，不随默认发布推送。
EXCLUDED = {"faster-whisper", "kokoro-tts"}

# 常用注册表的简写，避免用户必须记住完整主机名。
REGISTRY_ALIASES = {"ghcr": "ghcr.io", "dockerhub": "", "hub": ""}

# 每个镜像的推送尝试次数（含首次）。大镜像偶发的传输末尾失败重试即可恢复。
PUSH_ATTEMPTS = 3

SIZE_RE = re.compile(r"([\d.]+)\s*(B|kB|MB|GB)")


def normalize_registry(value: str) -> str:
    """把 --registry 的取值规范成完整主机名（空串表示 Docker Hub）。"""
    key = (value or "").strip().lower().rstrip("/")
    if key in REGISTRY_ALIASES:
        return REGISTRY_ALIASES[key]
    if key and "." not in key and ":" not in key and key != "localhost":
        # 裸单词（如 ghcr）不是合法主机名，交给别名表之外的情况直接报错更安全。
        raise SystemExit(
            f"无法识别的注册表 {value!r}。可用：ghcr（ghcr.io）、dockerhub（留空），"
            "或直接写完整主机名，例如 ghcr.io、registry.example.com:5000"
        )
    return key


def run(cmd: list[str], *, capture: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, text=True, capture_output=capture)


def local_image(service: str) -> str:
    if service in LOCAL_OVERRIDES:
        return LOCAL_OVERRIDES[service]
    base = NEXUS_IMAGES.get(service) or CODE_IMAGES[service]
    return f"{base}:latest"


def remote_image(namespace: str, service: str, tag: str, registry: str = "", repo_path: str = "") -> str:
    """拼出发布后的镜像引用。

    repo_path 非空时生成仓库级路径（ghcr.io/<owner>/<repo>/<image>），这是
    GitHub Actions 用 GITHUB_TOKEN 推送时自动关联仓库所用的形式；为空则是
    用户级路径（<registry>/<namespace>/<image>）。
    """
    base = REMOTE_OVERRIDES.get(service) or NEXUS_IMAGES.get(service) or CODE_IMAGES[service]
    prefix = f"{registry}/" if registry else ""
    if repo_path:
        return f"{prefix}{namespace}/{repo_path}/{base}:{tag}"
    return f"{prefix}{namespace}/{base}:{tag}"


def image_exists(ref: str) -> bool:
    probe = run(["docker", "image", "inspect", ref], capture=True)
    return probe.returncode == 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="推送 Ascent 镜像到 Docker Hub")
    parser.add_argument("--namespace", required=True, help="Docker Hub 命名空间，例如 miaogan")
    parser.add_argument("--tag", default="latest", help="目标标签（默认 latest）")
    parser.add_argument(
        "--registry",
        default="",
        help="注册表前缀，例如 ghcr（等价 ghcr.io）；留空或 dockerhub 表示 Docker Hub",
    )
    parser.add_argument(
        "--repo-path",
        default="",
        help=(
            "仓库级路径段，例如 ascent-platform，生成 ghcr.io/<namespace>/<repo-path>/<image>；"
            "需与 .github/workflows/publish-images.yml 建立的包路径一致"
        ),
    )
    parser.add_argument("--only", default="", help="只推送指定服务，逗号分隔")
    parser.add_argument("--dry-run", action="store_true", help="只打印将要执行的操作")
    args = parser.parse_args(argv)
    registry = normalize_registry(args.registry)
    repo_path = args.repo_path.strip().strip("/")

    services = list(NEXUS_IMAGES) + list(CODE_IMAGES) + list(LOCAL_OVERRIDES)
    if args.only:
        wanted = {s.strip() for s in args.only.split(",") if s.strip()}
        unknown = wanted - set(services)
        if unknown:
            print(f"未知服务：{sorted(unknown)}", file=sys.stderr)
            print(f"可选：{sorted(services)}", file=sys.stderr)
            return 2
        services = [s for s in services if s in wanted]

    prefix = f"{registry}/" if registry else ""
    scope = f"{args.namespace}/{repo_path}" if repo_path else args.namespace
    print(f"目标：{prefix}{scope}/*:{args.tag}")
    print(f"排除（可选 GPU 语音能力）：{sorted(EXCLUDED)}\n")

    missing: list[str] = []
    pushed: list[str] = []
    failed: list[str] = []

    for service in services:
        src = local_image(service)
        dst = remote_image(args.namespace, service, args.tag, registry, repo_path)
        if not image_exists(src):
            missing.append(f"{service}（本地缺少 {src}）")
            continue
        if args.dry_run:
            print(f"  [dry-run] {src} -> {dst}")
            continue
        tag = run(["docker", "tag", src, dst], capture=True)
        if tag.returncode != 0:
            failed.append(f"{service}：打标签失败 {(tag.stderr or '').strip()}")
            continue
        print(f"  推送 {dst} ……")
        # 大镜像推送常在传输末尾因网络抖动返回非零，而层其实已经传完（重试时全是
        # Layer already exists）。因此失败后自动重试，避免把「假失败」报给用户。
        last_detail = ""
        ok = False
        for attempt in range(1, PUSH_ATTEMPTS + 1):
            push = run(["docker", "push", dst], capture=True)
            if push.returncode == 0:
                ok = True
                break
            detail = ((push.stderr or "") + (push.stdout or "")).strip()
            tail = detail.splitlines()[-3:] if detail else ["(无输出)"]
            last_detail = " / ".join(line.strip() for line in tail)
            if attempt < PUSH_ATTEMPTS:
                print(f"    第 {attempt} 次失败（{last_detail}），重试……")
        if ok:
            pushed.append(dst)
        else:
            failed.append(f"{service}：推送失败（重试 {PUSH_ATTEMPTS} 次）{last_detail}")

    print()
    if args.dry_run:
        print(f"dry-run 完成，共 {len(services)} 个服务。")
        return 0
    print(f"成功 {len(pushed)} 个，失败 {len(failed)} 个，缺失 {len(missing)} 个。")
    if missing:
        print("\n本地缺少镜像（先运行 python scripts/quickstart.py 构建）：")
        for item in missing:
            print(f"  - {item}")
    if failed:
        print("\n推送失败：")
        for item in failed:
            print(f"  - {item}")
        return 1
    if missing:
        return 1
    print("\n全部推送完成。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
