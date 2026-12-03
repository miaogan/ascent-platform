-- LDT 数字分身 · IP 集团队流水线 schema（ip_project + ip_character + ip_project_audit）
-- 设计原则（与 002_voice_model.sql 同构）：
--   1. IP 集（ip_project）：一个 IP/团队壳 的元数据 + 状态机
--      （draft→building→ready→applied→archived）
--   2. 角色（ip_character）：IP 集里每个角色的人格六段草稿 + 校验状态机
--      （empty→drafted→validated→seeded）
--   3. RBAC：account_id 关联 libs/accounts.py，配合 require_role 做三档（admin/user/guest）
--   4. 审计：所有状态变更写 ip_project_audit
--
-- 流水线定位：
--   「新建 IP 集 → 添加角色 → 逐角色补六段 → dry-run 校验 → 一键灌库
--    （persona.yaml + facts + 团队经历 + 挂团队） → 版本调整重灌 → 归档」
--   替代 XB3/赛博朋克那种「手写 plan.md + 手写 seed_*.py」的离线模式。

-- ============================================================
-- 1. IP 集表（ip_project）
-- ============================================================
-- 「一个 IP/团队壳」的元数据。state 机：
--   draft（新建，只有壳） → building（已加角色，补设定中） → ready（全部角色过校验）
--   → applied（已灌库，团队+人格生效） → archived（归档，不再用）
-- 注：applied 后还能回 building 继续改（版本调整），改完重新 applied。
CREATE TABLE IF NOT EXISTS ip_project (
    id              SERIAL PRIMARY KEY,
    project_id      TEXT NOT NULL UNIQUE,           -- 业务 id，如 "ipp-a1b2c3"
    account_id      TEXT NOT NULL,                  -- 属主（关联 account 表）
    name            TEXT NOT NULL,                  -- IP 集名，如 "异度神剑3 衔尾蛇"
    slug            TEXT NOT NULL UNIQUE,           -- 英文 slug，作 team_id/persona_id 前缀，如 "ouroboros"
    description     TEXT NOT NULL DEFAULT '',       -- 世界观/团队简介
    state           TEXT NOT NULL DEFAULT 'draft',  -- draft|building|ready|applied|archived

    -- 灌库配置
    team_name       TEXT NOT NULL DEFAULT '',       -- 团队显示名（灌库时建 team）
    shared_facts    JSONB NOT NULL DEFAULT '[]',    -- 团队共同经历 [{subject,predicate,obj}]
                                                    -- （灌库时写 persona_id=_default+team_id=slug+shareable=false，语义A）

    -- 灌库产物（apply 阶段填）
    applied_at      TIMESTAMPTZ,                    -- 最近一次灌库时间
    applied_by      TEXT,                           -- 最近一次灌库操作人（admin account_id）
    apply_count     INTEGER NOT NULL DEFAULT 0,     -- 灌库次数（版本调整重灌会 +1）

    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_ip_project_account ON ip_project(account_id);
CREATE INDEX IF NOT EXISTS idx_ip_project_state ON ip_project(state);
CREATE INDEX IF NOT EXISTS idx_ip_project_slug ON ip_project(slug);

-- ============================================================
-- 2. 角色表（ip_character）
-- ============================================================
-- 「IP 集里一个角色」的人格六段草稿。state 机：
--   empty（只有名字+定位） → drafted（六段已填，未校验） → validated（dry-run 过安全校验）
--   → seeded（已灌库成 persona.yaml + facts）
-- 六段与 libs/persona.py 的六段 schema 对齐（identity/voice/values/boundaries
-- + profile_private/profile_public）。
CREATE TABLE IF NOT EXISTS ip_character (
    id              SERIAL PRIMARY KEY,
    char_id         TEXT NOT NULL UNIQUE,           -- 业务 id，如 "ipc-x9y8z7"
    project_id      TEXT NOT NULL REFERENCES ip_project(project_id) ON DELETE CASCADE,
    persona_id      TEXT NOT NULL,                  -- 灌库后的 persona_id，如 "noah"（slug 内唯一）
    name            TEXT NOT NULL,                  -- 显示名，如 "诺亚"
    role_desc       TEXT NOT NULL DEFAULT '',       -- 定位，如 "主剑士/送别者"
    state           TEXT NOT NULL DEFAULT 'empty',  -- empty|drafted|validated|seeded

    -- 人格六段草稿（drafted 阶段填）
    identity        JSONB,                          -- {name, self_description, origin}
    voice           JSONB,                          -- {tone, tics, ...}
    "values"        JSONB,                          -- ["诚实", "克制", ...]
    boundaries      JSONB,                          -- {hard_no, soft_no, ...}
    profile_private JSONB,                          -- 私密档案段
    profile_public  JSONB,                          -- 公开档案段

    -- 核心事实（灌库时逐条写 semantic，persona_id=自己+team_id=IP slug）
    facts           JSONB NOT NULL DEFAULT '[]',    -- [{subject,predicate,obj,confidence,shareable}]

    -- 外在维度（弱合并，2026-10-24 补）：声音 + 外貌。可空降级——
    -- 只内在=文字对话；只外在=模拟声音讲话/唱歌；内外合一才是完整数字人。
    voice_model_id  TEXT,                           -- 关联 voice_model.model_id（外在·声音）
    portrait_path   TEXT,                           -- Live2D 立绘路径（外在·外貌）

    -- 校验产物（validate 阶段填）
    validation      JSONB NOT NULL DEFAULT '{}',    -- {ok, errors[], warnings[], checked_at}

    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE(project_id, persona_id)                  -- 同 IP 集内 persona_id 唯一
);
CREATE INDEX IF NOT EXISTS idx_ip_character_project ON ip_character(project_id);
CREATE INDEX IF NOT EXISTS idx_ip_character_state ON ip_character(state);

-- ============================================================
-- 3. 审计表（ip_project_audit）
-- ============================================================
CREATE TABLE IF NOT EXISTS ip_project_audit (
    id              BIGSERIAL PRIMARY KEY,
    ts              BIGINT NOT NULL,                -- 毫秒时间戳
    project_id      TEXT NOT NULL,
    char_id         TEXT,                           -- 角色级操作才有（create_char/draft_char/validate_char/seed_char）
    action          TEXT NOT NULL,                  -- create_project|add_char|draft_char|validate|apply|archive|delete|state_change
    actor           TEXT NOT NULL,                  -- account_id
    old_state       TEXT,
    new_state       TEXT,
    detail          JSONB,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_ip_audit_project ON ip_project_audit(project_id);
CREATE INDEX IF NOT EXISTS idx_ip_audit_ts ON ip_project_audit(ts);

-- ============================================================
-- 4. 约束注释
-- ============================================================
-- 状态转移合法性由 libs/ip_project_pg.py 在应用层校验（DB 层不加 CHECK 约束，
-- 保留扩展弹性）。
--
-- 权限矩阵（在 services/api/main.py 用 require_role 强制）：
--   admin  : 全量 CRUD + validate + apply（灌库）任何人的 IP 集 + archive/delete
--   user   : CRUD 自己的 IP 集（account_id=自己） + 加角色 + 补六段 + dry-run 校验
--            （不能 apply——灌库写全局共享人格与团队，属系统侧，要 admin）
--   guest  : 完全不可见（IP 集是创作设定底稿，一律 403；灌库后的成品人格
--            走 /persona/list 的既有脱敏公开）
