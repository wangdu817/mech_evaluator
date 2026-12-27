import hashlib
from pathlib import Path
import zipfile

import pytest


@pytest.mark.parametrize(("part", "reason"), [("中", "NonAscii"), ("a" * 65, "RootTooLong"),
                                                ("BaiduSyncdisk", "NotLocal")])
def test_scratch_root_rejections(tmp_path, part, reason):
    from pyteck.respecth.workspace_identity import scratch_preflight

    root = tmp_path / part
    result = scratch_preflight(root)
    assert result["can_compute"] is False
    assert result["reason"]["code"] == reason
    assert not root.exists()


@pytest.mark.parametrize("member", ["../escape", "C:/escape", "/escape"])
def test_zip_paths_rejected(tmp_path, member):
    from pyteck.respecth.project_archive import validated_archive

    package = tmp_path / "bad.ptproj.zip"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr(member, b"bad")
    with pytest.raises(ValueError, match="path"):
        with validated_archive(package, tmp_path):
            pytest.fail("An unsafe archive passed validation")


def test_archive_reopens_after_input_originals_move(tmp_path):
    from pyteck.respecth import project_repository as repo
    from pyteck.respecth.project_archive import export_project, import_project

    root = tmp_path / "workspace"
    root.mkdir()
    originals = tmp_path / "originals"
    originals.mkdir()
    inputs = {}
    expected = set()
    for kind in ("mechanism", "thermo", "transport", "xml"):
        source = originals / f"{kind}.dat"
        source.write_bytes(kind.encode())
        inputs[kind] = source
        expected.add(hashlib.sha256(source.read_bytes()).hexdigest())
    rev = repo.save_revision(root, "Source", inputs=inputs)
    package = tmp_path / "archive.ptproj.zip"
    export_project(rev.parents[1], package)
    originals.rename(tmp_path / "moved")
    imported = import_project(root, package, "Imported")
    assert {item["sha256"] for item in repo.open_project(imported)["input_catalog"]} == expected


@pytest.mark.parametrize("case", ["duplicate", "case", "link", "reparse", "executable",
                                  "undeclared", "free", "count", "member", "total"])
def test_zip_structural_checks(tmp_path, monkeypatch, case):
    import shutil
    import stat
    import warnings
    from pyteck.respecth import project_archive as packages
    from pyteck.respecth.workspace_protocol import encode

    package = tmp_path / "bad.ptproj.zip"
    names = {"duplicate": ["same", "same"], "case": ["Folder/A", "folder/b"],
             "executable": ["thing.exe"]}.get(case, ["ordinary"])
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        with zipfile.ZipFile(package, "w") as archive:
            for name in names:
                info = zipfile.ZipInfo(name)
                if case == "link":
                    info.create_system = 3
                    info.external_attr = stat.S_IFLNK << 16
                if case == "reparse":
                    info.external_attr = 0x400
                archive.writestr(info, b"payload")
            archive.writestr("manifest.json", encode({"format": "ptproj", "schema_version": 1, "files": {}}))
    if case == "free":
        monkeypatch.setattr(shutil, "disk_usage", lambda _: shutil._ntuple_diskusage(0, 0, 0))
    if case in {"count", "member", "total"}:
        monkeypatch.setattr(packages, {"count": "_MAX_ITEMS", "member": "_MAX_MEMBER",
                                      "total": "_MAX_TOTAL"}[case], 1)
    with pytest.raises(ValueError):
        with packages.validated_archive(package, tmp_path):
            pytest.fail(f"Archive check did not reject {case}")
    assert not list(tmp_path.glob(".unpack-*"))


def test_scratch_fail_closed_with_disk_and_permission_checks(tmp_path, monkeypatch):
    import shutil
    from pyteck.respecth import workspace_identity as identity

    monkeypatch.setattr(identity, "_platform_base", lambda: tmp_path)
    assert identity.scratch_preflight()["can_compute"]
    for path in ("x/" * 100 + "history.h5", "elsewhere/../history.h5"):
        result = identity.scratch_preflight(internal_path=path)
        assert not result["can_compute"]
        assert result["reason"]["code"] in {"InternalPathTooLong", "InvalidInternalPath"}
    with monkeypatch.context() as ctx:
        ctx.setattr(shutil, "disk_usage", lambda _: shutil._ntuple_diskusage(1, 1, 0))
        assert identity.scratch_preflight()["reason"]["code"] == "InsufficientSpace"
    with monkeypatch.context() as ctx:
        def denied(_):
            raise PermissionError("injected")
        ctx.setattr(identity, "_verify_private_workspace_directory", denied)
        assert identity.scratch_preflight()["reason"]["code"] == "PermissionDenied"
    with identity.scratch_directory(prefix="a-") as first, identity.scratch_directory(prefix="b-") as second:
        assert first != second
        assert Path(first).parent == Path(second).parent
    assert not Path(first).exists() and not Path(second).exists()
    with monkeypatch.context() as ctx:
        ctx.setattr(identity, "_platform_base", lambda: tmp_path / "中文")
        assert identity.scratch_preflight()["reason"]["code"] == "NonAscii"
    assert identity.scratch_preflight("//server/share/PyTeCK")["reason"]["code"] == "NotLocal"


def test_simulation_package_identity_and_missing_inputs(tmp_path):
    from pyteck.respecth import project_repository as repo
    from pyteck.respecth.project_archive import export_simulation, import_simulation, validated_archive

    mech = tmp_path / "m.yaml"
    mech.write_text("test", encoding="utf-8")
    digest = hashlib.sha256(mech.read_bytes()).hexdigest()
    initial = repo.save_revision(tmp_path, "Source", inputs={"mechanism": mech},
                                 simulation={"selection": {"input_ids": [digest]},
                                             "draft": {"attempt_id": "prior", "solver": {"rtol": 1e-7}}})
    target = repo.save_revision(tmp_path, "Target")
    source, destination = initial.parents[1], target.parents[1]
    original = repo.open_project(source)["active_simulation_id"]
    path = tmp_path / "simulation.ptsim.zip"
    export_simulation(source, original, path)
    with validated_archive(path, tmp_path) as (_, manifest):
        assert manifest["portable"] is True
        assert "attempt_id" not in manifest["simulation"]["draft"]
    receipt = import_simulation(tmp_path, destination.name, path, expected_revision=target.name)
    saved = repo.open_project(destination)
    assert receipt.name == saved["revision"]
    assert saved["active_simulation_id"] != original
    assert len(saved["input_catalog"]) == 1 and saved["input_catalog"][0]["sha256"] == digest
    incomplete = repo.save_revision(tmp_path, "Missing",
                                    simulation={"selection": {"input_ids": ["missing"]}})
    path = tmp_path / "missing.ptsim.zip"
    project = incomplete.parents[1]
    export_simulation(project, repo.open_project(project)["active_simulation_id"], path)
    with validated_archive(path, tmp_path) as (_, manifest):
        assert manifest["portable"] is False
        assert manifest["missing_inputs"] == [{"input_id": "missing"}]


def test_archive_cancel_has_zero_publication(tmp_path):
    from pyteck.respecth import project_repository as repo
    from pyteck.respecth.project_archive import export_project, preview_project

    revision = repo.save_revision(tmp_path, "Source")
    source = revision.parents[1]
    marker = source / "project.json"
    before = marker.read_bytes()
    path = tmp_path / "cancelled.ptproj.zip"
    assert preview_project(source)["attachments"] == []
    with pytest.raises(InterruptedError):
        export_project(source, path, cancel=lambda: True)
    assert not path.exists()
    assert marker.read_bytes() == before
