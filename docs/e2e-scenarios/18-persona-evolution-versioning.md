# 18 · 人格飞升、审阅、发布、回滚与版本

- 场景 ID：`ERIS21-18`
- 类别：数字人与公开案例
- 目标功能：验证数字人应用的人格版本状态机能够生成提案、保留基线并在批准后发布和回滚。

## 前置条件

- 数字人本地 API 可用
- 配置了模型与检索依赖

## 测试数据

- 一次性 persona 名称 eris21-persona-*
- 合成反思材料，不含真实个人数据

## 执行步骤

1. 创建一次性 persona。
2. 读取 persona 版本与基线。
3. 调用人格飞升提案接口。
4. 批准提案并检查版本递增。
5. 回滚到基线并删除 persona。

## 预期结果

- persona 创建、读取和版本接口成功。
- 提案包含 Diff 或结构化变更，不静默覆盖基线。
- 发布与回滚状态可追溯。

## 实际结果

**结论：BLOCKED** — 阻塞原因：http://127.0.0.1:8766/health unreachable: ConnectError: [WinError 10061] 由于目标计算机积极拒绝，无法连接。



| 结果 | 断言 | 实测 |
| --- | --- | --- |
| FAIL | digital-human API | http://127.0.0.1:8766/health unreachable: ConnectError: [WinError 10061] 由于目标计算机积极拒绝，无法连接。 |

## 截图

[![evidence](18-persona-evolution-versioning/01-evidence.png)](18-persona-evolution-versioning/01-evidence.png)

截图：`18-persona-evolution-versioning/01-evidence.png` — evidence

## 复跑与自动化

- 自动化入口：`python tests/e2e/eris21_full_e2e.py --base-url http://127.0.0.1:8080`
- 静态截图检查：`python scripts/check-e2e-scenarios.py`

## 清理结果

- 删除一次性 persona 及本轮产生的版本/记忆。
