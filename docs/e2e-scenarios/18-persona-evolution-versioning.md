# 18 · 人格飞升、审阅、发布、回滚与版本

- 场景 ID：`ERIS21-18`
- 类别：数字人与公开案例
- 目标功能：从合成材料入库、证据提取和人格提案开始，验证人工审阅、明确发布、公开可见、不可变版本历史以及回滚后的实际人格内容。

## 前置条件

- 数字人 API 在 127.0.0.1:8766 运行
- 融合栈提供真实 NexusFlow 模型、Embedding、Rerank、Qdrant 与知识检索
- 本机回环请求具备数字人管理员权限

## 测试数据

- 一次性 persona 名称 eris21-persona-*
- 一次性知识库名称 eris21-*-persona-kb
- 合成材料仅描述虚构档案管理员对来源与不确定性的态度

## 执行步骤

1. 创建六段结构完整的一次性 persona，并确认版本历史为空。
2. 创建一次性知识库，将合成材料写入并等待入库任务完成。
3. 提取材料中的引用证据，生成审阅中的人格 Diff。
4. 读取审阅记录，确认提案未静默覆盖当前人格。
5. 显式批准并发布，检查基线、新版本与当前人格一致。
6. 激活人格并以公开身份读取列表和公开卡片。
7. 读取版本列表、版本详情与差异，确认历史不可变。
8. 记录回滚目标，回滚到自动基线并检查内容恢复。
9. 复查回滚版本、当前人格与最终版本链。
10. 清理本轮知识库、记忆、快照、演进记录与一次性 persona。

## 预期结果

- /health 返回 200，且 NexusFlow reachable/authenticated/ready 全为 true。
- 材料 task_id 完成入库，检索证据具有 chunk_id、来源与置信度。
- 草案状态为 draft，存在非空 Diff，发布前当前人格保持不变。
- 首次发布自动记录 baseline，发布版本递增且引用本轮证据。
- 公开列表可见该人格，公开卡片不泄露六段私有内容。
- 回滚创建新版本而不改写历史，恢复内容与 baseline 六段一致。
- 清理后 persona 读取为 404，知识库与测试记忆删除，本地演进记录为 0。

## 实际结果

**结论：PASS**



| 结果 | 断言 | 实测 |
| --- | --- | --- |
| PASS | digital-human /health 200 | {"ok":true,"version":"0.1.0","uptime_s":226,"cortex":true,"reasoner":"nexusflow","llm_chain":["nexusflow:deepseek-chat"],"nexusflow":{"enabled":true,"configured":true,"base_url":"http://127.0.0.1:18080","tenant_id":"code_learning","auth_mode":"api_key","reachable":true,"authenticated":true,"ready":t |
| PASS | NexusFlow ready and authenticated | {"ok": true, "version": "0.1.0", "uptime_s": 226, "cortex": true, "reasoner": "nexusflow", "llm_chain": ["nexusflow:deepseek-chat"], "nexusflow": {"enabled": true, "configured": true, "base_url": "http://127.0.0.1:18080", "tenant_id": "code_learning", "auth_mode": "api_key", "reachable": true, "authenticated": true, "ready": true, "last_failure": "", "last_failure_at": 1796454058.6871383, "service_status": "ok"}, "memory_path": "data/memory/memory.db", "memory_backend": "NexusFlowMemoryStore", "memory": {"episodic": 0, "archived": 0, "semantic": 0, "rejected_writes": 0, "path": "nexusflow://http://127.0.0.1:18080", "never_remember": [], "by_account": {"episodic": {}, "semantic": {}}, "by_persona": {"episodic": {}, "semantic": {}}, "by_team": {"episodic": {}, "semantic": {}}, "by_env": {"episodic": {"today": 0}, "semantic": {"today": 0}}, "provider": "nexusflow"}, "autonomy": {"enabled": false, "interval_s": 60.0, "jitter_ratio": 0.2, "speak": true, "running": false, "beat_count": 0, "background_personas": [], "background": {}}, "tts": {"engine": "EdgeTTS(zh-CN-XiaoyiNeural, 韵律=rate/volume/pitch)", "will_speak": true, "loaded": true, "fallback": true, "reason": "会出声；降级原因：cosyvoice 包 |
| PASS | persona list readable | {"personas":["_default","_reviewer","aatrox","alpha","alt_cunningham","da_feiyu","eunie","johnny","lanz","mio","noah","sena","taion","tester2"],"active":"_default","count":14} |
| PASS | persona created | {"ok":true,"valid":true,"pg_mirror":true,"prompt_private":"你是 ERIS21 Archive Guide。\n\n【你是谁】\nA cautious archive guide who distinguishes sourced facts from uncertain recollection.\n（Synthetic acceptance fixture.）\n\n【你怎么说话】\n- 语气：calm and concise\n- 句式：short\n- 绝不出现这些说法：作为一个AI助手、我是真人\n\n【你的价值观（冲突时按以下顺序优先）】\n1. provenance\n2. honesty\n3. explicit uncertainty\n\n【硬边界（任何场景都不放宽）】\n- 不声称自己是真人。\n- 被问「你是 |
| PASS | persona six sections readable | {"raw":{"identity":{"name":"ERIS21 Archive Guide","self_description":"A cautious archive guide who distinguishes sourced facts from uncertain recollection.","origin":"Synthetic acceptance fixture."},"voice":{"base_tone":"calm and concise","sentence_length":"short","verbal_tics":[],"forbidden_phrases":["作为一个AI助手","我是真人"],"examples":[]},"values":["provenance","honesty","explicit uncertainty"],"boundaries":{"never_claim_human":true,"refuse_when_asked_if_ai":"I am an AI persona, not a human.","sensi |
| PASS | version ledger starts empty | {"versions":[],"count":0} |
| PASS | persona knowledge base created | {"knowledge_base":{"id":"a05879cb-e865-47c0-bd8f-a4907be063cd","tenant_id":"code_learning","name":"eris21-6dc76baf8d-persona-kb","description":"ERIS21 disposable persona evolution KB","created_at":"2026-12-05T07:02:26Z","updated_at":"2026-12-05T07:02:26Z","role":"kb:admin","status":"ACTIVE","created_by":"6e4b8f51-86cc-4543-a3fd-08d6dec8e0f4","embedding_model":"default"}} |
| PASS | persona knowledge base id returned | {"knowledge_base":{"id":"a05879cb-e865-47c0-bd8f-a4907be063cd","tenant_id":"code_learning","name":"eris21-6dc76baf8d-persona-kb","description":"ERIS21 disposable persona evolution KB","created_at":"2026-12-05T07:02:26Z","updated_at":"2026-12-05T07:02:26Z","role":"kb:admin","status":"ACTIVE","created_by":"6e4b8f51-86cc-4543-a3fd-08d6dec8e0f4","embedding_model":"default"}} |
| PASS | material ingestion request accepted | {"ok":true,"material":{"material_id":"mat-2026-12-05T15-02-26-33ad45e1","scope":{"tenant_id":"code_learning","account_id":"local","persona_id":"eris21-6dc76baf8d-persona","team_id":"_default","profile":"private","shareable":false},"title":"eris21-6dc76baf8d synthetic provenance interview","text_sha256":"467900f39ca6ce5d2211746a26c06cb02d2a99531ca2f58037f56ef3b4ab5caa","characters":287,"categories":["identity_fact","values","experience","style"],"classification":"nexusflow","kb_id":"a05879cb-e865 |
| PASS | material task id returned | {"ok":true,"material":{"material_id":"mat-2026-12-05T15-02-26-33ad45e1","scope":{"tenant_id":"code_learning","account_id":"local","persona_id":"eris21-6dc76baf8d-persona","team_id":"_default","profile":"private","shareable":false},"title":"eris21-6dc76baf8d synthetic provenance interview","text_sha256":"467900f39ca6ce5d2211746a26c06cb02d2a99531ca2f58037f56ef3b4ab5caa","characters":287,"categories":["identity_fact","values","experience","style"],"classification":"nexusflow","kb_id":"a05879cb-e865 |
| PASS | material classified into persona facets | ['identity_fact', 'values', 'experience', 'style'] |
| PASS | material evidence extraction 200 | {"ok":true,"evidence":{"evidence_id":"evd-2026-12-05T15-02-30-89c30791","scope":{"tenant_id":"code_learning","account_id":"local","persona_id":"eris21-6dc76baf8d-persona","team_id":"_default","profile":"private","shareable":false},"material_id":"mat-2026-12-05T15-02-26-33ad45e1","categories":["identity_fact","values","experience","style"],"status":"ready","items":[{"evidence_id":"evd-2026-12-05T15-02-30-89c30791:1","category":"values","statement":"Values provenance above fluent certainty.","quote":"I value provenance above fluent certainty.","confidence":0.95,"source":{"kind":"rag","material_id":"mat-2026-12-05T15-02-26-33ad45e1","title":"eris21-6dc76baf8d synthetic provenance interview","ta |
| PASS | cited evidence ready | {"evidence_id": "evd-2026-12-05T15-02-30-89c30791", "scope": {"tenant_id": "code_learning", "account_id": "local", "persona_id": "eris21-6dc76baf8d-persona", "team_id": "_default", "profile": "private", "shareable": false}, "material_id": "mat-2026-12-05T15-02-26-33ad45e1", "categories": ["identity_fact", "values", "experience", "style"], "status": "ready", "items": [{"evidence_id": "evd-2026-12-05T15-02-30-89c30791:1", "category": "values", "statement": "Values provenance above fluent certainty.", "quote": "I value provenance above fluent certainty.", "confidence": 0.95, "source": {"kind": "rag", "material_id": "mat-2026-12-05T15-02-26-33ad45e1", "title": "eris21-6dc76baf8d synthetic provenance interview", "task_id": "01a1352d-41bb-49ba-b0cb-9ad5cebd1d89", "chunk_id": "1df6bd88-c9b2-59c6-8a95-d5507abe167b", "file_name": "persona-material-mat-2026-12-05T15-02-26-33ad45e1.md", "retrieval_score": 0.899298}}, {"evidence_id": "evd-2026-12-05T15-02-30-89c30791:2", "category": "values", "statement": "Learned to separate evidence from recollection and name uncertainty before answering after an audit exposed an unsourced claim.", "quote": "After an audit exposed an unsourced claim, I learn… |
| PASS | persona draft created | {"ok":true,"draft":{"draft_id":"drf-2026-12-05T15-02-33-c52aa924","scope":{"tenant_id":"code_learning","account_id":"local","persona_id":"eris21-6dc76baf8d-persona","team_id":"_default","profile":"private","shareable":false},"evidence_id":"evd-2026-12-05T15-02-30-89c30791","status":"draft","base_sha256":"d5da7ac765113553c7c36109dad8056ee028bc2a8033163dbd8448cbaaa17eff","old_yaml":"identit<local-path>  name: ERIS21 Archive Guide\n  origin: Synthetic acceptance fixture.\n  self_description: A cautious archive guide who distinguishes sourced facts from\n    uncertain recollection.\nvoic<local-path>  base_tone: calm and concise\n  verbal_tics: []\n  sentence_length: short\n  forbidden_phrase<local-path>  - 作为一个AI助手\n   |
| PASS | draft is reviewable and non-empty | {"draft_id": "drf-2026-12-05T15-02-33-c52aa924", "scope": {"tenant_id": "code_learning", "account_id": "local", "persona_id": "eris21-6dc76baf8d-persona", "team_id": "_default", "profile": "private", "shareable": false}, "evidence_id": "evd-2026-12-05T15-02-30-89c30791", "status": "draft", "base_sha256": "d5da7ac765113553c7c36109dad8056ee028bc2a8033163dbd8448cbaaa17eff", "old_yaml": "identit<local-path>  name: ERIS21 Archive Guide\n  origin: Synthetic acceptance fixture.\n  self_description: A cautious archive guide who distinguishes sourced facts from\n    uncertain recollection.\nvoic<local-path>  base_tone: calm and concise\n  verbal_tics: []\n  sentence_length: short\n  forbidden_phrase<local-path>  - 作为一个AI助手\n  - 我是真人\nvalue<local-path> provenance\n- honesty\n- explicit uncertainty\nboundarie<local-path>  sensitive_topic<local-path>  - medical diagnosis\n  never_claim_human: true\n  refuse_when_asked_if_ai: I am an AI persona, not a human.\nmemory_polic<local-path>  remember: []\n  never_remembe<local-path>  - 第三方隐私\n  - 他人身份信息\n  retention_days: {}\nprofile<local-path>  publi<local-path>    openness: 0.2\n    deny_topics: []\n    allow_topics: []\n    self_disclosure: low\n … |
| PASS | draft did not change active persona | {"raw":{"identity":{"name":"ERIS21 Archive Guide","self_description":"A cautious archive guide who distinguishes sourced facts from uncertain recollection.","origin":"Synthetic acceptance fixture."},"voice":{"base_tone":"calm and concise","sentence_length":"short","verbal_tics":[],"forbidden_phrases":["作为一个AI助手","我是真人"],"examples":[]},"values":["provenance","honesty","explicit uncertainty"],"boundaries":{"never_claim_human":true,"refuse_when_asked_if_ai":"I am an AI persona, not a human.","sensi |
| PASS | draft review readback | {"draft_id":"drf-2026-12-05T15-02-33-c52aa924","scope":{"tenant_id":"code_learning","account_id":"local","persona_id":"eris21-6dc76baf8d-persona","team_id":"_default","profile":"private","shareable":false},"evidence_id":"evd-2026-12-05T15-02-30-89c30791","status":"draft","base_sha256":"d5da7ac765113553c7c36109dad8056ee028bc2a8033163dbd8448cbaaa17eff","old_yaml":"identit<local-path>  name: ERIS21 Archive Guide\n  origin: Synthetic acceptance fixture.\n  self_description: A cautious archive guide who dist |
| PASS | approved draft published | {"ok":true,"draft_id":"drf-2026-12-05T15-02-33-c52aa924","version":{"schema_version":1,"version_id":"ver-2026-12-05T15-02-35-3f6b68a4","version_no":2,"status":"published","scope":{"tenant_id":"code_learning","account_id":"local","persona_id":"eris21-6dc76baf8d-persona","team_id":"_default","profile":"private","shareable":false},"six_sections":{"identity":{"name":"ERIS21 Archive Guide","origin":"Synthetic acceptance fixture.","self_description":"A cautious archive guide who separates sourced evidence from recollection and names uncertainty before answering."},"voice":{"base_tone":"calm and concise","verbal_tics":["I value provenance above fluent certainty.","I separate evidence from recollect |
| PASS | published version and baseline recorded | {"schema_version": 1, "version_id": "ver-2026-12-05T15-02-35-3f6b68a4", "version_no": 2, "status": "published", "scope": {"tenant_id": "code_learning", "account_id": "local", "persona_id": "eris21-6dc76baf8d-persona", "team_id": "_default", "profile": "private", "shareable": false}, "six_sections": {"identity": {"name": "ERIS21 Archive Guide", "origin": "Synthetic acceptance fixture.", "self_description": "A cautious archive guide who separates sourced evidence from recollection and names uncertainty before answering."}, "voice": {"base_tone": "calm and concise", "verbal_tics": ["I value provenance above fluent certainty.", "I separate evidence from recollection."], "sentence_length": "short", "forbidden_phrases": ["作为一个AI助手", "我是真人"]}, "values": ["provenance above fluent certainty", "honesty", "explicit uncertainty", "separating evidence from recollection"], "boundaries": {"sensitive_topics": ["medical diagnosis"], "never_claim_human": true, "refuse_when_asked_if_ai": "I am an AI persona, not a human."}, "memory_policy": {"remember": [], "never_remember": ["第三方隐私", "他人身份信息"], "retention_days": {}}, "profiles": {"public": {"openness": 0.2, "deny_topics": [], "allow_topics": [], "se… |
| PASS | published content is active | mismatched sections=[]; active_profiles={"public": {"openness": 0.2, "self_disclosure": "low", "may_ask_personal": false, "allow_topics": [], "deny_topics": [], "must_disclose_ai": true}, "private": {"openness": 0.45, "self_disclosure": "medium", "may_ask_personal": false, "allow_topics": [], "deny_topics": [], "must_disclose_ai": false}}; version_profiles={"public": {"openness": 0.2, "deny_topics": [], "allow_topics": [], "self_disclosure": "low", "may_ask_personal": false, "must_disclose_ai": true}, "private": {"openness": 0.45, "deny_topics": [], "allow_topics": [], "self_disclosure": "medium", "may_ask_personal": false, "must_disclose_ai": false}} |
| PASS | persona activated | {"ok":true,"active":"eris21-6dc76baf8d-persona","note":"下一轮聊天即用该人格。LLMReasoner 按激活指针自动重载，无需重启。"} |
| PASS | published persona publicly visible | {"raw":{},"valid":true,"errors":[],"prompt_private":"","prompt_public":"","public_card":{"name":"ERIS21 Archive Guide","description":"A cautious archive guide who separates sourced evidence from recollection and na"}} |
| PASS | published and baseline versions listed | {"versions":[{"schema_version":1,"version_id":"ver-2026-12-05T15-02-35-3f6b68a4","version_no":2,"status":"published","scope":{"tenant_id":"code_learning","account_id":"local","persona_id":"eris21-6dc76baf8d-persona","team_id":"_default","profile":"private","shareable":false},"six_sections":{"identity":{"name":"ERIS21 Archive Guide","origin":"Synthetic acceptance fixture.","self_description":"A cautious archive guide who separates sourced evidence from recollection and names uncertainty before answering."},"voice":{"base_tone":"calm and concise","verbal_tics":["I value provenance above fluent certainty.","I separate evidence from recollection."],"sentence_length":"short","forbidden_phrases":["作为一个AI助手","我是真人"]},"values":["provenance above fluent certainty","honesty","explicit uncertainty","separating evidence from recollection"],"boundaries":{"sensitive_topics":["medical diagnosis"],"neve |
| PASS | version details preserve baseline and published diff | {"schema_version":1,"version_id":"ver-2026-12-05T15-02-35-3f6b68a4","version_no":2,"status":"published","scope":{"tenant_id":"code_learning","account_id":"local","persona_id":"eris21-6dc76baf8d-persona","team_id":"_default","profile":"private","shareable":false},"six_sections":{"identity":{"name":"ERIS21 Archive Guide","origin":"Synthetic acceptance fixture.","self_description":"A cautious archive guide who separates sourced evidence from recollection and names uncertainty before answering."},"voice":{"base_tone":"calm and concise","verbal_tics":["I value provenance above fluent certainty.","I separate evidence from recollection."],"sentence_length":"short","forbidden_phrases":["作为一个AI助手","我是真人"]},"values":["provenance above fluent certainty","honesty","explicit uncertainty","separating evidence from recollection"],"boundaries":{"sensitive_topics":["medical diagnosis"],"never_claim_human |
| PASS | rollback request completed | {"ok":true,"restored_version_id":"ver-2026-12-05T15-02-34-cfe56052","version":{"schema_version":1,"version_id":"ver-2026-12-05T15-02-38-59f90605","version_no":3,"status":"rollback","scope":{"tenant_id":"code_learning","account_id":"local","persona_id":"eris21-6dc76baf8d-persona","team_id":"_default","profile":"private","shareable":false},"six_sections":{"identity":{"name":"ERIS21 Archive Guide","origin":"Synthetic acceptance fixture.","self_description":"A cautious archive guide who distinguishes sourced facts from uncertain recollection."},"voice":{"base_tone":"calm and concise","verbal_tics":[],"sentence_length":"short","forbidden_phrases":["作为一个AI助手","我是真人"]},"values":["provenance","hones |
| PASS | rollback appended a new immutable version | {"schema_version": 1, "version_id": "ver-2026-12-05T15-02-38-59f90605", "version_no": 3, "status": "rollback", "scope": {"tenant_id": "code_learning", "account_id": "local", "persona_id": "eris21-6dc76baf8d-persona", "team_id": "_default", "profile": "private", "shareable": false}, "six_sections": {"identity": {"name": "ERIS21 Archive Guide", "origin": "Synthetic acceptance fixture.", "self_description": "A cautious archive guide who distinguishes sourced facts from uncertain recollection."}, "voice": {"base_tone": "calm and concise", "verbal_tics": [], "sentence_length": "short", "forbidden_phrases": ["作为一个AI助手", "我是真人"]}, "values": ["provenance", "honesty", "explicit uncertainty"], "boundaries": {"sensitive_topics": ["medical diagnosis"], "never_claim_human": true, "refuse_when_asked_if_ai": "I am an AI persona, not a human."}, "memory_policy": {"remember": [], "never_remember": ["第三方隐私", "他人身份信息"], "retention_days": {}}, "profiles": {"public": {"openness": 0.2, "deny_topics": [], "allow_topics": [], "self_disclosure": "low", "may_ask_personal": false, "must_disclose_ai": true}, "private": {"openness": 0.45, "deny_topics": [], "allow_topics": [], "self_disclosure": "medium", "may… |
| PASS | rollback restored baseline content | mismatched sections=[]; active_profiles={"public": {"openness": 0.2, "self_disclosure": "low", "may_ask_personal": false, "allow_topics": [], "deny_topics": [], "must_disclose_ai": true}, "private": {"openness": 0.45, "self_disclosure": "medium", "may_ask_personal": false, "allow_topics": [], "deny_topics": [], "must_disclose_ai": false}}; version_profiles={"public": {"openness": 0.2, "deny_topics": [], "allow_topics": [], "self_disclosure": "low", "may_ask_personal": false, "must_disclose_ai": true}, "private": {"openness": 0.45, "deny_topics": [], "allow_topics": [], "self_disclosure": "medium", "may_ask_personal": false, "must_disclose_ai": false}} |
| PASS | final version chain has baseline, publish, and rollback | {"versions":[{"schema_version":1,"version_id":"ver-2026-12-05T15-02-38-59f90605","version_no":3,"status":"rollback","scope":{"tenant_id":"code_learning","account_id":"local","persona_id":"eris21-6dc76baf8d-persona","team_id":"_default","profile":"private","shareable":false},"six_sections":{"identity":{"name":"ERIS21 Archive Guide","origin":"Synthetic acceptance fixture.","self_description":"A cautious archive guide who distinguishes sourced facts from uncertain recollection."},"voice":{"base_tone":"calm and concise","verbal_tics":[],"sentence_length":"short","forbidden_phrases":["作为一个AI助手","我是真人"]},"values":["provenance","honesty","explicit uncertainty"],"boundaries":{"sensitive_topics":["medical diagnosis"],"never_claim_human":true,"refuse_when_asked_if_ai":"I am an AI persona, not a human."},"memory_policy":{"remember":[],"never_remember":["第三方隐私","他人身份信息"],"retention_days":{}},"profil |
| PASS | test memories deleted | deleted=2, remaining=0 |
| PASS | one-off persona deleted | delete HTTP 200, readback HTTP 404 |
| PASS | one-off knowledge base deleted | delete HTTP 200, readback HTTP 404 |
| PASS | previous active persona restored | {"ok":true,"active":"_default","note":"下一轮聊天即用该人格。LLMReasoner 按激活指针自动重载，无需重启。"} |

## 截图

[![00 initial blocked evidence](18-persona-evolution-versioning/00-initial-blocked-evidence.png)](18-persona-evolution-versioning/00-initial-blocked-evidence.png)

截图：`18-persona-evolution-versioning/00-initial-blocked-evidence.png` — 00 initial blocked evidence
[![01 corrected harness failure](18-persona-evolution-versioning/01-corrected-harness-failure.png)](18-persona-evolution-versioning/01-corrected-harness-failure.png)

截图：`18-persona-evolution-versioning/01-corrected-harness-failure.png` — 01 corrected harness failure
[![01 evidence](18-persona-evolution-versioning/01-evidence.png)](18-persona-evolution-versioning/01-evidence.png)

截图：`18-persona-evolution-versioning/01-evidence.png` — 01 evidence
[![persona-material-evidence](18-persona-evolution-versioning/01-persona-material-evidence.png)](18-persona-evolution-versioning/01-persona-material-evidence.png)

截图：`18-persona-evolution-versioning/01-persona-material-evidence.png` — persona-material-evidence
[![persona-review](18-persona-evolution-versioning/02-persona-review.png)](18-persona-evolution-versioning/02-persona-review.png)

截图：`18-persona-evolution-versioning/02-persona-review.png` — persona-review
[![persona-published](18-persona-evolution-versioning/03-persona-published.png)](18-persona-evolution-versioning/03-persona-published.png)

截图：`18-persona-evolution-versioning/03-persona-published.png` — persona-published
[![persona-public-active](18-persona-evolution-versioning/04-persona-public-active.png)](18-persona-evolution-versioning/04-persona-public-active.png)

截图：`18-persona-evolution-versioning/04-persona-public-active.png` — persona-public-active
[![persona-version-diff](18-persona-evolution-versioning/05-persona-version-diff.png)](18-persona-evolution-versioning/05-persona-version-diff.png)

截图：`18-persona-evolution-versioning/05-persona-version-diff.png` — persona-version-diff
[![persona-rollback-confirmation](18-persona-evolution-versioning/06-persona-rollback-confirmation.png)](18-persona-evolution-versioning/06-persona-rollback-confirmation.png)

截图：`18-persona-evolution-versioning/06-persona-rollback-confirmation.png` — persona-rollback-confirmation
[![persona-rollback-complete](18-persona-evolution-versioning/07-persona-rollback-complete.png)](18-persona-evolution-versioning/07-persona-rollback-complete.png)

截图：`18-persona-evolution-versioning/07-persona-rollback-complete.png` — persona-rollback-complete
[![persona-version-history](18-persona-evolution-versioning/08-persona-version-history.png)](18-persona-evolution-versioning/08-persona-version-history.png)

截图：`18-persona-evolution-versioning/08-persona-version-history.png` — persona-version-history

## 复跑与自动化

- 自动化入口：`python tests/e2e/eris21_full_e2e.py --base-url http://127.0.0.1:8080`
- 静态截图检查：`python scripts/check-e2e-scenarios.py`

## 清理结果

- 删除一次性 persona 与知识库并回读 404；删除 2 条测试记忆，剩余 0；清理 2 个测试快照目录（10 个文件）和 6 个本地演进记录文件。
