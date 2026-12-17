# Windows App queue 验证范围

本页按时间区分历史基线、仓库实验和产品封装。[旧版安装后验收](windows-installed-skill-acceptance.md)单独记录。

## 2.4.1 驻留与深链接兜底

新 Windows 分支默认请求 24 小时卸载延迟，可在预计时长上再加一天。新 Windows 作业默认开启 [深链接兜底](../background-job-continuation/references/windows-app-queue.md#deep-link-fallback)。只读核对 [官方 CLI 回执](https://github.com/openai/codex/blob/rust-v0.178.0-alpha.5/codex-rs/tui/src/session_queue_commands.rs)、[队列序列化](https://github.com/openai/codex/blob/rust-v0.178.0-alpha.5/codex-rs/ext/queue/src/service.rs)和 [消息格式](https://github.com/openai/codex/blob/rust-v0.178.0-alpha.5/codex-rs/protocol/src/turn_input.rs)。无法确认本次消息时不打开。

本版的 [隔离测试](testing.md) 覆盖计时和触发保护。旧版实验曾在手动请求打开后 1.542 秒启动原排队消息，但恢复后权限快照发生变化。下方的 3.5 小时成功样本无需打开链接。两次样本均不能证明新版自动兜底的实机效果或 24 小时稳定性。

## 2026-12-17 同目录分支验收与 2.4.0

**真实 Windows App 长时间验证通过。** App 26.1212.5555.0 和同包 CLI 0.178.0-alpha.5 上，临时将受信任项目的卸载延迟设为 14,400 秒，创建同目录分支，恢复项目后启动任务。App 三小时后取消订阅。三个半小时后分支仍为 `idle`，普通 queue 一次提交，9.672 秒后唯一匹配的模型轮开始。完整设置从分支启动到续接保持一致，正确答案、回执、ack 和同轮完成均已确认。未打开深链接。父子推理档位、可视化输出目录差异及证据见 [实测时间线](windows-idle-continuation.md#同目录分支三个半小时验收)。

真实验证使用仓库 worker 和单次编排脚本，未显式指定首条消息的推理档位。2.4.0 封装项目配置恢复、分支绑定与一次性启动，并新增父子模型和推理档位一致性检查。Windows 原生 Python 3.12.14 的隔离回归为 103 项通过，1 个 Unix 集成模块跳过，含临时项目真实脱离进程的超时回滚。窗口焦点、已卸载会话恢复、App 重启及新版显式传参的实机效果均未验证。

只读复核了实验记录中的直接分支关系、创建时序和配置恢复顺序。新版比较逻辑拒绝实测中父聊天 `xhigh`、分支 `low` 的组合。在内存中仅将分支档位设成与父聊天相同，对照组通过。原始历史和报告保持不变。正式发布包的校验和见 [Release 附件](https://github.com/VictoriqueDeBlois/background-skill/releases/tag/v2.4.0)。

## 2026-12-16 复查新版 Windows App

原生 App **26.1212.4238.0**、同包 CLI **0.178.0-alpha.5** 仍有 `queue --thread … --message …`。本机 `codex queue --help` 还列出 `--resume`，该选项会尝试在本地 daemon 或指定远端恢复，恢复失败仍能返回成功。它不能证明目标是原 App 的 stdio server，本次不使用。CLI 导出的协议中也分别定义了 `thread/queue/add` 和 `thread/queue/start`，因此不能把入队当作模型已启动的证明。

已安装的旧副本拒绝了原 server 新增的 `--plugin-mcp-launch-cwd` 和 `--mcp-launch-cwd`。同包 CLI 的参数诊断确认两者各取三个值。仓库版按此解析重复参数，缺值、未知选项、冲突传输方式仍拒绝。未覆盖用户安装。当前用户运行仓库版只读 `doctor` 通过，精确会话、原 App 与同包 stdio server、模型和完整权限配置匹配，待处理消息为 0。默认工具沙箱无法核验祖先链，也不允许测试进程脱离启动器。普通同用户执行隔离回归 81 项，80 通过，1 个 Linux 模块跳过。

仓库版短间隔实测通过。独立观察器在续接轮结束后写入 `state=passed`、`final=true`。启动轮正常结束后，后台进程生成随机数并以 0 退出，原聊天接到唯一匹配的 `queue` 触发轮，模型计算结果为 472549。完整提示、回执、ack 和同一轮正常完成均已核对。从启动轮结束到续接轮开始为 15.779 秒，从后台任务退出到续接轮开始为 4.708 秒，从记录派发意图到续接轮开始为 4.434 秒。证据见本机忽略目录 `test-runs/windows-queue-20261216-001/report.json`。未采样窗口状态，未验证长期闲置、卸载或重启。

### 为什么切回旧聊天后才执行

用户曾观察到长时间未激活的聊天持续排队，点击后才执行。与本机 CLI 版本对应的公开代码和测试支持一种解释，但缺少该次聊天的实时加载状态，无法断定当时原因。

- [空闲卸载逻辑](https://github.com/openai/codex/blob/rust-v0.178.0-alpha.5/codex-rs/app-server/src/request_processors/thread_lifecycle.rs#L75-L95)会保留正在执行或仍有持有订阅的会话。进入空闲且失去持有订阅后，服务端可延迟卸载。[配置定义](https://github.com/openai/codex/blob/rust-v0.178.0-alpha.5/codex-rs/config/src/config_toml.rs#L361-L367)的 `thread_unload_delay_secs` 默认 60 秒，0 表示立即卸载，按线程加载时取值。不能从最后一次鼠标操作或切换标签的时刻直接推算。此次未在用户配置、项目配置或原 server 启动参数中发现显式覆盖，未读取该会话的实时生效值。
- [队列服务](https://github.com/openai/codex/blob/rust-v0.178.0-alpha.5/codex-rs/ext/queue/src/service.rs#L127-L228)约每 10 秒检查外部变更，按当前已加载的线程筛选，另行检查新加载和恢复的线程。[官方冷恢复测试](https://github.com/openai/codex/blob/rust-v0.178.0-alpha.5/codex-rs/app-server/tests/suite/v2/thread_queue.rs#L561-L642)验证入队后会话仍可为 `NotLoaded`，读取元数据不会加载它，`thread/resume` 后才开始消费并完成。原 App 和 server 仍在运行，单个聊天也可能已被卸载。
- 延长卸载等待会延长内存和 MCP 连接占用，不能唤醒已卸载的聊天。当前 Windows helper 没有能核验归属并恢复原 stdio server 上会话的外部入口。不要盲目添加 [`queue --resume`](https://github.com/openai/codex/blob/rust-v0.178.0-alpha.5/codex-rs/tui/src/session_queue_commands.rs#L146-L187) 或重复派发。消息可能在重新打开聊天后才执行。

另行授权的[十分钟闲置测试](windows-idle-continuation.md)中，首次因配置文件改变未派发，第二次在后台任务退出后 10.823 秒自动启动。[三小时样本](windows-idle-continuation.md#三小时实测与取消订阅时间)在后台任务退出后 2.503 秒启动，距 App 取消订阅仅 3.110 秒。两次均确认了回执和同一轮完成，未触发 90 秒后打开聊天的操作。单凭等待时长不能认定会话已经卸载。

2026-12-17 [三个半小时样本](windows-idle-continuation.md#三个半小时实测与深链接恢复)在入队前与排队期间均确认 `notLoaded`。消息持续排队超过两分钟，打开官方深链接后 1.542 秒启动。模型处理结果并正常结束，但完整权限快照不一致，严格验收未通过。此操作只用于获授权的单次测试，未在 helper 中启用自动打开。

## 2026-11-16 已有运行观察

2026-11-16，在 Windows Codex App **26.1111.2228.0**、同包 CLI **0.169.0-alpha.11.1** 上，官方 `codex queue --thread UUID --message TEXT` 曾在原聊天已加载、原 App/server 持续运行且用户手动关闭到托盘的条件下，自动启动并正常完成一个续接 turn。原 App/server 进程身份、模型、审批/reviewer、工作目录及完整 permission profile 保持。

独立 OS 观察器保存了 709 个连续样本，其中 616 个为窗口隐藏；最大单调时间采样间隔 2.75 秒，小于预定的 3 秒。精确续接开始和完成均落在隐藏样本区间内，完成后仍有约 149 秒隐藏样本。自动关闭窗口的调用失败，实际关闭由用户完成。

**严格的 close→reopen 验收报告仍为失败**：主消费观察器报过期样本及状态不可用，且在期限内未捕获首次重开。不得改写原报告或据此声称托盘 UI 的严格验收已通过。有限事实是“该次隐藏区间内原 App 自动续接并完成”，不是任意场景的可靠性保证。

原始私有证据保留在本机忽略目录 `test-runs/windows-queue-tray-20261116-002/`；详录随本地历史分支 `codex/windows-continuation` 的 `3afdf81` 保存。公开说明不含聊天原文、线程标识或完整日志。历史单次授权已消费，不授权再次入队、重算或重发。

## 2026-11-16 新 helper 的范围

本次新增代码基于上游 v2.2.0，使用官方 queue，而非历史私有 IPC 或独立 `exec resume`。历史实验并未运行这个新 helper，不能充作其完整真实验收。

本轮没有重启 App、加载聊天、调用聊天工具、修改模型或权限，也没有发送新的真实续接消息。

### 本机只读 preflight

2026-11-16，新 helper 2.3.0 的 `doctor --transport windows-app-queue` 在普通同用户、非管理员权限下通过：绑定了原 App 与原 stdio server 的 PID/创建时间/可执行路径/用户身份，可信当前聊天及工作目录匹配，完整 permission profile、模型、审批与 reviewer 可读取并与线程持久状态一致，同包官方 CLI 的 `queue --help` 能力存在。此时本线程无待入队项目。

默认受限工具执行器下的同一检查拒绝，原因是不能证明原 App/server 祖先链；普通同用户执行后通过。实现没有放宽归属门槛。这也是 Windows 后台 breakaway 可能需要普通同用户执行权限的操作前提，不要求管理员或改变聊天权限。

`loaded_runtime_verified=false` 保持：只读文件证据不能提供实时 loaded/idle 状态。这次 doctor 不代表队列发送、后台调度或新 helper 端到端通过。私有原始输出在忽略的 `.local/windows-app-queue-doctor.json`，不进入发布包。

### 打包与静态检查

- 官方 skill-creator 的 `quick_validate.py`：通过；PyYAML 仅装到本机忽略的 `.local/skill-validation-deps/`，未改系统 Python。
- 包构建：2.3.0，8 个白名单文件，包含两平台代码、Windows 引用文档及 MIT 许可证，无私有运行证据。
- 独立导出包测试：两次构建哈希一致；解压到独立含空格路径后运行 helper，并显式导入 Windows 模块，通过。最初在受限执行器的虚拟临时目录因写入/清理权限失败，改普通同用户执行后通过。
- 文档相对链接检查和 Python 编译检查通过；这两项不替代运行验证。

### 最终隔离回归与审查

普通同用户运行 `python -m unittest discover -s tests -v`：**47 个 discovery 项，46 通过，1 个 Linux 模块跳过**（2026-11-16，Python 3.12.14）。其中 Windows 组 45 项，独立导出包 1 项；原 Linux 36 项 tmux/RPC 集成本机未运行，保留在 Linux CI，不借 Windows 结果宣称 Linux 已重验。

覆盖身份/PID 重用、CLI/子聊天拒绝、完整权限/模型/reviewer 漂移、queue 成功返回不等于完成、未知请求不重发、精确 prompt/queue trigger/唯一新 turn、通知消费/取消及发送竞态、workflow 替代、恢复不重算、启动握手及晚到 setup 取消。真实 Windows 原语检查包括同用户进程创建身份、跨进程文件锁，以及启动器已经退出后 detached worker 才继续计算并正常收尾；该 fixture 无 Codex 可执行文件且预先取消通知，不调用真实 queue。

初轮发现 SQLite 只读连接未关闭导致 Windows 临时文件锁定，已改为显式关闭。独立审查发现并修复启动/恢复握手、setup 取消传播和空权限配置问题；后续定向审查又发现最终 release 落盘期间子进程退出仍可能误报成功，由主 agent 接管增加最终 readiness ack，并补真实线程晚到取消反例。最终定向复核无残余阻断。审查为静态代码/契约复核，没有运行真实 App 测试。

全部新测试均未向真实聊天入队或调用模型。新增 helper 的真实 queue、托盘 close→reopen 和长期运行验收依然未执行；历史严格失败报告保持不变。

未验证或不保证：未加载/归档聊天、长期空闲、其他 Windows App 版本、Windows CLI/WSL 的原生 App 续接、App/server 退出或重启、系统重启、客户端专属工具或审批无人值守完成。原 App/server 保持运行是必要条件；退出主窗口到托盘不等于退出 App。
