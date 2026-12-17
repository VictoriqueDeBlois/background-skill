# 已安装 Windows skill 验收

本页记录本机旧版 2.3.0 的历史安装和验收。2026-12-17 的 [真实分支实验](windows-idle-continuation.md#同目录分支三个半小时验收)使用仓库副本，之后本机升级到 2.4.0。旧测试仪器绑定 2.3.0，不能用于证明新版已安装或通过实机验收。当前安装方式见 [README](../README.md)。

2026-11-16，将本地提交 `2e0b35b` 的 `background-job-continuation` 2.3.0 安装到当前用户 Codex skills 目录，8 个维护文件逐一核对 SHA256 一致；原先没有同名安装，无需覆盖或备份。安装后的只读 `doctor` 在普通同用户、非管理员执行下通过，原 App/server 和完整权限配置可核验。

Computer Use 未列出可操作原窗口，未进行输入或重新启动 App。原生只读探测先看到隐藏，随后看到可见；测试按启动时实际状态采样，不能沿用旧观测。本次只验“独立样本证明的隐藏区间”，门槛为连续至少 180 秒，接着验证单次计算、已安装 helper 的官方 queue、精确新 turn、结果回执/ack，以及该 turn 正常完成。需要用户手动关闭主窗口后才开始隐藏计时。**不验证重开的 UI 动作**，不重跑历史测试。

首次安装验收 `test-runs/windows-installed-skill-20261116-001/` 已失败关闭：采样器写入 `os-status.json` 时发生 Windows `os.replace` WinError 5，独立观察器随后因采样过期取消验收。安装 helper 尚未 launch，没有计算或 queue 派发，不能据此判断后台续接是否可用。该次 marker、期限和失败证据保留，不重启或延长该次测试。

验收仪器已针对 Windows 读取句柄短暂阻止替换的情况，对 WinError 5/32/33 增加最多 0.5 秒重试；持续失败仍报错，1.5 秒新鲜度和 3 秒连续性门槛不变。此修复只修改测试仪器，不改变已安装的 2.3.0。修复后重新验收使用独立目录 `test-runs/windows-installed-skill-20261116-002/` 和新 marker/期限；是否通过仍以该目录最终报告为准。

2026-12-16 复核 002 的 `cancel.json`、`job/completion.json` 与 `report.json`。后台进程已启动，等待窗口连续隐藏 180 秒的门槛在期限内未满足，计算退出码为 1，通知已取消，`delivery_at_retirement=not_attempted`。这次未发送 queue，无法据此判断模型是否会自动续接。该目录的 `public-record.md` 末尾误指向 001，核对时以 002 目录内的原始记录为准。两次旧测试均已结束。

本轮回复不能等待自己 completed；观察器只读原聊天，在看到精确 turn 的正常完成后记录成功，截止时间或任一门槛未满足则记录失败，并退休本 job 未发出的通知。`report.json` 和 `result.md` 均先保存，再独占导出 `public-record.md`，便于后续人工复查和归档。后台进程不修改项目文档、不运行 Git、不推送，也不发送后续消息或重发。
