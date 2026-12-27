import json

import pytest

from pyteck.respecth import cli
from pyteck.respecth.workspace_client import WorkspaceClient
from pyteck.respecth.workspace_entry import write
from pyteck.respecth.workspace_service import WorkspaceService
from tests.test_t08_result_package import saved_run


def test_external_package_cli_offline(saved_run, tmp_path, monkeypatch, capsys):
    from pyteck.respecth import runner, solvers
    from pyteck.respecth.backends import environment
    from pyteck.respecth.result_package import export_result

    source, original_model = saved_run
    archive = tmp_path / "portable.ptresult.zip"
    export_result(source, archive, completeness="lightweight")
    original_model.rename(original_model.with_suffix(".hidden"))
    from pyteck.respecth import workspace_identity
    monkeypatch.setattr(workspace_identity, "_platform_base", lambda: tmp_path)
    workspace = workspace_identity.active_workspace_parent() / "w"
    workspace.mkdir()
    monkeypatch.setenv("PYTECK_WORKSPACE", str(workspace))
    from pyteck.respecth import inlet_properties
    def forbidden(*args, **kwargs):
        pytest.fail("offline postprocessing touched the solver, mechanism loader or backend probe")
    monkeypatch.setattr(environment, "doctor", forbidden)
    monkeypatch.setattr(inlet_properties, "load_gas", forbidden)
    monkeypatch.setattr(solvers, "simulate_case", forbidden)
    if hasattr(runner, "simulate_case"):
        monkeypatch.setattr(runner, "simulate_case", forbidden)
    before = archive.read_bytes()
    original_files = {path.relative_to(source).as_posix(): path.read_bytes()
                      for path in source.rglob("*") if path.is_file()}
    with WorkspaceService(workspace):
        assert cli.main(["--workspace", str(workspace), "result", "import", str(archive)]) == 0
        imported = json.loads(capsys.readouterr().out)
        client = WorkspaceClient(workspace)
        assert cli.main(["--workspace", str(workspace), "result", "inspect", str(archive)]) == 0
        assert json.loads(capsys.readouterr().out)["generation"] == imported["generation"]
        preview = client.result_slice(imported["result_id"], imported["generation"], pixel_width=20)
        assert preview["generation"] == imported["generation"]
        from pyteck.respecth.workspace_protocol import WorkspaceError
        with pytest.raises(WorkspaceError, match="RevisionConflict"):
            client.result_slice(imported["result_id"], "stale")
        with pytest.raises(WorkspaceError, match="InvalidValue"):
            client.result_slice(imported["result_id"], imported["generation"], series_ids=["<script>"])
        for command in ("score", "redraw"):
            assert cli.main(["--workspace", str(workspace), command, str(archive)]) == 0
            report = json.loads(capsys.readouterr().out)
            assert report["solves"] == 0
            output = workspace / report["output_ref"]
            assert output.is_dir()
            if command == "score":
                expected = json.loads((source / "evaluation.json").read_text(encoding="utf-8"))
                actual = json.loads((output / "evaluation.json").read_text(encoding="utf-8"))
                assert actual == expected
            else:
                assert list((output / "figures").glob("*.csv"))
        initial = write(client, "project.update", payload={"name": "Fixture Project"})
        attached = write(client, "result.attach", project_id=initial["project_id"],
                         expected_revision=initial["revision"],
                         payload={key: imported[key] for key in ("result_id", "generation")})
        assert attached["attachment_count"] == 1
        project_zip = tmp_path / "saved.ptproj.zip"
        assert cli.main(["--workspace", str(workspace), "project", "export", initial["project_id"],
                         str(project_zip), "--mode", "with_all_saved_batches"]) == 0
        assert cli.main(["--workspace", str(workspace), "project", "import", str(project_zip),
                         "--name", "Imported Fixture Project"]) == 0
        assert cli.main(["--workspace", str(workspace), "compare", str(workspace / "compare"),
                         str(archive), str(archive)]) == 0
    assert archive.read_bytes() == before
    assert original_files == {path.relative_to(source).as_posix(): path.read_bytes()
                              for path in source.rglob("*") if path.is_file()}
    (tmp_path / "t08-offline-counters.json").write_text(json.dumps({
        "operations": ["inspect", "score", "redraw", "compare"],
        "doctor_calls": 0, "backend_probe_calls": 0, "solver_calls": 0, "source_writes": 0,
        "original_result_files_checked": sorted(original_files)
    }, indent=2), encoding="utf-8")


def test_unconfirmed_trajectory_stays_offline(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import h5py
    from pyteck.respecth import analysis_reconstruction as recon

    history = tmp_path / "native.h5"
    with h5py.File(history, "w") as payload:
        payload.attrs["trajectory_sampling_interval"] = 100
    case = SimpleNamespace(id="one", kind="ignition", config={})
    result = SimpleNamespace(case_id="one", history_path=str(history))
    def forbidden(*args, **kwargs):
        pytest.fail("trajectory reconstruction auto-dispatched")
    monkeypatch.setattr(recon, "simulate_case", forbidden)
    preview = recon.preview_reconstruction(case, result)
    assert preview["solve_count"] == 1 and preview["requires_confirmation"]
    with pytest.raises(recon.ReconstructionRequired) as rejected:
        with recon.full_trajectory(case, result):
            pytest.fail("returned a sampled trajectory as full")
    assert rejected.value.preview == preview


def test_rerun_draft_is_separate_and_owns_frozen_inputs(saved_run, tmp_path, monkeypatch):
    from pyteck.respecth import workspace_identity
    from pyteck.respecth.atomic_io import atomic_json
    from pyteck.respecth.result_package import export_result
    from pyteck.respecth.project_repository import _project_dir, open_project, open_revision

    source, mechanism = saved_run
    marker = source / "manifest.json"
    original = json.loads(marker.read_text(encoding="utf-8"))
    for case in original["cases"]:
        case["config"].update(backend="cantera", _cache_backend={"versions": {"cantera_version": "3.2"}})
    atomic_json(marker, original)
    package = tmp_path / "replay.ptresult.zip"
    assert export_result(source, package)["capabilities"]["can_rerun"]
    mechanism.unlink()
    monkeypatch.setattr(workspace_identity, "_platform_base", lambda: tmp_path)
    workspace = workspace_identity.active_workspace_parent() / "w"
    workspace.mkdir()
    with WorkspaceService(workspace):
        client = WorkspaceClient(workspace)
        with cli._open_selection(client, package) as head:
            assert head["capabilities"]["can_rerun"]
            project = write(client, "project.update", payload={"name": "Draft Fixture"})
            prior = open_project(_project_dir(workspace, project["project_id"]))
            draft = write(client, "result.new_draft", project_id=project["project_id"],
                          expected_revision=project["revision"], payload={
                              "result_id": head["result_id"], "generation": head["generation"], "name": "Replay"})
            after = open_project(_project_dir(workspace, project["project_id"]))
            assert len(after["simulations"]) == len(prior["simulations"]) + 1
            assert after["attachments"] == prior["attachments"] == []
            sim = next(row for row in after["simulations"] if row["simulation_id"] == draft["simulation_id"])
            assert sim["name"] == "Replay" and sim["applied"] is None and sim["checked"] is None
            assert len(sim["required_inputs"]) == 2
            revision = open_revision(_project_dir(workspace, project["project_id"]))
            for ref in [*sim["draft"]["datasets"], sim["draft"]["mechanisms"][0]["path"]]:
                assert ref.startswith("@revision/") and (revision / ref.removeprefix("@revision/")).is_file()
            assert not (workspace / "results").exists()
