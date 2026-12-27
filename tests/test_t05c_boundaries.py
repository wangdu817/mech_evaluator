"""Fail-first probes for the L2 transport and legacy entry boundaries."""
import hashlib
import json
import sys
from threading import Event, Thread

import pytest

from pyteck.respecth import cli, workspace_identity
from pyteck.respecth.runner import load_run
from pyteck.respecth.workspace_client import WorkspaceClient
from pyteck.respecth.workspace_protocol import MAX_BODY, WorkspaceError
from pyteck.respecth.workspace_service import Method, WorkspaceService


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(workspace_identity, "_platform_base", lambda: tmp_path)
    root = workspace_identity.active_workspace_parent() / "w"
    root.mkdir()
    monkeypatch.setenv("PYTECK_WORKSPACE", str(root))
    return root


def _manifest(output, status):
    output.mkdir()
    (output / "manifest.json").write_text(json.dumps({
        "status": status, "config": {}, "experiments": [], "cases": [], "results": [],
    }), encoding="utf-8")


def _hashes(root):
    return {path.relative_to(root): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in root.rglob("*") if path.is_file()}


def test_interrupted_read_does_not_recover(workspace):
    output = workspace / "interrupted"
    _manifest(output, "running")
    (output / "run.lock").write_text('{"pid": 2147483647, "thread": 1}', encoding="utf-8")
    before = _hashes(output)
    load_run(output)
    assert _hashes(output) == before


def test_cli_does_not_create_bare_cancel(workspace, monkeypatch):
    output = workspace / "batch"
    _manifest(output, "running")
    (output / "run.lock").touch()
    monkeypatch.setattr(sys, "argv", ["pyteck-respecth", "cancel", str(output)])
    try:
        cli.main()
    except SystemExit as error:
        assert error.code
    assert not (output / "CANCEL").exists()


def test_l2_starts_without_openssl(workspace, monkeypatch):
    monkeypatch.setenv("PATH", str(workspace))
    with WorkspaceService(workspace):
        assert WorkspaceClient(workspace).snapshot()["state"]["schema_version"] == 1


def test_oversize_response_rejected_by_server(workspace):
    methods = {"test.large": Method(lambda request, state: {"text": "x" * MAX_BODY})}
    with WorkspaceService(workspace, methods=methods):
        with pytest.raises(WorkspaceError, match="413 PayloadTooLarge"):
            WorkspaceClient(workspace).call("test.large")


@pytest.mark.parametrize("command", ["score", "redraw"])
def test_cli_postprocessing_never_writes_source(workspace, monkeypatch, command):
    output = workspace / "batch"
    _manifest(output, "completed")
    entered, release = Event(), Event()

    def exporting():
        (output / "run.lock").write_text('{"pid": 1, "thread": 1}', encoding="utf-8")
        entered.set()
        release.wait(15)

    def legacy_write(*args, **kwargs):
        if command == "score":
            return {"formal": {"mechanisms": []}}
        from pathlib import Path
        target = Path(args[2]["output"])
        target.mkdir(exist_ok=True)
        (target / "figure.txt").write_text("legacy write", encoding="utf-8")
        return []

    monkeypatch.setattr(cli, "evaluate_results", legacy_write, raising=False)
    monkeypatch.setattr(cli, "render_figures", legacy_write, raising=False)
    monkeypatch.setattr(cli, "export_results", lambda *_: None, raising=False)
    monkeypatch.setattr(sys, "argv", ["pyteck-respecth", command, str(output)])
    worker = Thread(target=exporting)
    worker.start()
    try:
        assert entered.wait(5)
        before = _hashes(output)
        try:
            cli.main()
        except SystemExit:
            pass
        assert _hashes(output) == before
    finally:
        release.set()
        worker.join()

def test_byte_budget_cuts_page_without_losing_tail(workspace):
    from pyteck.respecth.workspace_business import page
    from pyteck.respecth.workspace_protocol import encode

    rows = [{"index": i, "data": "x" * 20_000} for i in range(120)]
    version = "2" * 64
    methods = {"test.page": Method(lambda request, state: page(rows, version, request.params["payload"]))}
    with WorkspaceService(workspace, methods=methods) as service:
        client = WorkspaceClient(workspace)
        found, cursor = [], None
        while True:
            result = client.call("test.page", payload={"cursor": cursor})
            assert len(encode(result)) <= MAX_BODY
            assert len(result["items"]) < 120
            found.extend(item["index"] for item in result["items"])
            cursor = result["next_cursor"]
            if cursor is None:
                break
        assert found == list(range(120))
        with pytest.raises(WorkspaceError, match="413 PayloadTooLarge"):
            service.journal.append_event("Large", phase="test", reason="x" * MAX_BODY)
        assert client.snapshot()["last_event_seq"] == 0

