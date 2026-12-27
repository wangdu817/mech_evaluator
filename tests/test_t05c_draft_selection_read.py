"""Exercise registered selection recovery through independent TLS clients."""
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from urllib.error import URLError
import xml.etree.ElementTree as ET

import pytest

from pyteck.respecth import workspace_identity
from pyteck.respecth.workspace_client import StaleDiscovery, WorkspaceClient
from pyteck.respecth.workspace_entry import apply_config, connect, write
from pyteck.respecth.workspace_protocol import MAX_BODY, WorkspaceError, decode


_GENERATION = ("edit_seq", "draft_ref", "scope_version")
_EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "respecth"


class MeasuredClient(WorkspaceClient):
    def _decode_response(self, response):
        body = response.read(MAX_BODY + 1)
        self.response_bytes = len(body)
        assert self.response_bytes == int(response.headers["Content-Length"]) < MAX_BODY
        return decode(body)


def _generation(receipt):
    return {field: receipt[field] for field in _GENERATION}


@pytest.fixture
def workspace(tmp_path_factory, monkeypatch):
    tmp_path = tmp_path_factory.mktemp("p1")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("PYTECK_T05CP1_TEST_PROFILE", str(tmp_path))
    monkeypatch.setattr(workspace_identity, "_platform_base", lambda: tmp_path)
    root = workspace_identity.active_workspace_parent() / "w"
    root.mkdir()
    inputs = root / "in"
    inputs.mkdir()
    xml, mech = inputs / "test.xml", inputs / "m.yaml"
    shutil.copyfile(_EXAMPLES / "synthetic-jsr.xml", xml)
    shutil.copyfile(_EXAMPLES / "mechanisms" / "h2o2.yaml", mech)
    shutil.copyfile(mech, inputs / "other.yaml")
    config = {
        "schema_version": 2, "datasets": [str(xml)],
        "mechanisms": [{"id": "m", "path": str(mech)},
                       {"id": "other", "path": str(inputs / "other.yaml")}],
        "output": str(root / "results" / "run"),
        "workers": 1, "grid": {"enabled": False},
    }
    _select(config, [0], ["m"])
    return root, config


def _select(config, indices, mechanisms):
    xml = Path(config["datasets"][0])
    config["selector"] = {
        "datasets": [{"path": str(xml), "sha256": hashlib.sha256(xml.read_bytes()).hexdigest(),
                      "groups": {"dg1": indices}}] if indices else [],
        "mechanisms": mechanisms,
    }


@contextmanager
def _service(root):
    command = [sys.executable, "-B", "-m", "pyteck.respecth.workspace_service", str(root)]
    if sys.platform != "win32":
        command[2:4] = ["-c", (
            "import os, runpy; from pathlib import Path; "
            "from pyteck.respecth import workspace_identity; "
            "workspace_identity._platform_base = lambda: Path(os.environ['PYTECK_T05CP1_TEST_PROFILE']); "
            "runpy.run_module('pyteck.respecth.workspace_service', run_name='__main__')"
        )]
    log = root / "service.log"
    with log.open("ab") as output:
        child = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=output, stderr=output)
        client = MeasuredClient(root, timeout=30)
        try:
            deadline = time.monotonic() + 40
            while time.monotonic() < deadline and child.poll() is None:
                try:
                    client.snapshot()
                except (FileNotFoundError, URLError, ConnectionRefusedError, StaleDiscovery):
                    time.sleep(.1)
                else:
                    break
            else:
                pytest.fail(f"TLS service did not start: {log.read_text(encoding='utf-8')}")
            print(json.dumps({"service_pid": child.pid, "root": str(root)}, sort_keys=True), flush=True)
            yield client
            write(client, "workspace.stop_idle")
            assert child.wait(timeout=15) == 0
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=10)


def _child(root, command, identity, options):
    process = subprocess.run(
        [sys.executable, "-B", str(Path(__file__).resolve()), str(root), command],
        input=json.dumps({"identity": identity, "options": options}),
        capture_output=True, encoding="utf-8", timeout=75, check=False,
    )
    assert process.returncode == 0, process.stderr
    result = json.loads(process.stdout)
    assert result["pid"] != os.getpid()
    print(process.stdout.strip(), flush=True)
    return result


def _saved_simulation(client, config):
    seed = apply_config(client, config, simulation_id="B")
    saved = write(client, "project.save", payload={"draft_ref": seed["draft_ref"], "name": "T05c-P1"})
    (simulation,) = client.open_project(saved["project_id"])["items"]
    return {"project_id": saved["project_id"], "simulation_id": simulation["simulation_id"]}


def _scope_rows(client, identity, version):
    pending, rows = ["root"], []
    while pending:
        reply = client.call("scope.page", **identity,
                            payload={"parent_id": pending.pop(), "scope_version": version})
        assert reply["next_cursor"] is None
        for node in reply["items"]:
            if node["row"]:
                rows.append(node["row"])
            if node["child_count"]:
                pending.append(node["id"])
    return sorted(rows, key=lambda row: row["point_index"])


def _delta(draft, rows, mechanisms):
    return {"edit_seq": draft["edit_seq"] + 1, "draft": {
        "base_ref": draft["draft_ref"], "rows": rows, "mechanism_ids": mechanisms, "settings": {},
    }}


def _assert_page(reply, identity, draft, revision, rows, mechanisms):
    assert reply["status"] == 200, reply
    result = reply["result"]
    assert {key: result[key] for key in identity} == identity
    assert _generation(result) == _generation(draft)
    assert result["project_revision"] == revision
    assert result["selection_state"] == "known" and result["selection_known"] is True
    assert result["rows"] == rows and result["mechanisms"] == mechanisms
    assert (result["offset"], result["total"], result["has_more"]) == (0, len(rows), False)
    return result


def _plan(client, identity, draft):
    try:
        head = write(client, "plan.check", **identity, expected_revision=draft["expected_revision"],
                     payload={"edit_seq": draft["edit_seq"]})
        keys = {field: head[field] for field in ("expected_revision", "plan_id", "config_digest")}
        tasks = client.call("plan.page", **identity, **keys)["items"]
    except WorkspaceError as error:
        pytest.fail(str(error.details), pytrace=False)
    print(json.dumps({"checked_plan": head["plan_id"], "edit_seq": head["edit_seq"],
                      "source_rows": [row for task in tasks for row in task["source_rows"]],
                      "mechanism_ids": [task["mechanism_id"] for task in tasks]}, sort_keys=True), flush=True)
    return tasks


def test_saved_simulation_row_switch_and_concurrent_cli(workspace):
    root, config = workspace
    with _service(root) as client:
        identity = _saved_simulation(client, config)
        published = client.open_project(identity["project_id"])
        assert published["items"][0]["draft"]["selector"]["datasets"][0]["groups"] == {"dg1": [0]}
        revision = published["revision"]
        draft = apply_config(client, config, **identity)
        rows = _scope_rows(client, identity, draft["scope_version"])
        assert [row["point_index"] for row in rows] == [0, 1]

        for row in rows:
            draft = write(client, "draft.apply", **identity, expected_revision=draft["expected_revision"],
                          payload=_delta(draft, [row], ["m"]))
            before = client.snapshot()
            assert before["state"]["simulations"][0]["plan_id"] is None
            reply = _child(root, "read", identity, _generation(draft))
            result = _assert_page(reply, identity, draft, revision, [row], ["m"])
            after = client.snapshot()
            assert after == before
            print(json.dumps({"before_read": before["state"]["simulations"][0],
                              "after_read": after["state"]["simulations"][0],
                              "watermark_before": before["last_event_seq"],
                              "watermark_after": after["last_event_seq"]}, sort_keys=True), flush=True)
            tasks = _plan(client, identity, draft)
            assert [source for task in tasks for source in task["source_rows"]] == result["rows"]

        before = client.snapshot()
        _assert_page(_child(root, "read", identity, {"project_revision": revision}),
                     identity, draft, revision, [rows[1]], ["m"])
        assert before["state"]["simulations"][0]["plan_id"]
        assert client.snapshot() == before

        empty = write(client, "draft.apply", **identity, expected_revision=draft["expected_revision"],
                      payload=_delta(draft, [], []))
        _assert_page(_child(root, "read", identity, _generation(empty)), identity, empty, revision, [], [])

        old = client.draft_selection_page(**identity, limit=1, **_generation(empty))
        updated = _child(root, "apply", identity, {
            "expected_revision": empty["expected_revision"], "payload": _delta(empty, [rows[0]], ["other"]),
        })["result"]
        before = client.snapshot()
        _assert_page(_child(root, "read", identity, {}), identity, updated, revision, [rows[0]], ["other"])
        for field, stale in _generation(old).items():
            with pytest.raises(WorkspaceError) as failure:
                client.draft_selection_page(**identity, **{field: stale})
            error = failure.value
            assert error.status == 409 and error.code == "SnapshotRequired"
            assert error.details["field"] == field
            assert error.details["differences"] == [
                {"field": field, "expected": stale, "actual": updated[field]},
            ]
            print(json.dumps(error.details, sort_keys=True), flush=True)
        with pytest.raises(WorkspaceError, match="409 SnapshotRequired") as failure:
            client.draft_selection_page(**identity, project_revision="r999999")
        assert failure.value.details["field"] == "project_revision"
        assert client.snapshot() == before
        assert client.open_project(identity["project_id"]) == published
        assert {task["mechanism_id"] for task in _plan(client, identity, updated)} == {"other"}

    xml = Path(config["datasets"][0])
    xml.rename(xml.with_suffix(".moved"))
    with _service(root) as client:
        before = client.snapshot()
        _assert_page(_child(root, "read", identity, {}), identity, updated, revision, [rows[0]], ["other"])
        assert client.snapshot() == before


def test_unregistered_and_legacy_selection_are_unknown(workspace):
    root, config = workspace
    with _service(root) as client:
        identity = _saved_simulation(client, config)
        revision = client.open_project(identity["project_id"])["revision"]

    with _service(root) as client:
        before = client.snapshot()
        reply = _child(root, "read", identity, {})
        assert reply["status"] == 200, reply
        result = reply["result"]
        assert result["project_revision"] == revision and _generation(result) == {
            "edit_seq": -1, "draft_ref": None, "scope_version": None,
        }
        assert result["selection_state"] == "unknown" and result["selection_known"] is False
        assert result["rows"] == result["mechanisms"] == [] and result["total"] == 0
        assert client.snapshot() == before
        legacy = deepcopy(config)
        legacy.pop("selector")
        legacy.pop("schema_version")
        draft = apply_config(client, legacy, **identity)
        before = client.snapshot()
        result = client.draft_selection_page(**identity, **_generation(draft))
        assert _generation(result) == _generation(draft)
        assert result["selection_state"] == "unknown" and result["selection_known"] is False
        assert result["rows"] == result["mechanisms"] == []
        assert client.snapshot() == before


def test_ten_thousand_rows_and_independently_paged_mechanisms(workspace):
    root, config = workspace
    xml = Path(config["datasets"][0])
    tree = ET.parse(xml)
    group = tree.find("dataGroup")
    points = group.findall("dataPoint")
    group_id = "\u754c" * 360
    group.set("id", group_id)
    for index in range(2, 10_000):
        group.append(deepcopy(points[index % 2]))
    tree.write(xml, encoding="utf-8")
    ids = [f"m{index:03d}" for index in range(270)]
    config["mechanisms"] = [{"id": ident, "path": str(root / "in/m.yaml")} for ident in ids]
    _select(config, list(range(10_000)), ids)
    groups = config["selector"]["datasets"][0]["groups"]
    groups[group_id] = groups.pop("dg1")

    with _service(root) as client:
        identity = {"project_id": None, "simulation_id": "bulk"}
        draft = apply_config(client, config, **identity)
        before = client.snapshot()
        # This first request uses the wire contract so the pre-fix failure is a real 404.
        reply = _child(root, "read", identity, _generation(draft) | {"limit": 1})
        assert reply["status"] == 200, reply
        rows, mechanisms, sizes = [], [], []
        cursor = mechanism_cursor = None
        while True:
            result = client.draft_selection_page(
                **identity, **_generation(draft), cursor=cursor, mechanism_cursor=mechanism_cursor,
            )
            sizes.append(client.response_bytes)
            assert result["selection_known"] is True
            assert _generation(result) == _generation(draft)
            assert result["total"] == 10_000 and result["mechanism_total"] == len(ids)
            assert result["offset"] == len(rows)
            assert 0 < len(result["rows"]) <= result["limit"] <= 256
            rows.extend(result["rows"])
            if len(mechanisms) < len(ids):
                assert result["mechanism_offset"] == len(mechanisms)
                mechanisms.extend(result["mechanisms"])
            cursor = result["next_cursor"]
            mechanism_cursor = result["mechanism_next_cursor"]
            assert result["has_more"] == (cursor is not None)
            assert result["mechanism_has_more"] == (mechanism_cursor is not None)
            if cursor is None:
                break
        assert len(sizes) > 40 and max(sizes) < MAX_BODY
        assert len(rows) == 10_000 and mechanisms == ids
        checksum = config["selector"]["datasets"][0]["sha256"]
        assert rows == [{"input_id": checksum[:16] + "-test", "sha256": checksum,
                         "group_id": group_id, "point_index": index} for index in range(10_000)]
        print(json.dumps({"row_count": len(rows), "mechanism_count": len(mechanisms),
                          "page_response_bytes": sizes, "watermark": before["last_event_seq"]}), flush=True)
        assert client.snapshot() == before

        old = client.draft_selection_page(**identity, limit=1)
        _select(config, [], [])
        apply_config(client, config, **identity)
        for cursor_field, stale in (("cursor", old["next_cursor"]),
                                    ("mechanism_cursor", old["mechanism_next_cursor"])):
            with pytest.raises(WorkspaceError, match="409 SnapshotRequired"):
                client.draft_selection_page(**identity, **{cursor_field: stale})
        with pytest.raises(WorkspaceError, match="422 InvalidValue"):
            client.draft_selection_page(**identity, limit=257)


def _command():
    root, action = Path(sys.argv[1]), sys.argv[2]
    if sys.platform != "win32":
        workspace_identity._platform_base = lambda: Path(os.environ["PYTECK_T05CP1_TEST_PROFILE"])
    request = json.load(sys.stdin)
    ids, options = request["identity"], request["options"]
    client = MeasuredClient(root, timeout=30)
    try:
        if action == "apply":
            # The shared CLI transport, targeting the exact saved simulation.
            client = connect(root)
            result = write(client, "draft.apply", **ids, **options)
        else:
            assert action == "read"
            result = client.call("draft.selection.page", **ids, payload=options)
    except WorkspaceError as error:
        reply = {"status": error.status, "error": error.details}
    else:
        reply = {"status": 200, "result": result}
        if action == "read":
            reply["response_bytes"] = client.response_bytes
    print(json.dumps({"pid": os.getpid(), **reply}, sort_keys=True))


if __name__ == "__main__":
    _command()

