# background-job-continuation

保存后台任务结果后，自动调用模型处理结果并继续工作。**Windows Codex App 默认在同目录分支中续接，Linux 和 macOS 通过 tmux 续接原聊天。** [下载 v2.4.1](https://github.com/VictoriqueDeBlois/background-skill/releases/tag/v2.4.1) · [版本说明](docs/releases/v2.4.1.md) · [MIT 许可证](LICENSE)

Windows 分支继承原聊天的历史，与原聊天共用文件。可继续使用原聊天，请避免两边同时改同一文件。Linux 和 macOS 的监控器与任务一起留在主机上，保持原 app-server 的订阅。两条路线都先保存退出码和日志，再向启动作业的聊天发送已授权的后续任务。

## 环境要求

### Windows Codex App

- 原生 Windows、Python 3.11+、已受信任的项目根目录、提供分支与发送消息工具且支持官方 `queue` 的 Codex App。保持电脑清醒、原 App 和原 server 运行。
- 获授权后，技能临时设置项目的 `thread_unload_delay_secs`，通过 App 创建同目录分支。第一条启动消息显式指定父聊天的模型和推理档位。分支核对设置、归属、权限和一次性凭据，恢复项目原配置后才启动后台任务。计算结束后只提交一次普通 `queue`，等待期间无需定时调用模型。
- **分支默认延迟卸载 24 小时。** 已知时长时传入 `prepare --estimated-secs N`，在预计时长上增加 24 小时。也可单独用 `--delay-secs N` 明确指定。已有更长的项目设置会保留。计时取决于服务端空闲和订阅状态，不限制后台计算时长。延长驻留会占用内存和 MCP 连接，准备期间加载的其他聊天也可能受影响。启动失败时核对配置，清理进程会在十分钟后尝试恢复。
- **新 Windows 作业默认开启深链接兜底。** 确认本次消息独自积压至少 120 秒且未开始处理时，尝试打开目标聊天一次。可能切换聊天或使窗口置前。要求全程不切换窗口时，在 `launch` 的 `--` 前加 `--no-deep-link`。旧作业不会因升级启用。详见 [触发条件及状态](background-job-continuation/references/windows-app-queue.md#deep-link-fallback)。
- 当前只接受已知的 `managed` 权限配置及 `restricted` 文件系统结构；未知或不完整配置拒绝派发。
- 明确要求留在原聊天时可用直接 queue（Python 3.10+），不延长驻留。已卸载的聊天可能一直排队。两种方式均不保证重启后恢复，不支持 Windows CLI 或 WSL 到原生 App。
- 真实 App [三个半小时分支实验](docs/windows-idle-continuation.md#同目录分支三个半小时验收)通过，派发意图到模型启动 9.672 秒。实验采用仓库 worker 和专用编排脚本。2.4.0 将这套流程封装进技能，封装另做隔离验证。[旧安装验收](docs/windows-installed-skill-acceptance.md)另列。

命令、状态解释和恢复见 [Windows App 操作](background-job-continuation/references/windows-app-queue.md)，实验证据与严格验收限制见 [Windows 验证范围](docs/windows-app-validation.md)。入队成功或 CLI exit 0 都不代表 turn 已开始或完成。

### Linux 和 macOS

- Python 3.10+、tmux。可显式使用 `--transport tmux`，原默认参数 `linux` 继续兼容。
- Codex CLI 支持 `app-server proxy`，原聊天运行在可访问的共享 app-server 上。
- 使用执行主机上的同一用户、Codex home 和工作目录。

Linux 历史实测环境为 Codex CLI / app-server 0.159.3、tmux 3.4、Python 3.12.3。macOS 复用同一实现，尚未实机验收。先用 `doctor` 核实共享控制 socket 和会话归属。只有私有 stdio 的桌面会话不适用。

## 安装 skill

下载 Release 中的 `background-job-continuation-2.4.1.zip`，对照 `SHA256SUMS` 核验后，将解压出的 `background-job-continuation` 目录放到 `$CODEX_HOME/skills`（默认 `~/.codex/skills`）。升级前备份已有同名目录。也可从源码安装，在仓库根目录执行以下命令。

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

Windows 可这样提出请求：

> 用 $background-job-continuation 在后台运行这个任务，预计 3.5 小时。允许临时调整项目驻留时间、创建同目录聊天分支并给它发一次启动消息。完成后在分支里检查结果并继续。

若父聊天的模型或推理档位无法确定、App 无法传递参数，或分支实际设置不同，技能会停止启动。准备后遇到异常，请按 [恢复说明](background-job-continuation/references/windows-app-queue.md#setup-failure-cancellation-and-expiry) 核对项目配置。安装后可用 Python 运行 `scripts/bgjob.py --version` 核对版本。

## Linux 和 macOS 直接使用 helper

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

## tmux 工作机制与共同边界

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

打包输出为 `dist/background-job-continuation-2.4.1.zip`，包含三平台所需的脚本、操作文档和 MIT 许可证。ZIP 不提交到源码仓库。

2.1.0 的 19 项隔离测试、真实服务器的断开与卸载测试、物理 SSH 断线测试均已通过。物理测试中，任务和续接均在用户报告的断线区间内完成。2.1.1 的 22 项隔离测试通过；已安装 helper 的真实前端断开与线程卸载测试也确认续接完成后 tmux 会话自行退出。测试覆盖默认关闭 tmux、调试保留窗口、续接与审批期间保持监控、超时后的恢复，以及不影响其他会话。公开摘要见 [test-report.json](test-report.json)，其中 `tmux_cleanup_validation` 记录本次修复的验证；原始日志、会话标识和本机安装记录仅保留在本地。

2.2.0 增加通知生命周期控制及工作流替代，复盘见 [通知积压问题审查](docs/notification-lifecycle-review.zh.md)。新控制使用隔离 fake RPC/tmux 测试验证，未在真实用户会话注入通知或重新执行历史构建；历史真实断线结果不能当作本版新功能的真实服务器验收。

复现测试见 [docs/testing.md](docs/testing.md)，首次发布步骤见 [docs/publishing.md](docs/publishing.md)。

项目资料入口：[知识索引](docs/知识索引.md)、[项目摘要](docs/项目摘要.md)、[代码地图](docs/代码地图.md)。
