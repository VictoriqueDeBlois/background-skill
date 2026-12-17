"""Windows Codex App official queue transport (stdlib; no App RPC).

Persisted history can prove an exact queue-triggered turn. A one-shot Windows
deep link can request navigation but cannot prove live state or turn start.
"""
import ctypes
import contextlib
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time
import uuid

import bgjob as bg
from windows_process import (NativeProcessInspector, ProcessBoundary,
                             app_server_identity, canonical_path, token_sid)

TRANSPORT = "windows-app-queue"
DEEP_LINK_AFTER_SECS = 120
MAX_SAMPLE_GAP_SECS = 30
CONTEXT_KEYS = ("cwd", "model", "approval_policy", "approvals_reviewer",
                "permission_profile", "effort", "summary", "sandbox_policy",
                "file_system_sandbox_policy", "disabled_plugin_ids")
DB_KEYS = "id,rollout_path,cwd,model,model_provider,approval_mode,sandbox_policy,archived,source"


def require_windows():
    if os.name != "nt":
        raise bg.Boundary("windows-app-queue requires native Windows and the original running Codex App; WSL/CLI is unsupported")


def host_scope(codex_home):
    import winreg
    inspector = NativeProcessInspector()
    user = token_sid(inspector.api, inspector.api.GetCurrentProcess())
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography",
                        0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
        host = winreg.QueryValueEx(key, "MachineGuid")[0]
    return hashlib.sha256(f"{host}:{user}:{canonical_path(codex_home)}".encode()).hexdigest()


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode()).hexdigest()


@contextlib.contextmanager
def readonly_db(path):
    # Do not use immutable=1: it would ignore the live WAL and observe stale state.
    db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
    try:
        db.execute("PRAGMA query_only=ON")
        db.row_factory = sqlite3.Row
        yield db
    finally:
        db.close()


def history(raw):
    """Parse complete records only; a partial final write is not evidence."""
    if len(raw) > 128 * 1024 * 1024:
        raise bg.Boundary("Rollout exceeds the bounded 128 MiB observation limit")
    complete = raw[:raw.rfind(b"\n") + 1] if raw else b""
    values = []
    for line in complete.splitlines():
        value = json.loads(line)
        if not isinstance(value, dict) or not isinstance(value.get("payload"), dict):
            raise bg.Boundary("Unsupported rollout record")
        values.append(value)
    return complete, values


def context_settings(context):
    required = ("cwd", "model", "approval_policy", "approvals_reviewer", "permission_profile")
    if (any(key not in context for key in required)
            or any(not isinstance(context.get(key), str) or not context[key].strip() for key in required[:-1])):
        raise bg.ConfigurationMismatch("Complete current turn permission_profile/model/approval/reviewer context is required")
    profile = context["permission_profile"]
    fs = profile.get("file_system") if isinstance(profile, dict) else None
    if (not isinstance(profile, dict) or profile.get("type") != "managed"
            or profile.get("network") not in ("restricted", "enabled")
            or not isinstance(fs, dict) or fs.get("type") != "restricted"
            or not isinstance(fs.get("entries"), list)):
        raise bg.ConfigurationMismatch("Unsupported or incomplete permission_profile schema; managed restricted file-system profile required")
    for entry in fs["entries"]:
        path = entry.get("path") if isinstance(entry, dict) else None
        if (not isinstance(path, dict) or entry.get("access") not in ("read", "write", "deny")
                or path.get("type") not in ("path", "special")
                or (path["type"] == "path" and (not isinstance(path.get("path"), str) or not path["path"]))
                or (path["type"] == "special" and (not isinstance(path.get("value"), dict) or not path["value"].get("kind")))):
            raise bg.ConfigurationMismatch("Unsupported permission_profile entry schema")
    result = {key: context[key] for key in CONTEXT_KEYS if key in context}
    result["cwd"] = canonical_path(context["cwd"])
    if "collaboration_mode" in context:
        result["collaboration_mode_digest"] = digest(context["collaboration_mode"])
    return result


def read_state(codex_home, thread_id, cwd):
    home = Path(codex_home)
    with readonly_db(home / "state_5.sqlite") as db:
        row = db.execute(f"SELECT {DB_KEYS} FROM threads WHERE id=?", (thread_id,)).fetchone()
    if row is None:
        raise bg.Boundary("Exact thread not found in supported state_5.sqlite schema")
    saved = dict(row)
    path = Path(canonical_path(saved["rollout_path"]))
    if not path.is_relative_to(Path(canonical_path(home / "sessions"))):
        raise bg.Boundary("Rollout is outside this Codex home's active sessions directory")
    raw, records = history(path.read_bytes())
    contexts = [v["payload"] for v in records if v.get("type") == "turn_context"]
    meta = [v["payload"] for v in records if v.get("type") == "session_meta"]
    if not contexts or len(meta) != 1 or meta[0].get("id") != thread_id:
        raise bg.Boundary("Exact session metadata/current context unavailable")
    context = contexts[-1]
    settings = context_settings(context)
    if saved["archived"] or canonical_path(saved["cwd"]) != canonical_path(cwd) or settings["cwd"] != canonical_path(cwd):
        raise bg.ConfigurationMismatch("Archived thread or workspace mismatch")
    if saved["source"] != "vscode":
        raise bg.Boundary("Only a current Windows App chat with recognized vscode source metadata is supported")
    profile = json.loads(saved["sandbox_policy"])
    if saved["model"] != settings["model"] or saved["approval_mode"] != settings["approval_policy"] or profile != settings["permission_profile"]:
        raise bg.ConfigurationMismatch("Persisted thread settings and full current turn permission profile differ")
    if not saved["model_provider"] or not settings["model"] or not settings["approvals_reviewer"]:
        raise bg.ConfigurationMismatch("Missing effective model provider or approvals reviewer")
    # Canonicalize only workspace/history paths. Full permission objects compare unchanged.
    saved["cwd"], saved["rollout_path"] = canonical_path(saved["cwd"]), str(path)
    saved["sandbox_policy"] = profile
    config = home / "config.toml"
    config_hash = hashlib.sha256(config.read_bytes()).hexdigest() if config.exists() else None
    starts, terminal = set(), set()
    for value in records:
        payload = value["payload"]
        if value.get("type") == "event_msg":
            if payload.get("type") == "task_started":
                starts.add(payload.get("turn_id"))
            elif payload.get("type") in {"task_complete", "turn_aborted"}:
                terminal.add(payload.get("turn_id"))
    return {"saved": saved, "context": settings, "config_sha256": config_hash,
            "context_turn_id": context.get("turn_id"), "active_recorded_turns": sorted(starts - terminal),
            "rollout_size": len(raw), "rollout_sha256": hashlib.sha256(raw).hexdigest()}, raw, records


def queued(codex_home, thread_id):
    with readonly_db(Path(codex_home) / "queue_1.sqlite") as db:
        # Read only metadata, never other queued prompts.
        return [dict(row) for row in db.execute(
            "SELECT id,created_at_ms,updated_at_ms FROM queued_items WHERE thread_id=? ORDER BY queue_order", (thread_id,))]


def original_owner(app_pid=None, inspector=None):
    """Trusted current tool process must descend from the bound App's server."""
    inspector = inspector or NativeProcessInspector()
    rows = {row["pid"]: row for row in inspector.processes()}
    current, visited = os.getpid(), set()
    while current in rows and current not in visited and len(visited) < 64:
        visited.add(current)
        row = rows[current]
        parent = rows.get(row["parent_pid"])
        if row["name"].lower() == "codex.exe" and parent and parent["name"].lower() == "chatgpt.exe":
            app = inspector.identity(parent["pid"])
            server = app_server_identity(app, inspector)
            if server["pid"] != current or (app_pid is not None and app["pid"] != app_pid):
                raise bg.Boundary("Current tool is not owned by the specified original App/server")
            app_path, server_path = Path(app["executable"]), Path(server["executable"])
            if (app_path.parent != server_path.parent.parent or server_path.parent.name.lower() != "resources"
                    or not app_path.parent.parent.name.lower().startswith("openai.codex_")):
                raise bg.Boundary("Only the installed Windows Codex App and its same-package server are supported")
            if server["transport"] != "stdio://":
                raise bg.Boundary("Only the Windows App's original stdio server is supported")
            return {"app": app, "server": server}
        if row["name"].lower() == "codex.exe":
            raise bg.Boundary("Nested/standalone Codex process is not the original App-server tool owner")
        current = row["parent_pid"]
    raise bg.Boundary("Cannot bind current tool ancestry to one original Windows Codex App/server; standalone CLI/WSL is unsupported")


def owner_unchanged(identity, inspector=None):
    inspector = inspector or NativeProcessInspector()
    try:
        if inspector.identity(identity["app"]["pid"]) != identity["app"]:
            raise bg.ConfigurationMismatch("Original App identity changed")
        if app_server_identity(identity["app"], inspector) != identity["server"]:
            raise bg.ConfigurationMismatch("Original App/server identity changed")
    except (OSError, ProcessBoundary) as exc:
        raise bg.ConfigurationMismatch("Original App/server is unavailable or changed") from exc


def hidden_options(detached=False):
    flags = subprocess.CREATE_NO_WINDOW
    if detached:
        # Failure to break away is a launch failure, never silently downgraded.
        flags |= subprocess.CREATE_BREAKAWAY_FROM_JOB | subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    return {"creationflags": flags, "close_fds": True}


def binding(args):
    require_windows()
    if args.socket or getattr(args, "tmux_socket", None) or getattr(args, "keep_tmux", False):
        raise bg.Boundary("Windows App queue does not accept Linux socket/tmux options")
    thread_id = args.thread or os.environ.get("CODEX_THREAD_ID")
    try:
        if str(uuid.UUID(thread_id)) != thread_id:
            raise ValueError("noncanonical UUID")
    except (ValueError, TypeError, AttributeError) as exc:
        raise bg.Boundary("Exact canonical current thread UUID required") from exc
    if thread_id != os.environ.get("CODEX_THREAD_ID"):
        raise bg.Boundary("Windows queue launch requires the trusted current App CODEX_THREAD_ID")
    cwd = canonical_path(args.cwd)
    if not Path(cwd).is_dir():
        raise bg.Boundary("Workspace does not exist")
    try:
        identity = original_owner(args.app_pid)
    except ProcessBoundary as exc:
        raise bg.Boundary(str(exc)) from exc
    codex = identity["server"]["executable"]
    if args.codex != "codex" and canonical_path(args.codex) != codex:
        raise bg.Boundary("--codex differs from the original App package executable")
    env = {**os.environ, "CODEX_HOME": bg.home()}
    probe = subprocess.run([codex, "queue", "--help"], stdin=subprocess.DEVNULL,
                           capture_output=True, env=env, timeout=15, **hidden_options())
    help_text = probe.stdout.decode("utf-8", "replace")
    if probe.returncode or "--thread" not in help_text or "--message" not in help_text:
        raise bg.Boundary("Original App CLI does not expose the supported official queue command")
    state, _, _ = read_state(bg.home(), thread_id, cwd)
    if state["context_turn_id"] not in state["active_recorded_turns"]:
        raise bg.Boundary("Current executing App turn is not visible; persisted idle history cannot prove App ownership/loading")
    owner_unchanged(identity)
    return {"thread_id": thread_id, "cwd": cwd, "transport": TRANSPORT, "owner": identity,
            "settings": state, "queue_pending": len(queued(bg.home(), thread_id)),
            "loaded_runtime_verified": False, "ownership_source": "trusted-current-thread-and-App-server-tool-ancestry",
            "limits": "Read-only persisted settings. No live idle query. New jobs can request navigation once for a verified backlog."}


def validate(job):
    owner_unchanged(job["identity"]["owner"])
    current, raw, records = read_state(job["codex_home"], job["thread_id"], job["cwd"])
    expected = job["settings"]
    for key in ("saved", "context", "config_sha256"):
        if current[key] != expected[key]:
            raise bg.ConfigurationMismatch("Original persisted settings/config/full permission_profile changed: " + key)
    if "fork" in job:
        import windows_fork
        windows_fork.check_restored(Path(job["cwd"]), job["fork"])
    size = expected["rollout_size"]
    if len(raw) < size or hashlib.sha256(raw[:size]).hexdigest() != expected["rollout_sha256"]:
        raise bg.ConfigurationMismatch("Original rollout prefix changed/truncated")
    # Recheck after slow history/config reads; identity is never inferred from a PID alone.
    owner_unchanged(job["identity"]["owner"])
    return current, raw, records


def launch(args):
    identity = binding(args)
    fork = None
    if getattr(args, "fork_ticket", None) is not None:
        import windows_fork
        fork = windows_fork.consume(args.fork_ticket, identity)
        # Restore while the fork is loaded and check its effective settings again.
        fresh = binding(args)
        if (fresh["owner"] != identity["owner"] or fresh["thread_id"] != identity["thread_id"]
                or fresh["queue_pending"] or any(fresh["settings"][k] != identity["settings"][k]
                    for k in ("saved", "context", "context_turn_id", "config_sha256"))):
            raise bg.ConfigurationMismatch("Bound fork changed during project configuration restoration")
        windows_fork.check_restored(Path(fresh["cwd"]), fork)
        identity = fresh
    command = args.command[1:] if args.command and args.command[0] == "--" else args.command
    next_task = Path(args.next_file).read_text(encoding="utf-8").strip()
    if not command or not next_task:
        raise bg.Boundary("Command and authorized next-task file must be nonempty")
    jobdir = Path(args.job_dir).resolve()
    jobdir.mkdir(parents=True, exist_ok=False)
    job = {"version": bg.VERSION, "transport": TRANSPORT, "job_id": uuid.uuid4().hex,
           "deep_link_fallback": not args.no_deep_link,
           "created_at": bg.now(), "scope": bg.scope(bg.home()), "codex_home": bg.home(),
           "codex": identity["owner"]["server"]["executable"], "thread_id": identity["thread_id"],
           "cwd": identity["cwd"], "identity": identity, "settings": identity["settings"],
           "command": command, "next_task": next_task,
           "artifacts": [str(Path(p).resolve()) for p in args.artifact],
           "lock_root": str(Path(args.lock_root or Path(bg.home()) / "background-job-continuation/locks").resolve()),
           "poll_interval": args.poll_interval, "wait_timeout": args.wait_timeout,
           "observe_timeout": args.observe_timeout, "rpc_timeout": args.rpc_timeout}
    if fork is not None:
        job["fork"] = fork
    if args.workflow:
        job["workflow"] = {"id": args.workflow}
        with bg.workflow_guard(job):
            path = bg.workflow_path(job)
            previous = bg.read_json(path, {})
            job["workflow"]["generation"] = previous.get("generation", 0) + 1
            bg.atomic(jobdir / "job.json", job)
            bg.atomic(path, {"job_id": job["job_id"], "job_dir": str(jobdir), "at": bg.now(), **job["workflow"]})
    else:
        bg.atomic(jobdir / "job.json", job)
    bg.put_state(jobdir, "pending")
    result = start_worker(jobdir, job)
    result["deep_link_fallback"] = job["deep_link_fallback"]
    if fork is not None:
        result["fork"] = fork
    return result


def start_worker(jobdir, job, recovery=False):
    require_windows()
    with bg.lock(jobdir / "launch.lock", blocking=False):
        if bg.worker_running(jobdir):
            raise bg.Boundary("An existing worker already owns this job")
        if setup_cancelled(jobdir):
            raise bg.Boundary("This job's detached setup was cancelled; recover must not revive it")
        return spawn_worker(jobdir, job, recovery)


def setup_cancelled(jobdir):
    return (jobdir / "setup-cancelled.json").exists()


def cancel_setup(jobdir, gate):
    # Serialize cancellation with both process-start and queue-start boundaries.
    with bg.lock(jobdir / "setup.lock"):
        bg.atomic(jobdir / "setup-cancelled.json", {"cancelled": True, "at": bg.now(), "gate": str(gate)})
        bg.atomic(jobdir / (gate.name + ".cancel"), {"cancelled": True, "at": bg.now()})
        bg.put_state(jobdir, "setup_cancelled", error="Detached setup did not finish; no new computation or queue attempt is allowed")


def spawn_worker(jobdir, job, recovery=False):
    gate = jobdir / ("ready-" + uuid.uuid4().hex + ".json")
    ack = gate.with_name(gate.name + ".ack")
    proceed = gate.with_name(gate.name + ".proceed")
    started = gate.with_name(gate.name + ".started")
    argv = [sys.executable, str(Path(bg.__file__).resolve()), "_worker", "--job-dir", str(jobdir), "--gate", str(gate)]
    if recovery:
        argv.append("--recover-only")
    env = {**os.environ, "CODEX_HOME": job["codex_home"]}
    child = None
    try:
        with (jobdir / "worker.stdout.log").open("ab") as stdout, (jobdir / "worker.stderr.log").open("ab") as stderr:
            child = subprocess.Popen(argv, cwd=job["cwd"], env=env, stdin=subprocess.DEVNULL,
                                     stdout=stdout, stderr=stderr, **hidden_options(detached=True))
        info = {"pid": child.pid, "at": bg.now(), "transport": TRANSPORT, "recovery": recovery,
                "detached": True, "breakaway_required": True}
        bg.atomic(jobdir / "detached.json", info)
        bg.atomic(gate, {"ready": True})
        deadline = time.monotonic() + 15
        while not ack.exists():
            if child.poll() is not None:
                raise bg.Boundary("Detached worker exited before acknowledging scope/worker lock")
            if time.monotonic() >= deadline:
                raise bg.Boundary("Detached worker did not acknowledge scope/worker lock within 15 seconds")
            time.sleep(0.05)
        acknowledgement = bg.read_json(ack)
        if acknowledgement != {"pid": child.pid, "scope": job["scope"]}:
            raise bg.Boundary("Detached worker acknowledgement identity mismatch")
        # Child has checked scope and holds worker.lock, but cannot compute until
        # this final release. The cancel/start boundaries share setup.lock.
        with bg.lock(jobdir / "setup.lock"):
            if setup_cancelled(jobdir):
                raise bg.Boundary("Detached setup was cancelled")
            if child.poll() is not None:
                raise bg.Boundary("Detached worker exited before final release")
            bg.atomic(proceed, {"ready": True})
        # The release write itself can be slow enough for the child's wait to
        # expire. Only the child can confirm it actually received that release.
        # Do not hold setup.lock while waiting for its final acknowledgement.
        deadline = time.monotonic() + 15
        while not started.exists():
            if child.poll() is not None:
                raise bg.Boundary("Detached worker exited before confirming final release")
            if time.monotonic() >= deadline:
                raise bg.Boundary("Detached worker did not confirm final release within 15 seconds")
            time.sleep(0.05)
        if bg.read_json(started) != {"pid": child.pid, "scope": job["scope"]}:
            raise bg.Boundary("Detached worker final acknowledgement identity mismatch")
    except BaseException:
        cancel_setup(jobdir, gate)
        raise
    return {"job_dir": str(jobdir), **info, "worker_ready_verified": True, "stdout": str(jobdir / "job.stdout.log"),
            "stderr": str(jobdir / "job.stderr.log")}


def computation(jobdir, job):
    if (jobdir / "completion.json").exists():
        return
    if (jobdir / "execution.json").exists():
        bg.put_state(jobdir, "job_execution_unverified", error="Execution already attempted; refusing to rerun")
        return
    execution = {"started_at": bg.now(), "state": "starting", "command": job["command"]}
    child = None
    try:
        with (jobdir / "job.stdout.log").open("ab") as stdout, (jobdir / "job.stderr.log").open("ab") as stderr:
            with bg.lock(jobdir / "setup.lock"):
                if setup_cancelled(jobdir):
                    bg.put_state(jobdir, "setup_cancelled")
                    return
                bg.atomic(jobdir / "execution.json", execution)
                child = subprocess.Popen(job["command"], cwd=job["cwd"], stdin=subprocess.DEVNULL,
                                         stdout=stdout, stderr=stderr, **hidden_options())
                execution.update(state="running", pid=child.pid)
                bg.atomic(jobdir / "execution.json", execution)
            exit_code = child.wait()
        error = None
    except OSError as exc:
        exit_code, error = child.wait() if child is not None else 127, str(exc)
    bg.atomic(jobdir / "completion.json", {"job_id": job["job_id"], "started_at": execution["started_at"],
              "ended_at": bg.now(), "exit_code": exit_code, "state": "job_finished", "error": error,
              "artifacts": [{"path": p, "exists": Path(p).exists()} for p in job["artifacts"]],
              "stdout": str(jobdir / "job.stdout.log"), "stderr": str(jobdir / "job.stderr.log")})


def observe(jobdir, job, record, raw):
    size = record["history_size_before_dispatch"]
    if len(raw) < size or hashlib.sha256(raw[:size]).hexdigest() != record["history_sha256_before_dispatch"]:
        raise bg.ConfigurationMismatch("Pre-dispatch history was changed or truncated")
    _, values = history(raw[size:])
    current, starts, contexts, matches, completed, aborted = None, {}, {}, [], set(), set()
    last_timestamp = None
    for value in values:
        try:
            timestamp = dt.datetime.fromisoformat(value["timestamp"].replace("Z", "+00:00"))
            if timestamp.tzinfo is None or (last_timestamp is not None and timestamp < last_timestamp):
                raise ValueError("missing timezone or reversed order")
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise bg.Boundary("Rollout tail timestamps are unavailable or out of order") from exc
        last_timestamp = timestamp
        payload = value["payload"]
        if value.get("type") == "event_msg" and payload.get("type") == "task_started":
            current = payload.get("turn_id")
            if not current or current in starts:
                raise bg.Boundary("Missing or duplicate task_started identity")
            starts[current] = payload
        elif value.get("type") == "turn_context":
            current = payload.get("turn_id")
            if current in contexts:
                raise bg.Boundary("Duplicate turn_context identity")
            contexts[current] = context_settings(payload)
        elif value.get("type") == "response_item" and payload.get("type") == "message" and payload.get("role") == "user":
            message = "".join(item.get("text", "") for item in payload.get("content", []) if item.get("type") == "input_text")
            if record["marker"] in message:
                matches.append((current, message))
        elif value.get("type") == "event_msg":
            if payload.get("type") == "task_complete":
                if payload.get("turn_id") in completed:
                    raise bg.Boundary("Duplicate task_complete record")
                completed.add(payload.get("turn_id"))
            elif payload.get("type") == "turn_aborted":
                aborted.add(payload.get("turn_id"))
    if len(matches) > 1:
        raise bg.Boundary("Multiple messages match the exact dispatch marker; no automatic recovery/send")
    if not matches:
        return bg.put_state(jobdir, "queued_unverified" if record.get("queue_cli_exit_code") == 0 else "dispatch_outcome_unknown")
    turn_id, message = matches[0]
    if (not turn_id or turn_id in record.get("previous_turn_ids", []) or turn_id not in starts or message != record["prompt"]
            or (record.get("turn_id") and record["turn_id"] != turn_id)):
        raise bg.Boundary("Exact prompt does not belong to one uniquely identified new turn")
    if starts[turn_id].get("turn_attribution", {}).get("turn_trigger") != "queue":
        raise bg.Boundary("Matching prompt has no official queue trigger attribution")
    if turn_id not in contexts:
        return bg.put_state(jobdir, "completion_status_unverified", error="Matching turn context not yet persisted")
    if contexts[turn_id] != job["settings"]["context"]:
        raise bg.ConfigurationMismatch("Queue-triggered turn's full settings/permission_profile differ")
    fields = {"turn_id": turn_id, "prompt_verified": True, "evidence_source": "read-only-original-rollout",
              "turn_trigger": "queue", "matching_new_turn_count": 1}
    if turn_id in aborted:
        return bg.put_state(jobdir, "followup_finished_with_error", turn_status="interrupted", **fields)
    if turn_id in completed:
        return bg.put_state(jobdir, "followup_completed", turn_status="completed", **fields)
    return bg.put_state(jobdir, "followup_started", turn_status="inProgress", **fields)


def receipt_id(stdout, thread_id):
    """Accept only the exact official CLI receipt for this canonical chat."""
    match = re.fullmatch(rb"Queued message ([a-f0-9-]{36}) for thread ([a-f0-9-]{36})\.(?:\r?\n)?", stdout)
    if match:
        item, target = (value.decode("ascii") for value in match.groups())
        try:
            if str(uuid.UUID(target)) == target == thread_id and str(uuid.UUID(item)) == item:
                return item
        except ValueError:
            pass
    return None


def exact_pending(job, record):
    """Compare only our receipted item. Never retrieve any queued text."""
    with readonly_db(Path(job["codex_home"]) / "queue_1.sqlite") as db:
        row = db.execute("""
            SELECT created_at_ms, updated_at_ms FROM queued_items
            WHERE thread_id=?1 AND id=?2
              AND (SELECT count(*) FROM queued_items WHERE thread_id=?1)=1
              AND json_array_length(payload_json, '$.UserInput.content')=1
              AND json_extract(payload_json, '$.UserInput.content[0].type')='text'
              AND json_extract(payload_json, '$.UserInput.content[0].text')=?3
            """, (job["thread_id"], record["queue_item_id"], record["prompt"])).fetchone()
    return tuple(row) if row else None


def open_chat(thread_id):
    require_windows()
    if str(uuid.UUID(thread_id)) != thread_id:
        raise bg.Boundary("Invalid deep link target")
    os.startfile("codex://threads/" + thread_id)


def check_backlog(jobdir, job, record, current, raw, sample, deadline):
    """A new monitor must observe its own uninterrupted 120-second interval."""
    path = jobdir / "deep-link.json"
    if (job.get("deep_link_fallback") is not True or path.exists()
            or record.get("state") != "queued_unverified" or record.get("queue_cli_exit_code") != 0
            or not record.get("queue_item_id") or record.get("turn_id") or record.get("prompt_verified")
            or current["active_recorded_turns"]
            or not record.get("dispatch_context_turn_id")
            or current["context_turn_id"] != record["dispatch_context_turn_id"]):
        return None
    try:
        pending = exact_pending(job, record)
    except sqlite3.Error:
        # Queue schemas and SQLite JSON support vary. A failed navigation
        # check must not invalidate an otherwise verified CLI receipt.
        return None
    if pending is None:
        return None
    now = time.monotonic()
    key = (record["dispatch_id"], record["queue_item_id"], pending)
    if sample is None or sample[0] != key or not 0 <= now - sample[2] <= MAX_SAMPLE_GAP_SECS:
        return key, now, now
    since = sample[1]
    if now - since < DEEP_LINK_AFTER_SECS:
        return key, since, now

    # Use the same lock order as dispatch. No competing cancellation, workflow
    # replacement or setup retirement can slip between the last check and open.
    with bg.lock(Path(job["lock_root"]) / f"{job['thread_id']}.lock", blocking=False), \
            bg.workflow_guard(job), bg.lock(jobdir / "notification.lock"), bg.lock(jobdir / "setup.lock"):
        if path.exists() or setup_cancelled(jobdir) or bg.retired(jobdir, job):
            return None
        claim = bg.read_json(jobdir / "queue-claim.json", {})
        marker = f"[background-job-continuation job={job['job_id']} dispatch={record['dispatch_id']}]"
        if (claim.get("dispatch_id") != record["dispatch_id"] or claim.get("marker") != marker
                or claim.get("dispatch_context_turn_id") != record["dispatch_context_turn_id"]
                or claim.get("prompt") != record["prompt"] or record["prompt"] != bg.prompt_for(job, jobdir, marker)
                or receipt_id((jobdir / "queue.stdout.log").read_bytes(), job["thread_id"]) != record["queue_item_id"]
                or bg.read_json(jobdir / "completion.json", {}).get("job_id") != job["job_id"]):
            return None
        if time.monotonic() >= deadline or time.monotonic() - now > MAX_SAMPLE_GAP_SECS:
            return None
        # dispatch.lock serializes monitors. Persist the one-shot claim first.
        # Even a crash or a shell error must never invite a second open.
        action = {"state": "outcome_unknown", "attempted_at": bg.now(), "dispatch_id": record["dispatch_id"],
                  "queue_item_id": record["queue_item_id"], "observed_seconds": round(now - since, 3)}
        bg.atomic(path, action)
        # Persistence may stall. Recheck immediately before asking Windows to
        # navigate. The original App and external queue cannot share our locks.
        fresh, latest, _ = validate(job)
        if (latest != raw or fresh["active_recorded_turns"] or exact_pending(job, record) != pending
                or time.monotonic() >= deadline or time.monotonic() - now > MAX_SAMPLE_GAP_SECS):
            bg.atomic(path, {**action, "state": "suppressed"})
            return None
        try:
            open_chat(job["thread_id"])
        except OSError as exc:
            action.update(state="open_failed", error=str(exc))
        else:
            action.update(state="open_requested")
        bg.atomic(path, action)
    return None


def send_once(jobdir, job, current, raw):
    """Caller holds workflow, job-control and per-thread dispatch locks."""
    with bg.lock(jobdir / "setup.lock"):
        if setup_cancelled(jobdir):
            return bg.put_state(jobdir, "setup_cancelled")
        return send_under_setup_guard(jobdir, job, current, raw)


def send_under_setup_guard(jobdir, job, current, raw):
    if bg.retired(jobdir, job):
        return bg.notification(jobdir, job)
    if (jobdir / "queue-claim.json").exists():
        claim = bg.read_json(jobdir / "queue-claim.json")
        # Crash after claim but before continuation.json must never enable a resend.
        return bg.put_state(jobdir, "dispatch_outcome_unknown", **claim)
    dispatch_id = str(uuid.uuid4())
    marker = f"[background-job-continuation job={job['job_id']} dispatch={dispatch_id}]"
    prompt = bg.prompt_for(job, jobdir, marker)
    if len(subprocess.list2cmdline([job["codex"], "queue", "--thread", job["thread_id"], "--message", prompt])) > 30000:
        raise bg.Boundary("Queue prompt exceeds bounded Windows command-line length; shorten next task/checkpoint paths")
    _, previous = history(raw)
    previous_ids = sorted({value["payload"]["turn_id"] for value in previous if value["payload"].get("turn_id")})
    claim = {"dispatch_id": dispatch_id, "marker": marker, "prompt": prompt, "attempted_at": bg.now(),
             "dispatch_context_turn_id": current["context_turn_id"],
             "history_size_before_dispatch": len(raw), "history_sha256_before_dispatch": hashlib.sha256(raw).hexdigest(),
             "previous_turn_ids": previous_ids}
    # Durable exclusive claim is the point of no automatic retry, including local failures.
    with (jobdir / "queue-claim.json").open("x", encoding="utf-8") as stream:
        json.dump(claim, stream, ensure_ascii=False)
        stream.flush()
        os.fsync(stream.fileno())
    bg.put_state(jobdir, "dispatching", **claim)
    if bg.retired(jobdir, job):
        return bg.notification(jobdir, job)
    # Settings/identity are checked again immediately before invoking official CLI.
    validate(job)
    try:
        result = subprocess.run([job["codex"], "queue", "--thread", job["thread_id"], "--message", prompt],
                                cwd=job["cwd"], env={**os.environ, "CODEX_HOME": job["codex_home"]},
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=job["rpc_timeout"], **hidden_options())
        (jobdir / "queue.stdout.log").write_bytes(result.stdout)
        (jobdir / "queue.stderr.log").write_bytes(result.stderr)
        # Nonzero exit can still follow a committed queue write. It is not a safe retry.
        return bg.put_state(jobdir, "queued_unverified" if result.returncode == 0 else "dispatch_outcome_unknown",
                            queue_cli_exit_code=result.returncode,
                            queue_item_id=receipt_id(result.stdout, job["thread_id"]) if result.returncode == 0 else None)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return bg.put_state(jobdir, "dispatch_outcome_unknown", error=str(exc))


def monitor(jobdir, job):
    with bg.lock(jobdir / "dispatch.lock", blocking=False):
        if setup_cancelled(jobdir):
            return bg.put_state(jobdir, "setup_cancelled")
        completion = bg.read_json(jobdir / "completion.json")
        if not completion or completion.get("job_id") != job["job_id"]:
            return bg.put_state(jobdir, "job_execution_unverified", error="No durable completion record; computation not rerun")
        deadline = time.monotonic() + job["wait_timeout"]
        observe_deadline = None
        sample = None
        while True:
            if setup_cancelled(jobdir):
                return bg.put_state(jobdir, "setup_cancelled")
            if bg.retired(jobdir, job):
                return bg.notification(jobdir, job)
            record = bg.read_json(jobdir / "continuation.json", {})
            if record.get("state") in bg.FINAL:
                return record
            if not record.get("dispatch_id") and (jobdir / "queue-claim.json").exists():
                record = bg.put_state(jobdir, "dispatch_outcome_unknown", **bg.read_json(jobdir / "queue-claim.json"))
            if record.get("dispatch_id") and observe_deadline is None:
                observe_deadline = time.monotonic() + job["observe_timeout"]
            if time.monotonic() >= (observe_deadline or deadline):
                return bg.put_state(jobdir, record.get("state", "waiting_endpoint"), wait_expired=True)
            try:
                current, raw, _ = validate(job)
                if record.get("dispatch_id"):
                    result = observe(jobdir, job, record, raw)
                    if result["state"] in bg.FINAL:
                        return result
                    sample = check_backlog(jobdir, job, result, current, raw, sample, observe_deadline)
                elif queued(job["codex_home"], job["thread_id"]):
                    bg.put_state(jobdir, "waiting_queue", error="Other queued items exist; no backlog added")
                else:
                    with bg.lock(Path(job["lock_root"]) / f"{job['thread_id']}.lock", blocking=False):
                        with bg.workflow_guard(job), bg.lock(jobdir / "notification.lock"):
                            if bg.retired(jobdir, job):
                                return bg.notification(jobdir, job)
                            current, raw, _ = validate(job)
                            if not queued(job["codex_home"], job["thread_id"]):
                                send_once(jobdir, job, current, raw)
            except bg.ConfigurationMismatch as exc:
                return bg.put_state(jobdir, "configuration_mismatch", error=str(exc))
            except (OSError, bg.Boundary, ValueError, KeyError, sqlite3.Error, ProcessBoundary) as exc:
                sample = None
                state = "dispatch_outcome_unknown" if (jobdir / "queue-claim.json").exists() else "waiting_endpoint"
                bg.put_state(jobdir, state, error=str(exc))
            time.sleep(min(job["poll_interval"], 10) if sample is not None else job["poll_interval"])


def worker(args):
    require_windows()
    jobdir = Path(args.job_dir).resolve()
    job = bg.read_json(jobdir / "job.json")
    if job["scope"] != bg.scope(bg.home()):
        raise bg.Boundary("Execution host/user/Codex home differs from saved job")
    gate, deadline = Path(args.gate), time.monotonic() + 30
    cancel = gate.with_name(gate.name + ".cancel")
    ack, proceed = gate.with_name(gate.name + ".ack"), gate.with_name(gate.name + ".proceed")
    started = gate.with_name(gate.name + ".started")
    while not gate.exists():
        if cancel.exists() or setup_cancelled(jobdir) or time.monotonic() > deadline:
            raise bg.Boundary("Detached setup cancelled/timed out; no computation or dispatch")
        time.sleep(0.05)
    with bg.lock(jobdir / "worker.lock", blocking=False):
        if cancel.exists() or setup_cancelled(jobdir):
            raise bg.Boundary("Detached launch cancelled; no computation or dispatch")
        gate.unlink()
        bg.atomic(jobdir / "worker.json", {"pid": os.getpid(), "started_at": bg.now(), "notification_control_version": 1})
        try:
            bg.atomic(ack, {"pid": os.getpid(), "scope": job["scope"]})
            while not proceed.exists():
                if cancel.exists() or setup_cancelled(jobdir) or time.monotonic() > deadline:
                    raise bg.Boundary("Detached setup cancelled before final release")
                time.sleep(0.05)
            with bg.lock(jobdir / "setup.lock"):
                if setup_cancelled(jobdir):
                    return bg.put_state(jobdir, "setup_cancelled")
                bg.atomic(started, {"pid": os.getpid(), "scope": job["scope"]})
            if not args.recover_only:
                computation(jobdir, job)
            return monitor(jobdir, job)
        finally:
            bg.atomic(jobdir / "worker.json", {"pid": os.getpid(), "exited_at": bg.now(), "notification_control_version": 1})


def recover(args, jobdir, job):
    require_windows()
    if setup_cancelled(jobdir):
        raise bg.Boundary("Detached setup was cancelled; recover must not revive it")
    if bg.retired(jobdir, job):
        return bg.status(args)
    with bg.lock(jobdir / "worker.lock", blocking=False):
        if bg.read_json(jobdir / "continuation.json", {}).get("state") in bg.FINAL:
            return bg.status(args)
        if not (jobdir / "completion.json").exists():
            bg.put_state(jobdir, "job_execution_unverified", error="No completion record; computation was not rerun")
            return bg.status(args)
    # Never hold worker.lock while waiting for the new worker's acknowledgement.
    return start_worker(jobdir, job, recovery=True)
