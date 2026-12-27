"""Local ownership context and the boundary for transitional file writers."""
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from pathlib import Path
import time

from .workspace_locks import acquire, workspace_lock
from .workspace_protocol import WorkspaceError

_owned_root = ContextVar("l2_owned_root", default=None)


def owned_root():
    return _owned_root.get()


@contextmanager
def service_writer(root):
    """Enter only from code running under WorkspaceService's lifetime lock."""
    token = _owned_root.set(Path(root).resolve())
    try:
        yield
    finally:
        _owned_root.reset(token)


def managed_root(path):
    path = Path(path).resolve()
    from .workspace_identity import _platform_base
    try:
        home = (_platform_base() / "PyTeCK-L2" / "workspaces").resolve()
    except (KeyError, OSError):
        home = None
    for candidate in (path, *path.parents):
        if home is not None and candidate.parent == home:
            return candidate
        marker = candidate / ".pyteck/state/l2/binding.json"
        if marker.is_file():
            return candidate
    return None


def require_writer(path):
    root = managed_root(path)
    if root is not None and root != owned_root():
        raise WorkspaceError("LegacyWriteDisabled", phase="lock",
                             message="Use the workspace L2 protocol for this operation.")


def legacy_write_guard(root):
    require_writer(root)
    if owned_root() == Path(root).resolve():
        return nullcontext()
    return acquire(workspace_lock(root), "shared", time.monotonic())


def contained(root, value, *, field, exists=False):
    if not isinstance(value, str) or not value:
        raise WorkspaceError("InvalidValue", phase="resource", field=field)
    try:
        path = Path(value)
        if path.is_absolute() or path.drive or path.root or ".." in path.parts:
            raise ValueError("Expected a workspace-relative reference")
        resolved = (root / path).resolve(strict=exists)
        if resolved == root or not resolved.is_relative_to(root):
            raise ValueError("Workspace reference escapes its owner")
        if any(":" in component for component in path.parts):
            raise ValueError("Alternate streams are forbidden")
    except (ValueError, OSError, RuntimeError) as error:
        raise WorkspaceError("Forbidden", phase="resource", field=field) from error
    return resolved


def relative_ref(root, value):
    path = Path(value).resolve()
    if path == root or not path.is_relative_to(root):
        raise ValueError("Select a resource inside this controlled workspace")
    return path.relative_to(root).as_posix()
