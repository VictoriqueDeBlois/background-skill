"""Manual Windows lab for the app-server idle timer. No App, turns or queue.

Use a disposable CODEX_HOME and the supplied Windows codex.exe. Only empty
ephemeral threads created by this process are ever unsubscribed.
"""
import argparse
import json
import os
from pathlib import Path
import queue
import subprocess
import tempfile
import threading
import time


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def probe(server, trusted, control):
    replies = queue.Queue()

    def receive():
        try:
            for line in server.stdout:
                replies.put(json.loads(line))
        finally:
            replies.put(None)

    threading.Thread(target=receive, daemon=True).start()

    def send(message):
        server.stdin.write(json.dumps(message).encode() + b"\n")
        server.stdin.flush()

    def request(method, **params):
        request_id = time.monotonic_ns() // 1000
        send(dict(method=method, id=request_id, params=params))
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                response = replies.get(timeout=max(0, deadline - time.monotonic()))
            except queue.Empty:
                break
            require(response is not None, f"Server closed during {method}")
            if response.get("id") == request_id:
                require("result" in response, f"Server rejected {method}")
                return response["result"]
        raise TimeoutError(method)

    def check_config(root, expected):
        config = request("config/read", cwd=str(root))["config"]
        require(config.get("thread_unload_delay_secs") == expected, "Unexpected config layer")

    def loaded():
        result = request("thread/loaded/list")
        require(not result.get("nextCursor"), "Unexpected pagination")
        return set(result["data"])

    pending = {}

    def start(label, root, expected, override=None):
        params = {"cwd": str(root), "ephemeral": True}
        if override is not None:
            params["config"] = {"thread_unload_delay_secs": override}
        thread = request("thread/start", **params)["thread"]
        require(thread["ephemeral"] is True and thread["id"] not in pending, "Unexpected thread")
        pending[thread["id"]] = (label, expected)

    request("initialize", clientInfo={"name": "windows_idle_probe", "version": "1"})
    send({"method": "initialized", "params": {}})
    require(not loaded(), "Expected an isolated empty server")
    check_config(control, 1)
    check_config(trusted, 4)
    start("untrusted", control, 1)
    start("before_edit", trusted, 4)
    start("thread_override", trusted, 2, override=2)
    (trusted / ".codex/config.toml").write_text("thread_unload_delay_secs = 6\n", encoding="utf-8")
    check_config(trusted, 6)
    start("after_edit", trusted, 6)
    require(loaded() == set(pending), "Unexpected initial set of threads")
    starts = {}
    for key in pending:
        starts[key] = time.monotonic()
        reply = request("thread/unsubscribe", threadId=key)
        require(reply["status"] == "unsubscribed", "Subscription was not released")
    measured = {}
    while pending and time.monotonic() - min(starts.values()) < 10:
        remaining = loaded()
        require(remaining <= set(pending), "Unexpected thread appeared")
        for key in set(pending) - remaining:
            label, expected = pending.pop(key)
            elapsed = time.monotonic() - starts[key]
            measured[label] = round(elapsed, 3)
            require(expected - 0.05 <= elapsed < expected + 0.8,
                    f"{label} left the loaded list after {elapsed:.3f}s, expected about {expected}s")
        if pending:
            time.sleep(0.08)
    require(not pending, "Idle thread did not unload within the observation window")
    return measured


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", type=Path, required=True, help="Absolute path to the App's codex.exe")
    exe = parser.parse_args().codex
    require(os.name == "nt" and exe.is_absolute() and exe.is_file() and exe.name.lower() == "codex.exe",
            "Requires a native Windows codex.exe")
    lab = Path(__file__).resolve().parents[1] / ".local"
    lab.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=lab, prefix="idle-probe-") as directory:
        base = Path(directory)
        home, trusted, control = base / "home", base / "trusted", base / "control"
        home.mkdir()
        for workspace in (trusted, control):
            (workspace / ".git").mkdir(parents=True)
            (workspace / ".codex").mkdir()
            (workspace / ".codex/config.toml").write_text("thread_unload_delay_secs = 4\n", encoding="utf-8")
        (home / "config.toml").write_text(
            'thread_unload_delay_secs = 1\nmodel_provider = "offline_probe"\n'
            'check_for_update_on_startup = false\n[model_providers.offline_probe]\n'
            'name = "Offline probe"\nbase_url = "http://127.0.0.1:1/v1"\nwire_api = "responses"\n'
            '[analytics]\nenabled = false\n'
            f'[projects.{json.dumps(str(trusted), ensure_ascii=False)}]\ntrust_level = "trusted"\n'
            f'[projects.{json.dumps(str(control), ensure_ascii=False)}]\ntrust_level = "untrusted"\n',
            encoding="utf-8")
        keep = {"SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATH", "PATHEXT",
                "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS", "OS", "PROGRAMFILES"}
        env = {key: value for key, value in os.environ.items() if key.upper() in keep}
        env.update(CODEX_HOME=str(home), USERPROFILE=directory, HOME=directory, TEMP=directory,
                   TMP=directory, LOCALAPPDATA=directory, APPDATA=directory)
        with subprocess.Popen([str(exe), "app-server", "--listen", "stdio://"], cwd=base, env=env,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              creationflags=subprocess.CREATE_NO_WINDOW) as server:
            try:
                measured = probe(server, trusted, control)
            finally:
                server.stdin.close()
                try:
                    server.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    server.terminate()
                    server.wait(timeout=5)
        require(server.returncode == 0, "Isolated server did not exit normally")
        require(not any(home.rglob("rollout-*.jsonl")), "Unexpected persistent history")
    print(json.dumps({"seconds_to_first_absent_sample": measured, "rollouts": 0}))


if __name__ == "__main__":
    main()
