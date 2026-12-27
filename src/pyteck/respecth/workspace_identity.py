"""Local storage admission, private runtime directories and workspace binding."""
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import stat
import sys
import time
import uuid

from .atomic_io import atomic_json
from .workspace_locks import acquire
from .workspace_protocol import decode


try:
    from ntpath import isreserved as _windows_reserved_name
except ImportError:  # Python 3.12
    from pathlib import PureWindowsPath

    def _windows_reserved_name(name):
        return PureWindowsPath(name).is_reserved()


if os.name == "nt":
    from .workspace_locks import _api, _kernel, _close, _win_path, C, W

    _advapi = C.WinDLL("advapi32", use_last_error=True)
    _process = _api(_kernel, "GetCurrentProcess", W.HANDLE)
    _free = _api(_kernel, "LocalFree", C.c_void_p, C.c_void_p)
    _drive_type = _api(_kernel, "GetDriveTypeW", W.UINT, W.LPCWSTR)
    _volume_path = _api(_kernel, "GetVolumePathNameW", W.BOOL, W.LPCWSTR, W.LPWSTR, W.DWORD)
    _volume_info = _api(_kernel, "GetVolumeInformationW", W.BOOL, W.LPCWSTR, W.LPWSTR, W.DWORD,
                        C.c_void_p, C.c_void_p, C.c_void_p, W.LPWSTR, W.DWORD)
    _open_token = _api(_advapi, "OpenProcessToken", W.BOOL, W.HANDLE, W.DWORD, C.POINTER(W.HANDLE))
    _token_info = _api(_advapi, "GetTokenInformation", W.BOOL, W.HANDLE, C.c_int, C.c_void_p,
                       W.DWORD, C.POINTER(W.DWORD))
    _sid_string = _api(_advapi, "ConvertSidToStringSidW", W.BOOL, C.c_void_p, C.POINTER(W.LPWSTR))
    _to_sd = _api(_advapi, "ConvertStringSecurityDescriptorToSecurityDescriptorW", W.BOOL,
                  W.LPCWSTR, W.DWORD, C.POINTER(C.c_void_p), C.c_void_p)
    _from_sd = _api(_advapi, "ConvertSecurityDescriptorToStringSecurityDescriptorW", W.BOOL,
                    C.c_void_p, W.DWORD, W.DWORD, C.POINTER(W.LPWSTR), C.c_void_p)
    _file_sd = _api(_advapi, "GetFileSecurityW", W.BOOL, W.LPCWSTR, W.DWORD, C.c_void_p,
                    W.DWORD, C.POINTER(W.DWORD))

    class _SecurityAttributes(C.Structure):
        _fields_ = [("length", W.DWORD), ("descriptor", C.c_void_p), ("inherit", W.BOOL)]

    _mkdir = _api(_kernel, "CreateDirectoryW", W.BOOL, W.LPCWSTR, C.POINTER(_SecurityAttributes))

    def _checked(ok):
        if not ok:
            raise C.WinError(C.get_last_error())

    def _user_sid():
        handle = W.HANDLE()
        _checked(_open_token(_process(), 8, C.byref(handle)))
        try:
            size = W.DWORD()
            _token_info(handle, 1, None, 0, C.byref(size))
            buffer = C.create_string_buffer(size.value)
            _checked(_token_info(handle, 1, buffer, size, C.byref(size)))
            sid = W.LPWSTR()
            _checked(_sid_string(C.cast(buffer, C.POINTER(C.c_void_p))[0], C.byref(sid)))
            try:
                return sid.value
            finally:
                _free(sid)
        finally:
            _close(handle)

    def _private_windows_directory(path):
        sid = _user_sid()
        definition = f"O:{sid}D:P(A;OICI;FA;;;{sid})"
        descriptor = C.c_void_p()
        _checked(_to_sd(definition, 1, C.byref(descriptor), None))
        name = _win_path(path)
        try:
            attributes = _SecurityAttributes(C.sizeof(_SecurityAttributes), descriptor, False)
            if not _mkdir(name, C.byref(attributes)) and C.get_last_error() != 183:
                raise C.WinError(C.get_last_error())
        finally:
            _free(descriptor)
        _verify_windows_private(path, protected=True)

    def _verify_windows_private(path, *, protected=False):
        _plain_directory(path)
        sid = _user_sid()
        name = _win_path(path)
        required = W.DWORD()
        _file_sd(name, 5, None, 0, C.byref(required))
        buffer = C.create_string_buffer(required.value)
        _checked(_file_sd(name, 5, buffer, required, C.byref(required)))
        result = W.LPWSTR()
        _checked(_from_sd(buffer, 1, 5, C.byref(result), None))
        try:
            flags = "P" if protected else "(?:P)?(?:AI)?"
            inherited = "" if protected else "(?:ID)?"
            acl = rf"O:{re.escape(sid)}D:{flags}\(A;OICI{inherited};FA;;;{re.escape(sid)}\)"
            if not re.fullmatch(acl, result.value):
                raise PermissionError("Workspace directory does not have the required private DACL")
        finally:
            _free(result)

    def _certify_filesystem(path):
        volume = C.create_unicode_buffer(32768)
        fs = C.create_unicode_buffer(32)
        _checked(_volume_path(str(path), volume, len(volume)))
        if _drive_type(volume.value) != 3:
            raise ValueError("Workspace requires a fixed local disk")
        _checked(_volume_info(volume.value, None, 0, None, None, None, fs, len(fs)))
        if fs.value.upper() != "NTFS":
            raise ValueError("Workspace requires a certified NTFS volume")

    def _platform_base():
        return Path(os.environ["LOCALAPPDATA"])


elif sys.platform == "linux":
    def _certify_filesystem(path):
        mount_type = None
        longest = -1
        with open("/proc/self/mountinfo", encoding="utf-8") as mounts:
            for line in mounts:
                before, after = line.split(" - ", 1)
                mount = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), before.split()[4])
                if path.is_relative_to(mount) and len(mount) >= longest:
                    longest = len(mount)
                    mount_type = after.split()[0]
        if mount_type not in {"ext4", "xfs", "btrfs"}:
            raise ValueError("Workspace requires a certified local Linux filesystem")

    def _platform_base():
        return Path.home() / ".local" / "share"

else:
    def _certify_filesystem(path):
        raise ValueError("Unsupported workspace platform")


def _plain_directory(path):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or
            getattr(info, "st_file_attributes", 0) & 0x400):
        raise ValueError("Workspace layout contains a link or a non-directory")
    return info


def _private_directory(path):
    if os.name == "nt":
        _private_windows_directory(path)
    else:
        path.mkdir(mode=0o700, exist_ok=True)
        info = _plain_directory(path)
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PermissionError("Runtime directory must be private to the current user")
    _certify_filesystem(path)
    return path


def _verify_private_workspace_directory(path):
    if os.name == "nt":
        _verify_windows_private(path)
    else:
        info = _plain_directory(path)
        if info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise PermissionError("Workspace directory must be writable only by the current user")


def _local_path(path):
    requested = Path(path).absolute()
    if os.name == "nt":
        name = str(requested)
        if name.startswith("\\\\?\\"):
            name = name[4:]
            if name.casefold().startswith("unc\\"):
                raise ValueError("Remote and synchronization roots are archival only")
        if name.startswith("\\\\"):
            raise ValueError("Remote and synchronization roots are archival only")
        if _drive_type(Path(name).anchor) != 3:
            raise ValueError("Workspace requires a fixed local disk")
    if _sync_path(requested):
        raise ValueError("Remote and synchronization roots are archival only")
    path = requested.resolve(strict=True)
    if str(path).startswith("\\\\") or any(
        component.casefold().startswith(("onedrive", "baidusyncdisk", "dropbox", "icloud drive",
                                         "google drive"))
        for component in path.parts
    ):
        raise ValueError("Remote and synchronization roots are archival only")
    _certify_filesystem(path)
    return path


def runtime_root():
    """Runtime and durable machine binding live in the local user profile."""
    base = _platform_base()
    if not base.exists() and sys.platform == "linux":
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
    return _private_directory(_local_path(base) / "PyTeCK-L2")


def active_workspace_parent():
    """Each direct child is a separate active workspace; nested roots are invalid."""
    return _private_directory(runtime_root() / "workspaces")


@dataclass(frozen=True)
class WorkspaceIdentity:
    path: Path
    volume: int
    directory: int
    runtime: Path

    @property
    def key(self):
        return hashlib.sha256(f"{self.volume}:{self.directory}".encode("ascii")).hexdigest()

    @property
    def discovery(self):
        return self.runtime / "discovery" / f"{self.key}.json"

    @property
    def state_dir(self):
        return self.path / ".pyteck" / "state" / "l2"

    def credential(self, instance_id):
        if not re.fullmatch(r"[0-9a-f]{32}", instance_id):
            raise ValueError("Malformed service instance ID")
        return self.runtime / "secrets" / self.key / instance_id / "ticket.json"

    def ensure_state_directory(self):
        parent = self.path
        for name in (".pyteck", "state", "l2"):
            parent = parent / name
            # Python 3.13 special-cases 0700 on Windows, replacing inherited ACLs.
            mode = 0o777 if os.name == "nt" else 0o700
            parent.mkdir(mode=mode, exist_ok=True)
            _verify_private_workspace_directory(parent)
            _certify_filesystem(parent)
        for name in ("binding.json", "events.jsonl", "transactions.sqlite3",
                     "transactions.sqlite3-journal", "transactions.sqlite3-wal", "transactions.sqlite3-shm"):
            try:
                info = (parent / name).lstat()
            except FileNotFoundError:
                continue
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or getattr(info, "st_file_attributes", 0) & 0x400):
                raise ValueError("Workspace journal contains a link or a non-regular file")
        return parent

    def bind(self):
        """Under the lifetime workspace lock, validate or provision a local binding."""
        location = self.ensure_state_directory() / "binding.json"
        anchor = self.runtime / "machine.json"
        with acquire(self.runtime / "binding.lck", "exclusive", time.monotonic() + 2):
            if not anchor.exists():
                atomic_json(anchor, {"id": uuid.uuid4().hex})
            machine = decode(anchor.read_bytes())["id"]
        identity = {"machine": machine, "directory": self.directory, "volume": self.volume,
                    "path": os.path.normcase(str(self.path))}
        if location.exists():
            saved = decode(location.read_bytes())
            workspace_id = saved.get("workspace_id", "")
            if saved != {**identity, "workspace_id": workspace_id} or not re.fullmatch(
                r"[0-9a-f]{32}", workspace_id
            ):
                raise ValueError("Workspace copy or move requires explicit offline import and rebinding")
            return workspace_id
        if (self.state_dir / "transactions.sqlite3").exists():
            raise ValueError("A journal without its workspace binding requires offline recovery")
        workspace_id = uuid.uuid4().hex
        atomic_json(location, {**identity, "workspace_id": workspace_id})
        return workspace_id

    def prepare_runtime(self, instance_id):
        _private_directory(self.discovery.parent)
        secret_root = _private_directory(self.runtime / "secrets")
        secret_dir = _private_directory(secret_root / self.key)
        for old in secret_dir.iterdir():
            if re.fullmatch(r"[0-9a-f]{32}", old.name):
                _plain_directory(old)
                for name in ("ticket.json", "certificate.pem", "private.pem"):
                    (old / name).unlink(missing_ok=True)
                for stage in old.glob(".write-*.tmp"):
                    stage.unlink()
                old.rmdir()
        return _private_directory(secret_dir / instance_id)


def identify(root):
    path = _local_path(root)
    parent = active_workspace_parent()
    if path.parent != parent:
        raise ValueError("Active root must be a direct child of the private local workspace directory")
    _verify_private_workspace_directory(path)
    info = _plain_directory(path)
    if not info.st_ino:
        raise ValueError("Filesystem did not return a stable workspace directory ID")
    return WorkspaceIdentity(path, info.st_dev, info.st_ino, parent.parent)

_SYNC_NAMES = ("onedrive", "baidusyncdisk", "dropbox", "icloud drive", "google drive")
_SCRATCH_PROBE = "w12345678/a12345678-12345678/task-12345678-12345678/history_all_species.hdf5"


def _sync_path(path):
    return any(part.casefold().startswith(_SYNC_NAMES) for part in path.parts)


def _no_reparse_ancestors(path):
    for part in reversed((path, *path.parents)):
        _plain_directory(part)


def _scratch_relative(name):
    if (not isinstance(name, str) or not name or not name.isascii() or
            any(not re.fullmatch(r"[A-Za-z0-9_.-]+", part) or part in {".", ".."}
                or _windows_reserved_name(part) for part in name.split("/"))):
        raise ValueError("Scratch member must be a relative ASCII file path")
    return Path(name)


@dataclass(frozen=True)
class LocalPreferences:
    """Machine-local settings. Only the local process may construct these choices."""
    installation: str | None = None
    recent_directory: str | None = None
    max_workers: int | None = None
    memory_limit_bytes: int | None = None
    scratch_root: Path | None = None


def _scratch_root(root):
    return Path(root).absolute() if root is not None else _platform_base().absolute() / "PyTeCK-S"


def scratch_preflight(root=None, *, internal_path=_SCRATCH_PROBE, required_bytes=0, reserve_bytes=1024 * 1024):
    """Probe a local private root. Failures leave offline capabilities available."""
    from shutil import disk_usage
    from tempfile import TemporaryDirectory

    def deny(code, field):
        return {"can_compute": False, "reason": {"code": code, "field": field}}

    try:
        requested = _scratch_root(root)
    except (KeyError, OSError):
        return deny("NoPrivateRoot", "scratch_root")
    name = str(requested)
    if name.startswith("\\\\") or _sync_path(requested):
        return deny("NotLocal", "scratch_root")
    if not name.isascii():
        return deny("NonAscii", "scratch_root")
    if len(name) > 64:
        return deny("RootTooLong", "scratch_root")
    if type(required_bytes) is not int or required_bytes < 0 or type(reserve_bytes) is not int or reserve_bytes < 0:
        return deny("InvalidSpace", "required_bytes")
    try:
        member = _scratch_relative(internal_path)
    except ValueError:
        return deny("InvalidInternalPath", "internal_path")
    if len(str(requested / member)) > 200:
        return deny("InternalPathTooLong", "internal_path")
    try:
        if ".." in requested.parts:
            return deny("ReparseOrAlias", "scratch_root")
        _no_reparse_ancestors(requested.parent)
        local_parent = _local_path(requested.parent)
        if local_parent != requested.parent:
            return deny("ReparseOrAlias", "scratch_root")
        if root is None:
            _private_directory(requested)
        _no_reparse_ancestors(requested)
        final = _local_path(requested)
        if final != requested:
            return deny("ReparseOrAlias", "scratch_root")
        _verify_private_workspace_directory(final)
        free = disk_usage(final).free
        if free < required_bytes + reserve_bytes:
            return deny("InsufficientSpace", "required_bytes")
        # Use a unique path and a real write/read probe with the longest leaf.
        # Probe directory names fit inside the projected internal path budget.
        with TemporaryDirectory(prefix="probe-", dir=final) as probe:
            candidate = Path(probe) / member.name
            if len(str(candidate)) > 200:
                return deny("InternalPathTooLong", "internal_path")
            with candidate.open("xb") as stream:
                stream.write(b"PyTeCK")
                stream.flush()
                os.fsync(stream.fileno())
            if candidate.read_bytes() != b"PyTeCK":
                return deny("ReadbackFailed", "scratch_root")
    except PermissionError:
        return deny("PermissionDenied", "scratch_root")
    except ValueError as error:
        return deny("NotLocal" if "volume" in str(error) or "disk" in str(error) or "Remote" in str(error)
                    else "ReparseOrAlias", "scratch_root")
    except (OSError, RuntimeError):
        return deny("NoPrivateRoot", "scratch_root")
    return {"can_compute": True, "reason": None, "available_bytes": free,
            "root_length": len(str(final)), "internal_length": len(str(final / member))}


def scratch_directory(*, prefix, root=None, internal_path=_SCRATCH_PROBE, required_bytes=0):
    """Allocate an exclusive local calculation directory after admission."""
    from tempfile import TemporaryDirectory
    from .workspace_protocol import WorkspaceError

    result = scratch_preflight(root, internal_path=internal_path, required_bytes=required_bytes)
    if not result["can_compute"]:
        raise WorkspaceError("NotAvailable", phase="scratch", **result)
    return TemporaryDirectory(prefix=prefix, dir=_scratch_root(root))

