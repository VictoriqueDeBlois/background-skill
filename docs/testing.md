# 测试与结果解释

## 隔离测试

Windows 使用原生 Python 3.11+ 运行相同的 discovery 命令。使用普通同用户权限，受限沙箱可能不允许创建硬链接或脱离进程。`test_bgjob.py` 的 tmux/fake-RPC 集成组在 Windows 跳过。GitHub Actions 配置了 Linux、macOS 和 Windows 作业，均不调用真实模型。配置了 CI 不代表已在目标平台运行通过。

Windows 测试会分别用普通进程和仅加 `CREATE_BREAKAWAY_FROM_JOB` 的进程运行同一个空程序。若后者被系统拒绝（WinError 5），还必须验证真实启动路径安全取消、没有计算和派发、项目文件保持原样，随后把两项无法验证的独立进程存活测试标为跳过。普通同用户环境仍验证启动器退出后的计算和实际超时恢复。生产代码始终要求成功脱离。

Linux 和 macOS 上安装 Python 3.10+ 和 tmux。完整的分支配置解析测试需要 Python 3.11+。从仓库根目录运行：

```bash
python3 -m unittest discover -s tests -v
```

tmux 组使用临时目录、专用 tmux socket 和 fake app-server proxy，不访问真实模型或用户聊天。覆盖失败计算、部分结果、审批等待、线程卸载重载、配置变化、writer 冲突、丢失回复、精确 turn 匹配、并发恢复和不重复运行，以及完成后默认关闭 tmux、`--keep-tmux` 调试保留、全局 tmux 配置隔离和超时后的旧任务恢复。审批和续接仍在等待且通知未退休时，worker 窗口必须保持运行。

2.2.0 的新增场景包括结果已消费后不补发，计算中只取消通知，取消与发送并发，发送丢失回复，同一工作流多次替代及其发送竞态，独立业务通知，退休后 recover 不复活，失败结果消费，以及对旧运行中 worker 拒绝虚假的取消声明。测试以 fake RPC 请求数、marker/turn ID、实际子进程存活、结果/日志与 worker 锁状态验证行为，不向真实用户聊天注入旧消息。

Windows queue 组使用临时本地证据和模拟进程/queue 边界，检查原身份与设置漂移、计算/派发单次约束、精确提示与 turn 完成关联、未知结果不重发、取消/消费和 workflow 替代、恢复不重算。导出包检查解压到独立临时目录再运行 helper，核对依赖完整和可复现哈希。具体通过数和本机只读检查见 [Windows 验证记录](windows-app-validation.md)。

`test_windows_fork.py` 在临时项目和临时 Codex home 中验证配置原字节恢复、原文件不存在、并发写入保护、非信任项目和链接拒绝、分支来源和创建时间、一次性票据、恢复后二次核验、原聊天直发入口及平台分派。测试还核对首条消息的 `model` 和 `thinking` 参数。父聊天档位未知时不改项目，分支从 `xhigh` 降为 `low` 时恢复配置并阻止启动。Windows 上另启动真实的独立清理进程，在缩短的测试期限后确认原配置恢复。没有创建真实聊天或发送消息。

隔离测试不证明实际 App 后台调度、托盘 UI 或进程长期存活。另行授权的 [3.5 小时分支实验](windows-idle-continuation.md#同目录分支三个半小时验收)覆盖原 App 和仓库 worker。历史隐藏窗口观察与严格失败报告分开记录，不修改旧阈值或报告。

### Windows v2.4.1 长任务与积压保护

`test_windows_fork.py` 通过命令行解析验证默认 86,400 秒、预计时长加一天、显式覆盖和保留更大项目值。`test_windows_app_queue.py` 使用临时 SQLite、模拟单调时钟及替代系统打开动作的测试对象，核对消息正文与编号、连续积压、采样中断、派发前后的轮次变化、超时、取消、恢复、打开失败和落盘时消息被消费的竞态。测试不会向真实会话派发，也不会操作窗口。

## 已安装 Windows 2.3.0 helper 的历史单次验收

操作与证据入口见 [安装后验收](windows-installed-skill-acceptance.md)。`tests/windows_installed_smoke.py` 只负责 prepare、独立 OS 采样、无害单次计算与原聊天的只读观察，不发送 queue。正式派发必须由实际安装路径的 `bgjob.py launch --transport windows-app-queue` 完成一次。观察器核对 prepare 的配置基线、完整 180 秒隐藏采样、唯一精确 queue turn、turn 内回执及 ack，最终 completed 必须在该 turn 结束后独立观察。

2026-11-16 安装准备阶段：完整 discovery 76 项，75 通过、1 个 Linux 模块跳过；新增仪器 24 项、摘要导出 5 项均通过。独立审查发现的通知取消、设置漂移和回执归属缺口已补齐，定向复核无阻断。这些是仪器回归结果，不是尚未执行的真实 queue 验收结果。

安装验收 001 在 launch 前因 Windows 文件替换冲突停止。仪器增加仅针对 WinError 5/32/33 的有限重试，新增短暂冲突成功、持续冲突失败并保留旧记录、其他权限错误不重试三个反例；完整 discovery 79 项，78 通过、1 个 Linux 模块跳过。默认 sandbox 的重定向临时目录曾拒绝访问；上述通过结果使用工作区内专用临时目录、普通同用户执行，不包含真实 queue。

真实 run 的唯一目录、marker、过期时间由新 prepare 创建；过去的运行命令不授权再次启动。实际窗口可能在准备期间改变，以启动后的独立采样为准。后台 finalizer 仅在本次忽略目录独占生成 `public-record.md`，不修改 Git 或项目文件。取消/失败会退休本 job 未发出的通知，已入队或结果未知的消息不能撤回。

## 真实服务器测试

需要已登录的 Codex 和运行中的共享 app-server。下面的测试创建临时持久线程，运行无害任务，主动断开测试前端并卸载线程；核验续接后只删除该临时线程。输出目录必须尚不存在。

```bash
python3 tests/live_smoke.py \
  --script background-job-continuation/scripts/bgjob.py \
  --output test-runs/native-smoke-001 \
  --disconnect-client --force-unload
```

验证 workspace 权限和自动审批审查配置时追加 `--workspace-profile`。它将临时线程的 runtime workspace roots 指向测试输出目录。

这是协议层前端断开测试，不等同于实际断开 SSH。该测试专门观察精确 turn 完成事件，未让测试续接执行 ack；若测试消费退休，应分别检查 notification 与 continuation，不能要求退休后仍持续观察 turn 完成。测试结果写入 `smoke-result.json`；检查 `passed`、`test_thread_deleted`、退出码、精确续接 turn、最终响应、`lease.reload_count` 和 `tmux_session_closed`。最后一项必须在测试清理临时 tmux server 之前验证，确认会话由 worker 退出自行关闭。

## 物理 SSH 断线测试

在当前 Codex 聊天中授权执行一次无害的 180 秒任务，让已安装 skill 将下面的程序放入 tmux，并准备结果核验作为后续任务：

```bash
python3 tests/ssh_disconnect_job.py --output /absolute/test-directory --seconds 180
```

输出目录应预先建立。后续任务需要读取 `completion.json`、stdout/stderr、`result.json` 和 `heartbeats.jsonl`，核验退出码 0、`BGJOB_SSH_TIMED_JOB_OK` 标记、约 180 秒心跳与 `settings_verified=true`，并记录核验实际执行时间。

1. 先确认 `lease.json` 中的订阅与配置核验成功，任务已开始产生心跳。
2. 记录实际断开时间，断开 SSH，保持至少 5 分钟后重连。
3. 记录重连时间，检查任务结束、续接派发、核验执行和监控器确认完成的时间是否都落在断线区间内。

续接 turn 应正常结束，让外部监控器随后记录其最终状态；不要在续接 turn 内等待自身完成。没有实际断开、重连时间时，只报告已观察到的任务和派发结果，不宣布物理断线测试通过。

完整日志可能包含提示词、会话标识和本机路径，保留在 Git 忽略的 `test-runs/` 中。公开测试摘要记录在 [test-report.json](../test-report.json)。
