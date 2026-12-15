# 运行状态契约

状态：implemented · 适用版本：AgentHub V31 数据库及本次前端。

完成或取消后再次启动、排队、重试、等待审批或失败会显示异常。失败后的重试和等待审批后的继续不会因此告警。仅检查已知事件，不推断缺失转换。

工作流执行与节点接口返回原始状态。展示映射见 `web-ui/src/components/runStatus.ts`。大小写不敏感，未知值保留原文，不推断成功。

| 规范状态 | 接口别名 | 展示 |
| --- | --- | --- |
| QUEUED | queued | 排队中 |
| RUNNING | running | 运行中 |
| PENDING_APPROVAL | waiting_for_approval | 等待审批 |
| RETRYING | retrying | 重试中 |
| COMPLETED | completed | 已完成 |
| FAILED | failed | 失败 |
| CANCELED | cancelled | 已取消 |
| PARTIAL_FAILED | partial_failed | 部分失败 |
| SKIPPED | skipped | 已跳过 |
| UPSTREAM_BLOCKED | upstream_blocked | 被上游阻塞 |
| UNKNOWN | 缺失或未识别 | 未知状态 |

字典表示可识别的状态，不承诺 worker 已产生每一个枚举。状态转换由服务端执行。时间线按 sequence 排序，执行和各节点分别检查完成后重新启动的异常；仅告警，不覆盖原始事件。当前失败按节点最新 attempt 统计，历史尝试仍保留。依赖关系使用快照 edges 与 inputRefs，不以时间线先后推断因果。
