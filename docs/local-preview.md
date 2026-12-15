# 本机预览与配置清单

> implemented · 适用版本：2026-12-15 main，数据库 V31。仅限本机开发。

## 当前预览

浏览器访问 http://127.0.0.1:55173/login ，本机初始账号 `admin`，密码 `admin123`。不可对外开放。进入工作台的“运行跟进”查看失败记录，点运行编号进入节点诊断。新建流程后直接运行“工单输入交接”无需模型密钥。

| 服务 | 本机端口 | 配置位置 |
|---|---|---|
| Vite | 55173 | scripts/preview.ps1 的代理目标与启动参数 |
| Java HTTP / gRPC | 58080 / 59090 | SERVER_PORT、GRPC_SERVER_PORT |
| Python HTTP / gRPC | 58000 / 59091 | uvicorn 参数、PYTHON_GRPC_PORT |
| PostgreSQL 16 | 55439 | 容器 hub-preview-db，库和用户名 hub_preview |
| Redis 7 | 56379 | 容器 hub-preview-cache，REDIS_URL |

## 启停

在仓库根目录使用 PowerShell 7.4+。需 Docker Desktop、Java 21、Maven、Node 22、Python 3.11。首次准备依赖：

```powershell
npm ci --prefix web-ui
py -3.11 -m venv python-engine/.venv
python-engine/.venv/Scripts/python.exe -m pip install -r python-engine/requirements.txt
pwsh -File scripts/preview.ps1 all
```

当前机器已经启动，无需再执行 all。首次启动创建两个容器和 `.agenthub/preview/local.json`。保留该文件与容器配套使用；日志在同目录，勿提交或公开。Java 就绪后再启动 Python，以便工具自动注册。

停止时通过 `Get-NetTCPConnection -State Listen -LocalPort 55173,58080,58000` 查看 OwningProcess，确认对应本项目后在任务管理器结束这三个进程，再执行 `docker stop hub-preview-db hub-preview-cache`。全部停止或电脑重启后执行 `pwsh -File scripts/preview.ps1 resume`，不要重复创建容器。单独启动某端用 `java`、`python` 或 `web` 代替 `resume`。

## 可选配置

1. 预览使用 `.agenthub/preview/local.json`，不要修改已生成的 DB_PASSWORD 或四个根密钥。新增字符串字段后重启对应服务。普通开发方式使用根目录 `.env`，字段见 `.env.example`；不要覆盖已有文件。不要把密钥写入 VITE_ 变量。
2. 真实 Agent：按模型选择 `DEEPSEEK_API_KEY`、`OPENAI_API_KEY` 或其他对应供应商字段，重启 Python，进入 Agent 创建、选择对应模型、保存并发布，再绑定流程。真实调用可能收费。
3. 估算成本：Python 环境变量 `AGENTHUB_USD_PER_MILLION` 为 JSON 字符串，例如 `{"demo":{"input":1,"output":2}}`。替换为实际模型标识和每百万 token 美元单价。缺价格不推断账单。
4. 多模态：Java 配置 `DASHSCOPE_API_KEY`、`DASHSCOPE_VISION_MODEL`、`DASHSCOPE_AUDIO_MODEL` 和 `FFMPEG_PATH`。渠道按需配置 `.env.example` 中的 DINGTALK、FEISHU、WECHAT 字段，回调见 channel-callback-setup.md。不要将预览服务暴露到公网。
5. 联调：在“运行与诊断 → 配置诊断”检查数据库、Redis、供应商等。Java 配置映射见 `java-console/src/main/resources/application.yml`，Python 入口 `python-engine/main.py`，前端代理 `web-ui/vite.config.ts`。普通部署要独立设置 JWT_SECRET、AGENTHUB_INTERNAL_TOKEN、AGENTHUB_KMS_MASTER_KEY、AGENTHUB_ECOSYSTEM_SIGNING_KEY，禁用默认账号密码，配置 HTTPS、Secure Cookie 和允许来源。

## 浏览器复验

在 web-ui 目录设置 `$env:E2E_BASE_URL='http://127.0.0.1:55173'` 后运行 `npx playwright test`。真实规格会在预览库创建工作流和运行记录，不要指向业务库。
