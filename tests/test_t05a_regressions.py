import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, local

from pyteck.respecth import atomic_io, project_repository, solvers, ui_state


def test_two_json_writers_get_independent_staging(tmp_path, monkeypatch):
    target = tmp_path / "manifest.json"
    sources = []
    seen = local()
    barrier = Barrier(5, timeout=10)
    replace = Path.replace

    def synchronized(source, destination):
        if destination == target and not getattr(seen, 'arrived', False):
            seen.arrived = True
            sources.append(source)
            barrier.wait()
            assert len(set(sources)) == 5
        return replace(source, destination)

    monkeypatch.setattr(Path, "replace", synchronized)
    with ThreadPoolExecutor(5) as pool:
        list(pool.map(lambda n: (atomic_io.atomic_json if n % 2 else solvers.atomic_json)(
            target, {"writer": n}), range(5)))
    assert json.loads(target.read_text())["writer"] in range(5)
    assert list(tmp_path.iterdir()) == [target]


def test_half_written_project_marker_has_no_write_authority(tmp_path):
    lock = tmp_path / ".pyteck/state/project-locks/repository/.write.lock"
    lock.parent.mkdir(parents=True)
    lock.write_bytes(b'{"pid":')
    project = project_repository.save_revision(tmp_path, "Alpha", include_results=False)
    assert project.is_dir()
    assert lock.read_bytes() == b'{"pid":'


def test_half_written_session_marker_has_no_write_authority(tmp_path):
    path = ui_state.state_path(tmp_path, "one")
    path.parent.mkdir(parents=True)
    marker = path.with_suffix(".json.lock")
    marker.write_bytes(b'{"pid":')
    assert ui_state.save_durable_state(path, {})["revision"] == 1
    assert marker.read_bytes() == b'{"pid":'