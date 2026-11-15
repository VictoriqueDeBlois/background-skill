# background-job-continuation

保存后台任务结果后，自动续接原来的 Codex 聊天。支持 Linux tmux，以及 **Windows Codex App 的官方 queue 路线**。当前源码版本：**2.3.0（未发布）**，基于 GitHub v2.2.0；许可证：[MIT](LICENSE)。

Linux 监控器与任务一起留在主机上，保持原 app-server 的线程订阅。Windows 使用同用户后台进程和原 App 包内的 `codex queue`，不另起 server 或接管聊天。两条路线都先保存退出码和日志，再向精确的原聊天发送已授权的后续任务。

## 环境要求

### Windows Codex App

- 原生 Windows、Python 3.10+、支持官方 `queue` 的 Codex App，原 App/server 必须持续运行。
- 在原 App 聊天内运行只读 `doctor`，核验精确聊天、工作目录、同用户原进程身份、模型、审批/reviewer 及完整 permission profile。使用显式 `--transport windows-app-queue`。
- 当前只接受已知的 `managed` 权限配置及 `restricted` 文件系统结构；未知或不完整配置拒绝派发。
- 已有版本的隐藏窗口实验观察到原 App 自动续接并完成；新增 helper 的安装后实机状态见 [安装后验收](docs/windows-installed-skill-acceptance.md)。未加载聊天、长期空闲、App/server 重启不作保证，Windows CLI 和 WSL 到原生 App 不支持。

命令、状态解释和恢复见 [Windows App 操作](background-job-continuation/references/windows-app-queue.md)，实验证据与严格验收限制见 [Windows 验证范围](docs/windows-app-validation.md)。入队成功或 CLI exit 0 都不代表 turn 已开始或完成。

### Linux

- Linux、Python 3.10+、tmux。
- Codex CLI 支持 `app-server proxy`，原聊天运行在可访问的共享 app-server 上。
- 使用执行主机上的同一用户、Codex home 和工作目录。

已验证环境：Codex CLI / app-server 0.159.3、tmux 3.4、Python 3.12.3。其他版本需先运行 `doctor` 核验接口和归属。

## 安装 skill

将仓库克隆到本地，在仓库根目录执行：

```bash
skill_root="${CODEX_HOME:-$HOME/.codex}/skills"
mkdir -p "$skill_root"
test ! -e "$skill_root/background-job-continuation" && \
  cp -a background-job-continuation "$skill_root/" && \
  cp LICENSE "$skill_root/background-job-continuation/LICENSE"
```

如果已安装同名 skill，先备份旧目录；上面的命令拒绝覆盖。安装后在下一轮 Codex 对话中使用 `$background-job-continuation`，例如：

> 用 background-job-continuation 在 tmux 中运行这个任务。完成后读取结果并继续当前任务，SSH 断开期间也要自动续接。

也可使用 Codex 自带的 skill-installer，从本仓库的 `background-job-continuation` 路径安装。

Windows 可在仓库根目录用 PowerShell 安装，同样拒绝覆盖已有 skill：

```powershell
$skillRoot = if ($env:CODEX_HOME) { Join-Path $env:CODEX_HOME 'skills' } else { Join-Path $env:USERPROFILE '.codex\skills' }
$skillTarget = Join-Path $skillRoot 'background-job-continuation'
if (Test-Path -LiteralPath $skillTarget) { throw '请先备份已安装的同名 skill' }
New-Item -ItemType Directory -Path $skillRoot -Force | Out-Null
Copy-Item -LiteralPath .\background-job-continuation -Destination $skillTarget -Recurse
Copy-Item -LiteralPath .\LICENSE -Destination (Join-Path $skillTarget 'LICENSE')
```

Windows 的使用示例：“用 background-job-continuation 的 Windows App queue 路线后台运行这个任务，保存结果后继续当前聊天，保持原模型和权限。”本次只更新仓库与本地导出包，不自动覆盖已安装的 skill。

## Linux 直接使用 helper

下面的路径需替换为自己的工作目录、后续任务文件和待运行脚本：

```bash
helper="${CODEX_HOME:-$HOME/.codex}/skills/background-job-continuation/scripts/bgjob.py"
python3 "$helper" doctor --cwd /absolute/workspace
python3 "$helper" launch \
  --cwd /absolute/workspace \
  --workflow evaluation \
  --job-dir /absolute/workspace/.background-jobs/run-001 \
  --next-file /absolute/next-task.txt \
  --artifact /absolute/result.json \
  -- python3 /absolute/workspace/job.py
```

`next-task.txt` 应写明已授权的后续任务，以及如何解释成功、失败和部分结果。命令参数放在 `--` 后；需要 shell 语法时显式使用 `bash -lc`。

默认读取可信的 `CODEX_THREAD_ID` 和同一 Codex home 下的控制 socket；也可指定精确的 `--thread` 和 `--socket`。在普通 SSH shell 中没有线程环境变量时，需要提供准确的线程 ID。

`launch` 返回 tmux attach 命令和日志路径。`lease.json` 确认持久订阅，`completion.json` 记录计算结果，`continuation.json` 记录续接状态。

后台计算完成后，tmux 中的 worker 会继续等待并核验续接。监控结束后默认关闭 worker 窗口；只有该窗口的任务会话随之退出。成功、失败或等待超时的结果和日志仍保存在任务目录中，不影响 `status` 和 `recover`。需要保留结束后的窗口调试时，在 `launch` 中添加 `--keep-tmux`；这个选择也适用于后续恢复监控。仅设置该 worker pane 的行为，不修改全局 tmux 配置或关闭其他会话。

```bash
python3 "$helper" status --job-dir /absolute/job-directory
python3 "$helper" recover --job-dir /absolute/job-directory
```

主会话已经处理结果时，必须确认消费，关闭尚未发出的通知：

```bash
python3 "$helper" ack --job-dir /absolute/job-directory --reason '当前会话已处理结果'
```

用户只要求停止通知、计算还需继续时：

```bash
python3 "$helper" cancel-notification --job-dir /absolute/job-directory --reason '用户停止通知'
```

这两个接口保存持久化状态，不终止计算或现有 Codex turn。`status` 中的 `notification.state` 和 `notification.delivery` 区分已消费、已取消、被新一代替代，以及尚未发送、已经发出或发送结果未知；`worker_running` 检查实际 worker 锁。已经入站的消息不能撤回。计算还在运行时，worker 保留到结果落盘；仅监控时，等待当前 RPC/轮询结束后退出。

同一业务的多个并行批次和重试，默认由一个协调器汇总，子任务只保存结果。`--workflow evaluation` 为协调器提供稳定身份；相同线程、工作目录和锁根下以同一 ID 启动替代协调器，会关闭旧一代的通知，保留旧计算。它不是自动汇总器，不能给每个并行子任务都注册同一个 workflow 并期待等待所有结果。独立业务使用不同 ID；未指定 ID 的旧用法仍是每个 job 独立通知。

`recover` 只恢复监控；不会重跑计算、盲目重发结果未知的续接请求，也不会复活已消费、已取消或被替代的通知。升级文件不会改变正在运行的 2.1.x worker；新 CLI 会拒绝声称取消此类旧进程。迁移方法见 [协议说明](background-job-continuation/references/protocol.md#legacy-workers)。

## Linux 工作机制与共同边界

1. 核验当前线程、工作目录和原服务器，保存有效模型、审批和权限配置。
2. tmux worker 在任务开始前建立持久订阅，运行期间保持连接。
3. 若线程变成 `notLoaded`，通过原服务器的 `thread/resume` 重新加载并比较配置。
4. 计算完成后先保存结果，等待线程空闲，再派发后续任务。
5. 用精确的线程 ID、turn ID 和任务标记核验续接，通过完成事件或历史查询记录最终状态。

自动续接以原 app-server 持续运行、执行主机可访问模型服务为前提。当前支持原则是：

- SSH 或客户端连接断开、原服务器仍运行时，后台计算继续，完成后自动续接；人工审批和客户端专属工具仍可能等待重连。
- 用户主动退出 App 后，是否还能续接取决于原 app-server 是否继续运行，不作保证。
- 服务器意外退出时，只要主机和 tmux worker 仍运行，后台计算尽量继续并保存结果。已有监控会在等待期限内尝试重连；服务器恢复后也可使用 `recover` 恢复监控。这是补救措施，不承诺服务器重启后的自动续接。

当前不包含 App 启动时扫描待续接任务、自动重启服务器或安装常驻服务。真实测试覆盖 SSH 断线和原线程卸载后的恢复，尚未验证 App 完全退出或 app-server 真正退出、重启。

tmux 不保证主机重启后的恢复。旧版或 `--no-daemon` 客户端没有可核验的共享控制端点时不适用。配置变化或 writer 冲突会停止派发并保留结果。

详细操作见 [SKILL.md](background-job-continuation/SKILL.md)，协议和恢复说明见 [protocol.md](background-job-continuation/references/protocol.md)。

## 测试与打包

隔离测试使用 fake RPC 和临时 tmux socket，不调用模型：

```bash
python3 -m unittest discover -s tests -v
python3 scripts/package_skill.py
```

打包输出为 `dist/background-job-continuation-2.3.0.zip`，同时包含两平台 helper、操作文档和 MIT 许可证。ZIP 不提交到源码仓库；本次不推送或发布 Release。

2.1.0 的 19 项隔离测试、真实服务器的断开与卸载测试、物理 SSH 断线测试均已通过。物理测试中，任务和续接均在用户报告的断线区间内完成。2.1.1 的 22 项隔离测试通过；已安装 helper 的真实前端断开与线程卸载测试也确认续接完成后 tmux 会话自行退出。测试覆盖默认关闭 tmux、调试保留窗口、续接与审批期间保持监控、超时后的恢复，以及不影响其他会话。公开摘要见 [test-report.json](test-report.json)，其中 `tmux_cleanup_validation` 记录本次修复的验证；原始日志、会话标识和本机安装记录仅保留在本地。

2.2.0 增加通知生命周期控制及工作流替代，复盘见 [通知积压问题审查](docs/notification-lifecycle-review.zh.md)。新控制使用隔离 fake RPC/tmux 测试验证，未在真实用户会话注入通知或重新执行历史构建；历史真实断线结果不能当作本版新功能的真实服务器验收。

复现测试见 [docs/testing.md](docs/testing.md)，首次发布步骤见 [docs/publishing.md](docs/publishing.md)。

项目资料入口：[知识索引](docs/知识索引.md)、[项目摘要](docs/项目摘要.md)、[代码地图](docs/代码地图.md)。
