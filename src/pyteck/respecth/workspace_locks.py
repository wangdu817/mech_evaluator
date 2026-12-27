"""Stable OS-handle locks. Deadlines use the local monotonic clock."""
from contextlib import ExitStack, contextmanager
import errno
import os
import re
from pathlib import Path
import stat
import sys
import threading
import time

from .workspace_protocol import WorkspaceLocked


if os.name == "nt":
    import ctypes as C
    from ctypes import wintypes as W

    _kernel = C.WinDLL("kernel32", use_last_error=True)

    class _Overlapped(C.Structure):
        _fields_ = [("internal", C.c_size_t), ("internal_high", C.c_size_t),
                    ("offset", W.DWORD), ("offset_high", W.DWORD), ("event", W.HANDLE)]

    def _api(dll, name, result, *args):
        entry = getattr(dll, name)
        entry.restype, entry.argtypes = result, args
        return entry

    _create = _api(_kernel, "CreateFileW", W.HANDLE, W.LPCWSTR, W.DWORD, W.DWORD,
                   C.c_void_p, W.DWORD, W.DWORD, W.HANDLE)
    _close = _api(_kernel, "CloseHandle", W.BOOL, W.HANDLE)
    _lock = _api(_kernel, "LockFileEx", W.BOOL, W.HANDLE, W.DWORD, W.DWORD,
                 W.DWORD, W.DWORD, C.POINTER(_Overlapped))
    _unlock = _api(_kernel, "UnlockFileEx", W.BOOL, W.HANDLE, W.DWORD, W.DWORD,
                   W.DWORD, C.POINTER(_Overlapped))
    _attributes = _api(_kernel, "GetFileAttributesW", W.DWORD, W.LPCWSTR)

    def _win_path(path):
        value = str(path)
        if value.startswith("\\\\?\\"):
            return value
        if value.startswith("\\\\"):
            return "\\\\?\\UNC\\" + value[2:]
        return "\\\\?\\" + value

    def _open(path):
        filename = _win_path(path)
        # OPEN_ALWAYS with no inheritable security attributes and no delete sharing.
        handle = _create(filename, 0xC0000000, 3, None, 4, 0x00200080, None)
        if handle == C.c_void_p(-1).value:
            error = C.get_last_error()
            if error == 32:
                raise BlockingIOError(errno.EAGAIN, "lock file sharing violation")
            raise C.WinError(error)
        attributes = _attributes(filename)
        if attributes == 0xFFFFFFFF or attributes & 0x410:
            _close(handle)
            raise OSError("Lock resource is not a regular file")
        return handle

    def _try_lock(handle, exclusive):
        if _lock(handle, 1 | (2 if exclusive else 0), 0, 1, 0, C.byref(_Overlapped())):
            return True
        error = C.get_last_error()
        if error != 33:
            raise C.WinError(error)
        return False

    def _release(handle):
        if not _unlock(handle, 0, 1, 0, C.byref(_Overlapped())):
            raise C.WinError(C.get_last_error())

elif sys.platform == "linux":
    import fcntl

    _fork_lock = threading.Lock()
    _handles = set()

    def _child_close():
        # flock is tied to the open description. Close inherited duplicates
        # without LOCK_UN so the parent keeps its lock.
        for handle in _handles:
            os.close(handle)
        _handles.clear()
        _fork_lock.release()

    os.register_at_fork(before=_fork_lock.acquire, after_in_parent=_fork_lock.release,
                        after_in_child=_child_close)

    def _open(path):
        with _fork_lock:
            handle = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
            info = os.fstat(handle)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                os.close(handle)
                raise OSError("Lock resource is not a regular file")
            _handles.add(handle)
            return handle

    def _close(handle):
        with _fork_lock:
            _handles.remove(handle)
            os.close(handle)

    def _try_lock(handle, exclusive):
        try:
            fcntl.flock(handle, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True

    def _release(handle):
        fcntl.flock(handle, fcntl.LOCK_UN)


class Guard:
    def __init__(self, handle):
        self._handle = handle
        self._pid = os.getpid()

    def close(self):
        handle, self._handle = self._handle, None
        if handle is not None and self._pid == os.getpid():
            try:
                _release(handle)
            finally:
                _close(handle)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def acquire(resource, mode, deadline):
    """Acquire a fixed lock file; a deadline of now still allows one attempt."""
    if mode not in {"shared", "exclusive"}:
        raise ValueError("Unknown lock mode")
    if os.name != "nt" and sys.platform != "linux":
        raise OSError("Unsupported workspace lock platform")
    path = Path(resource).absolute()
    path.parent.mkdir(parents=True, exist_ok=True)
    delay = .005
    handle = None
    try:
        while True:
            if handle is None:
                try:
                    handle = _open(path)
                except BlockingIOError:
                    pass
            if handle is not None and _try_lock(handle, mode == "exclusive"):
                return Guard(handle)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise WorkspaceLocked()
            time.sleep(min(remaining, delay))
            delay = min(delay * 2, .05)
    except BaseException:
        if handle is not None:
            _close(handle)
        raise


def workspace_lock(root):
    return Path(root).resolve() / ".pyteck/state/l2-workspace.lck"


def project_lock(root, project_id):
    if not re.fullmatch(r"[0-9a-f]{32}", project_id):
        raise ValueError("Invalid project lock identity")
    return workspace_lock(root).parent / "project-locks" / "projects" / (project_id + ".lck")


def run_lock(root, output):
    """All aliases for the same physical output map to one fixed run guard."""
    root = Path(root).resolve(strict=True)
    output = Path(output).resolve(strict=True)
    if output == root or not output.is_relative_to(root):
        raise ValueError("Run output is outside the workspace")
    info = output.stat()
    if not stat.S_ISDIR(info.st_mode) or not info.st_ino or info.st_dev != root.stat().st_dev:
        raise ValueError("Run output requires a stable directory ID on the workspace volume")
    key = f"{info.st_dev:x}-{info.st_ino:x}.lck"
    return workspace_lock(root).parent / "run-locks" / key


@contextmanager
def ordered_guards(resources, deadline):
    """Acquire caller-selected locks in workspace, catalog, sorted project, run, generation order."""
    with ExitStack() as stack:
        for path, mode in resources:
            stack.enter_context(acquire(path, mode, deadline))
        yield
