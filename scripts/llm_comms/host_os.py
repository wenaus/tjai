"""Process, lock and inbox primitives of the receivers, on POSIX and Windows (standard library only)."""

import os
import subprocess
import time

WINDOWS = os.name == "nt"

if WINDOWS:
    import _winapi
    import ctypes
    from ctypes import wintypes
    import msvcrt

    SYNCHRONIZE = 0x00100000
    ERROR_INVALID_PARAMETER = 87  # OpenProcess: no such process
    ERROR_PIPE_BUSY = 231
    # Popen arguments for a process that outlives the hook that starts it, without a console window.
    DETACHED = {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
else:
    import fcntl

    DETACHED = {"start_new_session": True}


def check_alive(pid):
    """Raise ProcessLookupError unless pid is running. On Windows os.kill(pid, 0) sends Ctrl+C."""
    if not WINDOWS:
        os.kill(pid, 0)
        return
    try:
        handle = _winapi.OpenProcess(SYNCHRONIZE, False, pid)
    except OSError as exc:
        if exc.winerror == ERROR_INVALID_PARAMETER:
            raise ProcessLookupError(f"No process {pid}") from exc
        raise
    try:
        if _winapi.WaitForSingleObject(handle, 0) == _winapi.WAIT_OBJECT_0:
            raise ProcessLookupError(f"Process {pid} has exited")
    finally:
        _winapi.CloseHandle(handle)


def open_lock(path):
    """Open a lock file that only its owner can read."""
    fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    return os.fdopen(fd, "w")


def lock_exclusive(handle):
    """Lock an open file until it closes; raise BlockingIOError when another process holds it."""
    if not WINDOWS:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return
    try:
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    except PermissionError as exc:
        raise BlockingIOError(exc.errno, "The lock is held by another process") from exc


def write_pipe(path, payload, server_pid, timeout=5):
    """Write to the named pipe that process server_pid serves (Windows only)."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            pipe = _winapi.CreateFile(path, _winapi.GENERIC_READ | _winapi.GENERIC_WRITE, 0, _winapi.NULL,
                                      _winapi.OPEN_EXISTING, _winapi.FILE_FLAG_OVERLAPPED, _winapi.NULL)
            break
        except OSError as exc:
            if exc.winerror != ERROR_PIPE_BUSY or time.monotonic() > deadline:
                raise
            time.sleep(0.05)
    try:
        # A pipe has no owner or mode to check, as a socket has: its server identifies it.
        owner = wintypes.ULONG()
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        if not kernel32.GetNamedPipeServerProcessId(wintypes.HANDLE(pipe), ctypes.byref(owner)):
            raise ctypes.WinError(ctypes.get_last_error())
        if owner.value != server_pid:
            raise ValueError(f"The inbox pipe belongs to process {owner.value}, not {server_pid}")
        operation, _ = _winapi.WriteFile(pipe, payload, overlapped=True)
        remaining = max(0, int((deadline - time.monotonic()) * 1000))
        if _winapi.WaitForSingleObject(operation.event, remaining) != _winapi.WAIT_OBJECT_0:
            operation.cancel()
            raise TimeoutError("The inbox pipe did not accept the message in time")
        written, _ = operation.GetOverlappedResult(True)
        if written != len(payload):
            raise OSError(f"The inbox pipe accepted {written} of {len(payload)} bytes")
    finally:
        _winapi.CloseHandle(pipe)
