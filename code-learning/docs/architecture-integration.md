系统融合架构设计文档（code_learning × NexusFlow V1.0）


1. 背景与定位

• 业务前台（code_learning · 逃跑计划）：面向程序员职业跃迁的垂直业务工作台，承担交互界面、学习进度状态机、JD 三态对位逻辑（零分数纯证据）及跃迁档案聚合。 [1] (https://github.com/miaogan/code_learning/tree/dev#:~:text=%E8%B7%91%E8%B7%AF%E8%AE%A1%E5%88%92%20%C2%B7%20%E5%A4%96%E5%8C%85%E5%B7%A5%E7%A8%8B%E5%B8%88%E7%9A%84%E8%B7%83%E8%BF%81%E5%B7%A5%E4%BD%9C%E5%8F%B0%20CI%20%E4%BB%8E%E5%A4%96%E5%8C%85%E4%BA%A4%E4%BB%98%E5%88%B0%E6%9B%B4%E9%AB%98%E5%B9%B3%E5%8F%B0%EF%BC%8C%E4%B8%8D%E9%9D%A0%E4%B8%80%E5%8F%A5%E2%80%9C%E6%88%91%E6%83%B3%E8%BF%9B%E5%A4%A7%E5%8E%82%E2%80%9D%EF%BC%8C%E9%9D%A0%E5%8F%AF%E9%AA%8C%E8%AF%81%E7%9A%84%E8%83%BD%E5%8A%9B%E8%AF%81%E6%8D%AE%E3%80%82,%E5%8E%9F%E5%8F%A5%20%2B%20%E7%94%BB%E5%83%8F%E8%AF%81%E6%8D%AE%20%2B%20%E7%BC%BA%E5%8F%A3%E4%BA%8C%E5%88%86)
• 引擎底座（NexusFlow）：分布式 AI 编排与 RAG 基础设施，隐藏于容器内网，统一接管全局认证权限、文档版面解析、混合检索、多智能体面试编排、代码沙箱判题、安全门禁与可观测性。
• 核心设计原则：
	1. 前后台物理收敛：仅暴露 code_learning 唯一公网入口（Nginx），NexusFlow 零公网端口暴露。
	2. 唯一身份事实源（SSOT）：退役 code_learning 独立账号库，全局认证、RBAC 权限点与令牌即时吊销统一收口至 NexusFlow。
	3. 管理员同源内嵌管控：普通学员仅见前台业务界面；管理员登录后通过同源路由（/admin/engine/*）无缝内嵌打开 NexusFlow 控制台，实现轨迹白盒排障与在线策略调优。
	4. 单机轻量化保留：保留 NEXUSFLOW_ENABLED 降级开关（默认 false），确保无重型依赖时的单机启动与 CI 零网络单测门禁不受影响。 [1] (https://github.com/miaogan/NexusFlow/tree/trae/agent-YSRSaB#:~:text=%E8%AE%A4%E8%AF%81%E4%B8%8E%E8%B4%A6%E5%8F%B7%E7%AE%A1%E7%90%86%E6%8B%86%E6%88%90%E4%B8%A4%E4%B8%AA%E7%8B%AC%E7%AB%8B%20gRPC%20%E6%9C%8D%E5%8A%A1%EF%BC%88%20identity.proto%20%E5%A5%91%E7%BA%A6%EF%BC%89%EF%BC%9A,JWT%20%E7%AD%BE%E5%8F%91%E3%80%82%20-%20User%20Service%EF%BC%88:9097), [2] (https://github.com/miaogan/code_learning/tree/dev#:~:text=%E6%B2%A1%E6%9C%89%20PostgreSQL%20/%20Redis%20%E4%B9%9F%E8%83%BD%E8%B7%91%EF%BC%88%E9%BB%98%E8%AE%A4%E8%87%AA%E5%8A%A8%EF%BC%89,%E5%85%A8%E9%83%A8%E9%80%9A%E8%BF%87%EF%BC%88AI%20%E5%85%A8%E9%93%BE%E8%B7%AF%E6%B3%A8%E5%85%A5%20FakeAI%20%EF%BC%8C%20%E9%9B%B6%E7%BD%91%E7%BB%9C)

2. 总体架构拓扑

```mermaid
flowchart TB
    U["学员 / 管理员浏览器"]

    NG["Nginx<br/>唯一公网入口"]

    subgraph CL["code_learning 前店"]
        FE["前台 Web<br/>学习 · JD 对位 · 面试 · 刷题 · 跃迁档案"]
        BE["后端 API<br/>RS256 公钥验签 + jti 吊销校验"]
        ADMIN["管理壳页面<br/>/admin/engine/*"]
    end

    subgraph NF["NexusFlow 后厂 · Docker 内网 · 零公网端口"]
        GW["gateway"]
        WEB["web 控制台"]
        WF["workflow-engine"]
        AUTH["Auth Service · gRPC<br/>JWT 签发"]
        USER["User Service :9097"]
        AGENT["Agent Hub<br/>多角色 SubAgent"]
        SBOX["OpenSandbox<br/>代码判题"]
        MINERU["MinerU<br/>版面解析 + PII 脱敏"]
        NL2SQL["NL2SQL 节点"]
        RAG["混合检索<br/>Dense + Sparse + LightRAG"]
    end

    subgraph PG["PostgreSQL 16 · 单实例双库"]
        PGN["nexusflow 库<br/>identity_users · kb_permissions · 会话 · 审计"]
        PGS["skillcoach 库<br/>学习进度 · 刷题 · JD 快照 · 跃迁档案"]
    end

    subgraph RD["Redis · 单实例多 DB"]
        R0["DB 0 · NexusFlow<br/>jti 黑名单 · 任务状态 · Trace Span"]
        R1["DB 1 · code_learning<br/>限流窗口 · 只读缓存"]
    end

    U -->|"HTTPS"| NG
    NG -->|"/ 业务路由"| FE
    NG -->|"/admin/engine/*<br/>JWT 需含 * 权限点，否则 404"| ADMIN
    ADMIN -->|"同源内嵌<br/>SAMEORIGIN · frame-ancestors self"| WEB
    FE --> BE
    BE -->|"/v1/search"| GW
    BE -->|"SSE 流式对话"| GW
    BE -->|"沙箱判题 / 反馈"| GW
    BE -->|"jti 黑名单查询"| R0
    BE -->|"限流 / 缓存"| R1
    BE -->|"业务读写"| PGS
    GW --> AUTH
    GW --> WF
    GW --> AGENT
    GW --> SBOX
    GW --> MINERU
    AUTH --> USER
    AUTH -->|"签发 / 吊销"| R0
    AUTH --> PGN
    USER --> PGN
    AGENT --> RAG
    RAG --> PGN
    WF --> NL2SQL
    NL2SQL -->|"只读角色 skillcoach_ro"| PGS
    PGS -->|"user_id 引用 identity_users.id"| PGN
    MINERU -.->|"task.completed Webhook"| BE
```

3. 身份认证与 RBAC 权限模型


3.1 全局安全策略

• 关闭公开入口：在 NexusFlow 中配置 ALLOW_SELF_REGISTER=false 与 ALLOW_ANONYMOUS=false，所有学员账号均由管理员在控制台统一创建与启停。
• 共享验签与秒级吊销：code_learning 后端配置与 NexusFlow 相同的 JWT 签名密钥（JWT_SECRET）与 Redis 实例。请求到达时在本地解析 Token 内的 permissions 声明，并查询 Redis jti 黑名单，实现免 RPC 回调的高性能鉴权与全局毫秒级封禁。 [1] (https://github.com/miaogan/NexusFlow/tree/trae/agent-YSRSaB#:~:text=%E8%87%AA%E5%8A%A9%E6%B3%A8%E5%86%8C%EF%BC%88%20ALLOW_SELF_REGISTER%20%E5%8F%AF%E5%85%B3%EF%BC%89%EF%BC%8C%E9%BB%98%E8%AE%A4%E5%88%86%E9%85%8D%20viewer%20POST,/login%20%E7%99%BB%E5%BD%95%E5%90%8E%EF%BC%8C%20admin%20%E5%8F%AF%E5%9C%A8%22%E7%94%A8%E6%88%B7%E7%AE%A1%E7%90%86%22%E9%A1%B5%E5%88%9B%E5%BB%BA%E8%B4%A6%E5%8F%B7%E3%80%81%E5%88%86%E9%85%8D%E8%A7%92%E8%89%B2%E3%80%81%E5%90%AF%E5%81%9C%E7%94%A8%E6%88%B7%EF%BC%8C%E5%B9%B6%E6%96%B0%E5%BB%BA%E8%87%AA%E5%AE%9A%E4%B9%89%E8%A7%92%E8%89%B2%E3%80%82%E6%9C%AA%E7%99%BB%E5%BD%95%E5%8F%AF%E7%82%B9%22%E4%BB%A5%E5%8C%BF%E5%90%8D%E8%BA%AB%E4%BB%BD%E6%B5%8F%E8%A7%88%22%EF%BC%88%E9%9C%80%20ALLOW_ANONYMOUS=true), [2] (https://github.com/miaogan/NexusFlow/tree/trae/agent-YSRSaB#:~:text=HS256%20JWT%EF%BC%8Cclaims%20%E6%90%BA%E5%B8%A6%20tenant_id%20/,%E4%B8%8D%E8%83%BD%E5%BD%93%20access%20%E7%94%A8%E3%80%82%E6%9D%83%E9%99%90%E7%82%B9%E5%9C%A8%E7%99%BB%E5%BD%95%E6%97%B6%E7%94%B1%E8%A7%92%E8%89%B2%E5%B1%95%E5%BC%80%E5%B9%B6%E5%86%99%E5%85%A5%20token%EF%BC%8C%E7%BD%91%E5%85%B3%E6%8D%AE%E6%AD%A4%E6%9C%AC%E5%9C%B0%E5%88%A4%E5%AE%9A%E6%9D%83%E9%99%90%EF%BC%8C%E6%97%A0%E9%9C%80%E6%AF%8F%E6%AC%A1%E5%9B%9E%E8%B0%83%E9%89%B4%E6%9D%83%E6%9C%8D%E5%8A%A1%EF%BC%9B%E4%BB%85%E9%A2%9D%E5%A4%96%E6%9F%A5%E8%AF%A2%E4%B8%80%E6%AC%A1%E5%90%8A%E9%94%80%E5%90%8D%E5%8D%95%E4%BB%A5%E6%8B%A6%E6%88%AA%E5%B7%B2%E7%99%BB%E5%87%BA%E7%9A%84%20jti)

3.2 角色与知识库权限矩阵


角色标识	全局 RBAC 权限点	知识库级隔离 (kb_permissions)	系统可见性
admin	*（通配符全量权限）	所有知识库默认 kb:admin	前台全功能 + 侧边栏展示「引擎控制台」内嵌入口
student	search:use, kb:read, usage:read	• 公共教程库 (kb_sys_tutorials)：kb:viewer
• 公共题库 (kb_sys_questions)：kb:viewer
• 个人简历库 (kb_user_<user_id>)：上传时自动创建并授予本人 kb:editor	仅可访问 code_learning 前台；访问 /admin/engine/* 均被拦截

4. 全链路业务与能力归属映射


4.1 职责边界划分（前店后厂）


能力域	code_learning（前店保留）	NexusFlow（后厂接管）	联动契约
简历与画像	画像页面展示、逐条 sourceQuote 编辑、简历版本管理	MinerU 复杂版面解析（生成 Markdown + layout.json）+ PII 敏感信息自动脱敏	透传学员 JWT 上传至私有库 → 解析完成通过 task.completed Webhook 回调通知前端入库
岗位对位 (JD)	技术词三态判定（已具备/待验证/缺失）、“零分数纯证据”展示规则	私有简历库 Dense + Sparse + LightRAG 图谱三路混合检索与重排	code_learning 提取 JD 技能点后并发查询 NexusFlow /v1/search 获取原文切片证据
模拟面试与问答	面试场次记录、成绩趋势图表、禁用实时作弊提示产品护栏	Agent Hub 多角色 SubAgent（简历深挖官/JD 考核官）、粘性追问（2 轮锁定）、跨场次长期记忆	通过 /v1/openai/chat/completions 流式 SSE 透传对话，完整保留 [n] 引用角标
工程题与刷题	章节树目录、阅读打勾进度 (✓)、标准选择题判分、错题本状态机	OpenSandbox 强隔离代码运行判题（ACP 工程题/算法题）、错题变式推荐、负反馈降权 (FeedbackPenalty)	编程提交转发 /v1/sandbox/execute 获取真实运行退出码；前端“踩/纠错”转发 /v1/feedback
学习与数据问答	跃迁档案（/leap）一页三块聚合展示	Workflow DAG + NL2SQL 节点（直连业务库只读账号，强制注入 user_id 过滤，生成学习单与历史统计）	code_learning 触发指定 workflow_id 运行，接收结构化诊断报告与推荐章节/题目 ID
采集与安全治理	管理员内嵌控制台壳页面（/admin/engine/*）	Connector 定时采集技术雷达、Guardrail 提示词注入拦截、LLM Gateway 熔断配额、Audit 分区审计	管理员在同源内嵌界面直接查看运行轨迹图（Trace）、调整 SubAgent 提示词与审核反馈

5. 数据存储与元数据对齐规范

5.1 中间件资源共享策略

• PostgreSQL 16（单实例双库隔离）：
	• nexusflow 库：存储权威身份表（identity_users、kb_permissions）、会话消息、记忆正文与审计日志。
	• skillcoach 库：存储学习进度、刷题记录、JD 对位快照与跃迁档案，所有业务表的 user_id 字段直接引用 nexusflow.identity_users.id。同时创建一个只读数据库角色（skillcoach_ro）供 NexusFlow 的 NL2SQL 节点查询。 [1] (https://github.com/miaogan/NexusFlow/tree/trae/agent-YSRSaB#:~:text=%E5%90%AF%E5%8A%A8%E6%97%B6%E8%87%AA%E5%8A%A8%E5%BB%BA%20identity_users%20/%20identity_roles%20/%20knowledge_bases%20/%20kb_permissions%20%E8%A1%A8)
• Redis（单实例多 DB 隔离）：
	• DB 0：归属 NexusFlow（JWT 吊销黑名单、任务状态机、分布式追踪 Span）。
	• DB 1：归属 code_learning（接口限流窗口、高频只读题目缓存）。 [1] (https://github.com/miaogan/code_learning/tree/dev#:~:text=redis%20%EF%BC%88%E9%99%90%E6%B5%81%E7%AA%97%E5%8F%A3%20/%20%E4%BC%9A%E8%AF%9D%E7%BC%93%E5%AD%98%20/%20%E8%AF%BB%E7%BC%93%E5%AD%98%20/%20%E5%88%86%E5%B8%83%E5%BC%8F%E9%94%81%E7%9A%84%E5%85%B1%E4%BA%AB%E5%B1%82)

5.2 知识库元数据打标规范

同步学堂教程与题库至 NexusFlow 时，必须在文档元数据中注入以下标准字段，确保检索命中后前端可渲染为可交互业务卡片：
• source_type：tutorial | question | resume
• chapter_id / section_id：对应学堂目录节点 ID（用于生成「点开即学」跳转链接）
• question_id / direction：对应题库主键与八大技术方向枚举（用于生成「专项练习」跳转链接）
• provenance：保留题库版权来源留痕标识（如 self 或 fe-interview），确保合规可追溯。 [1] (https://github.com/miaogan/code_learning/tree/dev#:~:text=%E7%AB%99%E5%86%85%E6%95%99%E7%A8%8B%E8%A6%86%E7%9B%96%E9%A2%98%E5%BA%93%E5%85%A8%E9%83%A8%208%20%E4%B8%AA%E6%96%B9%E5%90%91%EF%BC%88%E5%89%8D%E7%AB%AF%20/%20%E5%90%8E%E7%AB%AF,%E7%A0%94%E5%8F%91%E5%B7%A5%E7%A8%8B%E5%AE%9E%E8%B7%B5%EF%BC%89%EF%BC%8C%E6%AF%8F%E7%AB%A0%E6%A0%87%E3%80%8C%E5%9F%BA%E7%A1%80%20/%20%E8%BF%9B%E9%98%B6%20/%20%E9%AB%98%E7%BA%A7%E3%80%8D%EF%BC%8C%E8%AF%BB%E5%AE%8C%E5%8F%AF%E7%9B%B4%E6%8E%A5%E8%B7%B3%E5%88%B0%E8%AF%A5%E7%AB%A0%E4%BA%8C%E7%BA%A7%E6%96%B9%E5%90%91%E7%9A%84%E4%B8%93%E9%A1%B9%E7%BB%83%E4%B9%A0), [2] (https://github.com/miaogan/code_learning/tree/dev#:~:text=%E7%AC%AC%E4%B8%89%E6%96%B9%E9%A2%98%E5%BA%93%E7%B4%A0%E6%9D%90%EF%BC%9A%20backend/app/seed/questions.json%20%E4%B8%AD%20source%20=,20%20%E9%81%93%E9%A2%98%E6%94%B9%E5%86%99%E8%87%AA%20haizlin/fe%2Dinterview%EF%BC%88MIT%EF%BC%89%EF%BC%8C%E4%B8%8A%E6%B8%B8%E9%93%BE%E6%8E%A5%E3%80%81%E6%94%B9%E5%86%99%E8%AF%B4%E6%98%8E%E4%B8%8E%E8%AE%B8%E5%8F%AF%E5%85%A8%E6%96%87%E8%A7%81%20NOTICE%2Dfe%2Dinterview.md%EF%BC%9B%E5%85%B6%E4%BD%99%E7%B4%A0%E6%9D%90%E4%B8%BA%E8%87%AA%E5%BB%BA%EF%BC%8C%E6%9D%A5%E6%BA%90%E7%95%99%E7%97%95%E8%A7%81%20PROVENANCE.md)

6. 同源内嵌控制台与安全规范

1. 网络隔离：移除 NexusFlow 所有容器（gateway、web、workflow-engine 等）的宿主机端口映射，仅通过内部 Docker 网络互通。
2. 路由与安全头适配：
	• NexusFlow 前端构建时配置基础路径前缀为 /admin/engine/。
	• Nginx 针对 /admin/engine/* 挂载前置鉴权校验：验证 Cookie 中的 JWT 必须包含 * 权限点；未登录或普通学员访问统一返回 404 Not Found（隐藏管理后台存在感）。
	• 针对 /admin/engine/* 响应头设置 X-Frame-Options: SAMEORIGIN 与 Content-Security-Policy: frame-ancestors 'self'，允许 code_learning 管理壳同源内嵌，同时严防外部域名点击劫持。
3. 上下文联动协议：code_learning 管理页面在加载内嵌控制台时，支持通过 URL Query 参数透传 conversation_id 或 trace_id，一键直达对应面试会话的运行轨迹调试图。

7. 演进路线与 CI 门禁守卫

1. 阶段一（底座合并与开关预留）：合并 Docker Compose 编排与中间件实例；在 code_learning 引入 NEXUSFLOW_ENABLED（默认 false），确保现有单机模式与零网络 FakeAI 测试集 100% 通过。 [1] (https://github.com/miaogan/code_learning/tree/dev#:~:text=%E5%85%A8%E9%83%A8%E9%80%9A%E8%BF%87%EF%BC%88AI%20%E5%85%A8%E9%93%BE%E8%B7%AF%E6%B3%A8%E5%85%A5%20FakeAI%20%EF%BC%8C%20%E9%9B%B6%E7%BD%91%E7%BB%9C)
2. 阶段二（身份收口与存量迁移）：执行用户迁移脚本将存量账号导入 NexusFlow 并分配 student 角色，切换登录与鉴权中间件。
3. 阶段三（知识库托管与混合检索）：运行幂等同步脚本将 40 章教程与 1300+ 题库入库，切换检索接口并打通反馈闭环。
4. 阶段四（解析、多智能体与沙箱切流）：依次上线 MinerU 简历解析（Webhook 回调）、Agent Hub 专精面试官及 OpenSandbox 工程题判题。
5. 阶段五（同源管理台与评测统一）：上线 /admin/engine/* 内嵌管理页面，并将离线 RAG 评测统一收口至 NexusFlow 评测门禁。

8. 降级与失败处理风险说明

8.1 NEXUSFLOW_ENABLED 的能力边界

NEXUSFLOW_ENABLED（默认 false）是后厂能力开关，不是身份故障的逃生开关。它决定 code_learning 是否调用 NexusFlow 的版面解析、混合检索、多智能体编排、代码沙箱等能力；关闭后系统以单机模式运行，AI 全链路注入 FakeAI，且不依赖 PostgreSQL / Redis。但该开关不创建账号、不签发 JWT，也不替代 identity.proto 定义的 Auth / User Service，因此不能用于恢复登录。

8.2 身份收口后为什么兜不住登录链路

阶段二完成身份收口后，code_learning 独立账号库退役，登录与鉴权的事实源只剩 NexusFlow。此时登录链路断开，NEXUSFLOW_ENABLED=false 无法兜底，原因有四：

1. 无本地凭据可退。code_learning 不再保存可校验的账号与口令，关闭开关只能停掉对后厂的业务调用，无法凭空产生合法登录态。
2. 验签依赖公钥集。JWT 由 NexusFlow Auth Service 用 RS256 私钥签发，code_learning 只加载公钥；Auth Service 不可用或业务侧公钥未先完成滚动更新时，新登录与既有令牌校验都会失败。
3. 吊销依赖共享 Redis。jti 黑名单位于 Redis DB 0，Redis 不可达时无法判断令牌是否已被吊销：放行会破坏“秒级封禁”，全拒又会让所有已登录学员掉线。
4. 管理入口同源依赖。/admin/engine/* 内嵌控制台本身托管在 NexusFlow，后厂不可用时管理壳只能展示空白或错误页，降级开关无法补位。

结论：身份是硬依赖。NEXUSFLOW_ENABLED 只能降级“业务能力”，不能降级“身份”；把两者混为一谈，会在故障时误判为“切换开关即可恢复”。

8.3 处置建议

- 依赖分级：将 Auth / User Service 与 Redis 吊销查询列为 P0，检索、面试、判题等业务能力列为可降级项，分别设置 SLA 与告警阈值。
- 登录链路熔断：NexusFlow 登录不可用时，code_learning 不得静默回退本地账号库，应返回明确的 503 与重试指引；对已持有未过期 JWT 的学员，可在限定时间内仅放行本地验签通过的只读页面，写操作与 /admin/engine/* 一律拒绝。
- Redis 故障策略：为 jti 黑名单增加带 TTL 的本地或近端缓存；Redis 不可达时，普通学员只读请求在缓存 TTL 内给予有限宽限，管理员与敏感写操作 fail-closed 并触发审计告警。
- 应急通道：保留受控的 break-glass 管理员账号（独立存储、强制审计、限时启用），仅用于恢复 NexusFlow，不作为学员登录的长期旁路。
- 启动前校验：生产校验 RS256 公钥集、Auth Service 私钥匹配、Redis 连通性与 jti 黑名单可读性，不一致直接拒绝启动并告警，避免带病运行。
- 迁移期回滚：阶段二完成前保留 code_learning 账号表的只读快照与回滚脚本，完成切换演练并观察一个稳定窗口后再下线；回滚需同时回切登录中间件与密钥配置。
- 演练与观测：对 Auth 宕机、Redis 不可用、密钥轮换失败三类场景定期演练，监控中区分“身份不可用”与“能力降级”两类事件。

> 2026-12-03 更新：生产身份边界已切换为 RS256。Auth Service 独占私钥，Gateway 与业务侧只使用公钥/JWKS；Redis 吊销查询失败时所有受保护请求 fail-closed。权威发布边界见 `docs/teamflow/20261203-eris2-single-node-release-boundary/ADR.md`。
