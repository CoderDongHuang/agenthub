# fencelet

**多个 Agent 分头改完代码，这些改动放在一起能通过验收吗？**

Fencelet 是给个人开发者和小团队用的本地命令行工具。它让多个 Codex 任务在同一个 Git 仓库的独立工作树中运行，记录审批与用量，把改动组装到临时工作树里一起测试。你可以查看每项改动、冲突和验证结果，再决定是否合并。

**Can the changes from several coding agents pass your checks together?**

Fencelet is a local CLI for developers and small teams running parallel Codex tasks in one Git repository. It gives each task a separate worktree, records approvals and reported token usage, and tests the combined changes in a temporary checkout. Review the diffs, conflicts and test results before deciding what to merge.

[项目审查与路线图 / Roadmap](docs/项目审查与路线图.md) · [InfoPulse 试用 / Field trials](experiments/InfoPulse试用.md) · [能力边界 / Limits](experiments/能力实测.md)

## 快速开始 / Quick start

当前为 Python CLI 原型。准备 Python 3.11+、Git 和已登录的 Codex CLI。主要验证环境为 Windows、Python 3.12 和 Git 2.56。Fencelet 自身仅用 Python 标准库。真实任务会调用你的模型并产生用量。

Use Python 3.11+, Git and an authenticated Codex CLI. This prototype was tested primarily on Windows with Python 3.12 and Git 2.56. Fencelet uses the Python standard library. Running real tasks consumes model usage.

从 Fencelet 项目根目录运行，把 `../my-project` 换成已有提交的目标仓库。以下示例假定目标项目有 Python 单元测试。

Run from the Fencelet checkout. Replace `../my-project` with a repository that has at least one commit. The example assumes a Python test suite.

```powershell
$repo = (Resolve-Path ../my-project).Path
python fencelet.py --repo $repo init
$a = python fencelet.py --repo $repo run --task "给搜索接口增加分页参数" | ConvertFrom-Json
$b = python fencelet.py --repo $repo run --task "让搜索页面按新分页接口加载下一页" | ConvertFrom-Json
python fencelet.py --repo $repo status
```

用 `--claim backend/api.py` 申领精确文件，可重复指定。占用冲突会阻止创建，清理时释放。启用 `claims_required` 后，创建、启动、恢复和验收都要求声明。Fencelet 把路径写入任务提示，运行期间约每秒检查 Git 可见的改动，结束时再查一次。发现越界会请求中断、标记失败并保留现场，纠正后才能恢复。忽略文件、两次检查间撤销的写入及仓库外操作可能不可见。

Reserve exact files with repeated `--claim` flags. Claims remain until cleanup. Fencelet checks Git-visible changes about once a second and at completion. A violation requests interruption and blocks acceptance. This cannot prevent writes or detect every transient, ignored or external change.

`run` 返回任务 ID 后在后台运行，默认从 `HEAD` 开始。未提交的源目录修改不进入基准。可指定 `--base`、`--timeout`（秒）或 `--codex`（可执行文件路径）。查看 `pending_approvals` 并处理请求。等任务停止后再审查。

Each task runs in the background from the selected commit, excluding uncommitted source changes. Check pending approvals in `status`. Once both tasks have stopped, review their diffs and run your project's checks.

```powershell
python fencelet.py --repo $repo show $a.id --diff
python fencelet.py --repo $repo show $b.id --diff
python fencelet.py --repo $repo check $a.id $b.id --target HEAD
python fencelet.py --repo $repo check $a.id $b.id --test python -B -m unittest discover -s tests
```

## 如何判断结果 / Reading a report

例如，任务 A 改了接口参数，任务 B 仍按旧签名调用。两个文件可以毫无重叠，Git 合并也能成功。只有覆盖这条调用链的测试才能暴露这个错误。[离线回归](experiments/verify_state.py)包含这个场景。

Two tasks can change different files and still break an API call. A clean Git merge only answers the textual merge question. Run checks that exercise the interaction.

| `outcome` | 退出码 / Exit | 含义 / Meaning |
| --- | --- | --- |
| `merge_only` | 0 | 只完成合并预演，未运行测试 / Merge rehearsed, no tests run |
| `conflict` | 1 | Git 合并冲突，验证未运行 / Git conflict, validation skipped |
| `passed` | 0 | 指定命令成功 / The requested command passed |
| `out_of_scope` | 1 | 改动超出已声明文件，未运行验证 / A changed file is outside its claim |
| `policy_violation` | 1 | 缺少声明、用量缺失或达到阈值，详见 `policy_violations` / Missing claims or invalid usage |
| `failed` | 1 | 指定命令失败，查看 `validation.output` / Check failed, inspect its output |
| `timed_out` | 1 | 验证超时 / Validation timed out |

`clean` 只说明 Git 能否按输入顺序合并。对照多次报告时，核对 `target`、`merge_order`、`candidate_tree`，再检查任务状态和运行环境。目标目录有未提交改动时会标记 `source_has_uncommitted_changes`。参数、环境或执行错误可能只在标准错误中返回，调用方应检查退出码。

Compare `candidate_tree` across runs to confirm the same Git content was tested. Also check the target, task order, individual task states and environment. A passing check covers only the supplied command. Fencelet never merges the candidate into your current branch.

`check` 将报告保存在本地并返回 `review_id`。只有任务均已完成、基准与快照未变化、没有超范围改动且指定验证通过，才可记录接受决定。接受代表人工认可这份候选，不会自动合并。

Each check stores a local report and returns a `review_id`. Acceptance requires a valid seal, completed tasks, an unchanged policy, target and task snapshots, a clean source checkout, no scope violation and a passing validation command. It records approval without merging.

```powershell
$reviewId = Read-Host "Review ID returned by check"
python fencelet.py --repo $repo review show $reviewId
python fencelet.py --repo $repo decide $reviewId --decision accept --reason "合同测试和差异已复核"
python fencelet.py --repo $repo review export $reviewId --output review.json
python fencelet.py --repo $repo review verify --input review.json
```

可用 `--test-cwd backend` 指定工作目录，用 `--test-timeout 600` 设置秒数。选项放在 `--test` 前，每次执行一条可信命令。默认仅传递运行工具所需的一组路径、系统、临时目录、区域和 CI 变量，关闭标准输入。验证进程仍可读取当前用户可访问的文件，访问网络和共享依赖。

Put options before `--test`. Validation uses an environment allowlist by default and closes stdin. Run only trusted code. The validation process can still read local files and use the network or shared dependencies.

验证结束时若 HEAD 变化、存在已跟踪改动或新增未忽略文件，报告会标记 `candidate_modified` 并判定失败。检查只比较最终状态。

Changes to HEAD or Git-visible files remaining at exit fail the check, even after a successful commit. Ignored files and reverted writes may go undetected.

## 审批、停止与恢复 / Task controls

```powershell
python fencelet.py --repo $repo status
# 核对 status 中的审批内容和 ID 后，按需选择 accept 或 decline
$approvalId = Read-Host "Approval ID"
python fencelet.py --repo $repo approve $approvalId --decision decline
python fencelet.py --repo $repo stop $a.id
python fencelet.py --repo $repo resume $a.id
python fencelet.py --repo $repo open $a.id
python fencelet.py --repo $repo cleanup $a.id
```

- Codex 使用 `workspace-write` 和 `on-request`。等待审批计入回合超时。只记录接口实际发来的事件。用量属于事后统计，目前没有实时金额熔断。
- `stop` 请求中断，超时后尝试终止进程树。`status` 可识别异常退出，`resume` 核对会话记录路径和工作目录。恢复前检查已发生的文件修改和命令副作用。
- Windows 的 `open` 打开资源管理器。`cleanup` 移除任务工作树，保留分支和记录。未提交改动需要显式 `--discard` 才会丢弃。先保留需要的工作成果。
- Worktrees separate working files. They do not isolate credentials, network access or external side effects. Approval coverage depends on the adapter. Token counts arrive after usage. Review changes before resuming or discarding work.

## 存储与兼容 / Storage and compatibility

新仓库使用 `.fencelet/` 保存 SQLite、事件 JSONL、标准错误和工作进程日志。初始化会写入 Git 本地 exclude。日志可能含任务原文、路径和命令输出，请留在本机。每个新任务创建 `codex/fencelet-<id>` 分支和 `~/.codex/worktrees/fencelet-<id>/<repo>/` 工作树。

`show` 和 `check` 使用临时 Git index 汇总已提交、暂存、未暂存和未跟踪的可见修改。快照写入 `refs/fencelet/snapshots/<id>`，下次审查会更新该引用。预演会写入 Git 对象并清理临时目录，真实任务工作树保留。

Existing repositories with `.agenthub/tasks.sqlite3` continue to use that database and update the legacy snapshot refs as well. Existing worktrees and the `agenthub.py` CLI remain usable. If both databases exist, Fencelet stops to avoid mixing task histories.

## 可选共享依赖 / Optional shared dependencies

```powershell
python fencelet.py --repo $repo init --share-node-modules frontend
python fencelet.py --repo $repo init --clear-shared-node-modules
```

第一条为后续任务启用共享，第二条用于关闭。已有任务沿用创建时的设置。源目录需有 `package.json` 和 `node_modules`，清单和锁文件须一致，Git 须忽略依赖目录。Windows 使用 junction，其他系统使用目录符号链接。共享配置不一致的任务不能一起运行验证命令。

在 Linux 上，Git 按文件处理符号链接。请在目标仓库的 Git 忽略规则中使用 `node_modules`，仅写 `node_modules/` 会漏掉链接本身。Fencelet 会在创建链接前检查，防止把本机路径带进快照。

Sharing is opt-in. Installation, deletion and cache writes can affect all tasks and the source checkout. Use separate dependencies when the tasks need different versions. On Linux, ignore `node_modules` without a trailing slash so Git also ignores the symlink.

## 验证 / Verification

```powershell
python experiments/verify_state.py
```

离线回归使用临时 Git 仓库和协议夹具，无需模型。验签用例需要支持 `-Y` 的 OpenSSH `ssh-keygen`。真实端到端测试 `python experiments/verify_cli.py` 会启动两个 Codex 任务并模拟中断恢复。其他接口探针及其限制见[能力实测](experiments/能力实测.md)与[原型验证](experiments/原型验证.md)。本地输出在 Git 忽略的 `experiments/results/`。

The offline suite needs no model. The live CLI experiment uses your configured Codex account and deliberately interrupts a test worker to verify recovery.

## 审计账本 / Audit ledger

```powershell
python fencelet.py --repo $repo audit verify
python fencelet.py --repo $repo audit export --output audit.jsonl
python fencelet.py --repo $repo audit verify --input audit.jsonl
$head = Read-Host "Trusted head saved separately"
python fencelet.py audit verify --input audit.jsonl --anchor $head
python fencelet.py review verify --input review.json --audit audit.jsonl --anchor $head
```

账本记录任务状态、范围占用和人工决定，不写入任务原文或审批命令正文。SQLite 触发器阻止常规更新和删除，哈希链可发现事件修改与中间缺项。导出首行包含链头。检测尾部截断时，需把链头另存到独立可信位置并通过 `--anchor` 校验。若同一操作者能重写整个账本和链头，就能重新构造哈希链。

The ledger hashes events in append order. Save the export head separately to detect truncation or a fully rewritten export. A user able to rewrite both the ledger and its anchor can rebuild the chain.

审查报告单独导出，默认遮盖常见密钥字段、Bearer 值和本机用户路径。摘要能发现导出后的内容变化，但遮盖规则无法识别所有秘密。分享前仍要人工检查文件名和验证输出。原始任务及 Codex 事件日志继续留在本机。

Review exports redact common credential fields, bearer values and local user paths. The digest detects edits while unchanged, but redaction cannot identify every secret. Inspect filenames and validation output before sharing. Raw task and Codex event logs remain local.

### 独立验签 / Independent verification

单独校验新版报告只能发现摘要不一致。加上同一时点或决定后的账本，可核对报告封印及人工决定。决定变更后应重新导出报告。旧版报告需附账本。两种文件校验都可在 Git 仓库外执行。

在独立可信环境核对账本后，用受保护的签名密钥签署原始文件。验证端自行维护 `allowed_signers`，每行包含身份和受信任的 SSH 公钥。不要采用待验文件随附的信任名单。示例中的签名人与文件路径按团队配置替换。

```powershell
# On the trusted signing host
ssh-keygen -Y sign -f $signingKey -n fencelet-audit audit.jsonl
# On the verifier
python fencelet.py review verify --input review.json --audit audit.jsonl --signature audit.jsonl.sig --allowed-signers $trustedSigners --signer reviewer
```

Checksum verification alone does not authenticate the report. Use the ledger to verify the decision and the sealed report. Verify the exact signed ledger bytes with OpenSSH and an independently maintained signer list. A signature attests to a specific export. Keep the latest trusted head separately to detect replay of older signed exports. Both `audit verify` and `review verify` support the same signature options.

## 策略与能力检查 / Policy and capability checks

```powershell
Copy-Item fencelet.policy.example.json (Join-Path $repo fencelet.policy.json) -Confirm
python fencelet.py --repo $repo policy show
# Review and commit the policy, then use the digest from that review
$digest = Read-Host "Reviewed SHA-256"
python fencelet.py --repo $repo check $a.id $b.id --policy-sha256 $digest
```

请在目标仓库根目录审阅并提交策略。普通 `check` 只做预演。传入已审阅文件的 SHA-256 可执行其中固定的验证命令。也可在默认环境下显式传入完全匹配的 `--test` 命令。启用 `inherited` 必须提供策略摘要，它允许验证进程读取全部父进程环境。命令、目录、超时不匹配、未知字段或重复字段均会被拒绝。验收时重新核对策略摘要。

可选顶层字段 `"stop_at_reported_tokens": 50000` 表示单任务收到的会话累计用量达到示例阈值时请求中断。已达到阈值、完成时缺少用量或用量无效会阻止通过。它依赖适配器回报，可能超限，不能换算成调用前金额限制。未提供该字段时不设阈值。

Review and commit the project policy. A bare check only rehearses the merge. Run the pinned command with a trusted file digest, or explicitly supply the matching command in sanitized mode. Inherited environments require the digest. The optional `stop_at_reported_tokens` threshold uses reported session totals and can overshoot. It cannot reserve funds before a model call.
