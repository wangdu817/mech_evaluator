"""Exercise T12b's normal authenticated L2 entry points without commercial execution."""
from hashlib import sha256
import importlib.metadata
import json
import os
from pathlib import Path
from zipfile import ZipFile

import pytest

from pyteck.respecth import workspace_identity
from pyteck.respecth.workspace_client import WorkspaceClient
from pyteck.respecth.workspace_entry import apply_config, write
from pyteck.respecth.workspace_protocol import WorkspaceError
from pyteck.respecth.workspace_service import WorkspaceService
from tests.test_t05c_draft_selection_read import _scope_rows, workspace
from tests.test_t08_result_package import saved_run
from tests.test_t12a_discovery_and_config import MODELS, blocked_processes_and_pychemkin, fake_install
from tests.test_t12a_input_preview import MECHANISM, PARAMETERS, THERMO, TRANSPORT


@pytest.fixture
def local_releases(tmp_path, monkeypatch):
    for key in tuple(os.environ):
        name = key.lower()
        if name.startswith(("awp_root", "ansys")) or name in ("pyck_chemkin_ver", "lm_license_file"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "no-system-installs"))
    return tmp_path / "local-only-install-marker"


@pytest.fixture
def rpc(workspace):
    root, config = workspace
    with WorkspaceService(root):
        client = WorkspaceClient(root)
        project = write(client, "project.update", payload={"name": "T12b fixture"})
        created = write(client, "simulation.save", project_id=project["project_id"],
                        expected_revision=project["logical_revision"],
                        payload={"simulation": {"name": "Solver fixture"}})
        ids = {key: created[key] for key in ("simulation_id", "project_id")}
        draft = apply_config(client, config, **ids)
        yield root, client, ids, draft


def read_solver(rpc, method, **params):
    _, client, ids, draft = rpc
    binding = {key: draft[key] for key in ("edit_seq", "draft_ref")}
    return client.call(f"solver.{method}", **ids, expected_revision=draft["expected_revision"],
                       payload={**binding, **params})


def apply_solver(rpc, backend, options=None, *, same_edit=False):
    _, client, ids, draft = rpc
    rows = _scope_rows(client, ids, draft["scope_version"])[:1]
    selection = {"base_ref": draft["draft_ref"], "rows": rows, "mechanism_ids": ["m"],
                 "settings": {"solver_change": {"backend": backend, "options": options or {}}}}
    return write(client, "draft.apply", **ids, expected_revision=draft["expected_revision"],
                 payload={"edit_seq": draft["edit_seq"] + (not same_edit), "draft": selection})


def assert_hold(matrix):
    assert set(matrix) == set(MODELS)
    for cell in matrix.values():
        assert cell["qualified"] is cell["production_enabled"] is cell["env_ready"] is False
        assert cell["license_status"] == "unknown"
        assert "t14_qualification_missing" in cell["reasons"]


def test_read_only_missing_runtime_package_and_license(rpc, local_releases, monkeypatch,
                                                       blocked_processes_and_pychemkin):
    def missing(*args):
        raise importlib.metadata.PackageNotFoundError("ansys-chemkin-core")

    monkeypatch.setattr(importlib.metadata, "version", missing)
    assert read_solver(rpc, "doctor", backend="chemkin")["code"] == "package_missing"
    assert read_solver(rpc, "doctor", backend="cantera")["license_status"] == "not_applicable"
    monkeypatch.setattr(importlib.metadata, "version", lambda _: "0.3.0")
    assert read_solver(rpc, "doctor", backend="chemkin")["code"] == "package_version"
    monkeypatch.setattr(importlib.metadata, "version", lambda _: "0.2.5")
    assert read_solver(rpc, "doctor", backend="chemkin")["code"] == "installation_missing"
    missing_install = read_solver(rpc, "doctor", backend="chemkin_cli")
    assert (missing_install["code"], missing_install["reason"]) == ("installation_missing", "no_candidates")
    assert_hold(missing_install["capabilities"])

    installation, bin_path = fake_install(local_releases)
    (bin_path / "run_chemkin_env_setup.bat").write_text("rem Chemkin version 25.2\n", encoding="ascii")
    assert "ANSYSLMD_LICENSE_FILE" not in os.environ and "LM_LICENSE_FILE" not in os.environ
    report = read_solver(rpc, "doctor", backend="chemkin_cli", installation=str(installation))
    assert report["code"] == "ok"
    assert report["license_status"] == "unknown"
    assert report["environment_initialized"] is False
    assert_hold(report["capabilities"])


def test_versions_and_invalid_explicit_path_never_fall_back(rpc, local_releases, monkeypatch,
                                                           blocked_processes_and_pychemkin):
    older, _ = fake_install(local_releases, "251")
    newer, _ = fake_install(local_releases, "252")
    invalid, _ = fake_install(local_releases / "wrong", "252", declared="251")
    monkeypatch.setenv("AWP_ROOT251", str(older))
    monkeypatch.setenv("AWP_ROOT252", str(newer))
    report = read_solver(rpc, "doctor", backend="chemkin_cli")
    assert report["actual_version"] == "252"
    assert [item["actual_version"] for item in report["candidates"]] == ["252", "251"]

    mismatch = read_solver(rpc, "doctor", backend="chemkin_cli", version="252", installation=str(invalid))
    assert mismatch["code"] == mismatch["reason"] == "version_mismatch"
    assert [item["source"] for item in mismatch["candidates"]] == ["explicit"]
    bad = read_solver(rpc, "doctor", backend="chemkin_cli", installation=str(local_releases / "missing"))
    assert (bad["code"], bad["reason"]) == ("installation_missing", "path_missing_or_unreadable")
    assert bad["source"] == "explicit" and bad["actual_version"] is None
    assert len(bad["candidates"]) == 1
    assert_hold(bad["capabilities"])
    assert "local-only-install-marker" not in json.dumps(report) + json.dumps(mismatch) + json.dumps(bad)
    with pytest.raises(WorkspaceError, match="InvalidValue"):
        read_solver(rpc, "doctor", backend="chemkin_cli", command="chem.exe")


def test_preview_native_bytes_and_generation_binding(rpc, local_releases, tmp_path,
                                                     blocked_processes_and_pychemkin):
    root, client, ids, original = rpc
    install, folder = fake_install(local_releases)
    assert_hold(read_solver(rpc, "settings")["matrix"])
    report = read_solver(rpc, "doctor", backend="chemkin_cli", installation=str(install))
    files = {"mechanism": tmp_path / "native.inp", "thermo": tmp_path / "therm.dat", "transport": tmp_path / "tran.dat"}
    source = dict(zip(files, (MECHANISM, THERMO, TRANSPORT)))
    for key, path in files.items():
        path.write_bytes(source[key])
    preview = {"model": "ignition", "version": "252", "installation": str(install), "build_id": report["build_id"],
               "parameters": {**PARAMETERS, "mole_fractions": {"H2": 0.25, "AR": 0.75}},
               **{name: str(path) for name, path in files.items()}}
    result = read_solver(rpc, "preview", **preview)
    assert result["code"] == "ok" and "preview_id" not in result, result
    assert len(result["template_sha256"]) == 64
    assert result["fields"]["PRES"]["written_value"] == 2
    assert result["fields"]["VOL"]["written_value"] == 2
    assert result["files"]["reactor.inp"]["sha256"] == sha256(result["text"].encode("ascii")).hexdigest()
    for key, name in zip(files, ("chem.inp", "therm.dat", "tran.dat")):
        assert files[key].read_bytes() == source[key]
        assert result["files"][name]["sha256"] == sha256(source[key]).hexdigest()
    assert "local-only-install-marker" not in json.dumps(result)
    assert list(workspace_identity._scratch_root(None).iterdir()) == []
    assert not (root / "results" / "run").exists()
    assert read_solver(rpc, "preview", **{**preview, "model": "pfr"})["code"] == "unsupported_model"
    (folder / "run_chemkin_env_setup.bat").write_text("rem Chemkin version 25.2\nrem changed build\n", encoding="ascii")
    assert read_solver(rpc, "preview", **preview)["reason"] == "installation_changed_since_detection"
    with pytest.raises(WorkspaceError, match="PlanStale"):
        client.call("solver.settings", **ids, expected_revision=original["expected_revision"],
                    payload={"edit_seq": original["edit_seq"], "draft_ref": "stale"})


def test_apply_saved_options_and_production_blocked_before_compute(rpc, blocked_processes_and_pychemkin):
    _, client, ids, _ = rpc
    with pytest.raises(WorkspaceError, match="PlanStale"):
        apply_solver(rpc, "chemkin_cli", same_edit=True)
    with pytest.raises(WorkspaceError, match="InvalidValue"):
        apply_solver(rpc, "chemkin_cli", {"location": "autodiscover forbidden"})
    with pytest.raises(WorkspaceError, match="InvalidValue"):
        apply_solver(rpc, "chemkin_cli", {"version": "252 --flags"})
    legacy = apply_solver(rpc, "chemkin", {"version": "251"})
    cli = apply_solver((*rpc[:3], legacy), "chemkin_cli", {"version": "252", "retain_raw": "all"})
    cli_rpc = (*rpc[:3], cli)
    saved = read_solver(cli_rpc, "settings")
    assert saved["backend"] == "chemkin_cli" and saved["chemkin"]["version"] == "251"
    assert saved["chemkin_cli"]["version"] == "252" and saved["chemkin_cli"]["retain_raw"] == "all"
    with pytest.raises(WorkspaceError, match="NotAvailable") as held:
        write(client, "plan.check", **ids, expected_revision=cli["expected_revision"],
              payload={"edit_seq": cli["edit_seq"], "operation": "start"})
    assert "t14_qualification_missing" in held.value.details["reason"]
    assert client.snapshot()["state"]["active_attempt_count"] == 0
    switched = apply_solver(cli_rpc, "cantera")
    assert read_solver((*rpc[:3], switched), "settings")["chemkin_cli"]["version"] == "252"


def test_selected_local_path_never_enters_portable_exports(rpc, local_releases, blocked_processes_and_pychemkin):
    root, client, ids, _ = rpc
    installation, _ = fake_install(local_releases)
    # The host's machine preference lives next to the private runtime, outside this workspace.
    preference = root.parent.parent / "workbench-chemkin-cli.json"
    preference.write_text(json.dumps(str(installation)), encoding="utf-8")
    report = read_solver(rpc, "doctor", backend="chemkin_cli", installation=str(installation))
    assert report["source"] == "explicit"
    cli = apply_solver(rpc, "chemkin_cli", {"version": "252", "retain_raw": "none"})
    published = write(client, "project.save", **ids, expected_revision=cli["logical_revision"],
                      payload={"draft_ref": cli["draft_ref"]})
    settings = client.call("settings.export", **ids, payload={})["yaml"]
    assert "chemkin_cli" in settings
    assert "local-only-install-marker" not in settings and "location:" not in settings
    (root / "exchange").mkdir(exist_ok=True)
    for suffix in ("ptproj", "ptsim"):
        name = f"exchange/export.{suffix}.zip"
        scope = ids if suffix == "ptsim" else {"project_id": ids["project_id"]}
        write(client, "archive.export", **scope, expected_revision=published["revision"], payload={"archive":name})
        with ZipFile(root / name) as package:
            assert not any(preference.name in filename for filename in package.namelist())
            members = [package.read(filename) for filename in package.namelist()]
            assert all(b"local-only-install-marker" not in member for member in members)
            assert any(b'"252"' in member for member in members)
    assert json.loads(preference.read_text(encoding="utf-8")) == str(installation)


def test_open_offline_package_zero_discovery_and_solve(rpc, saved_run, monkeypatch,
                                                       blocked_processes_and_pychemkin):
    from pyteck.respecth import solvers
    from pyteck.respecth.backends import chemkin_cli, environment
    from pyteck.respecth.result_package import export_result
    from pyteck.respecth.workspace_business import WorkspaceBusiness

    root, client, _, _ = rpc
    counts = {"probe": 0, "solve": 0}

    def forbidden(key):
        def fail(*args, **kwargs):
            counts[key] += 1
            raise AssertionError(f"Unexpected offline action: {key}")
        return fail

    monkeypatch.setattr(chemkin_cli, "doctor_chemkin_cli", forbidden("probe"))
    monkeypatch.setattr(environment, "doctor", forbidden("probe"))
    monkeypatch.setattr(WorkspaceBusiness, "_solver_diagnosis", forbidden("probe"))
    monkeypatch.setattr(WorkspaceBusiness, "_execute", forbidden("solve"))
    monkeypatch.setattr(solvers, "simulate_case", forbidden("solve"))
    source, original_model = saved_run
    original_model.unlink()
    external = source.parent / "offline.ptresult.zip"
    export_result(source, external, completeness="lightweight")
    folder = root / "exchange"
    folder.mkdir(exist_ok=True)
    archive = folder / "offline.ptresult.zip"
    archive.write_bytes(external.read_bytes())
    before = sha256(archive.read_bytes()).hexdigest()
    resource = write(client, "resource.register", payload={"relative": "exchange/offline.ptresult.zip", "purpose": "result"})
    result = write(client, "result.open", payload={"resource_ref":resource["resource_ref"]})
    assert result["capabilities"]["can_plot"]
    assert client.result_slice(result["result_id"], result["generation"])["series"]
    assert counts == {"probe": 0, "solve": 0}
    assert sha256(archive.read_bytes()).hexdigest() == before
