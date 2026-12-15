# 工作流使用与故障演练

> implemented · 适用于 2026-12-15 的 main 分支及后续兼容版本。本文仅描述已有实现与回归覆盖。生产交付前仍需完成本文末尾的边界项。

## 使用目标

从客服工单整理开始。业务人员提交客户请求，入口节点接收 message，后续节点用 inputRefs 引用上游产物。接入 Agent 后可扩展为分类、材料整理和答复草稿。涉及真实发送、退款和写数据库的工具需要审批与人工核对。

## 前置条件

- Java 21、Maven、Python 3.11.9、Node.js 22.19.0、Docker Compose。
- PostgreSQL 16 镜像包含 pgvector，Redis 7 可连接。
- 根目录 .env 中配置 JWT_SECRET 和 AGENTHUB_INTERNAL_TOKEN。生产环境四个根密钥必须独立且不能使用示例值。
- 仅在本机开发数据库使用 admin / admin123。生产 profile 会拒绝仍使用该默认密码的 active 账号。
- 无模型和外部工具的入口到输出流程无需供应商 Key。Agent 节点需要已发布的 Agent 和有效模型配置。

## 启动服务

在仓库根目录从 .env.example 创建 .env，填入本机配置。Docker Compose 仅用于开发数据库和 Redis，默认端口为 5432 和 6380，不适合直接暴露公网。

Windows PowerShell 在四个终端分别运行以下命令。

```powershell
docker compose up -d

# 终端二，从仓库根目录开始
cd python-engine
py -3.11 -m venv .venv
./.venv/Scripts/python.exe -m pip install -r requirements.txt
./.venv/Scripts/python.exe main.py

# 终端三，从仓库根目录开始
cd java-console
mvn spring-boot:run

# 终端四，从仓库根目录开始
cd web-ui
npm ci
npm run dev -- --host 127.0.0.1
```

Linux/macOS 使用相同的 .env 和 Docker Compose，在独立终端中运行。

```bash
docker compose up -d

# 第二个终端，从仓库根目录开始
cd python-engine
python3.11 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python main.py

# 第三个终端，从仓库根目录开始
cd java-console
mvn spring-boot:run

# 第四个终端，从仓库根目录开始
cd web-ui
npm ci
npm run dev -- --host 127.0.0.1
```

打开 http://127.0.0.1:5173。Java 健康检查为 http://127.0.0.1:8080/actuator/health。端口占用时检查实际 Vite 输出，并同步 AGENTHUB_CORS_ORIGINS。

多项目共存时，Java 可设置 SERVER_PORT、GRPC_SERVER_PORT、PYTHON_GRPC_PORT 和 PYTHON_RUNTIME_URL，Python 可设置 JAVA_CONSOLE_URL、JAVA_GRPC_ADDRESS、PYTHON_GRPC_PORT 和 REDIS_URL。设置 AGENTHUB_LOAD_DOTENV=false 可禁止 Python 加载根目录 .env。Vite 可设置 VITE_JAVA_PROXY_TARGET 和 VITE_PYTHON_PROXY_TARGET，代理目标应指向同一组隔离服务。浏览器来源需要加入 Java 的 AGENTHUB_CORS_ORIGINS。

## 完成一次成功交接

1. 登录后打开“流程编排”，点击“新建流程”。默认创建“工单输入交接”，包含 request 和 result 两个节点。
2. 在“业务输入”填入“客户反馈订单延迟，请整理处理请求”。选择 result 节点，其输入引用为下方 JSON。
3. 点击“保存草稿”，然后点击“运行流程”。成功判据为最近执行状态 completed，两个节点均为完成状态，失败节点数量为 0。
4. 选择执行记录可查看当次快照的只读画布、输入依赖虚线、失败影响范围和事件时间线。选择节点可查看状态、尝试、上游来源，以及 Agent 版本、模型和 Trace ID。点击“编辑定义”返回当前草稿。

```json
[{ "fromNodeId": "request", "outputKey": "message" }]
```

自动化 PostgreSQL 测试进一步断言 result 节点的 output.message 与入口 message 相同。当前公共诊断摘要不返回原始输入输出，页面不会展示这些敏感内容。

## 接入 Agent

1. 在 Agent 管理中创建草稿，配置模型和系统提示词，完成对话测试后发布，记录 Agent ID。
2. 在流程中添加 Agent 节点，填写 Agent ID 和处理要求。新节点会接到末尾节点之后。
3. 若接在 result 后，输入引用设置为 result.message。Agent 的字符串输出统一包装为 result 字段，后续节点应引用该 Agent 节点的 result。
4. 保存并运行。Agent 配置错误会记录为节点失败，诊断列表提供分类与建议。建议依据错误分类生成，不能证明供应商故障等具体根因。

流程 edges 表达控制依赖，inputRefs 表达数据依赖，两者都会影响排序。缺少 edges 的旧定义按节点数组顺序建立控制边。Branch 要求 condition.field 和 condition.equals，其控制边 condition 必须为字符串 true 或 false。画布尚未提供完整的分支编辑器，可通过工作区 API 保存完整 JSON 定义。

## 安全故障演练

只在独立开发数据库使用以下配置，不连接生产渠道、模型或工具。先使用前述无外部调用的两节点流程。

1. 停止本机 Java 服务，在 java-console 的启动命令追加以下参数。

```text
mvn spring-boot:run -Dspring-boot.run.profiles=test -Dspring-boot.run.arguments="--diagnostics.failure-injection.enabled=true --diagnostics.failure-injection.nodes.result=TIMEOUT"
```

2. 再次运行“工单输入交接”。预期 request 完成，result 失败，错误类型 TIMEOUT，失败列表仅列 result。
3. 选择 result，检查时间、尝试和 upstreamInputSource。注入发生在解析输入和调用 Agent/工具之前，指定节点不会发起外部调用。
4. 删除注入参数并重启 Java，创建一次新的执行。预期 completed，旧执行失败记录仍可查询，新执行失败数为 0。

支持 TIMEOUT、DEPENDENCY_MISSING、VALIDATION_ERROR 和 POLICY_REJECTED。必须显式启用且全部 active profile 都属于 dev/test。空 profile、prod、production 或 dev 与 prod 混合均会拒绝启用。子流程内部节点使用 parent/child 路径指定注入，嵌套审批必须提升到顶层流程。

## 多节点失败回归

WorkflowPostgresTest 创建隔离 schema，应用全部 26 个 Flyway 迁移，验证成功交接、三个独立节点顺序失败、递归快照、Trace 关联、子流程产物恢复、副作用策略和租户隔离，最终删除 schema。另有 24 次并发事件写入验证连续唯一序号，这项检查不代表节点并行执行。测试模拟运行时，不调用付费模型。

在独立的 pgvector PostgreSQL 测试数据库上运行，账号需要创建和删除 schema 的权限。

```powershell
$env:WORKFLOW_TEST_JDBC_URL='jdbc:postgresql://127.0.0.1:55439/agenthub_test'
$env:WORKFLOW_TEST_DB_USER='agenthub_test'
$env:WORKFLOW_TEST_DB_PASSWORD='isolated_test_only'
cd java-console
mvn test
```

Linux/macOS 使用 export 设置相同的三个环境变量。未设置 WORKFLOW_TEST_JDBC_URL 时集成测试会跳过，不能据此声称真实数据库验收通过。

浏览器隔离验收仅需 Web 服务，不登录真实后端，不调用模型。

```powershell
cd web-ui
$env:E2E_BASE_URL='http://127.0.0.1:5173'
npx playwright test e2e/workflow-diagnostics.spec.ts e2e/dashboard-status.spec.ts
```

Linux/macOS 首次执行 npx playwright install chromium 并用 export E2E_BASE_URL=http://127.0.0.1:5173 设置地址。CI 会启动专用 Web 服务、安装 Chromium 并运行此套用例。

## 排障与恢复

| 表现 | 检查与处理 |
| --- | --- |
| 诊断读取失败 | 检查 Java 可用性、登录状态、网络和执行所属租户，不能将读取失败视为无失败 |
| DEPENDENCY_MISSING | 检查 inputRefs 的节点 ID、outputKey、上游状态与分支条件 |
| UNKNOWN 与 missingFields | 说明诊断证据不完整，检查工作进程和数据库记录，不能推断节点已成功 |
| TIMEOUT 或 TOOL_ERROR | 核对运行时、供应商和外部系统，确认是否已有副作用后再决定重试 |
| waiting_for_approval | 在执行操作区对实际等待的节点点击“批准”或“拒绝”，处理后点击“刷新执行” |
| worker 租约过期 | 执行标记 failed，人工核对外部动作，再决定是否重试 |

失败执行的操作区提供“重试执行”。先核对外部动作是否已经发生，再勾选副作用确认框并提交。成功后点击“刷新执行”查看后台结果。审批、拒绝、取消和重试仅允许执行发起者、流程所有者或同租户管理员操作。

API 为 POST /api/workspace/workflow/executions/{executionId}/transition，沿用登录 Cookie 和 CSRF 防护。retry 仅接受 failed 执行，并要求 confirmSideEffects=true。顶层和子流程成功节点会复用已持久化产物，失败与跳过节点重新判断。产物保存是流程恢复所需的内部状态，诊断接口不会返回产物。无法确认的崩溃结果仍可能存在外部副作用，人工确认不能提供 exactly-once 保证。不要绕过 API 直接更新数据库状态。

## 记录与隐私

运行入队时递归冻结已发布 Agent 的版本、模型配置和子流程定义。后续修改不影响排队执行，Agent 被停用仍会阻止执行。历史快照缺失时画布显示 UNKNOWN，不使用当前草稿补造历史。

节点运行记录保存 Agent/版本/模型、Trace ID、副作用声明和上游来源。每次事件有独立 sequence、parentEventId 和 causationId，完整控制和输入依赖另行保存。sequence 表示展示顺序，单个 causationId 只标识直接关联事件，完整依赖需要结合依赖记录判断。

Trace 默认不保存输入输出全文，旧 span 的原文也不会由详情接口返回。工具日志不记录完整参数和异常消息。当前尚未开放显式授权的内容采集模式，也未证明审计、会话及其他产品模块均完成敏感数据治理。

工作流 Agent Trace 记录总体耗时、工具调用和首个 TEXT 响应延迟，后者不是供应商原生首 token 指标。当前工作流 token/cost 的 0 为未采集占位，不能用于计费或断言调用免费。模型内部重试、取消及 provider error 尚未完整贯通。

工具开发者通过 AgentTool.side_effect 或 @tool(side_effect=...) 声明 NONE、IDEMPOTENT、NON_IDEMPOTENT。Python 同步到 Java 注册表，入队时冻结为节点诊断字段，调用者在流程定义中伪造的声明会被覆盖。未注册、Agent、子流程和未声明工具按 NON_IDEMPOTENT 处理，计算器和日期工具声明 NONE。当前三种声明均不会触发自动失败重试。

## 当前边界

- 节点顺序执行，多个独立失败可全部记录。真正的并行失败验收属于 planned。
- 顶层历史画布来自当次快照，子流程内部节点目前在诊断列表展示，嵌套画布展开与完整分支编辑器属于 planned。
- 自动节点重试、端到端幂等键和完整供应商遥测仍属 planned。副作用声明不构成外部执行 exactly-once 保证。
- 工作流诊断和执行列表不返回原始产物。显式授权采集、角色分级内容诊断、存储保留策略仍需完善。
- 本轮浏览器测试使用隔离接口，未验证真实付费模型、生产渠道或公网基础设施。
