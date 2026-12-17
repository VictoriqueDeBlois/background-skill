# Windows Codex App fork and official queue

Use the native Windows App and its original running server. By default a new background job runs and continues in **one new same-directory App fork** with the source history. The original chat stays available. The two chats share files, so avoid competing edits. A detached same-user worker sends the result once with the App package's official queue. Never use private IPC, a second server or a separate `exec resume` session to take over a chat.

**New Windows jobs can open the target chat once by default.** Explain the [deep link fallback](#deep-link-fallback) before launch. It may switch the selected chat or bring the App to the foreground. For a no-navigation request pass `--no-deep-link` to `bgjob.py launch` before the command separator, including in the launch instructions sent to a fork.

The original App and its original server must stay running. Closing the main window to the tray can leave them running; quitting the App is different. Do not automatically close the user's window as part of normal use. Windows CLI chats and WSL-to-native-App continuation are unsupported. A queued prompt may remain pending if the frontend no longer schedules the chat; never promise it will wake an unloaded or long-idle chat.

## Default for a new job

Run in the trusted project root with an absolute native Python 3.11+ executable, the same Codex home and the bundled scripts. Check that the user requested this fork workflow including one launch message to the fork. The App messaging tool requires explicit user authorization. If missing, resolve it before changing the project. A task arriving with a ticket is already inside this workflow. Continue at step 4. Never create a second fork for that job.

1. Prepare the job command, new job directory, authorized next-task file and artifact paths first. Check the App offers `fork_thread` and `send_message_to_thread`. In the parent run the following commands from the project root. If the duration is unknown, omit `--estimated-secs` for a 24-hour delay. Otherwise pass the estimated seconds and the helper adds 86,400 seconds. The example requests 27.5 hours for a 3.5-hour job. Use `--delay-secs N` alone for an explicit delay. The timer depends on both idle state and loss of the last retaining subscription. It does not limit computation or renew automatically. Longer delays retain memory and MCP connections.

```powershell
$py = 'C:\absolute\python.exe'
$helper = 'C:\absolute\background-job-continuation\scripts\bgjob.py'
$fork = Join-Path (Split-Path -Parent $helper) 'windows_fork.py'
$prep = & $py -B $fork prepare --estimated-secs 12600 | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or $prep.phase -ne 'prepared') { throw 'Preparation failed' }
```

2. `prepare` performs the same read-only owner preflight as `doctor`, checks explicit project trust, then temporarily sets only the top-level `thread_unload_delay_secs` in `.codex/config.toml`. The change can affect **other chats loaded during this short interval**. A larger existing project value is kept. Do not edit trust, global config, models or permissions to pass preflight. Use the App's official `fork_thread` with `environment.type = "same-directory"` from this parent. Verify its returned source, new target and folder. Bind only the exact target ID from that response. Never use a title or the most recent chat.

```powershell
& $py -B $fork bind --ticket $prep.ticket --fork-thread $targetId
if ($LASTEXITCODE -ne 0) { throw 'Binding failed' }
```

3. Send the authorized launch request **once** to that target with `send_message_to_thread`. Set its four arguments as follows. The App's `fork_thread` only creates the fork. Model selection and reasoning effort belong on this first message.

| Argument | Value |
| --- | --- |
| `threadId` | The exact target returned by the fork operation and bound above |
| `model` | `$prep.launch.model`, copied verbatim from the parent's active turn |
| `thinking` | `$prep.launch.thinking`, the parent's reasoning effort, including an explicit `none` |
| `prompt` | Authorized task, actual ticket, absolute paths, command, expected artifacts and instructions to start at step 4 and end the launch turn when ready |

If either setting is unavailable or unsupported, stop and restore the pending preparation. Never omit it, guess a default, change permissions, or send a second launch on an uncertain outcome. Do not run the job in the parent. Check the fork's response, ticket status and local job files. Require both `fork.model_and_effort_verified` and `worker_ready_verified` before reporting readiness. Report the fork and log locations.

4. In the fork, run the exact authorized launch from the same directory with the same Python and helper. Pass literal values received in the launch request. Shell variables from the parent are not shared.

```powershell
& $py -B $helper launch --transport windows-app-queue --fork-ticket $ticket `
  --cwd (Get-Location).Path --job-dir $newJobDir --next-file $nextTask `
  --artifact $result -- $py $program
```

The fork verifies its active turn, direct parent, creation time, process identities, settings and queue. If the model or reasoning effort differs from the parent, it attempts to restore the original config and stops before starting the worker. When comparing permissions across the two chats, the helper accounts for duplicate rules and the new fork's own App visualizations output directory. After restoring the project file it preflights again, then starts the worker. Subsequent checks require the complete, unmodified fork settings and the restored project file. The unload delay is requested at load time. The helper cannot inspect the live timer or guarantee an unloaded chat will wake.

### Setup failure, cancellation and expiry

From the original parent and project, inspect `& $py -B $fork status`. If the current preparation succeeded but creation or launch fails or is cancelled before consumption, immediately run `& $py -B $fork restore --ticket $prep.ticket` and verify `original_config` in status. This invalidates the pending ticket. Never restore a different preparation. For an uncertain launch inspect the job too. Never retry a consumed ticket or dispatch. After worker launch use the normal job controls below. Workflow replacement is scoped to a single chat. For a replacement in a different fork retire the exact previous job first if authorized.

Only one preparation per project and Codex home can be pending. The same-user cleanup process attempts rollback at ten minutes, then exits. It never launches jobs or sends messages. Check status after interruption or reboot. The journal in `CODEX_HOME/background-job-continuation/forks` stores fingerprints and a reversible numeric edit. Malformed or ambiguous TOML, links, conflicting edits, or a replaced file stop automatic mutation. Preserve outside edits and report any remaining temporary value. Avoid simultaneous edits during setup. No configuration or file lock can serialize arbitrary editors.

## Direct queue in the original chat

Use this route if the user explicitly wants to stay in the original chat. It needs native Python 3.10+ and has no extra retention. If a fork cannot be prepared, explain the limitation before changing routes. Take the exact current UUID from trusted context or `CODEX_THREAD_ID`. Run in the original chat's workspace and Codex home, as its Windows user.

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

## Deep link fallback

For new Windows fork and direct queue jobs, the helper checks the CLI receipt for the exact thread and item IDs. It compares the queued text with the full original prompt and requires that this be the only pending item in that chat. After **120 seconds of continuous matching samples** with no active or newer recorded turn, it can ask Windows to open `codex://threads/<thread-id>` once. Missing or changed evidence, a gap over 30 seconds or a fresh monitor resets the interval. A short observation timeout may expire first. Unsupported receipts or queue schemas do not authorize opening.

The monitor rechecks the original process identities, settings, history, queue and notification controls. It persists a one-shot record before navigation. Acknowledgement, cancellation or workflow replacement before the action prevents it. Never retry the link, even if opening failed, and never resubmit a stalled message. The App and user input cannot be locked by this helper. An open request can change focus and cold loading may change permissions. A settings mismatch still stops verification.

`status` reports `deep_link_fallback` and the separate `deep_link` record. A null record means no attempt was recorded. `open_requested` means Windows accepted the request, `open_failed` means the shell raised an error, `suppressed` means the last check prevented navigation and `outcome_unknown` preserves an unresolved attempt. None proves the model started. Keep `deep-link.json` with the job. Older manifests without the option remain disabled, including during `recover`.

## Results, delivery and controls

`execution.json` records the single computation attempt. `completion.json` is saved on success or failure before any queue attempt. `job.stdout.log`, `job.stderr.log` and artifact paths remain available even if continuation fails. Artifact existence is not business success.

Before sending, the monitor rechecks the saved process identities, local settings, notification retirement and workflow generation under the shared dispatch locks. It persists a unique dispatch marker and the exact prompt **before** invoking queue once. It cannot lock user input or the App's scheduler; settings can still change after a check. Do not change model or permissions while relying on a pending notification.

Treat these as distinct facts:

| Observation | Permitted claim |
| --- | --- |
| Computation exit code and durable completion | The background computation ended, with that result. |
| Queue CLI exit 0 | Submission returned successfully; turn start/completion remain unverified. |
| Exact full prompt belongs to one new queue-triggered turn in the launch chat's rollout and settings match | That continuation turn started. |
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

On Windows App 26.1212.5555.0 with CLI 0.178.0-alpha.5, a same-directory fork loaded under a temporary 14,400-second project delay was idle and loaded after 3.5 hours. One ordinary queue submission started the verified continuation 9.672 seconds after dispatch intent. The same turn completed and acknowledged the result without a deep link. That experiment used a dedicated setup script and omitted explicit model and thinking arguments. The fork kept its settings through continuation but used lower effort than its parent. Version 2.4.0 rejects this mismatch in isolated tests. The explicit settings path, window focus, reboot and waking an unloaded chat still need live validation. See the repository's `docs/windows-app-validation.md`.
