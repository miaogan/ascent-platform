"""ACE-Step REST 客户端（曲风改造 / cover）。

为什么只用标准库：主服务运行在 cosyvoice 环境（Python 3.10），项目对驱动层
有「零新依赖」纪律；ACE-Step 自己跑在独立便携环境里，两边通过 HTTP 交互。
本模块只发请求/轮询/下载，不 import 任何 ACE-Step 代码。

服务端接口（ACE-Step v1.5）：
    POST /release_task   multipart：task_type=cover + src_audio + prompt ...
    POST /query_result   {"task_id_list": [id]}，status 0/1/2 = 进行中/成功/失败
    GET  /v1/audio       ?path=<结果里的 file 字段>
    GET  /health

失败一律抛 :class:`AceStepError`，由上层决定「如实报错」还是降级——
这里不搞静默回退（与项目其余引擎层同一纪律）。
"""
from __future__ import annotations

import io
import json
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any

DEFAULT_BASE_URL = "http://127.0.0.1:8001"

# 本地服务：不要走系统代理，否则 127.0.0.1 可能被 7890 代理拦一下。
_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class AceStepError(RuntimeError):
    """ACE-Step 服务不可用 / 任务失败 / 返回格式异常。"""


def _open(req: urllib.request.Request, timeout: float):
    try:
        return _LOCAL_OPENER.open(req, timeout=timeout)
    except urllib.error.HTTPError as exc:                   # noqa: PERF203
        detail = exc.read().decode("utf-8", "replace")[:500]
        raise AceStepError("ACE-Step HTTP %s: %s" % (exc.code, detail)) from exc
    except Exception as exc:                                # noqa: BLE001
        raise AceStepError("ACE-Step 连接失败: %s" % exc) from exc


def _parse_json(resp) -> dict[str, Any]:
    """读响应体并解析 JSON；非 JSON（反代/网关的 HTML 错误页）统一转 AceStepError。

    文件头承诺「失败一律抛 AceStepError」，裸 json.JSONDecodeError 会让上层
    （restyle.py 的 ``except AceStepError``）漏成 traceback。
    """
    body = resp.read().decode("utf-8", "replace")
    try:
        obj = json.loads(body)
    except json.JSONDecodeError as exc:
        raise AceStepError(
            "ACE-Step 返回非 JSON（%s）：%s" % (exc, body[:200])) from exc
    if not isinstance(obj, dict):
        raise AceStepError("ACE-Step 返回非预期 JSON：%r" % (obj,))
    return obj


def health(base_url: str = DEFAULT_BASE_URL, timeout: float = 3.0) -> dict[str, Any]:
    """探活。返回 health data；连不上抛 AceStepError。"""
    url = base_url.rstrip("/") + "/health"
    with _open(urllib.request.Request(url, method="GET"), timeout) as resp:
        obj = _parse_json(resp)
    if obj.get("code") not in (None, 200):
        raise AceStepError("ACE-Step health 异常: %s" % obj.get("error"))
    return obj.get("data") or {}


def _multipart(fields: dict[str, str],
               files: dict[str, Path]) -> tuple[bytes, str]:
    boundary = "----ldtrestyle" + uuid.uuid4().hex
    buf = io.BytesIO()
    for key, value in fields.items():
        buf.write(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n"
                   % (boundary, key)).encode("utf-8"))
        buf.write(str(value).encode("utf-8"))
        buf.write(b"\r\n")
    for key, path in files.items():
        path = Path(path)
        buf.write(("--%s\r\nContent-Disposition: form-data; name=\"%s\"; "
                   "filename=\"%s\"\r\nContent-Type: application/octet-stream"
                   "\r\n\r\n" % (boundary, key, path.name)).encode("utf-8"))
        buf.write(path.read_bytes())
        buf.write(b"\r\n")
    buf.write(("--%s--\r\n" % boundary).encode("utf-8"))
    return buf.getvalue(), "multipart/form-data; boundary=%s" % boundary


def submit_cover(src_path: str | Path, caption: str, *,
                 strength: float = 0.55, duration: float | None = None,
                 instrumental: bool = True,
                 base_url: str = DEFAULT_BASE_URL,
                 model: str | None = None,
                 api_key: str | None = None,
                 timeout: float = 180.0) -> str:
    """提交 cover 任务，返回 task_id。

    ``instrumental=True``：只生成伴奏（保留我们的演唱人声）；
    源音频应传「伴奏」而不是整首歌。
    """
    src = Path(src_path)
    if not src.is_file():
        raise AceStepError("源音频不存在: %s" % src)
    fields = {
        "task_type": "cover",
        "prompt": caption,
        "audio_cover_strength": "%.3f" % float(strength),
        "audio_format": "wav",
    }
    if instrumental:
        fields["instrumental"] = "true"
    if duration and duration > 0:
        fields["audio_duration"] = "%.3f" % float(duration)
    if model:
        fields["model"] = model
    body, content_type = _multipart(fields, {"src_audio": src})
    headers = {"Content-Type": content_type}
    if api_key:
        headers["Authorization"] = "Bearer %s" % api_key
    req = urllib.request.Request(base_url.rstrip("/") + "/release_task",
                                 data=body, headers=headers, method="POST")
    with _open(req, timeout) as resp:
        obj = _parse_json(resp)
    if obj.get("code") not in (None, 200) or obj.get("error"):
        raise AceStepError("提交任务失败: %s" % (obj.get("error") or obj))
    task_id = (obj.get("data") or {}).get("task_id")
    if not task_id:
        raise AceStepError("提交任务未返回 task_id: %r" % obj)
    return str(task_id)


def query_task(task_id: str, *,
               base_url: str = DEFAULT_BASE_URL,
               api_key: str | None = None,
               timeout: float = 30.0) -> dict[str, Any] | None:
    """查询单个任务；没有该任务返回 None。"""
    payload = json.dumps({"task_id_list": [task_id]}).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = "Bearer %s" % api_key
    req = urllib.request.Request(base_url.rstrip("/") + "/query_result",
                                 data=payload, headers=headers, method="POST")
    with _open(req, timeout) as resp:
        obj = _parse_json(resp)
    if obj.get("code") not in (None, 200) or obj.get("error"):
        raise AceStepError("查询任务失败: %s" % (obj.get("error") or obj))
    for item in obj.get("data") or []:
        if str(item.get("task_id")) == str(task_id):
            return item
    return None


def wait_task(task_id: str, *,
              base_url: str = DEFAULT_BASE_URL,
              api_key: str | None = None,
              poll_s: float = 2.0,
              timeout_s: float = 1800.0,
              on_progress=None) -> dict[str, Any]:
    """轮询到成功/失败；返回成功任务的原始 item（未解析 result）。"""
    t0 = time.time()
    last_status = None
    while True:
        item = query_task(task_id, base_url=base_url, api_key=api_key)
        elapsed = time.time() - t0
        if item is None:
            if elapsed > timeout_s:
                raise AceStepError("任务 %s 轮询超时（%.0fs）" % (task_id, elapsed))
        else:
            status = item.get("status")
            if status != last_status and on_progress:
                on_progress(status, elapsed)
            last_status = status
            if status == 1:
                return item
            if status == 2:
                raise AceStepError("任务 %s 失败: %s"
                                   % (task_id, item.get("result") or item))
        if elapsed > timeout_s:
            raise AceStepError("任务 %s 超时（%.0fs）" % (task_id, elapsed))
        time.sleep(max(0.5, poll_s))


def parse_result(item: dict[str, Any]) -> dict[str, Any]:
    """解析任务 item 里的 result（JSON 字符串），返回第一条结果。"""
    raw = item.get("result")
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise AceStepError("结果不是合法 JSON: %r" % raw[:200]) from exc
    else:
        data = raw
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list) or not data:
        raise AceStepError("结果为空: %r" % (item,))
    first = data[0]
    if not isinstance(first, dict) or not first.get("file"):
        raise AceStepError("结果缺少 file 字段: %r" % (first,))
    return first


def download_audio(file_ref: str, out_path: str | Path, *,
                   base_url: str = DEFAULT_BASE_URL,
                   timeout: float = 300.0) -> Path:
    """把结果里的 ``file`` 字段（/v1/audio?path=...）下载为本地文件。"""
    url = file_ref if file_ref.startswith("http") else base_url.rstrip("/") + file_ref
    with _open(urllib.request.Request(url, method="GET"), timeout) as resp:
        data = resp.read()
    if not data:
        raise AceStepError("下载到空音频: %s" % url)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    return out


def restyle(src_path: str | Path, out_path: str | Path, *, caption: str,
            strength: float = 0.55, duration: float | None = None,
            instrumental: bool = True,
            base_url: str = DEFAULT_BASE_URL,
            model: str | None = None, api_key: str | None = None,
            poll_s: float = 2.0, timeout_s: float = 1800.0,
            on_progress=None) -> dict[str, Any]:
    """端到端：提交 cover → 轮询 → 下载 → 返回元数据。"""
    t0 = time.time()
    task_id = submit_cover(src_path, caption, strength=strength,
                           duration=duration, instrumental=instrumental,
                           base_url=base_url, model=model, api_key=api_key)
    item = wait_task(task_id, base_url=base_url, api_key=api_key,
                     poll_s=poll_s, timeout_s=timeout_s,
                     on_progress=on_progress)
    first = parse_result(item)
    out = download_audio(first["file"], out_path, base_url=base_url,
                         timeout=min(float(timeout_s), 300.0))
    return {
        "task_id": task_id,
        "elapsed_s": round(time.time() - t0, 2),
        "out": str(out),
        "file": first.get("file"),
        "metas": first.get("metas") or {},
        "generation_info": first.get("generation_info") or "",
        "seed_value": first.get("seed_value") or "",
    }
