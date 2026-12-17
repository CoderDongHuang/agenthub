# InfoPulse 双任务真实仓库试用

2026 年 12 月 16 日，在 Windows 上使用本机 Codex CLI 0.173.0、Python 3.12.14、Node.js 22.19.0 和 Git 2.33.1 执行。目标仓库为 本机 InfoPulse 仓库，任务基准提交为 `988ee6d912f512e6731a3815cc9f59fc7d21b366`。

本次由助手选择两个可复现的前端缺陷，通过 Fencelet 的兼容 CLI `agenthub.py` 启动两个真实 Codex 任务，随后审查结果并独立验证。观察对象是这一次受协助的工程试用。真人独立操作、耗时对照和自发重复使用仍待观察。

## 两项任务与交付位置

| 任务 | 问题与修复 | Codex 回合耗时 | 最终独立全量测试 |
| --- | --- | --- | --- |
| `da45e15a4efc` | 搜索请求乱序返回时，旧响应覆盖新结果。为结果、总数、错误和加载状态加入请求序号校验 | 271.4 秒 | 98 项通过 |
| `19828d344169` | SSE 文本空白被截断、CR 分隔符解析失败。增量处理 LF、CRLF、CR 和跨块 UTF-8，保留文本空白 | 204.8 秒 | 104 项通过 |

搜索任务只修改 `frontend/src/views/SearchView.vue` 和 `frontend/tests/search-state.test.mjs`。审查时补充了“新请求先完成，旧请求随后成功或失败”的两项回归，覆盖最初复现顺序。

SSE 任务只修改 `frontend/src/utils/sse.ts` 和 `frontend/tests/sse.test.mjs`。覆盖空格、制表符、多行 data、跨块分隔符、逐字节 UTF-8、原有 JSON 事件行为及终止后的资源释放。

两个任务的工作树可用 `show <任务ID>` 定位。任务分支分别为 `codex/agenthub-da45e15a4efc` 和 `codex/agenthub-19828d344169`。分支 HEAD 为基准提交，修复作为工作树改动保存。Fencelet 审查快照引用为 `refs/agenthub/snapshots/da45e15a4efc` 和 `refs/agenthub/snapshots/19828d344169`，后续人工合并可以使用核对过的快照。

## 验证结果

| 检查 | 结果 |
| --- | --- |
| 原始前端测试基线 | 93 项通过，构建通过 |
| 新增搜索乱序回归运行于原始实现 | 两项断言失败，分别复现旧结果覆盖和旧错误污染 |
| 扩充后 SSE 测试运行于原始实现 | 8 项失败、8 项通过，复现空白与流分隔缺陷 |
| 两个任务的改动范围 | 合计四个指定文件 |
| 修改文件重叠 | 空集合 |
| 按搜索、SSE 顺序进行 Git 合并预演 | 两步通过 |
| 临时工作树实际组合两个审查快照 | 前端 109 项测试通过，构建通过 |
| 最初的独立缺陷复现脚本 | 最新搜索结果保留、空白保留、CR-only 终止事件均通过 |
| 两任务 `git diff --check` | 通过 |
| Fencelet 状态回归 | 初次验证 Git 2.33.1 与 Git 2.53.0 下各九项通过。依赖准备修复后各十一项通过。桌面挂接修复后，系统 Git 2.56.1 下十一项通过 |
| Fencelet Python 语法检查 | 通过 |

测试使用现有项目的单元测试与构建入口。完整浏览器交互、真实后端服务和部署环境仍待验证。

InfoPulse 主目录最终 HEAD 为上述基准提交，`git status --porcelain` 输出为空。新增的本地状态包括 `.agenthub/`、Git 本地 exclude、任务分支及审查快照。临时组合验证工作树已清理，两个真实任务工作树保留供审查。

## 对操作负担的观察

| 原本需要处理的事情 | 本次实际观察 | 后续需要观察 |
| --- | --- | --- |
| 找工作目录 | `run` 返回路径，`status` 汇总两任务路径，`show`、`check` 从仓库根目录执行 | 用户能否靠输出独立定位编辑器与终端 |
| 查执行状态 | 一次 `status` 查询返回两项任务状态、耗时及结果 | JSON 输出包含完整请求、回复与用量，阅读负担仍需观察 |
| 审查改动 | 两次 `show --diff` 分别提供四个文件的改动及快照 | 人工阅读、理解与确认四个文件的成本仍然存在 |
| 准备合并 | 一次 `check` 按指定顺序预演两个任务，约 3.03 秒 | 本次文件互不重叠，更复杂的真实冲突处理仍需试用 |
| 第二轮试用 | 首轮后，用户要求助手继续用另一组 InfoPulse 需求试用，第二轮已完成 | 这是用户发起的助手代办试用，不代表用户本人操作或自发复用 |

本次没有真人操作对照计时，可以确认命令提供了集中查询和预演入口。节省分钟数、操作减少比例以及重复使用率都待收集。自动轮询和验证脚本的调用次数仅用于工程记录。

## 试用暴露的阻力与处理

- Windows GBK 管道输出在 SSE 测试的 `🌍` 字符处导致 `show --diff` 失败。Fencelet 入口现在显式使用 UTF-8 输出标准输出与标准错误，新增回归强制设置 `PYTHONIOENCODING=gbk:strict`，验证中文和 emoji 差异可完整解析。故障日志保留，修复后两个任务均成功审查。
- 工作树的 `frontend/node_modules` 需要额外准备。本次人工创建 junction，共用原仓库的已安装依赖，验证工作树也采用该方式。依赖和构建缓存共享，本次构建时长适用于这一环境。
- 两个合法注册的任务工作树在桌面应用挂接时均收到 `Choose a registered linked Git worktree.`。后续查明系统 Git 2.33.1 不支持桌面校验所用的 `worktree list --porcelain -z`，升级至 2.56.1 后两棵工作树均成功挂接，详见下方验收记录。
- 任务完成后仍需要独立验收，搜索任务的原始五项测试遗漏了“新请求先完成”的原始复现顺序。补充两项后通过，并验证它们在旧实现上确实失败。

后续修复已为 InfoPulse 保存 `frontend` 共享依赖配置。新建验证任务通过正常启动入口自动创建 junction，搜索测试两项通过，清理后源依赖的 TypeScript 文件哈希与仓库状态保持一致。`open <任务ID>` 在 Windows 通过资源管理器打开目录。桌面挂接在系统 Git 升级后通过验收。

测试中还发现 Git 2.33.1 强制移除含 junction 的工作树时会删除共享目录内容，问题发生在独立测试夹具。现在清理会先解除未跟踪链接，新增回归确认共享目录在清理后保留。

## 桌面挂接故障的定位与验收

2026 年 12 月 16 日，检查本机已安装的 Codex 桌面 26.1212.4238.0 校验逻辑，并对两种 Git 执行同一命令。

| 检查 | 实测结果 |
| --- | --- |
| 系统 Git 2.33.1 执行 `worktree list --porcelain -z` | 退出码 129，提示 `unknown switch 'z'` |
| Codex 随附 Git 2.53.0 执行相同命令 | 成功列出 InfoPulse 主目录与两棵任务工作树 |
| 系统 Git 升级至 2.56.1 后执行相同命令 | 成功列出三项登记 |
| 搜索工作树调用 `attach_worktree` | 返回 `attached` |
| SSE 工作树调用 `attach_worktree` | 返回 `attached` |
| 当前 Fencelet 聊天调用 `list_attachments` | 返回两条工作树附件，路径分别对应搜索与 SSE 任务 |
| 升级后 Fencelet 状态回归 | 十一项通过，涵盖依赖准备、清理保护、状态恢复、审批、合并冲突与目录打开 |

桌面挂接校验在 Git 命令失败后返回了通用的工作树登记错误。系统 PATH 首选 `C:/Program Files/Git/cmd/git.exe`，其原版本缺少所需参数。此前将失败归因于跨仓库会话的判断应撤回，当前 Fencelet 聊天已成功挂接 InfoPulse 工作树。

修复使用 winget 的 Git.Git 官方升级包，安装程序哈希验证通过，将原系统安装升级至 2.56.1.windows.2。此次选择升级系统 Git，影响本机调用该安装的应用。Git 路径继续为原安装路径，桌面挂接重试直接成功。验收后 InfoPulse 主目录仍干净，两棵任务工作树合计保留原四个修改文件，`git diff --check` 通过，共享依赖 junction 均指向源仓库。

桌面附件由 Codex 会话中的工具调用创建。Fencelet CLI 的 `open` 继续提供资源管理器目录入口。下一次桌面试用应在创建任务后调用挂接接口，并查询附件列表核对两棵工作树。

本轮诊断、升级后 Git 输出、桌面附件返回与回归日志保存在 `experiments/results/20261216-desktop-attachment/`。

## 下一步验收

两轮试用均由助手操作。下次选择一对相互依赖的改动，记录组合时发现的错误、返工轮数、最终是否接受，以及接受时对应的候选树。目录查找和命令次数仅用于评估易用性，不能推算交付收益。具体指标见[项目审查与路线图](../docs/项目审查与路线图.md)。

## 在保留任务的本机重新查看

从 Fencelet 根目录运行，下例假设 InfoPulse 在同级目录，且仍保存原试用任务。

```powershell
$repo = (Resolve-Path ../InfoPulse).Path
python fencelet.py --repo $repo status
python fencelet.py --repo $repo show da45e15a4efc --diff
python fencelet.py --repo $repo show 19828d344169 --diff
python fencelet.py --repo $repo check da45e15a4efc 19828d344169
python fencelet.py --repo $repo check 097ce1481883 49808459a741 --test-cwd backend --test "$repo/backend/.venv-audit312/Scripts/python.exe" -B scripts/api_contract_check.py
```

## 本机原始证据

证据目录为 `experiments/results/20261216-024619-infopulse/`，属于 Git 忽略的本机实验输出。

- `summary.json` 保存初始基线、任务执行及 Unicode 故障记录。
- `followup.json` 保存修复后的审查、合并预演、组合验证和源目录校验。
- `final-validation.json` 保存两个真实工作树的最终全量测试以及新旧 Git 回归结果。
- `followup-search-regression-on-base.log` 与 `followup-sse-regression-on-base.log` 保存旧实现的失败断言。
- `followup-combined-tests.log` 与 `followup-combined-build.log` 保存组合后的测试和构建输出。

## 第二次真实任务试用

2026-12-16，在 InfoPulse 基准提交 `988ee6d912f512e6731a3815cc9f59fc7d21b366` 上并行运行两项真实开发任务。任务分别为关注主题改名与启停（Fencelet `097ce1481883`）和收藏管理页（Fencelet `49808459a741`）。两项任务都在各自 worktree 中完成，未提交、推送或合并，原工作区保持基准提交。

| 任务 | 实际改动 | 验证结果 | 执行耗时 |
|---|---|---|---:|
| 关注主题改名与启停 | 最初 8 个文件，补入合同快照后共 9 个，包含 API、schema、服务行为测试、store、页面与前端测试 | 后端 12/12，前端全量 98/98，主题相关测试 17/17，TypeScript 检查、生产构建与 bundle 检查通过 | 2 分 36 秒 |
| 收藏管理页 | 6 个文件，包含 API、页面、路由、首页入口与测试 | 定向测试 4/4，前端全量 97/97，生产构建与 bundle 检查通过 | 11 分 58 秒 |

两项变更的文件范围没有重叠。`check` 按输入顺序先组合关注主题、再组合收藏页。两个步骤均未发生 Git 冲突。两个任务的改动仍保存在各自工作树中，未执行正式合并。

首次联合验证报告 API 合同差异。关注主题任务后续加入了 `docs/api-contract-v1.json`，与新增的 `PATCH /api/v1/watch-topics/{topic_id}` 和 `TopicUpdateRequest` 一起验证。另有一次默认 Python 环境序列化结果不同，复核使用项目的 `.venv-audit312`，避免将环境差异算作接口变化。

## 第二次试用的临时整合验证

为验证“并行任务能否形成可接受的完整交付”，在不修改主仓库、不提交和不推送的前提下，使用 Fencelet 为同一合并候选创建临时整合工作树，并在整合后的代码上执行后端合同检查、前端全量测试、生产构建和相关后端回归测试。两个真实任务工作树均保留未提交修改，临时整合工作树在每次检查结束后清理，共用的 `frontend/node_modules` junction 也保留源目录内容。

| 验证 | 结果 | 说明 |
|---|---|---|
| 后端 API 合同检查 | 通过 | 在双任务整合候选中通过，验证 357 个 API 路径。 |
| 前端全量单元测试 | 通过 | 102 项通过，0 项失败。 |
| 前端类型检查、生产构建与 bundle 检查 | 通过 | `vue-tsc -b`、Vite 生产构建和 bundle 限额检查均通过。 |
| 关注主题与个性化后端回归 | 通过 | Python 3.12 环境执行 `tests.test_stage3` 与 `tests.test_workspace_personalization`，12 项通过。 |
| 合并预演与文件重叠 | 通过 | 两个任务文件重叠为空，输入顺序为 `097ce1481883` 后接 `49808459a741`。 |
| 主仓库与任务工作树 | 通过 | 主仓库仍为基准提交且 clean，两个任务工作树未被修改。 |

本次联合验证说明，两个任务可以在同一临时整合候选中共存，OpenAPI 合同、前端行为、生产构建和相关后端回归均通过。首次发现的合同差异已由关注主题任务中的快照改动解决，并在整合候选上复核通过。此次没有执行实际合并，也没有修改 InfoPulse 主工作区。

### 更名后复核

使用新入口和 Python 3.12.14 对以上四组命令分别复验，均返回 `outcome=passed`、`source_has_uncommitted_changes=false`。四次 `candidate_tree` 都是 `58e5c12a6ad0f973013093166bc83a9f5367b5b4`。后端使用项目的 Python 3.12 环境，前端运行 `npm test` 和 `npm run build`。复验后主目录仍在 `988ee6d` 且无改动，原四棵任务工作树保留，无临时验证工作树残留。旧入口也可读出四个已完成任务。

Windows 沙箱在启动 PowerShell 时曾报告 `CreateProcessWithLogonW` 错误 32，本轮使用获准的沙箱外进程完成检查。该启动问题仍属于本机执行环境的限制。

### 2026 年 12 月 17 日验签复核

在同一基准和双任务顺序上使用默认验证环境重新运行。四份报告均为 `passed`，候选树均为 `58e5c12a6ad0f973013093166bc83a9f5367b5b4`，`candidate_modified` 和 `source_has_uncommitted_changes` 均为假。

| 检查 | 报告 ID | 结果 |
| --- | --- | --- |
| API 合同 | `d6d546159ec8` | 357 条路径 |
| 后端回归 | `c38008a40cb1` | 12 项通过 |
| 前端测试 | `961682d18822` | 102 项通过 |
| 类型检查、构建和包体积 | `414ac3025089` | 通过 |

导出后，先比对同批次链头，再使用一次性测试密钥对账本签名。四份报告在 Git 仓库外均通过 OpenSSH 验签和封印核对。证据留在本地 `experiments/results/20261217-170539-sealed/`。本次复用了已有任务，未启动付费模型、代替维护者决定或合并代码。验签覆盖工具链，生产密钥托管和真实模型中断没有在本次试用中验证。
