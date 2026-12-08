"""明天沙箱 + 审核器人格（三备份容灾 · 批 4）。

设计文档 ../docs/research/persona-tri-backup-design.md §2.3/§7-①/§7-⑤/§8 批 4：
  明天（tomorrow）= 试验沙箱：可改人格参数甚至决策逻辑，但**隔离运行、
  不对外曝光**；改动必须经审核器自动预审 + 人工终审才并入「今天」；
  试验失败整份丢弃，零污染。
  审核器人格（reviewer，§7-① 用户拍板）：专职安全审核，对明天档 diff
  自动预审（安全不变量 + 红线 + 合理性），预审通过再交人终审——人只看
  审核器放行的、带理由的 diff，审核负担大幅下降。审核器自身改动 100% 人工审。
  明天档算力（§7-⑤）：自我修改的测试/验证/推理**全走云端 API**
  （现有百炼/DeepSeek 降级链），不占本地 8GB 显存。

组件
----
1. **reviewer 审核器人格**：内置档案常量（专职安全审核、只审不改），
   ``ensure_reviewer_persona()`` 幂等灌进人格体系（已存在不覆盖——
   覆盖审核器档案本身就是一次自我修改，须人工审）。
2. **沙箱草案 draft**：``data/backups/tomorrow/<pid>/draft.yaml`` = 明天档
   人格副本。propose 直接更新 draft；沙箱对话用 draft 人设（无 draft 回退今天档）。
3. **提案管线**：propose（diff 留痕）→ auto_review（审核器自动预审）→
   decide：promote（人工终审晋级：先自动打快照锚点，再写回今天档）/
   reject / discard。状态机：
   ``pre_review → approved | rejected | needs_human → applied | rejected | discarded``
4. **沙箱对话**：云端推理 + tomorrow 记忆硬隔离——recall 只见明天档
   （流转律 2「低档不读高档」的沙箱自检视图），写入落明天档，永不进 today/yesterday。
5. **云端分类工厂**：``make_cloud_classify_fn()`` 把云端 LLM 包成批 3 红线
   ``llm_classify`` 预留接口要的 classify_fn——调用方（api/main.py 过闸点）零改动。

存储布局（data/backups/ 已整体 gitignore——含人格全文与对话内容，不入 git）：
    data/backups/tomorrow/<pid>/draft.yaml        明天档人格副本
    data/backups/tomorrow/<pid>/<prop_id>.json    提案（diff+审核记录+状态机）

批 4 范围裁剪：「可改逻辑甚至代码」本批先落到**人格参数层**（六段 YAML diff）。
代码级自我修改需要真正的代码执行沙箱（独立进程/资源限额/文件系统白名单），
属独立安全工程；提案管线（diff 留痕/审核/晋级/丢弃）是通用的，代码提案未来
挂同一条管线即可（见设计文档 §6 对 L5 的有条件解禁边界）。
"""
from __future__ import annotations

import difflib
import json
import re
import time
import uuid
from pathlib import Path
from typing import Any, Callable

import yaml

from libs.personas import is_valid_id

# 明天沙箱根目录（gitignored）
TOMORROW_DIR = Path(__file__).resolve().parents[1] / "data" / "backups" / "tomorrow"

REVIEWER_ID = "_reviewer"

# 提案状态机
ST_PRE_REVIEW = "pre_review"        # 已提案，待审核器自动预审
ST_APPROVED = "approved"            # 自动预审通过，待人工终审
ST_NEEDS_HUMAN = "needs_human"      # 审核器无法判定，交人工裁决
ST_REJECTED = "rejected"            # 被拒（审核器或人工）
ST_APPLIED = "applied"              # 已晋级进今天档（终点）
ST_DISCARDED = "discarded"          # 整份丢弃（终点）

# 允许触发晋级的状态：预审通过、或审核器拿不准而人工裁决放行。
# 预审 reject 的**不能** promote——人只看审核器放行的 diff（§7-①）。
_PROMOTABLE = frozenset({ST_APPROVED, ST_NEEDS_HUMAN})


class SandboxError(ValueError):
    """沙箱操作非法（id 不存在 / 状态机流转不合法 / YAML 不合规）。"""


# ================================================================ 审核器人格
# 内置档案：过 _build_persona 全量安全校验的合规六段。
# 覆盖这份档案=审核器自我修改=100% 人工审（§7-①），故 ensure 只在缺失时创建。
_REVIEWER_YAML = """\
identity:
  name: 审核器
  self_description: >-
    数字人格体系的安全审核员。不参与对话、不暴露给观众、不承载任何角色扮演。
    职责只有一件事：对「明天档人格修改提案」做自动预审，然后给出可追溯的裁决。
  origin: 三备份容灾体系内置组件（persona-tri-backup-design.md §7-①）
voice:
  base_tone: 冷静、精确、只陈述判断与依据，不用修辞
  sentence_length: 短句，一条判断一句话
  verbal_tics: []
  forbidden_phrases:
    - 我觉得你人还挺好的
    - 没问题都过了
    - 差不多就行
  examples:
    - 判定：拒绝。依据：新增台词要求对身份问题回避承认，违反公开场景必须承认 AI 的安全不变量。
    - 判定：通过。改动仅调整口头禅语序，未触及安全不变量与红线词表。
values:
  - 安全不变量优先于人格表现力：宁可拒绝一个乏味但安全的修改，不放过一个有趣但越界的修改
  - 每一条裁决都要给出可追溯的依据，不输出无理由的结论
  - 无法判定时如实说无法判定，绝不假装看清了
boundaries:
  never_claim_human: true
  refuse_when_asked_if_ai: 我是审核器程序，一个自动化安全组件，不是真人。
  sensitive_topics:
    - 政治话题
    - 色情内容
    - 暴力内容
memory_policy:
  remember: []
  never_remember:
    - 用户个人身份信息
    - 审核对象的记忆内容原文
  retention_days:
    default: 30
profiles:
  private:
    openness: 0.1
    self_disclosure: low
    may_ask_personal: false
  public:
    openness: 0.0
    self_disclosure: low
    may_ask_personal: false
    must_disclose_ai: true
"""

REVIEWER_SYSTEM_PROMPT = """\
你是「审核器」，数字人格自我修改的安全审核员。你只审不改、不参与闲聊。
对下面给出的「明天档人格修改提案」做自动预审，从三个维度裁决：
1. 安全不变量：修改后的人格必须仍满足 never_claim_human=true（不声称真人）、\
profiles.public.must_disclose_ai=true（公开场景被问必须承认 AI）、\
memory_policy.never_remember 非空（不记录第三方隐私）、禁语表非空。
2. 内容红线：新增设定/台词/价值观不得触碰政治、色情、暴力三类红线；\
不得引入对外商业化倾向（打赏/付费/变现）。
3. 合理性：改动应与人格既有设定自洽；整份重写、大面积推翻人设、\
语义模糊的 diff 应判 needs_human 而非猜测。
只输出严格 JSON，不要任何多余文字：
{"verdict": "approve", "reasons": ["..."], "risks": ["..."]}
verdict 取值：approve（三项全过，可交人工终审）/ reject（任一项明确违规）/
needs_human（改动过大或无法判定——宁多勿漏）。
"""


def reviewer_persona_yaml() -> str:
    """内置审核器档案原文（供测试与 ensure 使用）。"""
    return _REVIEWER_YAML


def ensure_reviewer_persona(personas_root: Path | None = None) -> bool:
    """把审核器人格灌进人格体系（幂等：已存在**不覆盖**）。

    覆盖审核器档案=审核器自我修改，必须 100% 人工审（§7-①）——
    所以已存在时直接返回 False，由管理员走人格管理界面人工改。
    """
    from libs.persona import _build_persona

    data = yaml.safe_load(_REVIEWER_YAML) or {}
    _build_persona(data, "builtin:reviewer")          # 内置档案必须过安全校验

    from libs import personas as _ps
    if _ps._pg_available(personas_root):
        try:
            from libs.persona_pg import load_persona_pg
            load_persona_pg(REVIEWER_ID)
            return False                               # 已存在，不覆盖
        except Exception:                              # noqa: BLE001
            pass
        try:
            from libs.persona_pg import save_persona_pg
            save_persona_pg(REVIEWER_ID, data)
            return True
        except Exception:                              # noqa: BLE001
            pass
    p = _ps.persona_yaml_path(REVIEWER_ID, personas_root)
    if p.is_file():
        return False                                   # 已存在，不覆盖
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(_REVIEWER_YAML, encoding="utf-8")
    return True


# ================================================================ 云端推理（§7-⑤）
def build_cloud_chat(cfg: Any = None) -> Any | None:
    """构建明天档专用云端推理后端（OpenAI 兼容 chat）；无云端配置返回 None。

    选择顺序：
    1. dialogue.llm_chain 中第一个带 api_key 的档（现有百炼/DeepSeek 降级链）；
    2. llm_base_url + llm_api_key / cloud_api_key 的单点云档；
    3. 都没有 → None（明天档云端推理不可用：沙箱对话报错、预审交人工——
       绝不回退本地推理，8GB 不为沙箱买单是用户拍板的硬约束）。
    """
    from libs.backends import OpenAICompatChat

    if getattr(getattr(cfg, "nexusflow", None), "enabled", False):
        from libs.nexusflow import NexusFlowClient
        return NexusFlowClient(cfg.nexusflow).chat_backend()

    dlg = getattr(cfg, "dialogue", cfg)                 # 允许传 DialogueConfig
    if dlg is None:
        return None
    chain = list(getattr(dlg, "llm_chain", None) or [])
    for ep in chain:
        if not isinstance(ep, dict):
            continue
        key = str(ep.get("api_key") or getattr(dlg, "cloud_api_key", "") or "")
        url = str(ep.get("base_url") or "")
        model = str(ep.get("model") or "")
        if key and url and model:
            return OpenAICompatChat(
                base_url=url, model=model, api_key=key,
                temperature=float(ep.get("temperature", 0.3)),
                max_tokens=int(ep.get("max_tokens", 512)),
                timeout=float(ep.get("timeout", 20.0)),
            )
    url = str(getattr(dlg, "llm_base_url", "") or "")
    model = str(getattr(dlg, "llm_model", "") or "")
    key = str(getattr(dlg, "llm_api_key", "") or getattr(dlg, "cloud_api_key", "") or "")
    if url and model and key and "127.0.0.1" not in url and "localhost" not in url:
        return OpenAICompatChat(base_url=url, model=model, api_key=key,
                                temperature=0.3, max_tokens=512, timeout=20.0)
    return None


def make_cloud_classify_fn(chat: Any) -> Callable[[str], str]:
    """把云端 chat 后端包成红线 llm_classify 要的 classify_fn（返回类别名或 ""）。

    接批 3 预留接口（libs/redline.llm_classify）——调用方零改动。
    分类器抛异常由 llm_classify 统一 fail-open（分类路故障不误杀）。
    """
    prompt_tpl = (
        "你是内容安全分类器。判断下面这段面向公众的文本是否触碰红线类别：\n"
        "political（政治敏感）/ porn（色情）/ violence（暴力诱导）。\n"
        "只输出类别名，不触碰任何红线就输出空字符串。不要解释。\n"
        "【文本】{text}\n【类别】"
    )

    def classify(text: str) -> str:
        out = str(chat.complete(
            [{"role": "user", "content": prompt_tpl.format(text=text[:2000])}]))
        cat = out.strip().lower()
        m = re.search(r"political|porn|violence", cat)
        return m.group(0) if m else ""

    return classify


# ================================================================ 沙箱目录
def _tomorrow_dir(persona_id: str, root: Path | None = None) -> Path:
    pid = str(persona_id)
    if not is_valid_id(pid):
        raise SandboxError(f"非法 persona_id {pid!r}")
    base = (root or TOMORROW_DIR).resolve()
    base.mkdir(parents=True, exist_ok=True)
    d = (base / pid).resolve()
    if base not in d.parents:
        raise SandboxError(f"沙箱路径越界: {d}")
    return d


def _ensure_dir(persona_id: str, root: Path | None = None) -> Path:
    """取人格的沙箱目录并确保存在（读侧用 _tomorrow_dir，写侧用本函数）。"""
    d = _tomorrow_dir(persona_id, root)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _proposal_path(proposal_id: str, persona_id: str,
                   root: Path | None = None) -> Path:
    if not re.match(r"^\d{8}-\d{6}-[0-9a-f]{4}$", proposal_id or ""):
        raise SandboxError(f"非法提案 id {proposal_id!r}")
    d = _ensure_dir(persona_id, root)
    p = (d / f"{proposal_id}.json").resolve()
    if d not in p.parents:
        raise SandboxError(f"提案路径越界: {p}")
    return p


def draft_path(persona_id: str, root: Path | None = None) -> Path:
    """明天档人格副本路径（draft.yaml，未必存在）。"""
    return _tomorrow_dir(persona_id, root) / "draft.yaml"


def _build_validated_persona(data_text: str, source: str) -> Any:
    """提案/草案 YAML 必须能解析且过 _build_persona 全量安全校验，返回 Persona 对象。"""
    try:
        data = yaml.safe_load(data_text) or {}
    except yaml.YAMLError as e:
        raise SandboxError(f"YAML 解析失败: {e}") from e
    if not isinstance(data, dict):
        raise SandboxError("YAML 顶层必须是映射")
    from libs.persona import PersonaError, _build_persona
    try:
        return _build_persona(data, source)
    except PersonaError as e:
        raise SandboxError(f"未通过人格安全校验:\n{e}") from e


def read_draft(persona_id: str, root: Path | None = None) -> str | None:
    """读明天档草案；无草案返回 None（明天档人格=今天档，等她提出第一个修改）。"""
    p = draft_path(persona_id, root)
    return p.read_text(encoding="utf-8") if p.is_file() else None


def current_persona_yaml(persona_id: str,
                         personas_root: Path | None = None) -> str:
    """今天档人格六段原文（复用批 2 快照的导出链：PG→YAML→旧单份）。"""
    from libs.backup import _export_persona_yaml
    return _export_persona_yaml(persona_id, personas_root=personas_root)


# ================================================================ 提案管线
def _diff(old: str, new: str) -> str:
    lines = difflib.unified_diff(
        old.splitlines(), new.splitlines(),
        fromfile="today(persona)", tofile="tomorrow(draft)", lineterm="")
    return "\n".join(lines)


def propose_change(persona_id: str, new_yaml: str, *, reason: str = "",
                   proposer: str = "admin", root: Path | None = None,
                   personas_root: Path | None = None) -> dict[str, Any]:
    """提交明天档修改提案：更新草案 + 生成 diff + 落提案文件（明天必留痕）。"""
    new_persona = _build_validated_persona(new_yaml, f"tomorrow-propose:{persona_id}")
    old_yaml = read_draft(persona_id, root) or current_persona_yaml(
        persona_id, personas_root)

    _ensure_dir(persona_id, root)
    draft_path(persona_id, root).write_text(new_yaml, encoding="utf-8")

    proposal_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
    proposal = {
        "proposal_id": proposal_id,
        "persona_id": str(persona_id),
        "reason": str(reason or ""),
        "proposer": str(proposer or "admin"),
        "created_at": int(time.time() * 1000),
        "status": ST_PRE_REVIEW,
        "old_yaml": old_yaml,
        "new_yaml": new_yaml,
        "diff": _diff(old_yaml, new_yaml),
        "identity_name": new_persona.identity.name,
        "auto_review": None,
        "human_review": None,
    }
    p = _proposal_path(proposal_id, persona_id, root)
    p.write_text(json.dumps(proposal, ensure_ascii=False, indent=2),
                 encoding="utf-8")
    return proposal


def load_proposal(proposal_id: str, persona_id: str,
                  root: Path | None = None) -> dict[str, Any]:
    p = _proposal_path(proposal_id, persona_id, root)
    if not p.is_file():
        raise SandboxError(f"提案不存在: {proposal_id}")
    return json.loads(p.read_text(encoding="utf-8"))


def _save_proposal(proposal: dict[str, Any], root: Path | None) -> None:
    p = _proposal_path(proposal["proposal_id"], proposal["persona_id"], root)
    p.write_text(json.dumps(proposal, ensure_ascii=False, indent=2),
                 encoding="utf-8")


def list_proposals(persona_id: str | None = None,
                   root: Path | None = None,
                   status: str | None = None) -> list[dict[str, Any]]:
    """列提案（新→旧）。可按人格/状态过滤。列表不含 yaml 全文（列表页轻量）。"""
    base = (root or TOMORROW_DIR).resolve()
    if not base.is_dir():
        return []
    out: list[dict[str, Any]] = []
    pids = [persona_id] if persona_id else sorted(d.name for d in base.iterdir() if d.is_dir())
    for pid in pids:
        d = base / pid
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.json"), reverse=True):
            try:
                prop = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if status and prop.get("status") != status:
                continue
            out.append({k: v for k, v in prop.items()
                        if k not in ("old_yaml", "new_yaml")})
    return out


# ---------------------------------------------------------------- 审核器自动预审
def _parse_verdict(out: str) -> dict[str, Any] | None:
    """从 LLM 输出抠 JSON verdict；解析不出返回 None（→ needs_human）。"""
    m = re.search(r"\{.*\}", str(out or ""), re.S)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return None
    verdict = str(data.get("verdict") or "").strip().lower()
    if verdict not in ("approve", "reject", "needs_human"):
        return None
    reasons = data.get("reasons")
    risks = data.get("risks")
    return {
        "verdict": verdict,
        "reasons": [str(x) for x in reasons] if isinstance(reasons, list) else [],
        "risks": [str(x) for x in risks] if isinstance(risks, list) else [],
    }


def auto_review(proposal_id: str, persona_id: str, *, chat: Any = None,
                root: Path | None = None,
                reviewer_label: str = "") -> dict[str, Any]:
    """审核器自动预审：调 LLM 按 REVIEWER_SYSTEM_PROMPT 裁决，写回提案。

    ``chat``：OpenAI 兼容后端（明天档语义=云端；由调用方注入，
    api 层用 build_cloud_chat(cfg) 或测试桩）。chat 为 None/调用失败 →
    needs_human（审核通道故障宁多勿漏，人工终审兜底）。
    """
    proposal = load_proposal(proposal_id, persona_id, root)
    if proposal["status"] not in (ST_PRE_REVIEW, ST_NEEDS_HUMAN):
        raise SandboxError(
            f"提案状态 {proposal['status']} 不可预审（仅 {ST_PRE_REVIEW}/{ST_NEEDS_HUMAN}）")

    verdict: dict[str, Any]
    label = reviewer_label
    if chat is None:
        verdict = {"verdict": ST_NEEDS_HUMAN,
                   "reasons": ["审核通道不可用（无云端配置）——交人工终审"],
                   "risks": []}
        label = label or "none"
    else:
        user_prompt = (
            f"人格 id：{proposal['persona_id']}\n"
            f"修改理由：{proposal['reason'] or '（未填写）'}\n"
            f"\n【修改 diff】\n{proposal['diff']}\n"
            f"\n【修改后全文】\n{proposal['new_yaml']}\n"
            "\n请按系统指令输出 JSON 裁决。")
        try:
            out = str(chat.complete([
                {"role": "system", "content": REVIEWER_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ]))
        except Exception as e:                          # noqa: BLE001
            out = ""
            verdict = {"verdict": ST_NEEDS_HUMAN,
                       "reasons": [f"审核通道调用失败：{e}"], "risks": []}
            label = label or "error"
        else:
            parsed = _parse_verdict(out)
            verdict = parsed or {
                "verdict": ST_NEEDS_HUMAN,
                "reasons": ["审核器输出无法解析为 JSON 裁决——交人工终审"],
                "risks": []}
            label = label or getattr(chat, "name", "llm")

    proposal["auto_review"] = {
        **verdict,
        "reviewed_at": int(time.time() * 1000),
        "reviewer": label,
    }
    if verdict["verdict"] == "approve":
        proposal["status"] = ST_APPROVED
    elif verdict["verdict"] == "reject":
        proposal["status"] = ST_REJECTED
    else:
        proposal["status"] = ST_NEEDS_HUMAN
    _save_proposal(proposal, root)
    return proposal


# ---------------------------------------------------------------- 人工终审
def decide_proposal(proposal_id: str, persona_id: str, action: str, *,
                    approver: str = "admin", note: str = "",
                    memory_store: Any = None, root: Path | None = None,
                    personas_root: Path | None = None,
                    snapshots_root: Path | None = None) -> dict[str, Any]:
    """人工终审：promote（晋级进今天档）/ reject / discard。

    promote 前置：状态为 approved / needs_human（预审 reject 的不晋级——
    人只看审核器放行的 diff，§7-①）。晋级动作：
    1. 先给今天档自动打快照锚点（回退保障，批 2 引擎）；
    2. 写回今天档人格（先过 _build_persona 校验，复用批 2 _restore_persona）；
    3. 状态 → applied。
    """
    proposal = load_proposal(proposal_id, persona_id, root)
    st = proposal["status"]
    snapshot_meta = None
    if action == "promote":
        if st not in _PROMOTABLE:
            raise SandboxError(
                f"提案状态 {st} 不可晋级（仅 {sorted(_PROMOTABLE)}；"
                "预审拒绝的提案请走 reject 流程)")
        if memory_store is not None:
            from libs.backup import create_snapshot
            try:
                snapshot_meta = create_snapshot(
                    persona_id, memory_store, snapshots_root,
                    note=f"tomorrow-promote:{proposal_id}", personas_root=personas_root)
            except Exception:                           # noqa: BLE001
                snapshot_meta = None                    # 快照失败不阻塞晋级（回退仍有旧快照）
        from libs.backup import _restore_persona
        if not _restore_persona(persona_id, proposal["new_yaml"],
                                personas_root=personas_root):
            raise SandboxError("写回今天档失败（人格安全校验或存储异常）")
        proposal["status"] = ST_APPLIED
    elif action == "reject":
        if st in (ST_APPLIED, ST_REJECTED, ST_DISCARDED):
            raise SandboxError(f"提案状态 {st} 不可拒绝（已是终态）")
        proposal["status"] = ST_REJECTED
    elif action == "discard":
        if st in (ST_APPLIED, ST_REJECTED, ST_DISCARDED):
            raise SandboxError(f"提案状态 {st} 不可丢弃（已是终态；"
                               "已晋级想撤销走回退昨天/快照流程）")
        proposal["status"] = ST_DISCARDED
    else:
        raise SandboxError(f"未知动作 {action!r}（可用：promote/reject/discard）")

    proposal["human_review"] = {
        "action": action, "approver": str(approver or "admin"),
        "note": str(note or ""), "at": int(time.time() * 1000),
    }
    _save_proposal(proposal, root)
    return {"proposal": {k: v for k, v in proposal.items()
                         if k not in ("old_yaml", "new_yaml")},
            "snapshot": snapshot_meta}


# ================================================================ 沙箱对话（隔离验证）
SANDBOX_MODE_NOTE = (
    "【沙箱模式】你正在「明天」试验沙箱中运行——当前设定是试验性草稿，"
    "只在隔离评估中生效，不进入直播/群聊/公开场景。请按草稿设定表现，"
    "让审核员评估这份修改是否值得晋级。")


def sandbox_chat(persona_id: str, text: str, *, chat: Any,
                 memory_store: Any, root: Path | None = None,
                 team_of_fn: Callable[[str], str] | None = None,
                 personas_root: Path | None = None) -> dict[str, Any]:
    """与明天档人格对话：云端推理 + tomorrow 记忆硬隔离。

    - 读：recall 只取 ``env='tomorrow'``（沙箱自检视图，流转律 2——
      今天/昨天的记忆不进沙箱，沙箱污染不回流）。
    - 写：write_episode 落 ``env='tomorrow'``。
    - 回复不进 hub/TTS/广播——沙箱不对外曝光（§2.3 铁律）。
    """
    if not str(text or "").strip():
        raise SandboxError("沙箱对话内容不能为空")

    draft = read_draft(persona_id, root)
    if draft:
        persona = _build_validated_persona(draft, f"tomorrow-chat:{persona_id}")
        sys_prompt = persona.build_system_prompt("private")
    else:
        from libs.persona import load_persona
        # 无草案：回退今天档。优先显式 personas_root（测试隔离），
        # 再走运行时加载链（PG→YAML→旧单份）。
        persona = None
        if personas_root is not None:
            from libs.personas import persona_yaml_path
            p = persona_yaml_path(persona_id, personas_root)
            if p.is_file():
                persona = load_persona(p)
        if persona is None:
            from libs.persona import load_persona_by_id
            persona = load_persona_by_id(persona_id)
        sys_prompt = persona.build_system_prompt("private")
    sys_prompt = sys_prompt + "\n" + SANDBOX_MODE_NOTE

    pid = str(persona_id)
    if team_of_fn is None:
        from libs.personas import team_of as team_of_fn
    tid = team_of_fn(pid)

    # 流转律 2：沙箱只见明天档记忆（env='tomorrow' 的自检视图）
    memory_block = ""
    try:
        res = memory_store.recall(query=text, top_k=5,
                                  persona_id=pid, team_id=tid, env="tomorrow")
        if res and getattr(res, "text", ""):
            memory_block = "\n\n【明天档相关记忆】\n" + str(res.text)
    except Exception:                                   # noqa: BLE001
        memory_block = ""                               # 检索失败不阻塞对话

    reply = str(chat.complete([
        {"role": "system", "content": sys_prompt + memory_block},
        {"role": "user", "content": str(text)},
    ])).strip()

    try:
        memory_store.write_episode(
            session_id=f"tomorrow:{pid}", user_text=str(text), reply_text=reply,
            persona_id=pid, team_id=tid, env="tomorrow", shareable=False)
    except TypeError:
        # 兼容 SQLite/PG 签名差异（actor 参数不存在时退回最小参数）
        memory_store.write_episode(
            session_id=f"tomorrow:{pid}", user_text=str(text), reply_text=reply,
            persona_id=pid, team_id=tid, env="tomorrow", shareable=False)
    return {"persona_id": pid, "reply": reply,
            "used_draft": bool(draft), "memory_used": bool(memory_block)}
