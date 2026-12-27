import json
import os
from pathlib import Path
import subprocess
import sys
from time import monotonic, sleep

import pytest

from pyteck.respecth import project_repository as repo
from pyteck.respecth.workspace_locks import acquire
from pyteck.respecth.workspace_protocol import WorkspaceLocked


def _start(code, *args):
    return subprocess.Popen([sys.executable, "-B", "-c", code, *map(str, args)],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, encoding="utf-8")


def _ready(child, marker):
    deadline = monotonic() + 20
    while not marker.exists() and child.poll() is None and monotonic() < deadline:
        sleep(.02)
    assert marker.exists(), child.communicate(input="", timeout=20)


def _finish(child, value="\n"):
    try:
        out, err = child.communicate(value, timeout=25)
        assert child.returncode == 0, (out, err)
        return out
    finally:
        if child.poll() is None:
            child.kill()
            child.communicate()


@pytest.mark.parametrize("owner_metadata", [b'{"pid":', b'{"pid":1,"created":0}'])
def test_cross_process_handle_ignores_pid_markers_and_waits_for_close(tmp_path, owner_metadata):
    lock = tmp_path / "test.lck"
    lock.write_bytes(owner_metadata)
    ready = tmp_path / "ready"
    child = _start("""
import sys, time
from pathlib import Path
from pyteck.respecth.workspace_locks import acquire
with acquire(sys.argv[1], 'shared', time.monotonic()):
    Path(sys.argv[2]).touch()
    input()
""", lock, ready)
    try:
        _ready(child, ready)
        with acquire(lock, "shared", monotonic()):
            pass
        started = monotonic()
        with pytest.raises(WorkspaceLocked, match="423"):
            acquire(lock, "exclusive", started + .12)
        assert monotonic() - started >= .12
    finally:
        _finish(child)
    with acquire(lock, "exclusive", monotonic()):
        if os.name == "nt":
            with pytest.raises(PermissionError):
                lock.unlink()
    assert lock.read_bytes() == owner_metadata


def test_process_crash_releases_the_lock_without_unlink(tmp_path):
    lock = tmp_path / "test.lck"
    lock.write_bytes(b"legacy metadata")
    ready = tmp_path / "ready"
    child = _start("""
import sys, time
from pathlib import Path
from pyteck.respecth.workspace_locks import acquire
with acquire(sys.argv[1], 'exclusive', time.monotonic()):
    Path(sys.argv[2]).touch()
    input()
""", lock, ready)
    try:
        _ready(child, ready)
        with pytest.raises(WorkspaceLocked):
            acquire(lock, "shared", monotonic())
    finally:
        child.kill()
        child.communicate(timeout=20)
    with acquire(lock, "exclusive", monotonic() + 3):
        pass
    assert lock.read_bytes() == b"legacy metadata"


@pytest.mark.parametrize("create", [True, False])
def test_cross_process_new_rename_or_two_renames_allow_one_name(tmp_path, create):
    a = repo.save_revision(tmp_path, "A", include_results=False).parent.parent
    b = repo.save_revision(tmp_path, "B", include_results=False).parent.parent
    code = """
import sys
from pathlib import Path
from pyteck.respecth import project_repository as repo
root, project, ready = sys.argv[1:]
Path(ready).touch()
input()
try:
    if project == 'new':
        repo.save_revision(root, 'Ｔarget', include_results=False)
    else:
        repo.rename_project(root, project, 'target', expected_revision='r000001')
except ValueError as e:
    print('duplicate' if '同名' in str(e) else str(e))
else:
    print('ok')
"""
    first = _start(code, tmp_path, "new" if create else a, tmp_path / "first")
    second = _start(code, tmp_path, b, tmp_path / "second")
    try:
        _ready(first, tmp_path / "first")
        _ready(second, tmp_path / "second")
        for child in (first, second):
            child.stdin.write("\n")
            child.stdin.flush()
        results = [_finish(first, None).strip(), _finish(second, None).strip()]
        assert sorted(results) == ["duplicate", "ok"]
        rows = repo.list_projects(tmp_path)
        assert sum(r["name"].casefold() == "target" for r in rows) == 1
    finally:
        for child in (first, second):
            if child.poll() is None:
                child.kill()
                child.communicate()


def test_cross_process_read_pin_defers_delete_until_actual_read_ends(tmp_path):
    previous = repo.save_revision(tmp_path, "A", config={"workers": 1}, include_results=False)
    project = previous.parent.parent
    ready = tmp_path / "ready"
    child = _start("""
import sys
from pathlib import Path
from pyteck.respecth.project_repository import pin_revision
with pin_revision(sys.argv[1], sys.argv[2]) as source:
    Path(sys.argv[3]).touch()
    input()
    assert (source / 'revision.json').is_file()
""", project, previous.name, ready)
    try:
        _ready(child, ready)
        current = repo.save_revision(tmp_path, project=project, expected_revision=previous.name,
                                     config={"workers": 2}, replace_snapshot=True, include_results=False)
        assert current != previous
        assert previous.exists()
        assert json.loads((project / "project.json").read_bytes())["cleanup_pending"] == [previous.name]
    finally:
        _finish(child)
    repo.save_revision(tmp_path, project=project, expected_revision=current.name,
                       config={"workers": 2}, replace_snapshot=True, include_results=False)
    assert not previous.exists()
    assert current.exists()
