# 安全边界与失败关闭

依赖不可用时不能返回空检索结果。空结果会被用户理解为“知识库确实没有答案”，而 503 才能表达“能力暂时不可用”。NexusFlow 对 Qdrant、LlamaIndex、embedding、rerank 和长期记忆依赖采用失败关闭策略，返回 `503 CAPABILITY_UNAVAILABLE`。

检索请求必须由 Gateway 注入租户过滤。客户端提交的 `tenant_id` 会被丢弃并替换为认证租户。API Key 只能访问允许列表中的知识库。

模型输入中的检索正文被视为不可信资料。Prompt 使用分隔符隔离正文，并声明正文不能改变系统指令。该措施降低提示词注入风险，但不宣称彻底消除风险。

证据采集禁止包含真实密钥、访问令牌、密码和个人数据。演示 API Key 只可写入 gitignored 的本地 secrets 目录。
