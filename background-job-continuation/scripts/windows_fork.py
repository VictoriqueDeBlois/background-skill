"""Temporary project idle delay for one official Windows App same-directory fork.

The App creates the fork. This helper never sends a message, starts a second
server, changes trust, or opens a window. Only the bound fork can consume.
"""
import argparse
import ctypes
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import sys
import time
import uuid

import windows_app_queue as win
from windows_process import canonical_path

bg = win.bg
KEY = "thread_unload_delay_secs"
DEFAULT_DELAY_SECS = 24 * 60 * 60
TTL = 600
ACTIVE = {"preparing", "prepared", "bound"}
THINKING = {"none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"}


def require(condition, reason):
    if not condition:
        raise bg.Boundary(reason)


def parse(raw):
    if sys.version_info < (3, 11):
        raise bg.Boundary("Windows fork preparation needs native Python 3.11+ for tomllib")
    import tomllib
    try:
        return tomllib.loads(raw.decode("utf-8"))
    except ValueError as exc:
        raise bg.Boundary("Cannot safely parse config.toml as UTF-8 TOML") from exc


def trusted(root):
    home = Path(bg.home())
    target = canonical_path(root / ".codex/config.toml")
    require(root != Path.home() and not root.is_relative_to(home) and
            target not in {canonical_path(home / "config.toml"), canonical_path(Path.home() / ".codex/config.toml")},
            "Refusing a home-level config change")
    config = parse((home / "config.toml").read_bytes())
    key = os.path.normcase(str(root))
    levels = {item.get("trust_level") for name, item in config.get("projects", {}).items()
              if isinstance(item, dict) and os.path.normcase(os.path.normpath(name)) == key}
    require(levels == {"trusted"}, "Need an explicitly trusted project root; never grant trust automatically")


def regular(path, is_directory=False):
    if not os.path.lexists(path):
        return False
    st = path.lstat()
    expected = stat.S_ISDIR if is_directory else stat.S_ISREG
    require(expected(st.st_mode) and (is_directory or st.st_nlink == 1)
            and not getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
            "Refusing linked or unexpected project configuration path")
    return True


def read_project(root):
    folder = root / ".codex"
    path = folder / "config.toml"
    if regular(folder, True) and regular(path):
        return path.read_bytes()
    return None


def sha(data):
    return None if data is None else hashlib.sha256(data).hexdigest()


def patch_delay(raw, seconds):
    """Return a reversible numeric edit. Store no TOML contents in the journal."""
    require(type(seconds) is int and 0 < seconds <= 2**63 - 1, "Expected a positive integer delay")
    old = raw or b""
    parsed = parse(old)
    current = parsed.get(KEY)
    if current is not None:
        require(type(current) is int and current >= 0, "Invalid project unload delay")
        if current >= seconds:
            return raw, None
        matches = list(re.finditer(rb"(?m)^[ \t]*thread_unload_delay_secs[ \t]*=[ \t]*([0-9_]+)[ \t]*(?:#.*)?\r?$", old))
        require(len(matches) == 1, "Ambiguous project delay key; leave the file unchanged")
        start, end = matches[0].span(1)
        insert = str(seconds).encode()
    else:
        start = end = 0
        insert = (KEY + " = " + str(seconds)).encode() + (b"\r\n" if b"\r\n" in old else b"\n")
    updated = old[:start] + insert + old[end:]
    require(parse(updated) == {**parsed, KEY: seconds}, "Edit would change other TOML settings")
    return updated, {"start": start, "length": len(insert), "original": old[start:end].decode("ascii")}


def file_id(path):
    st = path.lstat()
    return [st.st_dev, st.st_ino]


def replace_project(root, before, after, staging=None):
    path = root / ".codex/config.toml"
    require(read_project(root) == before, "Project config changed; preserving concurrent edits")
    if before == after:
        return
    if after is None:
        path.unlink()
        return
    tmp = path.with_name(".fork-" + uuid.uuid4().hex + ".tmp")
    try:
        with tmp.open("xb") as stream:
            stream.write(after)
            stream.flush()
            os.fsync(stream.fileno())
        if staging is not None:
            # The staged file keeps its ID across rename / ReplaceFileW. A
            # simultaneous identical file from another writer is not ours.
            staging["staged_file"] = file_id(tmp)
            bg.atomic(journal(root), staging)
        require(read_project(root) == before, "Project config changed while staging the edit")
        if before is None:
            # Windows rename fails if another writer has just created the file.
            if os.name == "nt":
                tmp.rename(path)
            else:
                os.link(tmp, path)
        elif os.name == "nt":
            # Preserve the destination's Windows ACL and alternate streams.
            replace = ctypes.WinDLL("kernel32", use_last_error=True).ReplaceFileW
            replace.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_wchar_p,
                                ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p]
            if not replace(str(path), str(tmp), None, 0, None, None):
                raise ctypes.WinError(ctypes.get_last_error())
        else:
            os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def check_restored(root, state):
    if sha(read_project(root)) != state["project_sha256"]:
        raise bg.ConfigurationMismatch("Project config differs from the restored baseline")


def journal(root):
    return Path(bg.home()) / "background-job-continuation/forks" / (win.digest(canonical_path(root)) + ".json")


def restore(root, state, phase):
    raw = read_project(root)
    if sha(raw) != state["project_sha256"]:
        require(sha(raw) == state["applied_sha256"] and state["edit"] is not None and
                raw is not None and state.get("staged_file") == file_id(root / ".codex/config.toml"),
                "Concurrent config change; preserving contents. Review the temporary delay manually.")
        edit = state["edit"]
        start = edit["start"]
        original = raw[:start] + edit["original"].encode("ascii") + raw[start + edit["length"]:]
        if state["project_sha256"] is None:
            require(not original, "Unexpected temporary project file contents")
            original = None
        require(sha(original) == state["project_sha256"], "Cannot reconstruct original config")
        replace_project(root, raw, original)
    check_restored(root, state)
    folder = root / ".codex"
    if state.get("created_folder") and regular(folder, True) and file_id(folder) == state["created_folder"] and not any(folder.iterdir()):
        folder.rmdir()
    state.update(phase=phase, restored_at=bg.now())
    bg.atomic(journal(root), state)


def launch_settings(identity):
    """Map the active turn to the App's send_message_to_thread parameters."""
    context = identity["settings"]["context"]
    model, effort = context.get("model"), context.get("effort")
    require(isinstance(model, str) and model and model.strip() == model,
            "An explicit current model is required for a fork")
    require(isinstance(effort, str) and effort in THINKING,
            "Cannot pass this reasoning effort to the App; refusing to use a default")
    return {"model": model, "thinking": effort}


def policy(identity, fork=False):
    """Compare parent and branch, allowing only an App-created per-fork output root.

    The worker still compares the full, unmodified branch policy on every check.
    """
    settings = identity["settings"]
    context = settings["context"]
    profile = context["permission_profile"]
    fs = profile["file_system"]
    entries = fs["entries"]
    legacy = context.get("sandbox_policy", {})
    mirror = context.get("file_system_sandbox_policy")
    if mirror is not None:
        require(mirror.get("entries") == entries, "Conflicting filesystem snapshots")
    viz = Path(bg.home()) / "visualizations"

    def own_output(value):
        if not fork or not value:
            return False
        path = Path(value)
        if not path.is_relative_to(viz):
            return False
        parts = path.relative_to(viz).parts
        if len(parts) != 4 or parts[-1] != identity["thread_id"] or not all(
                re.fullmatch(fmt, part) for fmt, part in zip((r"\d{4}", r"\d{2}", r"\d{2}"), parts)):
            return False
        for child in (viz, *[viz.joinpath(*parts[:n]) for n in range(1, 5)]):
            regular(child, True)
        return True

    def local_write(rule):
        target = rule["path"]
        return (set(rule) == {"access", "path"} and rule["access"] == "write"
                and set(target) == {"type", "path"} and target["type"] == "path"
                and own_output(target["path"]))

    rules = list(dict.fromkeys(win.digest(e) for e in entries if not local_write(e)))
    if "writable_roots" in legacy:
        legacy = {**legacy, "writable_roots": [p for p in legacy["writable_roots"] if not own_output(p)]}
    return win.digest({
        "provider": settings["saved"]["model_provider"],
        "context": {k: v for k, v in context.items() if k not in
                    ("permission_profile", "file_system_sandbox_policy", "sandbox_policy")},
        "profile": {**profile, "file_system": {**fs, "entries": rules}},
        "mirror": None if mirror is None else {**mirror, "entries": rules},
        "legacy": legacy,
    })


def start_guardian(root, ticket):
    # A detached finite cleanup task, with no access to dispatch or computation.
    return subprocess.Popen([sys.executable, "-B", str(Path(__file__).resolve()), "_expire", "--ticket", ticket],
                            cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, **win.hidden_options(detached=True))


def prepare(root, identity, delay):
    require(identity["cwd"] == canonical_path(root) and not identity["queue_pending"], "Wrong project or busy queue")
    launch = launch_settings(identity)
    trusted(root)
    path = journal(root)
    with bg.lock(path.with_suffix(".lock")):
        previous = bg.read_json(path, {})
        require(previous.get("phase") not in ACTIVE, "Another fork pending. Inspect status before preparing")
        raw = read_project(root)
        updated, edit = patch_delay(raw, delay)
        state = {"ticket": uuid.uuid4().hex, "phase": "preparing", "expires": time.time() + TTL,
                 "parent": identity["thread_id"], "owner": win.digest(identity["owner"]),
                 "scope": bg.scope(bg.home()), "policy": policy(identity),
                 "home_config": identity["settings"]["config_sha256"],
                 "launch": launch,
                 "project_sha256": sha(raw), "applied_sha256": sha(updated),
                 "delay": parse(updated)[KEY], "edit": edit}
        bg.atomic(path, state)
        try:
            start_guardian(root, state["ticket"])
            if not os.path.lexists(root / ".codex"):
                (root / ".codex").mkdir()
                state["created_folder"] = file_id(root / ".codex")
                bg.atomic(path, state)
            replace_project(root, raw, updated, state)
            require(read_project(root) == updated, "Cannot verify temporary project config")
            require(not edit or file_id(root / ".codex/config.toml") == state["staged_file"],
                    "The staged project file was replaced")
            state.update(phase="prepared", prepared_ms=time.time_ns() // 1_000_000)
            bg.atomic(path, state)
        except BaseException:
            restore(root, state, "cancelled")
            raise
        return public(state)


def public(state):
    return {key: state.get(key) for key in ("phase", "ticket", "delay", "launch", "expires", "restored_at")}


def get(root, ticket):
    state = bg.read_json(journal(root))
    require(state and state["ticket"] == ticket and state["scope"] == bg.scope(bg.home()),
            "Wrong project, user or ticket")
    return state


def bind(root, ticket, target):
    path = journal(root)
    with bg.lock(path.with_suffix(".lock")):
        state = get(root, ticket)
        require(state["parent"] == os.environ.get("CODEX_THREAD_ID") and state["phase"] == "prepared",
                "Only the preparing parent may bind once")
        require(str(uuid.UUID(target)) == target and state["parent"] != target, "Need exact new fork ID")
        require(time.time() < state["expires"] and sha(read_project(root)) == state["applied_sha256"],
                "Expired or changed preparation")
        state.update(phase="bound", target=target, bound_ms=time.time_ns() // 1_000_000)
        bg.atomic(path, state)
        return public(state)


def consume(ticket, identity):
    root = Path(identity["cwd"])
    path = journal(root)
    with bg.lock(path.with_suffix(".lock")):
        state = get(root, ticket)
        require(state["phase"] == "bound" and state["target"] == identity["thread_id"]
                == os.environ.get("CODEX_THREAD_ID"), "Expected the bound App fork, once only")
        try:
            require(time.time() < state["expires"] and not identity["queue_pending"], "Expired or nonempty queue")
            require(sha(read_project(root)) == state["applied_sha256"], "Temporary config changed")
            require(win.digest(identity["owner"]) == state["owner"] and
                    identity["settings"]["config_sha256"] == state["home_config"], "App or user config changed")
            _, rows = win.history(Path(identity["settings"]["saved"]["rollout_path"]).read_bytes())
            meta = [v["payload"] for v in rows if v.get("type") == "session_meta"]
            require(len(meta) == 1 and meta[0].get("id") == identity["thread_id"]
                    and meta[0].get("forked_from_id") == state["parent"], "Missing direct fork provenance")
            created = dt.datetime.fromisoformat(meta[0].get("timestamp", "").replace("Z", "+00:00"))
            require(created.tzinfo is not None and
                    state["prepared_ms"] <= round(created.timestamp() * 1000) <= state["bound_ms"],
                    "Fork was not created between project preparation and binding")
            require(launch_settings(identity) == state.get("launch"),
                    "Fork model or reasoning effort differs from the parent")
            require(policy(identity, fork=True) == state["policy"], "Fork permissions or settings differ")
        except BaseException:
            restore(root, state, "cancelled")
            raise
        restore(root, state, "consumed")
        return {"project_sha256": state["project_sha256"], "delay": state["delay"],
                "restored_at": state["restored_at"], "parent_verified": True,
                "model_and_effort_verified": True}


def expire(root, ticket):
    path = journal(root)
    while True:
        with bg.lock(path.with_suffix(".lock")):
            state = bg.read_json(path, {})
            if state.get("ticket") != ticket or state.get("phase") not in ACTIVE:
                return
            state = get(root, ticket)
            remaining = state["expires"] - time.time()
            if remaining <= 0:
                restore(root, state, "expired")
                return
        time.sleep(min(5, remaining))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    delays = actions.add_parser("prepare").add_mutually_exclusive_group()
    delays.add_argument("--delay-secs", type=int, help="Explicit project unload delay in seconds")
    delays.add_argument("--estimated-secs", type=int,
                        help="Expected job duration in seconds, plus a 24-hour margin (default: 24 hours total)")
    actions.add_parser("status")
    for name in ("bind", "restore", "_expire"):
        sub = actions.add_parser(name)
        sub.add_argument("--ticket", required=True)
        if name == "bind":
            sub.add_argument("--fork-thread", required=True)
    args = parser.parse_args()
    win.require_windows()
    root = Path.cwd().resolve()
    if args.action == "prepare":
        if args.estimated_secs is not None and args.estimated_secs < 0:
            parser.error("--estimated-secs cannot be negative")
        delay = args.delay_secs if args.delay_secs is not None else DEFAULT_DELAY_SECS + (args.estimated_secs or 0)
        require(0 < delay <= 2**63 - 1, "Invalid unload delay")
        params = bg.parser().parse_args(["doctor", "--transport", win.TRANSPORT, "--cwd", str(root)])
        return prepare(root, win.binding(params), delay)
    if args.action == "bind":
        return bind(root, args.ticket, args.fork_thread)
    if args.action == "_expire":
        return expire(root, args.ticket)
    path = journal(root)
    with bg.lock(path.with_suffix(".lock")):
        if args.action == "status":
            state = bg.read_json(path, {})
            if not state:
                return {"phase": "absent"}
            return {**public(state), "original_config": sha(read_project(root)) == state["project_sha256"]}
        state = get(root, args.ticket)
        require(os.environ.get("CODEX_THREAD_ID") == state["parent"], "Only the preparing parent may cancel")
        if state["phase"] in ACTIVE:
            restore(root, state, "cancelled")
        return public(state)


if __name__ == "__main__":
    try:
        print(json.dumps(main(), indent=2))
    except (OSError, ValueError, KeyError, bg.Boundary, sqlite3.Error, subprocess.SubprocessError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        sys.exit(1)
