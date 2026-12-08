-- LDT 数字分身 · PostgreSQL schema
-- 设计原则：
--   1. 与 libs/persona.py 的六段结构对齐（identity/voice/values/boundaries/memory_policy/profiles）
--   2. 与 libs/memory.py 的三层记忆对齐（episodic/semantic/relational）
--   3. 支持多人格 + 团队共享 + 公众曝光三级隔离
--   4. 保留审计追踪（memory_audit）

-- ============================================================
-- 1. 人格表（personas）
-- ============================================================
-- 存储 persona.yaml 的六段内容，jsonb 类型保留灵活性
CREATE TABLE IF NOT EXISTS personas (
    id              SERIAL PRIMARY KEY,
    persona_id      TEXT NOT NULL UNIQUE,           -- 人格 id，如 "noah", "mio"
    identity        JSONB NOT NULL,                 -- {name, self_description, origin}
    voice           JSONB NOT NULL,                 -- {base_tone, sentence_length, verbal_tics, forbidden_phrases, examples}
    values          JSONB NOT NULL DEFAULT '[]',    -- ["诚实：不确定就说不确定", ...]
    boundaries      JSONB NOT NULL,                 -- {never_claim_human, refuse_when_asked_if_ai, sensitive_topics}
    memory_policy   JSONB NOT NULL DEFAULT '{}',    -- {remember, never_remember, retention_days}
    profiles        JSONB NOT NULL DEFAULT '{}',    -- {private: {...}, public: {...}}
    appearance      JSONB NOT NULL DEFAULT '{}',    -- {skin, hair, eye, cloth} 2D 形象基色（可选，后加列）
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_personas_persona_id ON personas(persona_id);

-- ============================================================
-- 2. 团队表（teams）
-- ============================================================
CREATE TABLE IF NOT EXISTS teams (
    id              SERIAL PRIMARY KEY,
    team_id         TEXT NOT NULL UNIQUE,           -- 团队 id，如 "ouroboros"
    name            TEXT NOT NULL DEFAULT '',       -- 显示名
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_teams_team_id ON teams(team_id);

-- ============================================================
-- 3. 团队成员表（team_members）
-- ============================================================
-- 单团队归属：一个人格最多属一个团队
CREATE TABLE IF NOT EXISTS team_members (
    id              SERIAL PRIMARY KEY,
    team_id         TEXT NOT NULL REFERENCES teams(team_id) ON DELETE CASCADE,
    persona_id      TEXT NOT NULL REFERENCES personas(persona_id) ON DELETE CASCADE,
    joined_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE(team_id, persona_id)                     -- 防重复加入
);
CREATE INDEX IF NOT EXISTS idx_team_members_team ON team_members(team_id);
CREATE INDEX IF NOT EXISTS idx_team_members_persona ON team_members(persona_id);

-- ============================================================
-- 4. 激活指针表（active_persona）
-- ============================================================
-- 单机只有一个激活人格，用单行表存
-- 注意：不加外键——初始 _default 人格可能还不存在
CREATE TABLE IF NOT EXISTS active_persona (
    id              INTEGER PRIMARY KEY CHECK (id = 1),  -- 单行约束
    persona_id      TEXT NOT NULL,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ============================================================
-- 5. 事件记忆表（episodic）
-- ============================================================
CREATE TABLE IF NOT EXISTS episodic (
    id              BIGSERIAL PRIMARY KEY,
    ts              BIGINT NOT NULL,                -- 毫秒时间戳
    session_id      TEXT NOT NULL,
    profile         TEXT NOT NULL,                  -- private | public
    summary         TEXT NOT NULL,
    detail          TEXT,
    emotion         TEXT,
    salience        REAL DEFAULT 0.5,
    shareable       BOOLEAN DEFAULT FALSE,
    sensitive       BOOLEAN DEFAULT FALSE,
    archived        BOOLEAN DEFAULT FALSE,
    account_id      TEXT NOT NULL DEFAULT 'local',
    persona_id      TEXT NOT NULL DEFAULT '_default',
    team_id         TEXT NOT NULL DEFAULT '_default',
    env             TEXT NOT NULL DEFAULT 'today',   -- 三备份容灾：yesterday/today/tomorrow
    embedding       BYTEA,                          -- numpy 向量二进制
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_episodic_ts ON episodic(ts);
CREATE INDEX IF NOT EXISTS idx_episodic_share ON episodic(shareable);
CREATE INDEX IF NOT EXISTS idx_episodic_persona ON episodic(persona_id);
CREATE INDEX IF NOT EXISTS idx_episodic_team ON episodic(team_id);
CREATE INDEX IF NOT EXISTS idx_episodic_env ON episodic(env);

-- ============================================================
-- 6. 语义记忆表（semantic）
-- ============================================================
CREATE TABLE IF NOT EXISTS semantic (
    id              BIGSERIAL PRIMARY KEY,
    subject         TEXT NOT NULL,
    predicate       TEXT NOT NULL,
    object          TEXT NOT NULL,
    confidence      REAL DEFAULT 0.6,
    first_seen      BIGINT NOT NULL,
    last_seen       BIGINT NOT NULL,
    evidence        TEXT,
    shareable       BOOLEAN DEFAULT FALSE,
    account_id      TEXT NOT NULL DEFAULT 'local',
    persona_id      TEXT NOT NULL DEFAULT '_default',
    team_id         TEXT NOT NULL DEFAULT '_default',
    env             TEXT NOT NULL DEFAULT 'today',   -- 三备份容灾：yesterday/today/tomorrow
    embedding       BYTEA,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    -- 唯一键：同一 SPO 可属不同人格、不同团队、不同环境档位
    UNIQUE(subject, predicate, object, persona_id, team_id, env)
);
CREATE INDEX IF NOT EXISTS idx_semantic_subject ON semantic(subject);
CREATE INDEX IF NOT EXISTS idx_semantic_persona ON semantic(persona_id);
CREATE INDEX IF NOT EXISTS idx_semantic_team ON semantic(team_id);
CREATE INDEX IF NOT EXISTS idx_semantic_env ON semantic(env);

-- ============================================================
-- 7. 关系记忆表（relational）
-- ============================================================
-- 多人格叙事分档（2026-10-25）：**每 persona_id 一行**——每份人格有自己的
-- 亲密度/信任/自我叙事。旧库（单行 CHECK(id=1)）由 memory_pg 的
-- _migrate_relational_persona() 幂等迁移（加列+去约束+回填 '_default'）。
CREATE TABLE IF NOT EXISTS relational (
    id              BIGSERIAL PRIMARY KEY,
    persona_id      TEXT NOT NULL UNIQUE DEFAULT '_default',
    intimacy        REAL DEFAULT 0.1,
    trust           REAL DEFAULT 0.5,
    open_questions  TEXT,
    self_narrative  TEXT,
    updated_at      BIGINT
);

-- ============================================================
-- 8. 审计表（memory_audit）
-- ============================================================
CREATE TABLE IF NOT EXISTS memory_audit (
    id              BIGSERIAL PRIMARY KEY,
    ts              BIGINT NOT NULL,
    action          TEXT NOT NULL,                  -- write | update | delete | reject
    table_name      TEXT,
    row_id          BIGINT,
    reason          TEXT,
    actor           TEXT,                           -- dialogue | reflect_loop | user | filter
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON memory_audit(ts);

-- ============================================================
-- 9. 元信息表（memory_meta）
-- ============================================================
CREATE TABLE IF NOT EXISTS memory_meta (
    key             TEXT PRIMARY KEY,
    value           TEXT
);

-- ============================================================
-- 10. 粉丝表（fans）
-- ============================================================
CREATE TABLE IF NOT EXISTS fans (
    id              BIGSERIAL PRIMARY KEY,
    user_id         TEXT NOT NULL UNIQUE,
    level           INTEGER DEFAULT 1,
    exp             INTEGER DEFAULT 0,
    last_seen_ms    BIGINT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ============================================================
-- 初始化数据
-- ============================================================
-- 默认激活指针（指向 _default 人格）
INSERT INTO active_persona (id, persona_id) VALUES (1, '_default')
ON CONFLICT (id) DO NOTHING;

-- 默认元信息
INSERT INTO memory_meta (key, value) VALUES ('embed_dim', '256')
ON CONFLICT (key) DO NOTHING;
