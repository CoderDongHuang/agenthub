# 2026-12-15 工作流改造验证

> implemented · 验证对象为 2026-12-15 本机 main 分支。仅记录实际运行结果，远端 CI 结果另行核对。

## 已运行检查

| 检查 | 结果 | 证据 |
| --- | --- | --- |
| Java 全量 mvn -o -q test | 通过 | java-console/target/surefire-reports |
| 真实 PostgreSQL 工作流集成 | 通过 | pgvector PostgreSQL 16，全部 Flyway 迁移，隔离 schema 创建和清理 |
| Python pytest -q | 25 项通过 | 本机 Python 虚拟环境 |
| Vue/TypeScript 生产构建 | 通过 | npm run build |
| 诊断页面隔离浏览器测试 | 5 项通过 | 真实节点 ID 高亮、多失败、手机无溢出、读取失败、保存失败保护、重试历史、规则建议和教程入口 |
| 生产默认账号防护 | 3 项通过 | ProductionAccountValidatorTest |
| 故障注入环境隔离 | 通过 | WorkflowFailureInjectionTest 和 worker 外部调用拦截测试 |
| CI YAML 与数据库环境配置 | 通过本机解析 | 远端 Java、Web 和交付镜像任务已通过，Python runner 兼容修复后继续验收 |

浏览器证据生成在 web-ui/test-results，失败时 CI 会上传该目录。测试产物不提交到源码仓库。上游 @vueuse/core 的两处 PURE 注解有构建警告，构建退出状态为成功。

## 实际覆盖

- 图排序、环与未知引用校验、显式产物传递和条件分支。
- 入队后修改顶层定义不影响已排队执行。
- 三个独立节点顺序失败全部持久化，诊断缺字段显式 UNKNOWN。
- 工作流诊断按租户隔离，公共摘要不含原始输入输出。
- 人工重试保留成功节点，失败历史不继续计入已恢复节点的当前失败。
- 注入只在明确启用的 dev/test 生效，指定节点在调用 Agent/工具之前失败。

## 未覆盖与边界

未运行真实付费模型、完整三端部署、生产渠道、生产高可用或真正并行节点故障验收。未证明全产品 Trace 的角色分级与字段脱敏已完善。工具副作用、Agent 版本和子流程冻结的剩余工作见工作流教程。

Java 集成测试未设置 WORKFLOW_TEST_JDBC_URL 时会跳过。本轮已显式设置该变量并连接独立测试容器，未连接或修改用户业务数据库。
