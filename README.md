# AgentMesh

AgentMesh 是面向企业团队的 AI Agent 控制平面：集中管理 Agent、模型、工具、知识库、工作流、审批、审计和协作渠道。仓库同时包含可独立扩展的 Java 管理面、Python 执行面和 Vue 控制台。

> 当前定位为可诊断的 Agent 协作 Alpha / MVP+，优先用于客服工单整理、材料分析和人工复核。本轮验证覆盖真实 PostgreSQL 工作流、Java/Python 回归和隔离浏览器测试。已提供 Agent/子流程快照、节点 Trace 关联和工具副作用声明。真正节点并行、自动安全恢复、授权内容采集及生产环境验收仍需完善，尚未达到生产交付标准。

## 先从这些场景开始

| 使用者 | 场景 | 当前可验收结果 |
| --- | --- | --- |
| 业务人员 | 客服工单整理与交接 | 在流程编排中新建工单流程，输入客户请求，运行并验证上游 message 传到输出节点 |
| Agent 开发者 | 知识检索与材料分析 | 创建、配置并发布 Agent，先在对话页测试，再通过 Agent ID 加入工作流，模型调用需要真实供应商配置 |
| 运维和管理员 | 定位流程失败 | 按执行记录查看全部失败节点、Agent ID、错误分类、上游输入来源和基于分类的处理建议 |

从[工作流使用与故障演练](docs/workflow-diagnostics.md)开始。资金划转、自动赔付和其他不可逆操作暂不作为无人值守使用场景。

## 核心能力

- Agent 生命周期：草稿、模型能力校验、发布、对话、停用与用量统计。
- 工作流基础闭环支持依赖图排序、显式产物引用、条件分支、人工审批、Agent/子流程快照、历史只读画布、事件因果关系和节点 Trace 关联。节点顺序执行，人工重试需要权限和副作用确认，成功子节点复用持久化产物。
- 工具副作用支持 NONE、IDEMPOTENT 和 NON_IDEMPOTENT，未声明时按 NON_IDEMPOTENT 处理。自动失败重试保持关闭，Trace 默认不采集输入输出原文。
- RAG 与多模态：文档解析、pgvector 检索、增量索引任务、图片/音频/视频语义提取。
- 安全治理：多租户隔离、RBAC、审批卡点、护栏、审计、KMS、API Key/HMAC 和配置诊断。
- 协作渠道：钉钉 Stream、飞书和企业微信；外部账号通过持久化绑定路由到租户与 Agent。
- 平台生态：MCP、开发者网关、制品签名、供应链扫描、Kubernetes 与双地域交付模板。

## 技术栈

| 层 | 技术 |
| --- | --- |
| Web | Vue 3、TypeScript、Vite、Element Plus、Pinia、Vue Router、Playwright |
| 管理面 | Java 21、Spring Boot 3、Spring Security、JDBC/JPA、Flyway、gRPC |
| 执行面 | Python 3.11.9、FastAPI、grpcio、Redis、httpx、pytest |
| 数据 | PostgreSQL 16、pgvector、Redis 7 |
| 模型 | DeepSeek、OpenAI、DashScope；Anthropic/Moonshot/Zhipu/Mistral 可选 |
| 交付 | Docker Compose、Nginx、Kustomize、Kubernetes、GitHub Actions |

## 架构

```text
Microsoft Edge / API / DingTalk Stream
                  |
           Vue 3 Console
                  |
       Spring Boot control plane
      /       |         |       \
PostgreSQL  Redis   gRPC/HTTP   audit
                       |
              Python Agent runtime
               /       |       \
             LLM      tools    RAG
```

## 本机启动

先从 `.env.example` 创建本机 `.env`，设置数据库、Redis、四个彼此独立的根密钥以及至少一个模型供应商 Key。真实值不得提交到 Git。

```powershell
# PostgreSQL / Redis
docker compose up -d

# Python Runtime
cd python-engine
.\.venv\Scripts\python.exe main.py

# Java control plane
cd ..\java-console
mvn spring-boot:run

# Web console
cd ..\web-ui
npm install
npm run dev
```

打开 `http://127.0.0.1:5173`。本机演示账号为 `admin / admin123`，仅限本机开发环境。

## 验证

```powershell
cd java-console
mvn test -q

cd ..\python-engine
.\.venv\Scripts\python.exe -m pytest -q

cd ..\web-ui
npm run build
npm run test:e2e

cd ..
.\python-engine\.venv\Scripts\python.exe scripts\verify_redis_sessions.py
```

`npm run test:e2e` 包含真实服务验收与隔离接口验收。Windows 使用系统 Microsoft Edge，Linux/macOS 使用 Playwright Chromium。仅运行不依赖后端的诊断页面验收可使用 `npx playwright test e2e/workflow-diagnostics.spec.ts e2e/dashboard-status.spec.ts`，其他真实服务用例需要三端和数据服务启动。

## 文档

- [文档状态与角色入口](docs/README.md)
- [工作流使用与故障演练](docs/workflow-diagnostics.md)

- [项目现状与改进路线](docs/项目现状与改进路线.md)
- [全链路验收与配置清单](docs/全链路验收与配置清单.md)
- [架构设计](docs/架构设计.md)
- [开发者指南](docs/developer-guide.md)
- [渠道与回调配置](docs/channel-callback-setup.md)
- [实施计划](docs/实施计划.md)

## 生产边界

`agentmesh.asia` 已注册，但在公网负载均衡、服务器或托管入口和 TLS 证书就绪前不创建 A/CNAME。企业微信要求企业主体可验证的 HTTPS 回调域名；外部 OIDC/SAML、托管 PostgreSQL/Redis、Kubernetes 双地域部署和恢复压测也需在目标生产环境完成。

## License

[MIT](LICENSE)
