# 工作流诊断验收记录

状态：implemented（验收清单） · 适用版本：数据库 V30 · 2026-12-15

结论：部分完成。完成仅指表中列出的范围。下表与《优化》第八节顺序一致。

| 项 | 状态 | 证据与边界 |
|---|---|---|
| 1 产物传递与条件路径 | 部分完成 | WorkflowGraph、WorkflowAutomationServiceTest 验证引用、分支和模拟 Agent 交接。未跑真实多模型链路；画布尚无完整条件编辑器。 |
| 2 节点身份与错误 | 已完成 | workflow_node_run、execution_error 保存节点及适用的 Agent 身份、尝试、分类和时间。 |
| 3 并行失败及上游 | 部分完成 | WorkflowPostgresTest 同步屏障验证顶层和子图；浏览器验证三个失败及下游影响。未完整展示嵌套历史依赖图和全部上游高亮。 |
| 4 时间线和快照 | 已完成 | V23/V24 关联、序号、父事件和依赖，WorkflowDefinitionSnapshot 冻结配置；序号不代表因果。 |
| 5 安全重试 | 已完成 | NONE、IDEMPOTENT 超时最多三次；派发不确定时阻断重试并对账。外部 exactly-once 仍要求目标端配合。 |
| 6 自动化故障注入 | 已完成 | WorkflowFailureInjectionTest、WorkflowPostgresTest 覆盖配置隔离、并发故障、租户、重试与恢复。 |
| 7 授权与脱敏 | 部分完成 | TraceService 支持限时摘要、审计和撤销；工作流诊断按发起人、所有者、管理员裁剪。未全量审计其他接口、存储和日志。 |
| 8 未知字段 | 部分完成 | WorkflowDiagnosticsService.normalize 标记缺失字段，前端保留未知枚举。未穷举所有历史记录和事件字段组合。 |
| 9 生产隔离 | 部分完成 | 混合及生产配置拒绝开启；独立演练接口没有外部执行器，生产包扫描通过。尚未部署生产环境做 HTTP 验收。 |
| 10 教程 | 待实机验收 | workflow-diagnostics.md 已有成功及故障路径，浏览器验证教程可读；未完成真实三端登录演练。 |
| 11 CI | 已配置，远端待验收 | ci.yml 包含 Java、独立数据库、Python、Web、隔离浏览器及生产包扫描；本地结果不代表远端执行结果。 |

## 扩展文档对照

- 已完成：运行详情双栏、移动标签、失败列表、尝试记录、规则依据、折叠时间线、未知状态保留、完成后重启告警、健康数据缺失提示、隔离演练入口与生产包检查。
- 部分完成：统一状态和主题目前集中在工作流，未覆盖全站；时间线未穷举所有非法转换；摘要不返回上游内容。首页缺少独立健康聚合，未展示异常成本。
- 未完成：跨运行差异对比、独立 Trace 切换视图、完整待办首页、导航重排、内嵌任务清单、全站文档逐篇核验。

## 复验

在独立 dev/test 后端按工作流教程开启注入，配置 `diagnostics.failure-injection.nodes.result=TIMEOUT`。前端开发服务器启动前设置 `VITE_DIAGNOSTICS_DEMO=true`。仅后端确认可用才显示入口，输入 result 可运行隔离探针。探针不创建真实执行，不代替完整链路验收。

本轮本地执行：Java 全套（独立 PostgreSQL，30 个迁移）、前端构建、`node scripts/check-production.mjs`、两个 Playwright 隔离规格共 14 项通过。未重跑 Python、真实服务登录、付费供应商、生产渠道或高可用故障测试。
