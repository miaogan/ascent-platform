"""epic/blend 阶段 5：NexusFlow `task.completed` Webhook 接收端。

三条硬边界：

- **服务间调用，不走登录态**：鉴权只认 HMAC 共享密钥（`NEXUSFLOW_WEBHOOK_SECRET`），
  未配置时端点伪装成 404，不暴露「这里有个接收器」；
- **验签 + 时间窗**：`X-NexusFlow-Signature` 格式与 NexusFlow 侧逐字一致
  （`sha256=<hex>`，对原始 body 计算）；`X-NexusFlow-Timestamp` 与服务端相差超过
  300s 直接拒绝，缩小重放窗口；
- **幂等**：`task_id` 是唯一键，Webhook 重试 / 死信重放只落第一份，重复投递仍返回 204。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time

from fastapi import APIRouter, Request, Response

from app.core import repository
from app.core.config import get_settings
from app.core.errors import FORBIDDEN, NOT_FOUND, VALIDATION_ERROR, AppError

#: 允许的事件时间偏差（秒）。与文档 §3.6 的时间戳防重放口径一致。
MAX_CLOCK_SKEW_S = 300
#: `status` 闭集：拼错的状态会让后续聚合静默漏数据，入口直接拒绝。
_TASK_STATUSES = frozenset({"succeeded", "failed"})

router = APIRouter(prefix="/api/webhooks", tags=["webhooks"])


def _verify_signature(secret: str, body: bytes, signature: str) -> bool:
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return bool(signature) and hmac.compare_digest(expected, signature)


@router.post("/nexusflow/task-completed", status_code=204, include_in_schema=False)
async def nexusflow_task_completed(request: Request) -> Response:
    secret = get_settings().nexusflow_webhook_secret.strip()
    if not secret:
        raise AppError(NOT_FOUND, "请求的资源不存在", status=404)

    body = await request.body()
    signature = request.headers.get("x-nexusflow-signature", "").strip()
    if not _verify_signature(secret, body, signature):
        raise AppError(FORBIDDEN, "事件签名校验失败", status=403)

    try:
        timestamp = int(request.headers.get("x-nexusflow-timestamp", ""))
    except ValueError as exc:
        raise AppError(FORBIDDEN, "事件时间戳缺失或格式不正确", status=403) from exc
    if abs(time.time() - timestamp) > MAX_CLOCK_SKEW_S:
        raise AppError(FORBIDDEN, "事件时间戳超出允许窗口", status=403)

    try:
        payload = json.loads(body)
    except ValueError as exc:
        raise AppError(VALIDATION_ERROR, "事件载荷不是合法 JSON", status=400) from exc
    if not isinstance(payload, dict):
        raise AppError(VALIDATION_ERROR, "事件载荷必须是 JSON 对象", status=400)
    # NexusFlow 控制台的「测试投递」是 webhook.test（data 为空）：只回 204，
    # 不写任务事件，避免把一次连通性测试记成业务事实。
    if str(payload.get("type") or "") == "webhook.test":
        return Response(status_code=204)
    # NexusFlow 统一事件包是 {id, type, tenant_id, created_at, data:{业务字段}}；
    # 早期直发形态则是业务字段直接在顶层。两种都兼容，业务字段以 data 为准。
    data = payload.get("data")
    if isinstance(data, dict):
        merged = dict(data)
        merged.setdefault("event", str(payload.get("type") or "task.completed"))
        payload = merged

    task_id = str(payload.get("task_id") or "").strip()
    event = str(payload.get("event") or "task.completed").strip()
    status = str(payload.get("status") or "").strip()
    # task.failed is a distinct lifecycle event and does not repeat a status
    # field in its payload. Derive the terminal state from the event name so
    # the owner can persist the failure without entering a 400/retry loop.
    if not status and event == "task.failed":
        status = "failed"
    if not task_id or status not in _TASK_STATUSES:
        raise AppError(
            VALIDATION_ERROR, "事件载荷缺少 task_id 或 status 不在闭集内", status=400
        )

    metadata = payload.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}
    repository.insert_nf_task_event(
        task_id=task_id,
        event=event,
        status=status,
        kb_id=str(payload.get("kb_id") or ""),
        doc_id=str(payload.get("doc_id") or ""),
        file_name=str(payload.get("file_name") or ""),
        error=str(payload.get("error") or ""),
        metadata={str(key): value for key, value in metadata.items()},
        completed_at=str(payload.get("completed_at") or ""),
    )
    return Response(status_code=204)
