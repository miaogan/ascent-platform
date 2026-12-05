#!/usr/bin/env python3
"""Rebuild docs/e2e-scenarios/README.md from the committed scenario records."""

from __future__ import annotations

import re
import subprocess
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
DOC_ROOT = ROOT / "docs" / "e2e-scenarios"


def git(*args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    return result.stdout.strip() if result.returncode == 0 else "unknown"


def main() -> int:
    rows: list[dict[str, str | int]] = []
    screenshots = 0
    for path in sorted(DOC_ROOT.glob("[0-9][0-9]-*.md")):
        text = path.read_text(encoding="utf-8")
        scenario_dir = DOC_ROOT / path.stem
        existing_images = set(re.findall(r"!\[[^\]]*\]\(([^)]+\.png)\)", text))
        missing_images = [
            f"{scenario_dir.name}/{image.name}"
            for image in sorted(scenario_dir.glob("*.png"))
            if f"{scenario_dir.name}/{image.name}" not in existing_images
        ]
        if missing_images:
            additions = "\n\n".join(
                f"[![{Path(relative).stem.replace('-', ' ')}]({relative})]({relative})\n\n"
                f"截图：`{relative}` — {Path(relative).stem.replace('-', ' ')}"
                for relative in missing_images
            )
            marker = "\n## 复跑与自动化"
            text = text.replace(marker, f"\n{additions}{marker}", 1)
            path.write_text(text, encoding="utf-8")
        title_match = re.search(r"^#\s+\d+\s+·\s+(.+)$", text, re.MULTILINE)
        category_match = re.search(r"^- 类别：(.+)$", text, re.MULTILINE)
        target_match = re.search(r"^- 目标功能：(.+)$", text, re.MULTILINE)
        status_match = re.search(r"\*\*结论：(PASS|FAIL|BLOCKED)\*\*", text)
        images = re.findall(r"!\[[^\]]*\]\(([^)]+\.png)\)", text)
        screenshots += len(images)
        rows.append(
            {
                "number": path.name[:2],
                "file": path.name,
                "title": title_match.group(1) if title_match else path.stem,
                "category": category_match.group(1) if category_match else "未分类",
                "target": target_match.group(1) if target_match else "",
                "status": status_match.group(1) if status_match else "BLOCKED",
                "images": len(images),
            }
        )

    counts = Counter(str(row["status"]) for row in rows)
    grouped: dict[str, list[dict[str, str | int]]] = defaultdict(list)
    for row in rows:
        grouped[str(row["category"])].append(row)

    table = "\n".join(
        f"| ERIS21-{row['number']} | [{row['title']}]({row['file']}) | "
        f"{row['category']} | **{row['status']}** | {row['images']} |"
        for row in rows
    )
    coverage = "\n".join(
        f"- **{category}**："
        + "、".join(
            f"[ERIS21-{item['number']}]({item['file']})"
            for item in items
        )
        for category, items in sorted(grouped.items())
    )
    blocked = [
        f"ERIS21-{row['number']} {row['title']}"
        for row in rows
        if row["status"] == "BLOCKED"
    ]
    now = datetime.now(timezone.utc).isoformat()
    branch = git("branch", "--show-current")
    head = git("rev-parse", "HEAD")
    subject = git("log", "-1", "--format=%s")

    body = f"""# Ascent 全链路 E2E 验收

本目录的所有 Markdown 与 PNG 来自 `tests/e2e/eris21_full_e2e.py` 对测试分支实际启动
的融合栈和 HA 栈的操作。截图由 Playwright 捕获真实页面或本轮真实 HTTP 请求/响应
证据页；没有使用设计稿、历史截图、mock 页面或手工拼接结果。

## 运行基线

- 分支：`{branch}`
- Evidence harness commit：`{head}`
- Evidence harness subject：{subject}
- 索引生成时间（UTC）：`{now}`
- 单机入口：`http://127.0.0.1:8080`
- HA 入口：`http://127.0.0.1:18080`
- 数字人公开入口：`http://127.0.0.1:4173/demo`
- 场景总数：{len(rows)}
- PASS：**{counts.get('PASS', 0)}**
- FAIL：**{counts.get('FAIL', 0)}**
- BLOCKED：**{counts.get('BLOCKED', 0)}**
- 真实截图：{screenshots} 张

执行时先完成单机场景，再停止单机模型容器并单独启动双副本 HA，避免同一 8 GiB GPU
上两套 embedding/rerank 与 ASR 模型互相争抢。每一场景可独立复跑，最终状态以各场景
文档中的断言和截图为证据。

## 三个产品入口

| 入口 | 路由 | 身份/权限 | 主要 API |
| --- | --- | --- | --- |
| Ascent 学习者入口 | `/`、`/profile`、`/interview`、`/exam`、`/report`、`/learn`、`/practice`、`/search`、`/coach`、`/sandbox`、`/jd`、`/history`、`/versions`、`/archive`、`/settings` | HttpOnly RS256 JWT Cookie；管理员由 `permissions=["*"]` 判定 | `/api/*` |
| NexusFlow 内嵌控制台 | `/admin/engine/` 下的概览、文件、任务、搜索、问答、工作流、审批、沙箱、用户、审计、门禁、连接器、反馈、API Key、Webhook | Nginx `auth_request` 管理门禁；非管理员/未登录统一 404 | `/admin/engine/api/v1/*`、`/admin/engine/wf/*` |
| 数字人公开案例 | `/demo` | 公开绿色素材；不调用浏览器语音合成 | 同源 `/tts/capabilities`、`/tts/audio/speech` |

### 权限与失败边界

- 统一身份使用 RS256/JWKS；改密、停用、登出后的旧访问/刷新令牌必须立即失效。
- Redis 不可用时，依赖吊销/限流的受保护请求必须 fail-closed，不静默放行。
- Qdrant、LlamaIndex、embedding、rerank 或模型失败时返回
  `503 CAPABILITY_UNAVAILABLE`，不回退 legacy BM25、共现图、RRF-only 或本地索引。
- `/admin/engine/` 的未授权访问伪装为 404；管理员会话可无二次登录进入。
- 语音 provider 缺失或故障时返回结构化 `CAPABILITY_UNAVAILABLE`，不使用静音、
  fake ASR、EdgeTTS 或浏览器 `speechSynthesis`。

## 功能矩阵

| 场景 | 说明 | 类别 | 结论 | 截图 |
| --- | --- | --- | --- | --- |
{table}

## 覆盖映射

{coverage}

## 复跑命令

单机阶段：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/setup-local.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/local.ps1 -Action up
python tests/e2e/eris21_full_e2e.py --only 1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19
```

HA 阶段：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ./code_learning/scripts/ha/local_ha.ps1 -Action up -Replicas 2
python tests/e2e/eris21_full_e2e.py --only 20,21
python tests/e2e/reindex_evidence.py
python scripts/check-e2e-scenarios.py
```

数字人 `/demo` 需要额外启动 Kokoro 与 Vite preview：

```powershell
cd alt-cunningham/ldt-mvp
.\\.venv-tts\\Scripts\\python.exe scripts\\serve_kokoro.py --device cpu --offline --warm
cd ..\\ldt-mvp-desktop
npm run preview -- --host 127.0.0.1 --port 4173
```

## 未覆盖与限制

- `{"；".join(blocked) if blocked else "无"}` 保留为 BLOCKED；场景文档包含实际错误、
  截图和下一步，不把桌面端未启动写成通过。
- 截图不证明生产容量、公网 DNS/TLS、外部模型吞吐、云服务可用性或多可用区容灾。
- 本地 HA 验证跨副本正确性与故障恢复，不等同于生产 PostgreSQL/Redis/Qdrant/
  RabbitMQ 高可用承诺。
- 公开 `/demo` 已证明本轮文本→Kokoro WAV→音频驱动口型/表情→页面输出；它仍不是
  NexusFlow 实时对话接入，也不是实时流式 ASR。
- 服务令牌代跑时把审计/用量归属到真实学员仍是已知上线前边界。
"""
    (DOC_ROOT / "README.md").write_text(body, encoding="utf-8")
    print(
        f"Wrote ERIS-21 index: {len(rows)} scenarios, "
        f"{counts.get('PASS', 0)} pass, {counts.get('FAIL', 0)} fail, "
        f"{counts.get('BLOCKED', 0)} blocked, {screenshots} screenshots."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
