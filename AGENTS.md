# background-skill

维护 `background-job-continuation` skill，基于 GitHub `publish` 主线保留 Linux tmux/RPC，并添加 Windows Codex App 官方 queue 路线。

- 知识入口：[索引](docs/知识索引.md)、[摘要](docs/项目摘要.md)、[代码地图](docs/代码地图.md)。Windows 操作见 skill 内 [Windows 说明](background-job-continuation/references/windows-app-queue.md)，证据边界见 [验证记录](docs/windows-app-validation.md)。
- 保留 Linux 行为。Windows CLI、WSL 到原生 App、App/server 重启、服务安装不在本次范围；不使用私有派发、独立 `exec resume`、强制卸载或数据库修改来绕过归属检查。
- 不 push、不发布；保留历史分支和私有证据。旧测试、记录和命令不授权再次入队、重算、重发或恢复历史任务。
- 隔离测试：`python -m unittest discover -s tests -v`；打包：`python scripts/package_skill.py`。Windows 用可运行的原生 Python；Linux tmux 测试在 Windows 跳过，普通 Windows 任务不重测真实 WSL/Linux。
- `.local/`、`test-runs/`、`.background-jobs/`、`dist/` 是忽略目录。不得提交完整聊天日志、凭据或私有配置。不要修改 Codex 安装包、权限、模型、数据库、锁或重启原 App/server。
