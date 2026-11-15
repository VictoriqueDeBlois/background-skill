# Windows Codex App: official queue

Use this route **only inside the original native Windows Codex App chat**. It uses the App package's official `codex queue --thread UUID --message TEXT` and a detached same-user Python worker. It does not use tmux, Linux sockets, private App IPC, `thread/resume` or a separate `exec resume` session.

The original App and its original server must stay running. Closing the main window to the tray can leave them running; quitting the App is different. Do not automatically close the user's window as part of normal use. Windows CLI chats and WSL-to-native-App continuation are unsupported. A queued prompt may remain pending if the frontend no longer schedules the chat; never promise it will wake an unloaded or long-idle chat.

## Preflight and launch

Use Python 3.10+ and the absolute installed helper path. Take the exact current UUID from trusted context or `CODEX_THREAD_ID`; do not select a title, latest chat or history file. Run in the original chat's workspace and Codex home, as its Windows user.

```powershell
$helper = 'C:\absolute\skills\background-job-continuation\scripts\bgjob.py'
& python $helper doctor --transport windows-app-queue --cwd 'C:\absolute\workspace'
& python $helper launch --transport windows-app-queue `
  --cwd 'C:\absolute\workspace' `
  --workflow evaluation `
  --job-dir 'C:\absolute\workspace\.background-jobs\run-001' `
  --next-file 'C:\absolute\next-task.txt' `
  --artifact 'C:\absolute\results.json' `
  -- python 'C:\absolute\workspace\evaluate.py'
```

`doctor` is read-only for this transport: it inspects process ownership, exact persisted chat metadata and settings, and official CLI capability. It does not subscribe, load or resume the chat. It must establish the original App/server lineage and same-user process creation identity, workspace, model, approval/reviewer and the **complete permission profile** from local evidence. A saved context is not a live runtime RPC snapshot. Unknown layouts, missing evidence or ambiguous ownership fail closed. Do not edit Codex files or bypass a failed preflight. `--app-pid` only narrows an already verifiable original App; it is not authority to select another App.

The current parser accepts only the known `managed` permission profile with a `restricted` file-system entry list and an explicit network policy. It retains and compares the whole object. Empty profiles and unknown structures are unsupported; do not convert or weaken a profile to make preflight pass.

The Windows tool sandbox may hide the parent process chain and prevent breakaway. On the verified machine, default sandbox preflight failed ownership detection and ordinary **same-user, non-administrator** execution passed. Use the execution tool's normal approval mechanism for that access when necessary, including launch/recovery; do not elevate to another user or weaken the ownership check. This changes how the local helper runs, not the continuation chat's saved approval/permission profile. A standalone terminal still cannot establish the required original App ancestry.

The next-task file must contain only an already authorized next step and a durable current checkpoint. Use one coordinator to aggregate related children and one stable `--workflow` ID for actual replacements, as described in [SKILL.md](../SKILL.md). Do not register every child as a replacement. Command arguments follow `--`; no implicit shell is used. If a shell is needed, invoke it explicitly and avoid secrets in arguments or logs.

The worker requests hidden detached, same-user execution outside the launcher's Windows job. Launch waits for the child's scope/worker-lock acknowledgement and, after releasing it, its final readiness acknowledgement, each with a 15-second parent wait. A successful `Popen` alone is insufficient. Failure to establish that launch is an error; do not silently fall back to a foreground or confined worker. Host reboot, forced termination and App/server lifetime are not controlled by this helper. Its local records and logs may contain sensitive task content; keep the job directory private.

After launch confirms the worker is ready, report the job directory and log paths, then finish the launching App turn. A queued follow-up cannot begin while this turn keeps the chat busy; do not hold it open polling for that follow-up's start or completion. The detached monitor performs those checks independently. The user may leave the App running in the tray.

## Results, delivery and controls

`execution.json` records the single computation attempt. `completion.json` is saved on success or failure before any queue attempt. `job.stdout.log`, `job.stderr.log` and artifact paths remain available even if continuation fails. Artifact existence is not business success.

Before sending, the monitor rechecks the saved process identities, local settings, notification retirement and workflow generation under the shared dispatch locks. It persists a unique dispatch marker and the exact prompt **before** invoking queue once. It cannot lock user input or the App's scheduler; settings can still change after a check. Do not change model or permissions while relying on a pending notification.

Treat these as distinct facts:

| Observation | Permitted claim |
| --- | --- |
| Computation exit code and durable completion | The background computation ended, with that result. |
| Queue CLI exit 0 | Submission returned successfully; turn start/completion remain unverified. |
| Exact full prompt belongs to one new turn in the original rollout | That continuation turn started. |
| The same turn has a normal final completion record | That turn completed; inspect its business outcome separately. |
| Timeout, lost reply or missing evidence | Outcome unknown or unverified; preserve the marker, never resend automatically. |

Queue contents becoming empty, a later unrelated completed turn, an idle chat or UI visibility are insufficient evidence. Read-only rollout observation must associate the exact user prompt, dispatch marker and turn ID. Ambiguous/duplicate matches stop a success claim. Approval waits and client-owned tools can still require user interaction. This worker does not grant approvals or impersonate frontend tools.

When the current chat has handled results, retire the exact notification before ending the turn:

```powershell
& python $helper ack --job-dir 'C:\absolute\job-directory' --reason 'Results handled in the current chat'
& python $helper status --job-dir 'C:\absolute\job-directory'
```

For an explicit notification-only stop, use `cancel-notification` with the same job path and a reason. Neither control kills computation or a running turn. A message already queued cannot be retracted. If handling calls `ack` inside the continuing turn, monitoring ends; it must not claim that turn completed. **Never wait for your own turn to complete.** Shared workflow ownership and notification retirement follow [the lifecycle protocol](protocol.md#result-consumption-and-notification-retirement); Windows uses native file locks instead of flock.

## Recovery and support limits

```powershell
& python $helper status --job-dir 'C:\absolute\job-directory'
& python $helper recover --job-dir 'C:\absolute\job-directory'
```

Recovery never reruns computation and never requeues a known or uncertain attempt. It respects acknowledged, cancelled and superseded notifications. It only resumes eligible monitoring using the saved original identities. If the original App/server exits, changes identity or settings cannot be confirmed, preserve results and report the failure; do not start another server, remove locks or modify Codex databases. A monitor deadline is not proof the queued prompt was rejected: it may appear later. Keep the retirement records and tell a delayed turn to consult current workflow state.

Failed detached setup persists `setup-cancelled.json` and a `setup_cancelled` state. Its short setup lock prevents new computation/queue starts after cancellation is durable; a computation already started may finish and save results. `recover` refuses to revive a setup-cancelled job. Preserve its execution records and diagnose the launch failure before arranging any separately authorized replacement. Do not delete the cancellation file to retry.

Windows writes same-directory temporary records, flushes files and atomically replaces them; unlike Linux it does not claim a directory-fsync guarantee. Loss of power or forced process termination can leave execution or dispatch unverified.

Historical runtime observation used App 26.1111.2228.0 / CLI 0.169.0-alpha.11.1: one loaded chat started and completed through official queue while the original App remained hidden in the tray. The strict close→reopen acceptance report still failed due to observer errors and missing timely reopen evidence. This is a bounded candidate, not a guarantee for unloaded chats, long idle, different versions, App/server restart or reboot. See the repository's `docs/windows-app-validation.md` for the distinction between that observation and validation of this helper.
