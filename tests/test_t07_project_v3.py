import hashlib
import json
from pathlib import Path

import pytest

from pyteck.respecth import project_repository as repo


def test_v3_pointer_and_simulation_isolation(tmp_path):
    rev = repo.save_revision(tmp_path, "Shared", config={})
    marker = rev.parents[1] / "project.json"
    document = json.loads(marker.read_text(encoding="utf-8"))
    assert document["schema_version"] == 3
    first = document["active_simulation_id"]
    update = {"name": "Other", "settings": {"solver": {"rtol": "bad"}}}
    rev = repo.save_revision(tmp_path, project=document["project_id"],
                             expected_revision=document["revision"], simulation=update)
    saved = repo.open_project(rev.parents[1])
    assert len(saved["simulations"]) == 2
    assert saved["simulations"][0]["simulation_id"] == first
    assert saved["simulations"][0]["settings"] == {}
    assert saved["simulations"][1]["settings"] == update["settings"]


def test_legacy_unknown_selection_and_upgrade_preserve_files(tmp_path):
    project = tmp_path / "projects" / "legacy"
    rev = project / "revisions" / "r000001"
    rev.mkdir(parents=True)
    (rev / "draft.yaml").write_text("workers: 1", encoding="utf-8")
    repo.atomic_json(rev / "revision.json", {"schema_version": 2, "project_id": "legacy",
                                            "revision_id": rev.name, "attachments": []})
    repo.atomic_json(project / "project.json", {"schema_version": 2, "project_id": "legacy",
                  "name": "Old", "latest_revision": rev.name, "revisions": [{"id": rev.name}]})
    before = {p.relative_to(project): hashlib.sha256(p.read_bytes()).hexdigest()
              for p in project.rglob("*") if p.is_file()}
    view = repo.open_project(project)
    assert view["read_only"] is True
    assert view["simulations"][0]["selection"] == {"status": "unknown"}
    upgraded = repo.save_project_as(tmp_path, project, "Upgraded")
    assert repo.open_project(upgraded)["schema_version"] == 3
    assert before == {p.relative_to(project): hashlib.sha256(p.read_bytes()).hexdigest()
                      for p in project.rglob("*") if p.is_file()}


def test_settings_scope_diff_and_no_embedded_paths():
    from pyteck.respecth.yaml_io import dump_settings, preview_settings

    settings = {"backend": "cantera", "solver": {"rtol": 1e-7},
                "scope": ["missing"], "mechanism": "SECRET/raw", "output": "PRIVATE"}
    document = dump_settings(settings)
    assert "SECRET" not in document and "PRIVATE" not in document
    preview = preview_settings(document, {"backend": "cantera", "solver": {"rtol": 1e-6}})
    assert preview["unmapped_references"] == ["missing"]
    assert any(item["field"] == "solver.rtol" for item in preview["differences"])


def _request(method="project.update"):
    from pyteck.respecth.workspace_protocol import Request

    params = dict.fromkeys(("project_id", "simulation_id", "plan_id", "run_id", "attempt_id"))
    params.update(idempotency_key="save-1", request_id="req")
    return Request(method, params)


@pytest.mark.parametrize("point", ["before_commit", "pointer", "projection"])
def test_sqlite_publication_recovery(tmp_path, monkeypatch, point):
    import sqlite3
    from functools import partial

    from pyteck.respecth.workspace_events import WorkspaceJournal
    from pyteck.respecth.workspace_protocol import WorkspaceError

    state = tmp_path / "journal"
    state.mkdir()
    rev = repo.save_revision(tmp_path, "Original")
    project = rev.parents[1]
    publish = partial(repo.replay_project_publication, tmp_path)
    journal = WorkspaceJournal(state, "workspace", publish_project=publish)
    request = _request()

    def change(_, txn):
        saved = repo.save_revision(tmp_path, project=project.name, expected_revision=rev.name,
                                   simulation={"name": "New draft"}, transaction=txn)
        txn.emit("Updated", phase="project")
        return {"revision": saved.name}

    def fail(*_):
        raise OSError("injected write failure")

    with monkeypatch.context() as ctx:
        if point == "before_commit":
            journal._db.execute("CREATE TRIGGER fail_receipt BEFORE INSERT ON receipts "
                                "BEGIN SELECT RAISE(ABORT, 'injected'); END")
            expected = sqlite3.IntegrityError
        else:
            ctx.setattr(journal, "_publish_project" if point == "pointer" else "_check_projection", fail)
            expected = WorkspaceError
        with pytest.raises(expected):
            journal.commit("user", request, change)
        current = repo.open_project(project)
        assert len(current["simulations"]) == (2 if point == "projection" else 1)
    if point == "before_commit":
        journal._db.execute("DROP TRIGGER fail_receipt")
    journal.close()
    journal = WorkspaceJournal(state, "workspace", publish_project=publish)
    try:
        receipt = journal.receipt("user", request.method, "save-1")
        if point == "before_commit":
            assert receipt is None
            assert list((project / "revisions").iterdir()) == [rev]
            assert journal.snapshot()["last_event_seq"] == 0
        else:
            assert receipt == {"status": 200, "receipt": {"result": {"revision": "r000002"}}}
            assert len(repo.open_project(project)["simulations"]) == 2
            assert journal.snapshot()["last_event_seq"] == 1
            assert len(journal.path.read_text().splitlines()) == 1
            assert journal.commit("user", request, lambda *_: pytest.fail("Receipt was replayed as a write"))[0] == 200
    finally:
        journal.close()


def test_l2_revision_domains_and_zero_side_effects(tmp_path, monkeypatch):
    from pyteck.respecth import workspace_identity as identity
    from pyteck.respecth.workspace_client import WorkspaceClient
    from pyteck.respecth.workspace_entry import write
    from pyteck.respecth.workspace_protocol import WorkspaceError
    from pyteck.respecth.workspace_service import WorkspaceService

    monkeypatch.setattr(identity, "_platform_base", lambda: tmp_path)
    root = identity.active_workspace_parent() / "w"
    identity._private_directory(root)
    with WorkspaceService(root):
        client = WorkspaceClient(root)
        initial = write(client, "project.update", payload={"name": "Project"})
        project = initial["project_id"]
        first = client.open_project(project)
        result = client.save_simulation(project, first["revision"], {"name": "New draft"},
                                        idempotency_key="new-draft")
        ledger = client.snapshot()["last_event_seq"]
        with pytest.raises(WorkspaceError, match="409 RevisionConflict"):
            client.save_simulation(project, first["revision"], {"name": "Too late"},
                                   idempotency_key="stale-draft")
        with pytest.raises(WorkspaceError, match="409 RevisionConflict"):
            client.save_simulation(project, result["revision"], {"name": "Missing sim revision"},
                                   simulation_id=result["simulation_id"], idempotency_key="missing-sim-rev")
        assert client.snapshot()["last_event_seq"] == ledger
        actual = client.open_project(project)
        target = next(row for row in actual["items"] if row["simulation_id"] == result["simulation_id"])
        assert target["name"] == "New draft"
        renamed = write(client, "project.rename", project_id=project, expected_revision=result["revision"],
                        payload={"name": "Renamed"})
        assert renamed["logical_revision"] != result["revision"]
        again = client.open_project(project)
        assert again["items"] == actual["items"]


def test_double_rename_and_stale_revision_are_serialized(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    projects = [repo.save_revision(tmp_path, name) for name in ("First", "Other")]
    ready = Barrier(2)

    def rename(rev):
        ready.wait(timeout=10)
        try:
            repo.rename_project(tmp_path, rev.parents[1].name, "Contested", expected_revision=rev.name)
        except ValueError as error:
            return str(error)
        return "published"

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(rename, projects))
    assert outcomes.count("published") == 1
    assert [item["name"] for item in repo.list_projects(tmp_path)].count("Contested") == 1


def test_history_binding_path_is_never_rewritten(tmp_path):
    bindings = {field: {"path": str(tmp_path / "history.h5"), "data": [1, 2]}
                for field in repo._BINDINGS}
    source = {**bindings, "history_path": str(tmp_path / "history.h5")}
    projected = repo._rewrite_paths(source, [(str(tmp_path), "@revision/runs/main")])
    assert {key: projected[key] for key in bindings} == bindings
    assert projected["history_path"] == "@revision/runs/main/history.h5"
