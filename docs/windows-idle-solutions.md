# Windows 后台续接的窗口与权限问题

**当前行为**见 [v2.4.1 版本说明](releases/v2.4.1.md)。分支默认延迟卸载 24 小时，已知时长可再加 24 小时。新 Windows 作业默认对持续积压的精确消息尝试一次官方深链接，可用 `--no-deep-link` 关闭。下文保留早期实验的 4 小时参数和权限研究。

2026-12-17，同目录分支在 [3.5 小时实测](windows-idle-continuation.md#同目录分支三个半小时验收)中保持加载并自动续接。2.4.0 默认在受信任项目临时延长卸载等待时间，加载新分支后还原项目配置，作业结束时发一次普通 queue。已卸载的聊天仍可能积压。操作与恢复见 [Windows 分支说明](../background-job-continuation/references/windows-app-queue.md)。

## 让会话保持加载

在 [3.5 小时样本](windows-idle-continuation.md#三个半小时实测与深链接恢复) 中，App 在三小时左右取消订阅。入队时原 server 已返回 `notLoaded`。打开深链接前，同一条消息至少积压 124.831 秒。打开后 1.542 秒启动。这次没有记录前台窗口和选中聊天，无法确定当时有没有抢焦点。

[服务端计时逻辑](https://github.com/openai/codex/blob/rust-v0.178.0-alpha.5/codex-rs/app-server/src/request_processors/thread_lifecycle.rs#L75-L95)和 [配置定义](https://github.com/openai/codex/blob/rust-v0.178.0-alpha.5/codex-rs/config/src/config_toml.rs#L361-L367)说明，非活动会话在失去保留它的订阅之后，服务端还会等一段时间。起点取进入空闲与订阅状态变化中较晚的那个时刻。默认 60 秒，0 会立即尝试卸载。这个值不改变 App 何时取消订阅。

实测在加载分支前，将下面这项放在受信任项目的 `.codex/config.toml` 顶层，位于所有 TOML 表之前。使用技能时由准备步骤处理，已有更大的值会保留。

```toml
thread_unload_delay_secs = 14400
```

四小时覆盖 3.5 小时和半小时余量，即使 App 很早取消订阅也有余地。若仍在第三小时取消订阅，服务端可能到约第七小时才卸载。只针对上次观测到的取消订阅时刻，额外 3,600 秒就有约半小时余量，代价是依赖 App 的三小时行为。该行为随版本或使用方式可能变化。

- 项目设置作用于受它影响的各个新加载会话。会延长内存、MCP 连接等资源的占用。还原项目设置后，已加载会话仍可能沿用原计时。避免为所有项目设置很大的值。
- [队列服务](https://github.com/openai/codex/blob/rust-v0.178.0-alpha.5/codex-rs/ext/queue/src/service.rs#L127-L228)会发现已加载会话的队列变化。延长等待不能解决已卸载、App 退出、机器休眠、会话中断或任务超出预计时间等情况。
- [官方深链接](https://learn.chatgpt.com/docs/app/commands#deep-links)只说明打开聊天，没有发现保证后台恢复且不导航的选项。隐藏启动器也不能约束已运行的 App。已入队的消息保留原标记，等待用户打开，或经授权打开一次，均不补发。
- 当前原 App 连接已核验为 `stdio://`。[CLI 的 `queue --resume`](https://github.com/openai/codex/blob/rust-v0.178.0-alpha.5/codex-rs/tui/src/session_queue_commands.rs#L85-L95) 先入队，随后[在本地 daemon 或指定远端尝试恢复](https://github.com/openai/codex/blob/rust-v0.178.0-alpha.5/codex-rs/tui/src/session_queue_commands.rs#L146-L187)。无法据此连接原 App 的私有标准输入输出流，恢复失败仍能返回成功。
- 无法估计时长的作业另有[原聊天定时检查](https://learn.chatgpt.com/docs/automations?surface=app#schedule-a-task-inside-a-chat)可选。每次检查可能消耗模型额度。应从启动时就把它作为唯一通知来源，独立进程只保存结果。尚未验证其对卸载聊天的恢复、窗口焦点和权限继承。

## 新版隔离实验

本机原 App 包为 26.1212.5555.0，同包 CLI 为 0.178.0-alpha.5。旧的 3.5 小时样本来自 26.1212.4238.0。用[手动实验脚本](../tests/windows_idle_probe.py)启动独立的临时 stdio 服务，隔离用户目录、配置和项目。只创建空的临时线程，释放测试客户端自己的订阅，约每 80 毫秒查询一次 `thread/loaded/list`。没有调用模型、操作真实聊天或提交队列消息。

在仓库根目录使用原生 Windows Python 3.10+，确认命令指向要测的 App 包。

```powershell
$exe = (Get-Command codex.exe -CommandType Application).Source
python -B tests/windows_idle_probe.py --codex $exe
```

临时用户层设置为 1 秒，两个临时项目都写入 4 秒。前三个线程加载后，将受信任项目改成 6 秒再加载第四个。下表按开始释放订阅到首次观察到线程从加载列表消失计算，含采样误差。

| 条件 | 预期 | 实测 |
| --- | ---: | ---: |
| 不受信任项目，项目层未生效 | 1 秒 | 1.063 秒 |
| 受信任项目，加载时显式传入线程覆盖值 | 2 秒 | 2.016 秒 |
| 受信任项目，修改前已加载 | 4 秒 | 4.047 秒 |
| 受信任项目，修改后新加载 | 6 秒 | 6.063 秒 |

服务正常退出，持久化聊天历史文件为 0。实验验证项目层、单线程覆盖与加载时机。当前 App 工具没有暴露此单线程参数，独立 worker 不能给已加载的原聊天追加该值。后续真实桌面实验验证了新分支的驻留和队列消费，未直接读取运行中的计时器。

## 冷恢复后的权限如何判定

离线核对原作业和派发前的两段历史前缀摘要，用唯一标记、完整输入、来源为 `queue` 的新轮次及同一轮结束记录定位续接。重放到仓库版 `observe` 仍得到权限不匹配。原报告和通知记录均未改写。

| 比较项 | 原轮次 | 冷恢复后的轮次 |
| --- | ---: | ---: |
| 文件系统规则总数 | 16 | 9 |
| 按完整规则去重 | 11 | 9 |
| 显式额外可写根目录 | 3 | 1 |

删除的 7 条包含 5 条重复项。去重后只少了主聊天、测试聊天各自的可视化输出目录写入规则。工作区写入、受保护的子目录读取规则、反馈目录以及临时目录规则保留，没有新增规则。历史元数据中的工作区根只有项目目录。样本产物与回执都在项目内。**这是可见的写授权减少，不能说完整权限等价**。历史记录不能还原当时所有路径别名和系统实际访问控制。

[冷恢复源码](https://github.com/openai/codex/blob/rust-v0.178.0-alpha.5/codex-rs/app-server/src/request_processors/thread_processor.rs#L4454-L4525)会从请求或历史重建工作区根，并[按覆盖值选择可恢复的权限](https://github.com/openai/codex/blob/rust-v0.178.0-alpha.5/codex-rs/app-server/src/request_processors/thread_processor.rs#L382-L415)。[核心配置代码](https://github.com/openai/codex/blob/rust-v0.178.0-alpha.5/codex-rs/core/src/config/mod.rs#L3895-L3936)限制未命名权限快照的复用，例如含具体路径的可读规则不能直接复用。样本符合这类条件，能解释配置文件字节未变但恢复后规则不同的可能性。缺少该次 App 恢复请求的参数，无法唯一确定哪一层省略了目录。

### 建议的校验方式

1. **发送前维持严格一致。** 保留进程身份、模型、审批、网络、配置与历史前缀校验。`config_sha256` 只覆盖用户级 `config.toml`。2.4.0 分支模式还会检查准备期间的项目配置和恢复后的项目文件摘要。文件检查不能证明所有覆盖来源或实时生效值。
2. **发送后分别记录执行事实和权限结论。** 如果数据库与当前轮次记录暂时不同步，只在既有观察期限内有限重读。只读核对唯一完整提示、原聊天、新轮次、队列触发、结束、回执及确认。权限仍不符就保留失败原因，不能用模型已完成覆盖失败，不能重发。确认消费后由独立观察器记录最终结束。
3. **比较完整规则，保留未知状态。** [官方优先级](https://learn.chatgpt.com/docs/permissions)规定更具体的路径优先，同路径依次为拒绝、写、读。删除父目录写权限下的只读或拒绝规则可能反而开放写权限。可参考[官方语义比较](https://github.com/openai/codex/blob/rust-v0.178.0-alpha.5/codex-rs/protocol/src/permissions.rs#L1559-L1569)及[其原生规则解析](https://github.com/openai/codex/blob/rust-v0.178.0-alpha.5/codex-rs/protocol/src/permissions.rs#L2455-L2465)。不能用规则数量、路径字符串前缀或子集判断安全。
4. **限定可选目录。** 只在事前明确记录了确切的可选写目录、所需输出与受保护路径均不受影响、各权限表示一致、能排除路径重叠与别名时，才考虑把丢失可选写权限单独标记为受限完成。仅有完全重复项变化可单独标记。新增权限、丢失必要权限、未知规则、路径别名不明或模型、审批、网络漂移均需复核。不能自动补回目录权限。

临时离线诊断用 20 个对照检查了重复项、这次真实差异、未声明可选目录、反向新增写入、删除只读或拒绝规则、同名前缀、父子路径重叠、不同权限表示冲突及模型、审批和网络变化等。原作业没有预先声明可选目录，仍应复核。这些检查只用于研究，没有改动生产校验。事后观察不能阻止已入队的模型执行。

## 仍未覆盖的场景

这次未采样前台窗口与 App 内选中的聊天，不能据此承诺完全无打扰。重复实验需另行授权。若验收目标包含窗口行为，需分别采样 Windows 焦点和 App 所选聊天。若验收目标是成品安装，则应从已核对的安装目录运行准备、绑定、启动和恢复，另行记录最终完成。
