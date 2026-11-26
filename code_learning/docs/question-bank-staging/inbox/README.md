# 题库候选 inbox

本目录的 `mcp-candidates.jsonl` 由题库 MCP 的 `submit_candidate` 工具追加，每行一条 JSON：

```json
{"submitted_at":"...","submitted_by":"agent","force":false,"candidate":{...},"normalized":{...},"duplicate_scan":{...}}
```

**这里不是权威题库**。`backend/app/seed/questions.json` 仍是唯一导入源；inbox 里的候选必须经过维护者评审、登记为新的 staging source、刷新门禁常量，再由 `rebuild_seed` 重算后才会生效。

`submit_candidate` 会先复用 `question_merge.normalize_record()` 的口径校验，再用同样的 NFKC 归一化 + 2-gram Jaccard 阈值查重；默认拒绝重复，`force=true` 会带标记收录，便于人工复核。
