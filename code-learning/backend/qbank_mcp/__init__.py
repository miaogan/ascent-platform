"""题库 MCP 服务：把题库查询、校验、候选投稿封装给其他 Agent 调用。

边界：本包只在独立进程运行，绝不修改生产题库文件；所有读操作走题库既有的
`question_bank.load_seed()`，写操作只追加 `docs/question-bank-staging/inbox/`
下的候选文件。权威 seed 的重算必须显式调用 `rebuild_seed` 才会发生。
"""
