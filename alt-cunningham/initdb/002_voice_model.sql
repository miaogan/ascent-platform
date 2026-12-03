-- LDT 数字分身 · 精调流水线 schema（voice_model + voice_train_job）
-- 设计原则：
--   1. 模型版本化：voice_model 存「一份音色」的元数据 + 状态机（draft→training→ready→published）
--   2. 训练任务分离：voice_train_job 存「一次训练」的过程数据（进度/日志/产物路径）
--   3. RBAC：account_id 关联 libs/accounts.py，配合 require_role 做三档（admin/user/guest）
--   4. 审计：所有状态变更写 voice_model_audit

-- ============================================================
-- 1. 音色模型表（voice_model）
-- ============================================================
-- 「一份音色」的元数据。state 机：
--   draft（草稿，可编辑素材） → training（训练中） → ready（可试听 demo）
--   → published（已发布，guest 可见可听） → archived（归档，不再用）
-- 注：published 才能被 TTS 引擎加载（正式生效）
CREATE TABLE IF NOT EXISTS voice_model (
    id              SERIAL PRIMARY KEY,
    model_id        TEXT NOT NULL UNIQUE,           -- 业务 id，如 "vm-a1b2c3"
    account_id      TEXT NOT NULL,                  -- 属主（关联 account 表）
    persona_id      TEXT,                           -- 绑定人格（可空；飞升人格训练入口用）
    name            TEXT NOT NULL,                  -- 显示名，如 "溟月本音"
    description     TEXT NOT NULL DEFAULT '',       -- 描述
    state           TEXT NOT NULL DEFAULT 'draft',  -- draft|training|ready|published|archived
    base_engine     TEXT NOT NULL DEFAULT 'cosyvoice2',  -- cosyvoice2|soulx_singer|gpt_sovits|rvc
    train_mode      TEXT NOT NULL DEFAULT 'quick',  -- quick（5~10min 素材）|full（30min+ 素材）

    -- 素材（上传阶段填）
    ref_audio_path  TEXT,                           -- 主参考音（30s 干声）
    ref_audio_duration_s REAL,                      -- 时长秒数（校验素材门槛）
    ref_text        TEXT,                           -- 参考音逐字转录（零样本/精调都要）
    extra_samples   JSONB NOT NULL DEFAULT '[]',    -- [{path, duration_s, text}] 额外样本（精调用）

    -- 训练产物（train 阶段填）
    ckpt_path       TEXT,                           -- 模型权重路径（优先相对仓库根）
    train_meta      JSONB NOT NULL DEFAULT '{}',    -- {epochs, lr, batch_size, loss, cer, ...}

    -- 试听与发布
    demo_audio_path TEXT,                           -- 试听 demo（30s 短音频）
    demo_text       TEXT NOT NULL DEFAULT '',       -- demo 用的文本
    published_at    TIMESTAMPTZ,                    -- 发布时间（published 后才有）
    published_by    TEXT,                           -- 发布操作人（admin account_id）

    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
-- 老库补列（initdb 只在首次建库跑，这里给手工重跑/升级兜底）
ALTER TABLE voice_model ADD COLUMN IF NOT EXISTS persona_id TEXT;
CREATE INDEX IF NOT EXISTS idx_voice_model_account ON voice_model(account_id);
CREATE INDEX IF NOT EXISTS idx_voice_model_persona ON voice_model(persona_id);
CREATE INDEX IF NOT EXISTS idx_voice_model_state ON voice_model(state);
CREATE INDEX IF NOT EXISTS idx_voice_model_published ON voice_model(published_at) WHERE state = 'published';

-- ============================================================
-- 2. 训练任务表（voice_train_job）
-- ============================================================
-- 「一次训练」的过程数据。一个 voice_model 可有多个 job（重训/调参）。
-- status 机：queued → preparing → training → evaluating → done|failed|cancelled
CREATE TABLE IF NOT EXISTS voice_train_job (
    id              SERIAL PRIMARY KEY,
    job_id          TEXT NOT NULL UNIQUE,           -- 业务 id，如 "vtj-x9y8z7"
    model_id        TEXT NOT NULL REFERENCES voice_model(model_id) ON DELETE CASCADE,
    account_id      TEXT NOT NULL,                  -- 触发人
    executor        TEXT NOT NULL,                  -- local_lora | cloud_gpu | rvc | placeholder
    status          TEXT NOT NULL DEFAULT 'queued', -- queued|preparing|training|evaluating|done|failed|cancelled
    progress        REAL NOT NULL DEFAULT 0,        -- 0.0~1.0
    current_step    TEXT NOT NULL DEFAULT '',       -- 当前阶段（人类可读，如 "epoch 12/50"）
    log_tail        TEXT NOT NULL DEFAULT '',       -- 日志尾部（最近 4KB）
    error           TEXT,                           -- 失败原因（status=failed 时）
    train_config    JSONB NOT NULL DEFAULT '{}',    -- {epochs, lr, batch_size, ...}
    metrics         JSONB NOT NULL DEFAULT '{}',    -- {final_loss, cer, similarity, ...}
    started_at      TIMESTAMPTZ,
    finished_at     TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_voice_train_job_model ON voice_train_job(model_id);
CREATE INDEX IF NOT EXISTS idx_voice_train_job_status ON voice_train_job(status);
CREATE INDEX IF NOT EXISTS idx_voice_train_job_account ON voice_train_job(account_id);

-- ============================================================
-- 3. 审计表（voice_model_audit）
-- ============================================================
CREATE TABLE IF NOT EXISTS voice_model_audit (
    id              BIGSERIAL PRIMARY KEY,
    ts              BIGINT NOT NULL,                -- 毫秒时间戳
    model_id        TEXT NOT NULL,
    action          TEXT NOT NULL,                  -- create|upload|train_start|train_done|publish|archive|delete|state_change
    actor           TEXT NOT NULL,                  -- account_id
    old_state       TEXT,
    new_state       TEXT,
    detail          JSONB,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_voice_audit_model ON voice_model_audit(model_id);
CREATE INDEX IF NOT EXISTS idx_voice_audit_ts ON voice_model_audit(ts);

-- ============================================================
-- 4. 约束注释
-- ============================================================
-- 状态转移合法性由 libs/voice_model_pg.py 在应用层校验（DB 层不加 CHECK 约束，
-- 保留扩展弹性）。
--
-- 权限矩阵（在 services/api/main.py 用 require_role 强制）：
--   admin  : 全量 CRUD + 任意 train + publish/archive/delete 任何人的模型
--   user   : CRUD 自己的模型（account_id=自己） + train 自己的 + 试听自己的 demo
--            （不能 publish——发布要 admin 审核）
--   guest  : 只读已发布（state=published）的列表 + 试听已发布的 demo
--            （不能创建、不能上传、不能训练）
