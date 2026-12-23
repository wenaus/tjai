"""Deliver a peer message to an explicitly selected local Claude Code inbox.

The socket is documented by Anthropic; the user-frame format was checked against
Claude Code 2.1.268. On Windows the inbox is a named pipe that takes the same
frames. A successful write is not a delivery acknowledgment.
"""

import argparse
import json
import os
from pathlib import Path
import socket
import stat
import sys
import uuid

from host_os import WINDOWS, write_pipe
from presentation import envelope


def check_socket(path):
    info = path.lstat()
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
        raise ValueError("Select a Claude inbox socket owned by the current user")
    if info.st_mode & 0o077:
        raise ValueError("The Claude inbox socket must be private to its owner")


def send(socket_path, session_id, text, sender, message_id, token=None, pid=None):
    """Write one message. On Windows pid, the Claude process, identifies the inbox pipe."""
    if not WINDOWS:
        check_socket(Path(socket_path))
    elif not pid:
        raise ValueError("Windows delivery requires the process id of the Claude session")
    if not text.strip():
        raise ValueError("Message is empty")
    uuid.UUID(session_id)
    uuid.UUID(message_id)
    # "next" waits for the turn's next boundary. "now" aborts the turn, and an
    # aborted question or tool reads to the model as the operator's refusal.
    frame = {"type": "user", "session_id": session_id, "uuid": message_id,
             "msg_id": message_id, "from": sender, "priority": "next",
             "message": {"role": "user", "content": envelope(text, message_id)}}
    payload = (json.dumps(frame) + "\n").encode()
    if len(payload) > 65536:
        raise ValueError("Peer messages are limited to 64 KiB")
    if token:
        payload = (json.dumps({"type": "auth", "token": token}) + "\n").encode() + payload
    if WINDOWS:
        write_pipe(socket_path, payload, pid)
    else:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stream:
            stream.settimeout(5)
            stream.connect(socket_path)
            stream.sendall(payload)
    return {"message_id": message_id, "session_id": session_id,
            "state": "written_to_transport"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", required=True)
    parser.add_argument("--session", required=True)
    parser.add_argument("--sender", required=True)
    parser.add_argument("--message-file", required=True, help="UTF-8 file, or - for stdin")
    parser.add_argument("--message-id", default=str(uuid.uuid4()))
    parser.add_argument("--pid", type=int, help="Claude process that owns the inbox; required on Windows")
    args = parser.parse_args()
    try:
        text = sys.stdin.read() if args.message_file == "-" else Path(args.message_file).read_text()
        print(json.dumps(send(args.socket, args.session, text, args.sender, args.message_id,
                              pid=args.pid)))
    except (OSError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
