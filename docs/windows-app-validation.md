# Windows App queue 验证范围

本页记录 2.3.0 开发阶段及其历史基线。随后安装版本的真实运行验收单独维护于 [安装后验收](windows-installed-skill-acceptance.md)，不改写以下阶段性事实或旧报告。

## 已有运行观察

2026-11-16，在 Windows Codex App **26.1111.2228.0**、同包 CLI **0.169.0-alpha.11.1** 上，官方 `codex queue --thread UUID --message TEXT` 曾在原聊天已加载、原 App/server 持续运行且用户手动关闭到托盘的条件下，自动启动并正常完成一个续接 turn。原 App/server 进程身份、模型、审批/reviewer、工作目录及完整 permission profile 保持。

独立 OS 观察器保存了 709 个连续样本，其中 616 个为窗口隐藏；最大单调时间采样间隔 2.75 秒，小于预定的 3 秒。精确续接开始和完成均落在隐藏样本区间内，完成后仍有约 149 秒隐藏样本。自动关闭窗口的调用失败，实际关闭由用户完成。

**严格的 close→reopen 验收报告仍为失败**：主消费观察器报过期样本及状态不可用，且在期限内未捕获首次重开。不得改写原报告或据此声称托盘 UI 的严格验收已通过。有限事实是“该次隐藏区间内原 App 自动续接并完成”，不是任意场景的可靠性保证。

原始私有证据保留在本机忽略目录 `test-runs/windows-queue-tray-20261116-002/`；详录随本地历史分支 `codex/windows-continuation` 的 `3afdf81` 保存。公开说明不含聊天原文、线程标识或完整日志。历史单次授权已消费，不授权再次入队、重算或重发。

## 新 helper 的范围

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
