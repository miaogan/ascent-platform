# 数字人 / Digital Human · RBAC 权限矩阵

> 基线：2026-10-24 · 71 个端点全部归一（含 IP 集团队流水线 12 端点）
>
> 三档角色：`guest`（访客）→ `user`（注册用户）→ `admin`（管理员）
> 单机默认：不带令牌 = `local` 账户 = admin（本机就是 owner）

## 权限原则

1. **读低写高**：GET 公开（guest 可看已发布内容）；POST/DELETE 必须 user+；系统级写必须 admin
2. **严格隔离**：记忆/训练任务/文件只能看/改自己的，admin 可看全部
3. **保守公开**：guest 只能看「已发布」内容（人格卡脱敏版、团队列表、已发布音色、直播公告、当前投票）——不能看流水线/亲密榜/粉丝数据

## 端点分组

### ① 认证与健康（公开）
| 端点 | 角色 | 说明 |
|---|---|---|
| POST `/auth/session` | 公开 | 发令牌（无密码，本地场景） |
| GET `/auth/whoami` | 公开 | 查自己身份 |
| GET `/health` | 公开 | 健康检查（不含敏感信息） |

### ② 用户管理（admin）
| 端点 | 角色 | 说明 |
|---|---|---|
| GET `/auth/users` | admin | 列出全部账户 |
| POST `/auth/set_role` | admin | 提权/降权 |

### ③ 对话与算力（user+）
| 端点 | 角色 | 说明 |
|---|---|---|
| POST `/chat` | user | 文本对话（耗 LLM） |
| POST `/cortex/run` | user | Cortex 调试执行 |
| POST `/tts/speak` | user | TTS 合成（耗算力） |
| POST `/drive/emotion` | user | 情绪演绎（驱动数字人开口） |
| POST `/sing/request` | user | 点歌（排队唱歌） |
| POST `/group/chat` | user | 多人格讨论组对话 |

### ④ 记忆（user+，严格隔离）
| 端点 | 角色 | 说明 |
|---|---|---|
| GET `/memory/recall` | user | 检索自己的记忆 |
| GET `/memory/stats` | user | 记忆库统计（含账户分布） |
| GET `/memory/list` | user | 列出记忆条目（按 account_id 隔离） |
| POST `/memory/fact` | user | 喂事实（只能喂给自己的 account_id） |
| POST `/memory/narrative` | user | 写自我叙事（只能写给自己的 account_id） |

### ⑤ 直播互动（读公开 / 写 admin）
| 端点 | 角色 | 说明 |
|---|---|---|
| WS `/ws/room` | 公开 | 弹幕 WebSocket（guest 可发弹幕，但不耗算力） |
| GET `/room/announce` | 公开 | 当前公告（guest 可看） |
| GET `/room/vote` | 公开 | 当前投票（guest 可看） |
| POST `/room/vote/cast` | 公开 | 投票（guest 可投，但不耗算力） |
| GET `/room/fans` | user | 亲密榜（含粉丝数据，user+） |
| POST `/room/announce` | admin | 发公告 |
| POST `/room/vote` | admin | 发起投票 |
| POST `/room/admin` | admin | 房管操作（设身份/拉黑词） |
| GET `/room/autorule` | admin | 自动规则列表 |
| POST `/room/autorule` | admin | 设自动规则 |

### ⑥ 人格与团队（读公开脱敏 / 写 admin）
| 端点 | 角色 | 说明 |
|---|---|---|
| GET `/persona` | 公开 | 读人格卡（**脱敏版**：只回 name/description，不回六段原文） |
| GET `/persona/list` | 公开 | 人格列表（id + name，不含六段） |
| POST `/persona` | admin | 改人格（六段编辑） |
| POST `/persona/activate` | admin | 切换激活人格 |
| GET `/team/list` | 公开 | 团队列表（id + 成员数，不含成员明细） |
| POST `/team/create` | admin | 建团队 |
| POST `/team/assign` | admin | 人格归属团队 |
| GET `/group/list` | 公开 | 讨论组列表（id + 名称，不含成员明细） |
| POST `/group/create` | admin | 建讨论组 |
| POST `/group/join` | admin | 加人 |
| POST `/group/leave` | admin | 移出 |
| POST `/group/delete` | admin | 解散 |

### ⑦ 流水线（admin）
| 端点 | 角色 | 说明 |
|---|---|---|
| GET `/pipeline/status` | admin | 资源盘点（含敏感资源路径） |
| POST `/pipeline/run` | admin | 执行流水线步骤 |
| GET `/pipeline/log` | admin | 执行日志 |

### ⑧ 飞升流水线（admin）
| 端点 | 角色 | 说明 |
|---|---|---|
| POST `/ascend/quiz` | admin | 问卷分析 |
| POST `/ascend/apply` | admin | 一键落盘 |

### ⑨ 唱歌管理（写 admin / 读公开）
| 端点 | 角色 | 说明 |
|---|---|---|
| GET `/sing/status` | 公开 | 队列状态（guest 可看排队） |
| POST `/sing/clear` | admin | 清空队列 |

### ⑩ 驱动（读公开 / 写 user）
| 端点 | 角色 | 说明 |
|---|---|---|
| GET `/drive/emotions` | 公开 | 情绪标签列表（guest 可看） |
| WS `/ws/drive` | 公开 | 驱动帧 WebSocket（guest 可连，但不广播情绪） |

### ⑪ 音色模型工厂（三档分级）
| 端点 | 角色 | 说明 |
|---|---|---|
| POST `/voice/model` | user | 新建模型（guest 不能建） |
| GET `/voice/model/list` | 公开 | guest 只看 published；user 看自己的+published；admin 看全部 |
| GET `/voice/model/{id}` | 公开 | guest 只能看 published；user 看自己的或 published；admin 任意 |
| POST `/voice/model/{id}/upload` | user | 上传素材（仅属主或 admin） |
| POST `/voice/model/{id}/train` | user | 触发训练（仅属主或 admin） |
| GET `/voice/model/{id}/train/status` | 公开 | guest 只能看 published 模型的状态；user 看自己的或 published |
| GET `/voice/model/{id}/demo` | 公开 | guest 只能听 published 的 demo；user 听自己的或 published |
| POST `/voice/model/{id}/publish` | admin | 发布（审核动作，user 不能自发布） |
| POST `/voice/model/{id}/archive` | user | 归档（仅属主或 admin） |
| DELETE `/voice/model/{id}` | user | 删除（仅属主或 admin，且必须 archived） |
| GET `/voice/model/{id}/audit` | 公开 | guest 只能看 published 的审计；user 看自己的或 published |

### ⑫ WebSocket 对话（公开）
| 端点 | 角色 | 说明 |
|---|---|---|
| WS `/ws/chat` | 公开 | 实时对话（guest 可连，但不耗算力——mock ASR/TTS 占位） |

### ⑬ IP 集团队流水线（三档分级，guest 完全不可见）
| 端点 | 角色 | 说明 |
|---|---|---|
| POST `/ip/project` | user | 新建 IP 集（guest 403） |
| GET `/ip/project/list` | user | admin 全部；user 仅自己；guest 403 |
| GET `/ip/project/{id}` | user | 仅属主或 admin；guest 403 |
| POST `/ip/project/{id}/character` | user | 加角色（仅属主或 admin） |
| POST `/ip/character/{id}/draft` | user | 补六段（仅属主或 admin） |
| POST `/ip/character/{id}/link_voice` | user | 关联音色模型·外在声音（仅属主或 admin；仅 ready/published 可关联） |
| POST `/ip/character/{id}/link_appearance` | user | 关联 Live2D 立绘·外貌（仅属主或 admin） |
| POST `/ip/project/{id}/validate` | user | dry-run 安全校验（仅属主或 admin） |
| POST `/ip/project/{id}/apply` | admin | **一键灌库**（写全局共享人格+团队，系统侧审核，user 不能灌） |
| POST `/ip/project/{id}/archive` | user | 归档（仅属主或 admin） |
| DELETE `/ip/project/{id}` | user | 删除（仅属主或 admin，且必须 archived） |
| GET `/ip/project/{id}/audit` | user | 审计（仅属主或 admin；guest 403） |

> IP 集是创作设定底稿（含未公开人设），比音色工厂更严——guest 一律 403，
> 不像音色模型有 published 公开态。灌库后的成品人格走 `/persona/list` 既有脱敏公开。

## 敏感信息处理

### 公开端点脱敏
- `GET /persona`：guest 只看到 `{name, description}`，**不返回六段原文**（identity/voice/values/boundaries/memory_policy/profiles）
- `GET /persona/list`：guest 只看到 `[{persona_id, name}]`，不含六段
- `GET /team/list`：guest 只看到 `{team_id: count}`，不含成员明细
- `GET /group/list`：guest 只看到 `[{group_id, name}]`，不含成员明细
- `GET /health`：不含敏感路径（memory_path/tts.engine 保留，但不含绝对路径）

### 严格隔离
- `/memory/*`：所有端点按 `account_id` 隔离，user 只能看/写自己的
- `/voice/model/*`：upload/train/archive/delete 只能对自己的模型操作（admin 除外）
- `/ip/project/*`：character/draft/validate/archive/delete 只能对自己的 IP 集操作（admin 除外）；apply（灌库）仅 admin
- 训练任务/审计：同上

## 前端 mock 模式对齐

后端未连接时前端切「**访客演示模式**」（原「mock 模式」更名），对齐 guest 档位：

- **可见**（返回假数据）：health / 人格卡脱敏 / 人格列表 / 团队计数 / 讨论组列表 / 情绪列表 / 唱歌队列
- **不可见**（抛 `GuestOnlyError`，页面层捕获显示 🔒 占位）：对话 / 记忆 / 亲密榜 / 任何写操作 / 音色工厂写 / IP 工厂整页 / 流水线 / 飞升 / 人格编辑 / 多人格对话
- **音色工厂特殊**：guest 档位是「只读已发布列表+试听」而非完全 403，所以 mock 下显示简化演示列表（2 个假已发布模型），不加载真实数据，写操作入口全隐藏
- 页面守卫实现：走 `api.ts` 的 6 页（Home/Status/Persona/Memory/Group/Cost）由 mock 路由返回假数据或抛错；直 fetch 的 10 页（Whale/Vtuber2D/Vrm/Room/Pipeline/Ascend/Sing/Emotion/VoiceModel/IpFactory）在组件层用 `isMockMode()` 加 🔒 占位或简化视图

## 实施 checklist

- [x] 音色模型工厂（11 个端点已按矩阵实现）
- [x] IP 集团队流水线（10 个端点已按矩阵实现，guest 完全不可见）
- [x] 记忆端点补 RBAC（`/memory/fact` `/memory/narrative` → user）
- [x] 人格/团队/讨论组读端点脱敏（`/persona` `/persona/list` `/team/list` `/group/list`）
- [x] 直播读端点公开化（`/room/announce` `/sing/status` `/drive/emotions`）
- [x] 亲密榜补 user（`/room/fans`）
- [x] 流水线全 admin（`/pipeline/status` `/pipeline/log`）
- [ ] WebSocket 端点标记公开（`/ws/room` `/ws/drive` `/ws/chat`——代码注释已标，未加显式 require）
