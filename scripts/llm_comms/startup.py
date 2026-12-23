"""Shared, nonblocking SessionStart integration (standard library only)."""

import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import uuid

from host_os import DETACHED, WINDOWS, check_alive, lock_exclusive, open_lock
from presentation import mark_instructions, session_instructions
from runtime_socket import private_socket_path


DIRECTORY = Path(__file__).resolve().parent


def machine():
    try:
        config = json.loads((Path.home() / ".tjai/config.json").read_text())
    except (OSError, ValueError):
        config = {}
    return config.get("location_name") or socket.gethostname(), config


def native_owner(client):
    """Find our own native ancestor, without inspecting other process environments."""
    if WINDOWS:  # No ps. Claude Code gives its hooks its own process id.
        pid = os.environ.get("CLAUDE_PID", "") if client == "claude" else ""
        return int(pid) if pid.isdigit() else None
    pid = os.getppid()
    for _ in range(8):
        try:
            result = subprocess.check_output(["ps", "-p", str(pid), "-o", "ppid=", "-o", "comm="], text=True)
            parent, command = result.strip().split(None, 1)
        except (OSError, ValueError, subprocess.CalledProcessError):
            return None
        if Path(command).name == client:
            return pid
        pid = int(parent)
        if pid <= 1:
            break
    return None


def claude_record(native_id):
    for path in (Path.home() / ".claude/sessions").glob("*.json"):
        try:
            record = json.loads(path.read_text())
            if record.get("sessionId") == native_id:
                check_alive(record["pid"])
                return record
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return {}


def session_id_for(client, native_id, host=None):
    """The TJAI registration id: stable for client, host and native session id."""
    host = host or machine()[0]
    return str(uuid.uuid5(uuid.NAMESPACE_URL, json.dumps(["tjai:llm", client, host, native_id])))


def start(client, data, host=None, *, context_loaded=False):
    if os.environ.get("TJAI_ACTION_ID") and not os.environ.get("TJAI_COMMS_TEST"):
        return ""  # Scheduled research/action workers are not interactive peers.
    native_id = (data.get("session_id") or data.get("conversationId")  # Antigravity
                 or os.environ.get("CODEX_THREAD_ID", ""))
    try:
        uuid.UUID(native_id)
    except (ValueError, TypeError, AttributeError):
        return ""
    location, config = machine()
    host = host or location
    cwd = data.get("cwd") or next(iter(data.get("workspacePaths") or []), "") or os.getcwd()
    record = claude_record(native_id) if client == "claude" else {}
    native_socket = (os.environ.get("CLAUDE_CODE_MESSAGING_SOCKET") or record.get("messagingSocketPath", "")) if client == "claude" else os.environ.get("TJAI_CODEX_SOCKET", "")
    pid = record.get("pid") or data.get("owner_pid") or native_owner("agy" if client == "antigravity" else client)
    # A name asked for — by the host's config, by the launcher's environment, or by the client
    # itself — is a base: the registry numbers it among live peers (deep -> deep-1, deep-2 …), so
    # the same harness can run twice without two sessions answering to one name. With no name asked
    # for, the derived default stands exactly as it was.
    if client == "antigravity":
        from antigravity_queue import name_file
        try:
            record = {"name": name_file(native_id).read_text().strip()}
        except FileNotFoundError:
            pass
    asked = (
        record.get("name")
        or data.get("session_name")
        or os.environ.get("TJAI_SESSION_NAME")
        or (config.get("session_name") if isinstance(config, dict) else "")
        or ""
    ).strip()
    name = asked or f"{host}-{client}-{native_id[-8:]}"
    model = data.get("model") or data.get("modelName") or ""
    if isinstance(model, dict):
        model = model.get("id") or model.get("display_name") or ""
    transcript = data.get("transcript_path") or ""  # Claude: the live model is read from here
    session_id = session_id_for(client, native_id, host)
    transport = (client if native_socket else "codex_queue" if client == "codex"
                 else "antigravity_queue" if client == "antigravity" else None)
    if not transport or not pid:
        return "TJAI communications could not find this client's live inbox/owner; inspect ~/.tjai/comms."
    if client == "codex" and native_socket:
        try:
            private_socket_path(native_socket)
        except FileNotFoundError:
            pass  # SessionStart may precede socket publication; the bridge retries.
        except (OSError, ValueError) as exc:
            return f"TJAI communications socket validation failed: {exc}. Registration and delivery are not confirmed; inspect ~/.tjai/comms."
    resources = config.get("comms_resources", [])
    if not isinstance(resources, list):
        resources = []
    resources = sorted(set([f"host:{host}", *resources,
                           *filter(None, os.environ.get("TJAI_COMMS_RESOURCES", "").split(","))]))
    directory = Path.home() / ".tjai/comms"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    identity = hashlib.sha256(f"{client}:{host}:{native_id}".encode()).hexdigest()
    with open_lock(directory / f"{identity}.lock") as lock:
        try:
            lock_exclusive(lock)
        except BlockingIOError:
            running = True
        else:
            running = False
    if not running:
        python = os.environ.get("TJAI_COMMS_PYTHON") or sys.executable
        command = [python, str(DIRECTORY / "bridge.py"), "--client", transport,
                   "--native-id", native_id, "--host", host, "--name", name,
                   "--cwd", cwd, "--model", model, "--socket", native_socket, "--pid", str(pid),
                   "--transcript", transcript]
        if asked:
            command.append("--instances")
        for resource in resources:
            command.extend(["--resource", resource])
        with open(directory / f"{session_id}.log", "a") as log:
            subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=log, **DETACHED)
    capability = ("native inbox transport selected" if native_socket else
                  "hook delivery selected (peer messages arrive before the next model call)" if client == "antigravity" else
                  "native queue transport selected (delivery at the next input boundary)")
    status = ("A receiver process holds this session's lock." if running else
              "Receiver launch requested; registration and delivery are not yet confirmed.")
    if context_loaded:
        mark_instructions(session_id)
    return (f"## TJAI peer communications\n\nName `{name}`; host `{host}`; {capability}. "
            f"{status} Registration, delivery and errors are recorded in `{directory / f'{session_id}.log'}`. "
            "For shared work, use TJAI messaging so Claude-only native conversations do not omit other clients. "
            + session_instructions(session_id))


if __name__ == "__main__":
    data = json.load(sys.stdin)
    print(start(sys.argv[1], data))
