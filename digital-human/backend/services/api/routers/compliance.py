"""AI 生成内容标识路由（4 端点）。

法律依据：《人工智能生成合成内容标识办法》（2025-09-01 施行）。
  ① 显式标识 → ``/compliance/ai-label`` 下发文案与位置，前端常驻角标；
     ``/compliance/ai-label.svg`` 直接产一张角标图，OBS 加"浏览器源"就能叠加。
  ② 隐式标识 → ``/compliance/stamp`` 往成片文件里写元数据，
     ``/compliance/verify`` 做验收（有/没有、字段全不全）。

为什么文案由后端下发而不是前端写死
--------------------------------
标识是**合规事实**，不是 UI 装饰：换措辞、改位置应该是改配置+重启，不该让
每个页面各写一遍（写死就会出现"直播页有角标、另一个页面没有"这种漏标）。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from services.api import _app_ctx as api

router = APIRouter()

# 打标只允许动这两个目录下的文件：标识是"给导出的成片盖章"，
# 不是"给任意路径写字节"。放开路径等于给了一个任意文件写入原语。
_WRITABLE_DIRS = ("outputs", "out")

# 兜底配置缓存（键 = 配置文件绝对路径）。只读一份 yaml，不写回 _state。
_CFG_CACHE: dict[str, Any] = {}


def _cfg():
    """取 AppConfig；``_state["config"]`` 缺失时按 config_path 现读一份。

    为什么不直接 ``api._load_state()``：它的守卫是 ``if _state: return``——任何在
    首次请求前预置过 ``_state`` 的调用方都会让它整体短路。两个现实来源：
      * 测试夹具为了隔离 PG 预置 ``memory_path=":memory:"``（不能覆盖）；
      * lifespan 预置 ``loop``。
    结果就是 ``_state["config"]`` 永远不出现。这里独立读一份只读配置，
    不写回 ``_state``，避免搅动那套"预置即优先"的注入语义。
    """
    cfg = api._state.get("config")
    if cfg is not None:
        return cfg
    path = Path(api._state.get("config_path")
                or (api.ROOT / "configs" / "default.yaml"))
    key = str(path.resolve())
    if key in _CFG_CACHE:
        return _CFG_CACHE[key]
    try:
        from libs.config import load_config
        cfg = load_config(path)
    except Exception:                                  # noqa: BLE001
        # 配置坏了不该让"标识"这条合规链路整体 500——标识本身有模块默认值。
        cfg = None
    _CFG_CACHE[key] = cfg
    return cfg


def _label():
    """从配置取 AILabel；配置缺失时用模块默认（配置不是标识的前提）。"""
    from libs.compliance import AILabel
    c = getattr(_cfg(), "compliance", None)
    if not c or not getattr(c, "enabled", True):
        return None, c
    return AILabel(text=c.label_text, notice=c.notice_text, position=c.position,
                   opacity=float(c.opacity), font_px=int(c.font_px)), c


def _safe_target(raw: str) -> Path:
    p = Path(raw)
    if not p.is_absolute():
        p = api.ROOT / p
    try:
        resolved = p.resolve()
    except OSError as e:                                  # noqa: BLE001
        raise HTTPException(400, f"路径不可解析：{e}") from e
    allowed = [(api.ROOT / d).resolve() for d in _WRITABLE_DIRS]
    if not any(resolved == d or d in resolved.parents for d in allowed):
        raise HTTPException(
            400, f"只能给 {' / '.join(_WRITABLE_DIRS)} 目录下的文件打标识"
                 f"（收到 {resolved}）")
    if not resolved.is_file():
        raise HTTPException(404, f"文件不存在：{resolved}")
    return resolved


@router.get("/compliance/ai-label")
def ai_label() -> dict[str, Any]:
    """显式标识配置（公开端点：前端角标、OBS 叠加、外部检查脚本都要读）。

    含 ``audio`` 段：音频语音提示的开关/文案/间隔与"本场是否已播过"。
    画面角标之外单列一份，是因为音频标识不属于前端角标（前端读不到声音），
    但检查脚本需要一次拿到"视觉 + 听觉"两条显式标识的真实状态。
    """
    from libs.compliance import label_svg
    label, cfg = _label()
    audio = None
    try:
        # 本端点可能先于 _state["config"] 就绪被调用（公开端点/检查脚本），
        # 传现读的那份配置进去，状态才不会误报"关闭"。
        audio = api._audio_announcer(_cfg()).as_dict()       # noqa: SLF001
    except Exception:                                  # noqa: BLE001
        # 策略对象取不到不该让"标识"端点整体 500（角标信息仍然有价值）
        audio = None
    if label is None:
        # 关掉标识是明确的选择，如实回 enabled=false；不假装"已开启但没有文案"。
        return {"enabled": False, "spec": "ldt-ai-label/1", "audio": audio}
    return {"enabled": True, **label.as_dict(), "svg": label_svg(label),
            "audio": audio}


@router.get("/compliance/ai-label.svg")
def ai_label_svg(w: int = 320, h: int = 64) -> Response:
    """直接出角标图（OBS 浏览器源；也可当 <img src> 用）。"""
    from libs.compliance import label_svg
    label, _cfg = _label()
    if label is None:
        raise HTTPException(404, "标识已在配置中关闭（compliance.enabled=false）")
    svg = label_svg(label, width=max(80, min(1024, w)), height=max(24, min(256, h)))
    return Response(content=svg, media_type="image/svg+xml",
                    headers={"Cache-Control": "no-cache"})


class StampReq(BaseModel):
    path: str
    persona_id: str = ""
    note: str = ""


@router.post("/compliance/stamp")
def stamp(req: StampReq, request: Request) -> dict[str, Any]:
    """给 outputs/ 下的成片写隐式标识，并回读校验（写完没读到 = 没写成）。

    user+ 权限：这是"把产物标成 AI 生成"，与算力类操作同级；
    guest 只读体验不该能改产物字节。
    """
    from libs import compliance
    account, _role = api.require_role(request, api.ROLE_USER)
    label, cfg = _label()
    target = _safe_target(req.path)
    try:
        payload = compliance.stamp(
            target,
            label=label.text if label else compliance.DEFAULT_LABEL_TEXT,
            provider=getattr(cfg, "provider", compliance.DEFAULT_PROVIDER)
            or compliance.DEFAULT_PROVIDER,
            persona_id=req.persona_id, note=req.note)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    ok, why = compliance.verify(target)
    return {"ok": ok, "detail": why, "path": str(target),
            "account": account, "metadata": payload}


@router.get("/compliance/verify")
def verify(path: str) -> dict[str, Any]:
    """验收：文件是否带完整隐式标识。公开端点——合规检查不该要令牌。"""
    from libs import compliance
    target = _safe_target(path)
    ok, why = compliance.verify(target)
    meta = compliance.read(target)
    return {"ok": ok, "detail": why, "path": str(target), "metadata": meta}
