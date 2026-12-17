# Windows App 官方 queue 支持

目标：从 GitHub `origin/publish` 的 v2.2.0（`282c6f4`）添加 Windows Codex App 专用路线，保留 Linux 主线及通知生命周期。历史 Windows 调查保存在 `codex/windows-continuation`，不合并整段实验历史。

## 方案与完成标准

- Windows 显式选择 `windows-app-queue`；只核验并使用当前原 App/server、同用户、同包官方 CLI、精确聊天和工作目录。
- 结果先持久化；官方 queue 单次发送前记录 durable intent；失败或结果未知都不自动补发。只读观察精确提示、唯一 turn 及最终状态。
- 复用 v2.2.0 的 `ack`、`cancel-notification`、workflow generation 和恢复边界；恢复不重算、不复活退休通知。
- Windows 进程在同用户后台运行，不切换 server、不恢复/加载聊天、不私有派发、不改权限或模型。无法证明安全条件时拒绝派发。
- 隔离测试覆盖关键失败路径；本机只读 doctor 验证实际入口。不重跑旧托盘实验，也不在本轮注入真实续接消息。
- 更新 skill、打包清单、CI 和范围文档，独立审查，整理本地提交；不 push、不发布。

## 2026-12-17 更新

[真实 Windows App 3.5 小时分支流程](../windows-idle-continuation.md#同目录分支三个半小时验收)已通过。2.4.0 的默认入口见 [分支与 queue](../../background-job-continuation/references/windows-app-queue.md)。下文保留首次引入直接 queue 时的验收范围。

## 初版状态

实现与本轮验证完成：Windows queue 模块、公共平台原语、技能入口、打包、Windows CI 及文档已接入；45 项 Windows 隔离测试和 1 项独立导出包测试通过，Linux 模块在本机跳过。普通同用户只读 doctor 通过；独立审查的启动握手、setup 取消和配置门槛问题已修复，最终定向复核无阻断。代码与文档整理为本地提交，不 push、不发布、不覆盖已安装 skill。

本轮未做真实 queue 端到端、新托盘 UI 或长期运行验收，也未在本机重测 Linux。历史观察与新 helper 的验证明确分开，见 [Windows 验证范围](../windows-app-validation.md)。这些未覆盖项是后续独立授权测试的范围，不是待自动恢复的实验。
