"""IP 集团队流水线 · PostgreSQL 后端

职责
----
- ip_project CRUD + 状态机校验（draft→building→ready→applied→archived）
- ip_character 角色生命周期（empty→drafted→validated→seeded）
- dry-run 校验：复用 libs/persona.py 的 _build_persona 安全校验（不落库）
- 一键灌库：persona.yaml + facts + 团队经历 + 挂团队（幂等，可重灌做版本调整）
- 审计写入 ip_project_audit

权限边界
--------
本层不做 RBAC——只负责数据存取和状态合法性。权限在 services/api/main.py
的端点里用 require_role 强制。

与 RBAC 配套的辅助方法（owner 校验用）：
    get_project(project_id) -> IpProject | None   # 含 account_id，调用方判 owner
    is_owner(project_id, account_id) -> bool

灌库语义（对齐 XB3/赛博朋克 seed 脚本）
--------------------------------------
- 每个角色 → save_persona_pg(persona_id, 六段 dict)
- 每个角色 facts → semantic 表（persona_id=角色, team_id=IP slug, shareable 按行）
- IP 集 shared_facts → semantic 表（persona_id=_default, team_id=IP slug,
  shareable=False）——团队共同经历，纯团队、不属任何具体人格（语义A）
- 团队挂载 → create_team_pg(slug) + assign_member_pg(slug, 各 persona_id)
- 幂等：persona 用 ON CONFLICT 覆盖，facts 依赖 SPO 唯一索引去重，
  团队 assign 自动移出旧队——重灌安全。
"""
from __future__ import annotations

import os
import re
import secrets
import time
from dataclasses import dataclass
from typing import Any

import psycopg2
from psycopg2.extras import Json, RealDictCursor

from libs import pg_probe
from libs.persona_pg import PGConfig


# ---------------------------------------------------------------- 常量
# IP 集状态机
IP_PROJECT_STATES = ("draft", "building", "ready", "applied", "archived")
IP_PROJECT_TRANSITIONS: dict[str, set[str]] = {
    "draft": {"building", "archived"},
    "building": {"ready", "draft", "archived"},
    "ready": {"applied", "building", "archived"},      # ready 可回 building 继续改
    "applied": {"building", "archived"},               # 已灌库可回 building 做版本调整
    "archived": set(),                                 # 终态
}

# 角色状态机
IP_CHAR_STATES = ("empty", "drafted", "validated", "seeded")
IP_CHAR_TRANSITIONS: dict[str, set[str]] = {
    "empty": {"drafted"},
    "drafted": {"validated", "empty"},                 # 可清空重来
    "validated": {"seeded", "drafted"},                # 校验后可再改（回 drafted）
    "seeded": {"drafted"},                             # 灌库后可改（改完需重灌）
}

# persona_id / slug 合法字符（小写字母开头，后接小写字母/数字/下划线/连字符，2~32）
_SLUG_RE = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")


# ---------------------------------------------------------------- 异常
class IpProjectError(Exception):
    """IP 流水线基础异常。"""


class IpProjectNotFound(IpProjectError):
    """IP 集不存在。"""


class IpCharacterNotFound(IpProjectError):
    """角色不存在。"""


class InvalidStateTransition(IpProjectError):
    """非法状态转移。"""


class InvalidSlug(IpProjectError):
    """slug / persona_id 不合法。"""


class ValidationFailed(IpProjectError):
    """dry-run 校验未过（六段不合安全规范）。"""


class NotReadyToApply(IpProjectError):
    """未达可灌库条件（仍有角色未过校验）。"""


# ---------------------------------------------------------------- 数据类
@dataclass(frozen=True)
class IpProject:
    project_id: str
    account_id: str
    name: str
    slug: str
    description: str
    state: str
    team_name: str
    shared_facts: list[dict]
    applied_at: Any
    applied_by: str | None
    apply_count: int
    created_at: Any
    updated_at: Any


@dataclass(frozen=True)
class IpCharacter:
    char_id: str
    project_id: str
    persona_id: str
    name: str
    role_desc: str
    state: str
    identity: dict | None
    voice: dict | None
    values: list | None
    boundaries: dict | None
    profile_private: dict | None
    profile_public: dict | None
    facts: list[dict]
    validation: dict
    voice_model_id: str | None      # 外在·声音（关联 voice_model.model_id）
    portrait_path: str | None       # 外在·外貌（Live2D 立绘路径）
    created_at: Any
    updated_at: Any


# ---------------------------------------------------------------- 连接
def _connect(cfg: PGConfig | None = None):
    cfg = cfg or PGConfig.from_env()
    # 同 persona_pg：先做 0.3s TCP 预检，端口不通直接判离线，
    # 避免 PG 离线时列表接口白等 4s 连接超时。
    if not pg_probe.tcp_reachable(cfg.host, cfg.port):
        raise IpProjectError(
            f"PostgreSQL 未连接（{cfg.host}:{cfg.port} 端口不可达）")
    return psycopg2.connect(
        host=cfg.host, port=cfg.port, user=cfg.user,
        password=cfg.password, dbname=cfg.dbname,
        connect_timeout=int(os.getenv("LDT_PG_CONNECT_TIMEOUT", "2")),
        cursor_factory=RealDictCursor,
    )


def _now_ms() -> int:
    return int(time.time() * 1000)


def _gen_id(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(4)}"


def _check_slug(slug: str, what: str = "slug") -> str:
    s = (slug or "").strip().lower()
    if not _SLUG_RE.match(s):
        raise InvalidSlug(
            f"{what} 必须是小写字母开头的 2~32 位小写字母/数字/下划线/连字符，得 {slug!r}")
    return s


# ---------------------------------------------------------------- 行→对象
def _row_to_project(row: dict) -> IpProject:
    return IpProject(
        project_id=row["project_id"], account_id=row["account_id"],
        name=row["name"], slug=row["slug"], description=row["description"],
        state=row["state"], team_name=row["team_name"],
        shared_facts=row["shared_facts"] or [],
        applied_at=row["applied_at"], applied_by=row["applied_by"],
        apply_count=row["apply_count"],
        created_at=row["created_at"], updated_at=row["updated_at"],
    )


def _row_to_char(row: dict) -> IpCharacter:
    return IpCharacter(
        char_id=row["char_id"], project_id=row["project_id"],
        persona_id=row["persona_id"], name=row["name"],
        role_desc=row["role_desc"], state=row["state"],
        identity=row["identity"], voice=row["voice"], values=row["values"],
        boundaries=row["boundaries"],
        profile_private=row["profile_private"], profile_public=row["profile_public"],
        facts=row["facts"] or [], validation=row["validation"] or {},
        voice_model_id=row.get("voice_model_id"),
        portrait_path=row.get("portrait_path"),
        created_at=row["created_at"], updated_at=row["updated_at"],
    )


# ---------------------------------------------------------------- 审计
def _audit(cur, project_id: str, action: str, actor: str,
           old_state: str | None = None, new_state: str | None = None,
           char_id: str | None = None, detail: dict | None = None) -> None:
    cur.execute(
        """
        INSERT INTO ip_project_audit (ts, project_id, char_id, action, actor,
                                      old_state, new_state, detail)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (_now_ms(), project_id, char_id, action, actor,
         old_state, new_state, Json(detail or {})),
    )


# ================================================================ IP 集 CRUD
def create_project(account_id: str, name: str, slug: str,
                   description: str = "", team_name: str = "") -> IpProject:
    """新建 IP 集（壳）。state=draft。"""
    slug = _check_slug(slug, "IP 集 slug")
    name = (name or "").strip()
    if not name:
        raise IpProjectError("IP 集名称不能为空")
    pid = _gen_id("ipp")
    with _connect() as conn:
        with conn.cursor() as cur:
            try:
                cur.execute(
                    """
                    INSERT INTO ip_project (project_id, account_id, name, slug,
                                            description, team_name)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    RETURNING *
                    """,
                    (pid, account_id, name, slug, description, team_name or name),
                )
            except psycopg2.errors.UniqueViolation:
                conn.rollback()
                raise IpProjectError(f"slug {slug!r} 已被占用（IP 集或团队已存在）")
            row = cur.fetchone()
            _audit(cur, pid, "create_project", account_id,
                   new_state="draft", detail={"name": name, "slug": slug})
        conn.commit()
    return _row_to_project(row)


def get_project(project_id: str) -> IpProject | None:
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM ip_project WHERE project_id = %s",
                        (project_id,))
            row = cur.fetchone()
    return _row_to_project(row) if row else None


def is_owner(project_id: str, account_id: str) -> bool:
    p = get_project(project_id)
    return p is not None and p.account_id == account_id


def list_projects(account_id: str | None = None,
                  state: str | None = None) -> list[IpProject]:
    """列 IP 集。account_id 给则只列该属主的（user 视角）；
    None 列全部（admin 视角）。guest 在端点层就被 403 了，不会到这。"""
    sql = "SELECT * FROM ip_project WHERE 1=1"
    args: list[Any] = []
    if account_id is not None:
        sql += " AND account_id = %s"
        args.append(account_id)
    if state is not None:
        sql += " AND state = %s"
        args.append(state)
    sql += " ORDER BY created_at DESC"
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, args)
            return [_row_to_project(r) for r in cur.fetchall()]


def _set_project_state(cur, project_id: str, new_state: str,
                       actor: str, detail: dict | None = None) -> None:
    cur.execute("SELECT state FROM ip_project WHERE project_id = %s FOR UPDATE",
                (project_id,))
    row = cur.fetchone()
    if row is None:
        raise IpProjectNotFound(f"IP 集不存在: {project_id}")
    old = row["state"]
    if new_state not in IP_PROJECT_TRANSITIONS.get(old, set()):
        raise InvalidStateTransition(
            f"IP 集当前状态 {old} 不可转 {new_state}"
            f"（允许：{sorted(IP_PROJECT_TRANSITIONS.get(old, set()))}）")
    cur.execute(
        "UPDATE ip_project SET state = %s, updated_at = NOW() WHERE project_id = %s",
        (new_state, project_id))
    _audit(cur, project_id, "state_change", actor,
           old_state=old, new_state=new_state, detail=detail)


def archive_project(project_id: str, actor: str) -> IpProject:
    """归档（非终态删除，可留档）。"""
    with _connect() as conn:
        with conn.cursor() as cur:
            _set_project_state(cur, project_id, "archived", actor)
        conn.commit()
    return get_project(project_id)


def delete_project(project_id: str, actor: str) -> None:
    """删除 IP 集（级联删角色）。仅 archived 状态可删（防误删已灌库的）。"""
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT state FROM ip_project WHERE project_id = %s",
                        (project_id,))
            row = cur.fetchone()
            if row is None:
                raise IpProjectNotFound(f"IP 集不存在: {project_id}")
            if row["state"] != "archived":
                raise InvalidStateTransition(
                    f"仅 archived 状态可删除（当前 {row['state']}），请先归档")
            _audit(cur, project_id, "delete", actor,
                   old_state="archived", detail={"deleted": True})
            cur.execute("DELETE FROM ip_project WHERE project_id = %s",
                        (project_id,))
        conn.commit()


# ================================================================ 角色 CRUD
def add_character(project_id: str, persona_id: str, name: str,
                  role_desc: str, actor: str) -> IpCharacter:
    """往 IP 集加角色（只有名字+定位）。state=empty。IP 集随之转 building。"""
    persona_id = _check_slug(persona_id, "persona_id")
    name = (name or "").strip()
    if not name:
        raise IpProjectError("角色名不能为空")
    cid = _gen_id("ipc")
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT state FROM ip_project WHERE project_id = %s FOR UPDATE",
                        (project_id,))
            prow = cur.fetchone()
            if prow is None:
                raise IpProjectNotFound(f"IP 集不存在: {project_id}")
            try:
                cur.execute(
                    """
                    INSERT INTO ip_character (char_id, project_id, persona_id, name, role_desc)
                    VALUES (%s, %s, %s, %s, %s)
                    RETURNING *
                    """,
                    (cid, project_id, persona_id, name, role_desc),
                )
            except psycopg2.errors.UniqueViolation:
                conn.rollback()
                raise IpProjectError(
                    f"persona_id {persona_id!r} 在本 IP 集内已存在（换个角色 id）")
            row = cur.fetchone()
            _audit(cur, project_id, "add_char", actor, char_id=cid,
                   new_state="empty", detail={"persona_id": persona_id, "name": name})
            # IP 集从 draft 进 building（加了第一个角色）
            if prow["state"] == "draft":
                _set_project_state(cur, project_id, "building", actor,
                                   detail={"trigger": "add_char", "persona_id": persona_id})
        conn.commit()
    return _row_to_char(row)


def get_character(char_id: str) -> IpCharacter | None:
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM ip_character WHERE char_id = %s", (char_id,))
            row = cur.fetchone()
    return _row_to_char(row) if row else None


def list_characters(project_id: str) -> list[IpCharacter]:
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM ip_character WHERE project_id = %s ORDER BY created_at",
                (project_id,))
            return [_row_to_char(r) for r in cur.fetchall()]


def draft_character(char_id: str, actor: str, *,
                    identity: dict, voice: dict, values: list,
                    boundaries: dict, profile_private: dict | None = None,
                    profile_public: dict | None = None,
                    facts: list[dict] | None = None) -> IpCharacter:
    """补全角色六段草稿。state: empty/drafted → drafted。"""
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT state, project_id FROM ip_character WHERE char_id = %s FOR UPDATE",
                        (char_id,))
            row = cur.fetchone()
            if row is None:
                raise IpCharacterNotFound(f"角色不存在: {char_id}")
            old = row["state"]
            if old not in ("empty", "drafted", "validated", "seeded"):
                raise InvalidStateTransition(f"角色状态 {old} 不可改草稿")
            cur.execute(
                """
                UPDATE ip_character SET
                    identity = %s, voice = %s, "values" = %s, boundaries = %s,
                    profile_private = %s, profile_public = %s, facts = %s,
                    state = 'drafted', validation = '{}', updated_at = NOW()
                WHERE char_id = %s
                """,
                (Json(identity), Json(voice), Json(values or []), Json(boundaries),
                 Json(profile_private or {}), Json(profile_public or {}),
                 Json(facts or []), char_id),
            )
            if old != "drafted":
                _audit(cur, row["project_id"], "draft_char", actor, char_id=char_id,
                       old_state=old, new_state="drafted")
            else:
                _audit(cur, row["project_id"], "draft_char", actor, char_id=char_id,
                       detail={"update": True})
        conn.commit()
    return get_character(char_id)


# ================================================================ 外在维度（声音 + 外貌）
def link_voice(char_id: str, voice_model_id: str | None, actor: str) -> IpCharacter:
    """关联音色模型（外在·声音）。voice_model_id=None 解除关联。
    校验模型存在且可加载（state=ready/published）。"""
    if voice_model_id is not None:
        from libs import voice_model_pg
        m = voice_model_pg.get(voice_model_id)
        if m is None:
            raise IpProjectError(f"音色模型 {voice_model_id} 不存在")
        if m.state not in ("ready", "published"):
            raise IpProjectError(
                f"音色模型 {voice_model_id} 状态 {m.state} 不可关联"
                f"（仅 ready/published 可作角色声音）")
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT project_id FROM ip_character WHERE char_id = %s",
                        (char_id,))
            row = cur.fetchone()
            if row is None:
                raise IpCharacterNotFound(f"角色不存在: {char_id}")
            cur.execute(
                "UPDATE ip_character SET voice_model_id = %s, updated_at = NOW()"
                " WHERE char_id = %s", (voice_model_id, char_id))
            _audit(cur, row["project_id"], "link_voice", actor, char_id=char_id,
                   detail={"voice_model_id": voice_model_id})
        conn.commit()
    return get_character(char_id)


def link_appearance(char_id: str, portrait_path: str | None, actor: str) -> IpCharacter:
    """关联 Live2D 立绘（外在·外貌）。portrait_path=None 解除关联。"""
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT project_id FROM ip_character WHERE char_id = %s",
                        (char_id,))
            row = cur.fetchone()
            if row is None:
                raise IpCharacterNotFound(f"角色不存在: {char_id}")
            cur.execute(
                "UPDATE ip_character SET portrait_path = %s, updated_at = NOW()"
                " WHERE char_id = %s", (portrait_path, char_id))
            _audit(cur, row["project_id"], "link_appearance", actor, char_id=char_id,
                   detail={"portrait_path": portrait_path})
        conn.commit()
    return get_character(char_id)


def readiness(char: IpCharacter) -> dict[str, Any]:
    """角色就绪度三维度（软门槛，灌库只警告不拦截）。

    只内在（persona✓）= 文字对话；只外在（voice/appearance✓）= 模拟声音讲话/唱歌；
    内外合一（三者全✓）才是完整数字人。
    """
    persona_ok = char.state in ("validated", "seeded")
    voice_ok = char.voice_model_id is not None
    appearance_ok = char.portrait_path is not None
    full = persona_ok and voice_ok and appearance_ok
    caps: list[str] = []
    if persona_ok:
        caps.append("文字对话")
    if voice_ok:
        caps.append("说话")
        if voice_ok and persona_ok:
            caps.append("唱歌")
    if appearance_ok:
        caps.append("出镜")
    return {
        "persona": persona_ok,
        "voice": voice_ok,
        "appearance": appearance_ok,
        "full_digital_human": full,
        "capabilities": caps,
        "label": ("完整数字人" if full else
                  "有声无形（内在+声音）" if persona_ok and voice_ok and not appearance_ok else
                  "有形无声（内在+外貌）" if persona_ok and appearance_ok and not voice_ok else
                  "仅内在（文字对话）" if persona_ok else
                  "外在待定（内在未过校验）" if (voice_ok or appearance_ok) else
                  "空壳"),
    }


# ================================================================ dry-run 校验
def _validate_one(char: IpCharacter) -> dict[str, Any]:
    """复用 libs/persona.py 的 _build_persona 安全校验（不落库）。

    返回 {ok, errors[], warnings[], checked_at}。
    """
    errors: list[str] = []
    warnings: list[str] = []

    if char.state == "empty":
        errors.append("六段未填（先 draft）")
        return {"ok": False, "errors": errors, "warnings": warnings,
                "checked_at": _now_ms()}

    # 拼成 persona.py 期望的顶层 dict，复用 _build_persona 的全量安全校验
    raw = {
        "identity": char.identity or {},
        "voice": char.voice or {},
        "values": char.values or [],
        "boundaries": char.boundaries or {},
        "memory_policy": {"never_remember": ["第三方隐私", "未公开的真实身份"]},
        "profiles": {},
    }
    if char.profile_private:
        raw["profiles"]["private"] = char.profile_private
    if char.profile_public:
        raw["profiles"]["public"] = char.profile_public
    # public 必须承认是 AI（灌库后直播被问要认）——缺则补一个保底再让校验把关
    if "public" in raw["profiles"] and "must_disclose_ai" not in raw["profiles"]["public"]:
        warnings.append("profile_public 缺 must_disclose_ai，灌库时会强制补 true")
        raw["profiles"]["public"]["must_disclose_ai"] = True
    if "public" not in raw["profiles"]:
        # 没给 public 段——补一个最小公开卡再校验
        raw["profiles"]["public"] = {"must_disclose_ai": True}
        warnings.append("缺 profile_public，灌库时补最小公开卡（must_disclose_ai）")

    from libs.persona import _build_persona, PersonaError
    try:
        _build_persona(raw, f"ip_character:{char.char_id}")
    except PersonaError as e:
        # _build_persona 的 detail 是多行 "  - xxx"，拆出来逐条收
        for line in str(e).splitlines():
            line = line.strip().lstrip("- ").strip()
            if line and not line.startswith("persona.yaml 不合法"):
                errors.append(line)

    # 六段外补充：facts 格式
    for i, f in enumerate(char.facts or []):
        if not (f.get("subject") and f.get("predicate") and f.get("obj")):
            errors.append(f"facts[{i}] 缺 subject/predicate/obj")

    # 外在就绪度（软门槛：只警告不拦截）。persona 维度按「本次校验结果」算
    # （readiness(char) 用的是校验前快照，state 还没翻 validated）。
    r = readiness(char)
    persona_ok_now = not errors  # 本次六段校验过了 = 内在就绪
    r = {**r, "persona": persona_ok_now,
         "full_digital_human": persona_ok_now and r["voice"] and r["appearance"]}
    r["label"] = ("完整数字人" if r["full_digital_human"] else
                  "有声无形（内在+声音）" if persona_ok_now and r["voice"] and not r["appearance"] else
                  "有形无声（内在+外貌）" if persona_ok_now and r["appearance"] and not r["voice"] else
                  "仅内在（文字对话）" if persona_ok_now else
                  "外在待定（内在未过校验）" if (r["voice"] or r["appearance"]) else
                  "空壳")
    if persona_ok_now and "文字对话" not in r["capabilities"]:
        r["capabilities"] = ["文字对话"] + r["capabilities"]
    if persona_ok_now and r["voice"] and "唱歌" not in r["capabilities"]:
        r["capabilities"] = r["capabilities"] + ["唱歌"]
    if not r["voice"]:
        warnings.append("外在·声音未关联（voice_model_id 空）——灌库后只能文字对话，"
                        "不能说话/唱歌。可后续 link_voice 补。")
    if not r["appearance"]:
        warnings.append("外在·外貌未关联（portrait_path 空）——灌库后无 Live2D 形象，"
                        "不能出镜。可后续 link_appearance 补。")

    return {"ok": not errors, "errors": errors, "warnings": warnings,
            "readiness": r, "checked_at": _now_ms()}


def validate_project(project_id: str, actor: str) -> dict[str, Any]:
    """对 IP 集全部角色做 dry-run 校验（不落库）。全过的角色转 validated。

    全角色 validated 时 IP 集转 ready。返回每角色校验结果汇总。
    """
    chars = list_characters(project_id)
    if not chars:
        raise IpProjectError("IP 集还没有角色（先 add_character）")
    results: list[dict] = []
    all_ok = True
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT state FROM ip_project WHERE project_id = %s FOR UPDATE",
                        (project_id,))
            prow = cur.fetchone()
            if prow is None:
                raise IpProjectNotFound(f"IP 集不存在: {project_id}")
            for c in chars:
                v = _validate_one(c)
                results.append({"char_id": c.char_id, "persona_id": c.persona_id,
                                "name": c.name, **v})
                new_state = "validated" if v["ok"] else "drafted"
                if c.state != new_state:
                    cur.execute(
                        "UPDATE ip_character SET state = %s, validation = %s,"
                        " updated_at = NOW() WHERE char_id = %s",
                        (new_state, Json(v), c.char_id))
                    _audit(cur, project_id, "validate_char", actor, char_id=c.char_id,
                           old_state=c.state, new_state=new_state,
                           detail={"errors": v["errors"]})
                else:
                    cur.execute(
                        "UPDATE ip_character SET validation = %s, updated_at = NOW()"
                        " WHERE char_id = %s",
                        (Json(v), c.char_id))
                if not v["ok"]:
                    all_ok = False
            # 全过 → IP 集转 ready（从 building/draft/ready 均可；applied 的重灌校验不降级）
            if all_ok and prow["state"] in ("draft", "building"):
                _set_project_state(cur, project_id, "ready", actor,
                                   detail={"trigger": "validate_all_ok"})
            elif not all_ok and prow["state"] == "ready":
                # ready 校验出新错 → 回 building
                _set_project_state(cur, project_id, "building", actor,
                                   detail={"trigger": "validate_has_errors"})
        conn.commit()
    return {"ok": all_ok, "project_id": project_id, "results": results}


# ================================================================ 一键灌库
def apply_project(project_id: str, actor: str) -> dict[str, Any]:
    """一键灌库：persona.yaml + facts + 团队经历 + 挂团队（幂等，可重灌）。

    前置：IP 集 state=ready（或 applied 重灌）。灌完：
    - 每角色 → save_persona_pg（六段覆盖）+ facts（SPO 去重）+ 状态转 seeded
    - IP 集 shared_facts → 团队共同经历（persona_id=_default + team_id=slug + shareable=False）
    - 团队挂载 → create_team_pg + assign_member_pg
    - IP 集 → applied，apply_count +1，applied_at/applied_by 更新
    """
    proj = get_project(project_id)
    if proj is None:
        raise IpProjectNotFound(f"IP 集不存在: {project_id}")
    if proj.state not in ("ready", "applied"):
        raise NotReadyToApply(
            f"IP 集当前状态 {proj.state} 不可灌库（仅 ready/applied 可；"
            f"{'重灌' if proj.state == 'applied' else '先 validate'}）")
    chars = list_characters(project_id)
    not_validated = [c for c in chars if c.state not in ("validated", "seeded")]
    if not_validated:
        raise NotReadyToApply(
            f"仍有 {len(not_validated)} 个角色未过校验："
            f"{[c.persona_id for c in not_validated]}（先 validate）")

    from libs.persona_pg import save_persona_pg, create_team_pg, assign_member_pg

    # 1. 灌每个人格六段 + facts
    seeded: list[str] = []
    for c in chars:
        raw = {
            "identity": c.identity or {},
            "voice": c.voice or {},
            "values": c.values or [],
            "boundaries": c.boundaries or {},
            "memory_policy": {"never_remember": ["第三方隐私", "未公开的真实身份"]},
            "profiles": {
                "private": c.profile_private or {},
                "public": {**(c.profile_public or {}), "must_disclose_ai": True},
            },
        }
        save_persona_pg(c.persona_id, raw)
        # 角色 facts → semantic（persona_id=自己，team_id=IP slug）
        for f in c.facts or []:
            _write_fact_pg(
                str(f.get("subject", "")), str(f.get("predicate", "")),
                str(f.get("obj", "")), confidence=float(f.get("confidence", 0.9)),
                shareable=bool(f.get("shareable", False)), actor="ip_apply",
                account_id=proj.account_id, persona_id=c.persona_id,
                team_id=proj.slug)
        seeded.append(c.persona_id)

    # 2. 团队共同经历（persona_id=_default，纯团队，语义A）
    for f in proj.shared_facts or []:
        _write_fact_pg(
            str(f.get("subject", "")), str(f.get("predicate", "")),
            str(f.get("obj", "")), confidence=float(f.get("confidence", 0.95)),
            shareable=False, actor="ip_apply",
            account_id=proj.account_id, persona_id="_default",
            team_id=proj.slug)

    # 3. 团队挂载
    create_team_pg(proj.slug, proj.team_name or proj.name)
    for pid in seeded:
        assign_member_pg(proj.slug, pid)

    # 4. 角色状态转 seeded + IP 集转 applied
    with _connect() as conn:
        with conn.cursor() as cur:
            for c in chars:
                cur.execute(
                    "UPDATE ip_character SET state = 'seeded', updated_at = NOW()"
                    " WHERE char_id = %s", (c.char_id,))
                _audit(cur, project_id, "seed_char", actor, char_id=c.char_id,
                       old_state=c.state, new_state="seeded",
                       detail={"persona_id": c.persona_id})
            cur.execute(
                """
                UPDATE ip_project SET state = 'applied', applied_at = NOW(),
                    applied_by = %s, apply_count = apply_count + 1, updated_at = NOW()
                WHERE project_id = %s
                """,
                (actor, project_id))
            _audit(cur, project_id, "apply", actor,
                   old_state=proj.state, new_state="applied",
                   detail={"seeded": seeded, "apply_count": proj.apply_count + 1})
        conn.commit()

    # 灌库后就绪度汇总（每角色三维度）
    char_readiness = {c.persona_id: readiness(get_character(c.char_id))
                      for c in chars}
    full_count = sum(1 for r in char_readiness.values() if r["full_digital_human"])
    return {"ok": True, "project_id": project_id, "slug": proj.slug,
            "seeded": seeded, "apply_count": proj.apply_count + 1,
            "team": proj.slug,
            "readiness": char_readiness,
            "note": f"已灌库 {len(seeded)} 个人格 + 团队 {proj.slug}。"
                    f"其中 {full_count} 个是完整数字人（内外合一），"
                    f"{len(seeded) - full_count} 个仅内在（文字对话）。"
                    f"补外在：link_voice/link_appearance 后无需重灌（外在是引用不是灌入）。"
                    f"版本调整：回 building 改设定后可重新 apply。"}


def _write_fact_pg(subject: str, predicate: str, obj: str, *,
                   confidence: float, shareable: bool, actor: str,
                   account_id: str, persona_id: str, team_id: str) -> None:
    """写一条 semantic fact（SPO 五元组去重）。复用 memory_pg 的写入。

    这里不直接调 memory_pg.add_fact 是因为它走全局 store 单例；
    流水线灌库要精确控制 persona_id/team_id，直接用底层接口。
    """
    from libs.memory_pg import MemoryStorePG
    store = MemoryStorePG()  # 连接参数全走 env，与全局一致
    store.add_fact(
        subject=subject, predicate=predicate, obj=obj,
        confidence=confidence, shareable=shareable,
        evidence=f"ip_apply:{actor}",
        account_id=account_id,
        persona_id=persona_id, team_id=team_id,
    )


# ================================================================ 审计查询
def list_audit(project_id: str, limit: int = 100) -> list[dict]:
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT ts, char_id, action, actor, old_state, new_state, detail
                FROM ip_project_audit WHERE project_id = %s
                ORDER BY ts DESC LIMIT %s
                """,
                (project_id, max(1, min(limit, 500))))
            return [dict(r) for r in cur.fetchall()]
