# 21 · HA 滚动替换、Redis 故障与 Webhook 幂等

- 场景 ID：`ERIS21-21`
- 类别：平台基础与工作流
- 目标功能：在持续业务负载下替换应用副本，并验证 Redis 故障关闭、恢复与新任务/事件跨副本一致。

## 前置条件

- HA 双副本全部健康
- 故障演练脚本可用

## 测试数据

- 使用现有 HA verifier 的临时数据；不写生产资源
- 滚动目标为 12 个应用副本

## 执行步骤

1. 对 Redis 注入 pause，检查业务和 Gateway 请求均 503。
2. 恢复 Redis 并确认请求恢复 200。
3. 滚动替换 Gateway/Auth/User/Query/Worker/Backend 副本。
4. 读取 HA verifier 的 Webhook 幂等和上传结果。

## 预期结果

- Redis 故障时安全请求 fail-closed，恢复后自动可用。
- 单副本终止后 Compose 恢复并重新接流。
- 持续负载无未处理 5xx，Webhook 重复事件只落一条。

## 实际结果

**结论：PASS**



| 结果 | 断言 | 实测 |
| --- | --- | --- |
| PASS | HA redis drill completed |  |
| PASS | HA rolling drill completed |  |

## 截图

[![ha-fault-recovery](21-ha-fault-recovery/01-ha-fault-recovery.png)](21-ha-fault-recovery/01-ha-fault-recovery.png)

截图：`21-ha-fault-recovery/01-ha-fault-recovery.png` — ha-fault-recovery

## 复跑与自动化

- 自动化入口：`powershell -NoProfile -ExecutionPolicy Bypass -File ./code-learning/scripts/ha/local_ha.ps1 -Action redis-fault; ./code-learning/scripts/ha/local_ha.ps1 -Action rolling`
- 静态截图检查：`python scripts/check-e2e-scenarios.py`

## 清理结果

- 故障演练恢复所有暂停/停止的容器；不删除 HA 数据卷。
