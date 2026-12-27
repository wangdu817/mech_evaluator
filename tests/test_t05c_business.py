"""Exercise business RPCs over TLS with private synthetic workspaces."""
import json
from pathlib import Path
import re
import shutil
from threading import Event

import pytest

from pyteck.respecth import cli, workspace_identity
from pyteck.respecth.workspace_client import WorkspaceClient
from pyteck.respecth.workspace_entry import apply_config, check_config, submit, wait_attempt, write
from pyteck.respecth.workspace_protocol import MAX_BODY, WorkspaceError, encode
from pyteck.respecth.workspace_service import WorkspaceService


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(workspace_identity, "_platform_base", lambda: tmp_path)
    root = workspace_identity.active_workspace_parent() / "w"
    root.mkdir()
    monkeypatch.setenv("PYTECK_WORKSPACE", str(root))
    return root


@pytest.fixture
def config(root):
    examples = Path(__file__).resolve().parents[1] / "examples" / "respecth"
    (root / "input").mkdir()
    shutil.copyfile(examples / "synthetic-jsr.xml", root / "input" / "test.xml")
    shutil.copyfile(examples / "mechanisms" / "h2o2.yaml", root / "input" / "m.yaml")
    return {"datasets": [str(root / "input/test.xml")], "mechanisms": [
        {"id": "m", "path": str(root / "input/m.yaml")}],
        "output": str(root / "results/run"), "workers": 1, "grid": {"enabled": False}}


def _plan_args(plan):
    return {key: plan[key] for key in ("simulation_id", "expected_revision", "plan_id", "config_digest")}


@pytest.mark.parametrize("workers", [1, 2])
def test_real_frozen_dispatch_cache_and_recompute(root, config, workers):
    config["workers"] = workers
    with WorkspaceService(root):
        client = WorkspaceClient(root, timeout=90)
        first = check_config(client, config, simulation_id="s")
        first_receipt = submit(client, first, key="submit-one")
        first_result = wait_attempt(client, first_receipt)
        assert first_result["phase"] == "completed", first_result
        assert first_result["submitted"] == first_result["committed"] == first["totals"]["Q"] == 2
        cached = check_config(client, config, simulation_id="s")
        assert cached["totals"]["H"] == 2
        assert wait_attempt(client, submit(client, cached))["submitted"] == 0
        forced = check_config(client, config, simulation_id="s", operation="recompute")
        recompute = wait_attempt(client, submit(client, forced))
        assert recompute["submitted"] == forced["totals"]["Q"] == 2, recompute
        assert recompute["output_ref"] != first_result["output_ref"]
    with WorkspaceService(root):
        client = WorkspaceClient(root)
        assert submit(client, first, key="submit-one") == first_receipt
        assert client.call("receipt.get", payload={"method": "run.start", "receipt_ref": "submit-one"})[
            "receipt"]["result"] == first_receipt
        with pytest.raises(WorkspaceError, match="409 IdempotencyConflict"):
            write(client, "run.start", key="submit-one", **_plan_args(first),
                  payload={"edit_seq": first["edit_seq"] + 1})


def test_revisions_fast_edit_and_old_control(root, config):
    with WorkspaceService(root):
        client = WorkspaceClient(root)
        old = check_config(client, config, simulation_id="s")
        draft = apply_config(client, config, simulation_id="s", edit_seq=2, revision=0)
        with pytest.raises(WorkspaceError, match="409 PlanStale"):
            submit(client, old)
        with pytest.raises(WorkspaceError, match="409 PlanStale"):
            apply_config(client, config, simulation_id="s", edit_seq=1, revision=0)
        project = write(client, "project.save", payload={"draft_ref": draft["draft_ref"], "name": "Test"})
        p = project["project_id"]
        checked = check_config(client, config, simulation_id="a", project_id=p)
        check_config(client, config, simulation_id="b", project_id=p)
        assert len(client.snapshot()["state"]["simulations"]) == 2
        with pytest.raises(WorkspaceError, match="409 RevisionConflict"):
            write(client, "project.rename", project_id=p, payload={"name": "New"})
        moved = write(client, "project.rename", project_id=p, expected_revision=project["logical_revision"],
                      payload={"name": "New"})
        assert moved["logical_revision"] != project["logical_revision"]
        assert moved["invalidated_count"] == 2
        with pytest.raises(WorkspaceError, match="409 RevisionConflict"):
            submit(client, checked)
        with pytest.raises(WorkspaceError, match="409 AttemptStale"):
            write(client, "attempt.cancel", run_id="old.run", attempt_id="old.attempt")


def test_10k_rows_parts_and_pagination(root, config):
    xml = Path(config["datasets"][0])
    content = xml.read_text(encoding="utf-8")
    points = "".join(f"<dataPoint><T_column>{700+i/10}</T_column><obs0>0.1</obs0>"
                     "<obs1>0.001</obs1></dataPoint>" for i in range(10_000))
    xml.write_text(re.sub(r"<dataPoint>.*</dataPoint>", points, content, flags=re.S), encoding="utf-8")
    with WorkspaceService(root):
        client = WorkspaceClient(root, timeout=120)
        from pyteck.respecth.workspace_entry import config_wire

        body = encode(config_wire(config, root)).decode("ascii")
        pivot = len(body) // 2
        identity = {"simulation_id": "pagination", "expected_revision": 0}
        first = {"parts_ref": "parts", "edit_seq": 0, "count": 2}
        write(client, "draft.part", **identity, payload={**first, "index": 1, "chunk": body[pivot:]})
        with pytest.raises(WorkspaceError, match="422 InvalidValue"):
            write(client, "draft.apply", **identity, payload={"edit_seq": 0, "parts_ref": "parts"})
        write(client, "draft.part", **identity, payload={**first, "index": 0, "chunk": body[:pivot]})
        draft = write(client, "draft.apply", **identity, payload={"edit_seq": 0, "parts_ref": "parts"})
        parent = "root"
        for _ in range(3):
            branch = client.call("scope.page", simulation_id="pagination", payload={"parent_id": parent})
            parent = branch["items"][0]["id"]
        plan = write(client, "plan.check", **identity, payload={"edit_seq": 0})
        assert plan["task_count"] == 10_000

        def collect(method, identities, query, id_field):
            keys, cursor = [], None
            pages = []
            while True:
                result = client.call(method, **identities, payload={**query, "cursor": cursor})
                size = len(encode({"jsonrpc": "2.0", "id": "request", "result": result}))
                assert size <= MAX_BODY
                assert len(result["items"]) <= 256
                pages.append({"rows": len(result["items"]), "json_rpc_bytes": size})
                keys.extend(row[id_field] for row in result["items"])
                cursor = result["next_cursor"]
                if cursor is None:
                    break
            assert len(keys) == len(set(keys)) == 10_000
            return pages

        scope = collect("scope.page", {"simulation_id": "pagination"},
                        {"parent_id": parent, "scope_version": draft["scope_version"]}, "id")
        tasks = collect("plan.page", _plan_args(plan), {}, "task_id")
        (root / "pagination-proof.json").write_text(json.dumps({"scope": scope, "plan": tasks}), encoding="utf-8")


@pytest.mark.parametrize("command", ["score", "redraw"])
def test_completed_source_race_runs_postprocess_in_copy(root, config, command, monkeypatch):
    from pyteck.respecth import runner, reporting
    from tests.test_t05c_boundaries import _hashes

    entered, release = Event(), Event()
    if command == "score":
        real = runner.evaluate_results
        def wait_in_runner(*args, **kwargs):
            entered.set()
            if not release.wait(30):
                raise RuntimeError("test export was not released")
            return real(*args, **kwargs)
        monkeypatch.setattr(runner, "evaluate_results", wait_in_runner)
    else:
        real = reporting.render_figures
        def wait_in_runner(*args, **kwargs):
            output = kwargs.get("figure_config") or args[2]
            if Path(output["output"]).parent == Path(config["output"]):
                entered.set()
                if not release.wait(30):
                    raise RuntimeError("test export was not released")
            return real(*args, **kwargs)
        monkeypatch.setattr(reporting, "render_figures", wait_in_runner)
    with WorkspaceService(root):
        client = WorkspaceClient(root, timeout=90)
        receipt = submit(client, check_config(client, config, simulation_id="s"))
        try:
            assert entered.wait(25), client.call("attempt.status", run_id=receipt["run_id"],
                                                 attempt_id=receipt["attempt_id"])
            with pytest.raises(WorkspaceError, match="423 WorkspaceActive"):
                write(client, "workspace.stop_idle")
            output = Path(config["output"])
            assert json.loads((output / "manifest.json").read_text(encoding="utf-8"))["status"] == "completed"
            before = _hashes(output)
            assert cli.main([command, str(output)]) == 0
            after = _hashes(output)
            assert after == before
            proof = {path.as_posix(): {"before": before[path], "after": after[path]} for path in before}
            (root / f"{command}-hash-proof.json").write_text(json.dumps(proof, indent=2), encoding="utf-8")
        finally:
            release.set()
        assert wait_attempt(client, receipt)["phase"] == "completed"

def _hold_or_solve(case, output, cancel_file):
    import time
    from pyteck.respecth.models import CaseResult
    from pyteck.respecth.process_entry import execute_case

    if case["condition"]["temperature"] < 800:
        while not Path(cancel_file).is_file():
            time.sleep(.03)
        return CaseResult(case["id"], "cancelled", reason="Injected cooperative stop")
    return execute_case(case, output, cancel_file)


def _crash_or_solve(case, output, cancel_file):
    import os
    from pyteck.respecth.process_entry import execute_case

    if case["condition"]["temperature"] < 800:
        os._exit(7)
    return execute_case(case, output, cancel_file)


@pytest.mark.parametrize("workers", [1, 2])
@pytest.mark.parametrize("fault", ["skip", "cancel", "timeout", "crash"])
def test_frozen_attempt_controls_and_resume(root, config, monkeypatch, workers, fault):
    from contextlib import closing
    from pyteck.respecth import process_entry

    real_worker = process_entry.execute_case
    monkeypatch.setattr(process_entry, "execute_case", _crash_or_solve if fault == "crash" else _hold_or_solve)
    config["workers"] = workers
    if fault == "timeout":
        config["task_timeout_seconds"] = 4
    with WorkspaceService(root):
        client = WorkspaceClient(root, timeout=90)
        baseline = client.snapshot()["last_event_seq"]
        plan = check_config(client, config, simulation_id="fault")
        receipt = submit(client, plan)
        pair = {name: receipt[name] for name in ("run_id", "attempt_id")}
        if fault in {"skip", "cancel"}:
            with closing(client.events(baseline)) as stream:
                event = next(event for event in stream if event["code"] == "TaskDispatched")
                assert event["attempt_id"] == receipt["attempt_id"] and event["slot_generation"] == 1
                details = {name: event[name] for name in ("task_id", "case_id")} if fault == "skip" else {}
                assert write(client, "attempt." + fault, **pair, payload=details)["accepted"]
        terminal = wait_attempt(client, receipt)
        assert terminal["phase"] in {"completed", "cancelled"}, terminal
        before = json.loads((Path(config["output"]) / "manifest.json").read_text(encoding="utf-8"))
        assert terminal["submitted"] <= plan["totals"]["Q"] == 2
        observed = {item["status"] for item in before["results"]}
        if fault in {"crash", "skip", "cancel"}:
            status = {"crash": "indeterminate", "skip": "skipped", "cancel": "cancelled"}[fault]
            assert status in observed
        else:
            assert any(item["metadata"].get("reason_code") == "task_timeout" for item in before["results"])
        monkeypatch.setattr(process_entry, "execute_case", real_worker)
        config.pop("task_timeout_seconds", None)
        operation = "retry_failed" if fault == "timeout" else "resume"
        followup = check_config(client, config, simulation_id="fault", operation=operation, source_ref=pair)
        resumed = wait_attempt(client, submit(client, followup, source_ref=pair))
        assert resumed["phase"] == "completed", resumed
        assert resumed["submitted"] == resumed["committed"] == followup["totals"]["Q"]
        after = json.loads((Path(config["output"]) / "manifest.json").read_text(encoding="utf-8"))
        if fault == "crash":
            assert "indeterminate" in {item["status"] for item in after["results"]}
            assert resumed["submitted"] == 0


def test_stream_reconnect_retention_and_pin_rotation(root, monkeypatch):
    from contextlib import closing
    from pyteck.respecth import workspace_business, workspace_events

    monkeypatch.setenv("PATH", str(root))
    monkeypatch.setattr(workspace_events, "REPLAY_EVENTS", 3)
    monkeypatch.setattr(workspace_business, "REPLAY_EVENTS", 3)
    with WorkspaceService(root) as service:
        client = WorkspaceClient(root)
        start = client.snapshot()
        service.journal.append_event("Ready", phase="test")
        with closing(client.events(start["last_event_seq"])) as stream:
            first = next(stream)
        initial_pin = service.discovery["cert_pin"]
        service.rotate_tls()
        assert service.discovery["cert_pin"] != initial_pin
        with closing(client.events(first["seq"])) as stream:
            assert next(stream)["code"] == "CertificateRotated"
        for _ in range(3):
            service.journal.append_event("Probe", phase="test")
        with pytest.raises(WorkspaceError, match="409 SnapshotRequired"):
            next(client.events(first["seq"]))
        snapshot = client.snapshot()
        assert snapshot["state"]["retention"]["oldest_cursor"] == snapshot["last_event_seq"] - 3
        with closing(client.events(snapshot["last_event_seq"] - 1)) as stream:
            assert next(stream)["seq"] == snapshot["last_event_seq"]


@pytest.mark.parametrize("phase", ["score", "redraw"])
def test_failed_export_can_be_repeated_without_solves(root, config, phase, monkeypatch):
    from pyteck.respecth import evaluation, reporting
    from pyteck.respecth.workspace_entry import open_result, result_ref

    with WorkspaceService(root):
        client = WorkspaceClient(root)
        receipt = submit(client, check_config(client, config, simulation_id="s"))
        assert wait_attempt(client, receipt)["phase"] == "completed"
        result = result_ref(open_result(client, config["output"]))
        module, attribute = ((evaluation, "evaluate_results") if phase == "score"
                             else (reporting, "render_figures"))
        def failure(*args, **kwargs):
            raise OSError("Injected primary publication failure")
        with monkeypatch.context() as scoped:
            scoped.setattr(module, attribute, failure)
            with pytest.raises(WorkspaceError, match="422 NotAvailable") as caught:
                write(client, f"result.{phase}", key="redo-export", payload=result)
            assert caught.value.details["reason"] == "Injected primary publication failure"
        repaired = write(client, f"result.{phase}", key="redo-export", payload=result)
        assert repaired["solves"] == 0
        assert repaired["generation"] != result["generation"]


def test_stop_receipt_replay_does_not_stop_new_instance(root):
    with WorkspaceService(root) as first:
        client = WorkspaceClient(root)
        assert write(client, "workspace.stop_idle", key="stop")["accepted"]
        assert first.stop_requested.is_set()
    with WorkspaceService(root) as second:
        assert write(client, "workspace.stop_idle", key="stop")["accepted"]
        assert not second.stop_requested.is_set()
        assert client.snapshot()["state"]["permissions"]["write"]


def test_managed_streamlit_submits_same_frozen_plan(root, config):
    import yaml
    from streamlit.testing.v1 import AppTest
    from pyteck.respecth.runner import project_root

    with WorkspaceService(root):
        client = WorkspaceClient(root, timeout=90)
        app_path = Path(pytest.importorskip("pyteck.respecth.app").__file__)
        app = AppTest.from_file(str(app_path), default_timeout=60).run()
        app.text_area(key="l2_config").set_value(yaml.safe_dump(config)).run()
        next(item for item in app.button if item.label == "检查任务条件").click().run()
        assert not app.exception and not app.error
        plan = app.session_state["l2_plan"]
        app.checkbox(key="l2_confirmed").check().run()
        next(item for item in app.button if item.label == "提交运行").click().run()
        assert not app.exception and not app.error
        receipt = app.session_state["l2_attempt"]
        assert receipt["plan_id"] == plan["plan_id"]
        latest = wait_attempt(client, receipt)
        assert latest["submitted"] == plan["totals"]["Q"] == 2
        assert project_root() == root


@pytest.mark.parametrize("workers", [1, 2])
def test_partial_history_reuse_and_input_change(root, config, workers):
    config["workers"] = workers
    with WorkspaceService(root):
        client = WorkspaceClient(root, timeout=90)
        initial = check_config(client, config, simulation_id="same")
        assert wait_attempt(client, submit(client, initial))["submitted"] == 2
        source = Path(config["output"])
        manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
        Path(manifest["results"][0]["history_path"]).unlink()
        partial = {**config, "output": str(source.with_name("partial")), "reuse_results": [str(source)]}
        preview = check_config(client, partial, simulation_id="same")
        assert preview["totals"]["H"] == preview["totals"]["Q"] == 1
        latest = wait_attempt(client, submit(client, preview))
        assert latest["submitted"] == latest["committed"] == 1
        xml = Path(config["datasets"][0])
        xml.write_text(xml.read_text(encoding="utf-8").replace(">700<", ">710<"), encoding="utf-8")
        changed = check_config(client, {**partial, "output": str(source.with_name("changed"))},
                               simulation_id="same")
        assert changed["totals"]["Q"] > 0
        fresh = wait_attempt(client, submit(client, changed))
        assert fresh["submitted"] == fresh["committed"] == changed["totals"]["Q"]


def test_restarted_accepted_attempt_is_reconciled_without_redelivery(root, config, monkeypatch):
    with WorkspaceService(root) as first:
        client = WorkspaceClient(root, timeout=90)
        monkeypatch.setattr(first.business, "after_commit", lambda *_: None)
        plan = check_config(client, config, simulation_id="same")
        receipt = submit(client, plan, key="not-delivered")
        assert not Path(config["output"]).exists()
    with WorkspaceService(root):
        assert submit(client, plan, key="not-delivered") == receipt
        state = client.snapshot()["state"]
        assert state["pending_reconciliation_count"] == 1
        assert not Path(config["output"]).exists()


def test_structured_selector_and_rejected_resource(root, config):
    from copy import deepcopy

    edited = deepcopy(config)
    edited.update(schema_version=2, selector={"datasets": [
        {"path": config["datasets"][0], "sha256": "0" * 64, "groups": {"dg1": [0]}}],
        "mechanisms": ["m"]})
    with WorkspaceService(root):
        client = WorkspaceClient(root)
        draft = apply_config(client, edited, simulation_id="selector")
        with pytest.raises(WorkspaceError, match="422 SelectorMismatch") as caught:
            write(client, "plan.check", simulation_id="selector", expected_revision=0,
                  payload={"edit_seq": draft["edit_seq"]})
        detail = caught.value.details
        assert detail["field"] == "selector" and detail["phase"] == "plan"
        assert detail["differences"] and not detail["retryable"]
        assert str(root) not in json.dumps(detail)
        with pytest.raises(WorkspaceError, match="403 Forbidden"):
            write(client, "result.open", payload={"resource_ref": "unregistered"})


def test_long_output_failure_keeps_first_cause(root, config, monkeypatch):
    from pyteck.respecth import runner

    config["output"] = str(root / "results" / ("x" * 110) / ("y" * 110))
    def fail_write(settings):
        raise OSError(206, "Injected long-path write rejection", settings.output)
    with WorkspaceService(root) as service:
        client = WorkspaceClient(root)
        plan = check_config(client, config, simulation_id="s")
        monkeypatch.setattr(runner, "_safe_output", fail_write)
        failed = wait_attempt(client, submit(client, plan))
        assert failed["phase"] == "failed" and failed["failed_phase"] == "dispatching"
        assert failed["log_ref"] == f"attempt:{failed['attempt_id']}"
        assert "Injected long-path write rejection" in failed["reason"]
        assert str(root) not in failed["reason"]
        log = service.business.work / "logs" / f"{failed['attempt_id']}.json"
        assert "Injected long-path write rejection" in log.read_text(encoding="utf-8")

