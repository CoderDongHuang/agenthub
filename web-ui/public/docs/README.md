# 文档入口与状态

> implemented · 适用于 2026-12-15 的 main 分支。implemented 表示操作与当前实现相符，planned 表示设计和待办，deprecated 表示历史记录。设计文档中的能力不能视为交付承诺。

## 按角色阅读

| 角色 | 阅读入口 | 目的 |
| --- | --- | --- |
| 业务人员 | [工作流使用与故障演练](workflow-diagnostics.md) | 先完成无外部调用的工单交接，再配置已发布 Agent |
| 管理员 | [渠道配置](channel-callback-setup.md)、[工作流教程](workflow-diagnostics.md) | 核对模型、凭据、默认账号、审批和生产限制 |
| 开发者 | [开发者指南](developer-guide.md)、[CI 配置](../.github/workflows/ci.yml) | 扩展工具与 API，运行回归 |
| 运维人员 | [工作流教程](workflow-diagnostics.md)、[验证记录](verification-2026-12-15.md) | 检查诊断、迁移和恢复边界 |

## 全部文档

| 文档 | 状态 | 适用范围 |
| --- | --- | --- |
| README.md | implemented | 当前角色入口和状态索引 |
| workflow-diagnostics.md | implemented | 当前成功交接和隔离故障演练 |
| verification-2026-12-15.md | implemented | 2026-12-15 本机实测证据与限制 |
| developer-guide.md | implemented | 当前开发入口，具体命令以根 README 和工作流教程为准 |
| channel-callback-setup.md | implemented | 配置参考，外部渠道需单独验收 |
| 架构设计.md | planned | 架构参考，含尚未落地能力 |
| 实施计划.md | planned | 历史计划与后续方向 |
| 项目现状与改进路线.md | deprecated | 本轮改造前的历史状态 |
| 全链路验收与配置清单.md | deprecated | 旧环境验证记录，不代表当前版本全量验收 |
| release-notes-v0.1.0.md | deprecated | v0.1.0 历史发布记录 |

## 尚未达到的交付要求

Agent/子流程版本快照、节点 Trace 关联、事件顺序与因果依赖、工具副作用声明、人工恢复权限均已实现并有回归覆盖。真正节点并行、自动安全恢复、授权内容采集及完整供应商用量指标仍需单独实现和测试。当前版本用于本机与隔离试点，生产能力以专项验收为准。
