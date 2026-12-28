"""Offline R2 contract regressions. No commercial process is started."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import time
from types import SimpleNamespace
from tempfile import TemporaryDirectory

import pytest

from pyteck.respecth.backends.chemkin_cli import process, protocol
from pyteck.respecth.workspace_identity import _private_directory

BAD_VERSIONS = [
    ["CHEMKIN_VERSION=25.2", "CHEMKIN_VERS=2025 R1"],
    ["CHEMKIN_VERS=25.2", "CHEMKIN_VERSION=2025 R1"],
    ["CHEMKIN_VERSION=252.1", "CHEMKIN_VERS=25.2.2"],
    ["CHEMKIN_VERS=2025 R2", "Chemkin_vers=252"],
    ["CHEMKIN_VERSION=", "CHEMKIN_VERS=252"],
    ["CHEMKIN_VERS=2025 R2 garbage"],
    [],
]


@pytest.mark.skipif(os.name != "nt", reason="Windows environment setup")
@pytest.mark.parametrize("versions, version_ok", [
    *[(v, False) for v in BAD_VERSIONS],
    (["CHEMKIN_VERSION=v25.2", "CHEMKIN_VERS=2025 R2"], True),
    (["CHEMKIN_VERS=252"], True),
])
def test_r2_environment_export(tmp_path_factory, monkeypatch, versions, version_ok):
    tmp_path = tmp_path_factory.mktemp("e")
    env_before = dict(os.environ)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    setup = bindir / "run_chemkin_env_setup.bat"
    setup.touch()
    (bindir / "chem.exe").touch()
    work = tmp_path / "cwd"
    work.mkdir()
    runtime_tmp = tmp_path / "rt"
    runtime_tmp.mkdir()
    monkeypatch.setattr(protocol, "_installed", lambda *_: setup)

    def launch(name, argv, env, outputs, **kwargs):
        assert env["TEMP"] == env["TMP"] == str(runtime_tmp)
        lines = [*(f"{k}={v}" for k, v in env.items() if k not in {"PATH", "TEMP", "TMP"}),
                 *versions, f"PATH={bindir}", f"TEMP={work}", f"TMP={work}"]
        (work / "runtime.env").write_text("\r\n".join(lines), encoding="utf-16-le")

    inst = SimpleNamespace(root=tmp_path)
    if version_ok:
        exported = protocol._environment(inst, {"components": {}}, work, launch, runtime_tmp=runtime_tmp)
        assert exported["TEMP"] == exported["TMP"] == str(runtime_tmp)
    else:
        with pytest.raises(process.ProtocolError, match="version_mismatch"):
            protocol._environment(inst, {"components": {}}, work, launch, runtime_tmp=runtime_tmp)
    assert not (work / "runtime.env").exists()
    assert dict(os.environ) == env_before


@pytest.mark.parametrize("report, old, license_error, expected", [
    ("prefix NO ERRORS FOUND ON INPUT: suffix", False, False, "preprocess_failed"),
    ("NO ERRORS FOUND ON INPUT:\n", True, False, "stale_output"),
    ("", False, False, "output_incomplete"),
    ("NO ERRORS FOUND ON INPUT:\nERROR: broken\n", False, False, "preprocess_failed"),
    ("NO ERRORS FOUND ON INPUT:\n", True, True, "license_error"),
    ("NO ERRORS FOUND ON INPUT:\n", False, False, None),
])
def test_r2_requires_fresh_complete_diagnostic(tmp_path, report, old, license_error, expected):
    for channel in ("stdout", "stderr"):
        (tmp_path / f"preprocess.{channel}").write_text(
            "License checkout rejected: license unavailable\n" if license_error else "", encoding="utf-8")
    path = tmp_path / "chem.out"
    path.write_text(report, encoding="utf-8")
    launched = time.time_ns()
    os.utime(path, ns=(launched, launched + (-1_000_000_000 if old else 1_000_000)))
    item = {"job": {}}

    def inspect():
        process.inspect_logs(tmp_path, "preprocess", 0, item, report=path,
                             required="NO ERRORS FOUND ON INPUT:", launched_ns=launched)
    if expected:
        with pytest.raises(process.ProtocolError, match=expected):
            inspect()
    else:
        inspect()


def _good_job():
    return dict(verified=True, job_handle_inheritable=False, cause="shutdown", forced=False,
                members_before=1, handles_before=2, members_after=0, handles_after=0,
                pipe_thread_alive=False, pipe_fds_after=0)


@pytest.mark.parametrize("mode", ["ok", "missing_job", "bad_job", "disk_full", "scratch_ansys", "cancel"])
def test_r2_stage_journal(tmp_path, monkeypatch, mode):
    work = tmp_path / "s"
    archive = tmp_path / "a"
    work.mkdir()
    archive.mkdir()
    stages = {}
    calls = []

    def invoke(argv, directory, env, stage, deadline, cancel, item):
        calls.append(stage)
        assert json.loads((archive / "stage-preprocess.json").read_text())["state"] == "running"
        item.update(launched=True, exitcode=0, elapsed_seconds=.1)
        if mode != "missing_job":
            item["job"] = _good_job()
        if mode == "bad_job":
            item["job"]["handles_after"] = 1
        if mode == "scratch_ansys":
            (work / ".ansys").mkdir()
        for channel in ("stdout", "stderr"):
            (work / f"preprocess.{channel}").touch()
        (work / "chem.out").write_text("NO ERRORS FOUND ON INPUT:\n")
        if mode == "cancel":
            raise process.ProtocolError("cancelled", stage)
        return 0

    monkeypatch.setattr(process, "execute", invoke)
    original = getattr(process, "atomic_json", None)
    if mode == "disk_full":
        def atomic_write(path, data):
            if data["state"] != "running":
                raise OSError("disk full")
            return original(path, data)
        monkeypatch.setattr(process, "atomic_json", atomic_write)
    code = {"missing_job":"job_evidence_incomplete", "bad_job":"job_not_drained",
            "disk_full":"evidence_write_failed", "scratch_ansys":"scratch_license_log",
            "cancel":"cancelled"}.get(mode)
    def launch():
        process.run_stage(work, archive, stages, "preprocess", [str(Path(os.__file__))], {},
                          ("chem.out",), time.monotonic()+10, None, report="chem.out",
                          required="NO ERRORS FOUND ON INPUT:")
    if code:
        with pytest.raises(process.ProtocolError, match=code):
            launch()
    else:
        launch()
    assert calls == ["preprocess"]
    assert work.is_dir()
    saved = json.loads((archive / "stage-preprocess.json").read_text())
    if mode not in {"ok", "disk_full"}:
        assert saved["state"] == code
    if mode == "ok":
        assert saved["job"] == _good_job()
        assert stages["preprocess"]["checkpoint_sha256"] == sha256((archive / "stage-preprocess.json").read_bytes()).hexdigest()


@pytest.mark.skipif(os.name != "nt", reason="Windows file sharing lock")
def test_r2_async_license_log_is_outside_scratch(tmp_path, monkeypatch):
    monkeypatch.setenv("COMPUTERNAME", "fixture-host")
    import _winapi
    work = tmp_path / "s"
    rt = tmp_path / "r"
    work.mkdir()
    rt.mkdir()
    (rt / ".ansys").mkdir()
    path = rt / ".ansys" / "ansyscl.fixture-host.1234.100.log"
    path.write_bytes(b"private")
    handle = _winapi.CreateFile(str(path), 0x80000000, 1, 0, 3, 0x80, 0)
    try:
        result = protocol._finish_scratch(work, rt, tmp_path, {}, (1234,))
        assert result["scratch_cleaned"] is True
        assert result["runtime_tmp_state"] == "deferred_license_logs"
        assert path.is_file()
    finally:
        _winapi.CloseHandle(handle)


@pytest.mark.parametrize("fault", ["copy", "cleanup", "renamed_checkpoint"])
def test_r2_cleanup_never_erases_failed_evidence(tmp_path, monkeypatch, fault):
    work = tmp_path / "s"
    rt = tmp_path / "r"
    archive = tmp_path / "a"
    for folder in (work,rt,archive):
        folder.mkdir()
    (work/"chem.inp").write_bytes(b"input")
    journal = archive/"stage-preprocess.json"
    journal.write_bytes(b"{}")
    stages = {"preprocess":{"launched":True, "job":_good_job(),
                            "checkpoint_sha256":sha256(journal.read_bytes()).hexdigest()}}
    if fault == "copy":
        def refuse(*args):
            raise OSError("archive unavailable")
        monkeypatch.setattr(protocol, "_archive", refuse)
    elif fault == "cleanup":
        def refuse(*args):
            raise PermissionError("fixture lock")
        monkeypatch.setattr(protocol.shutil, "rmtree", refuse)
    else:
        journal.unlink()
    evidence = protocol._finish_scratch(work, rt, archive, stages, (), names=("chem.inp",))
    assert evidence["scratch_cleaned"] is False
    assert evidence["scratch_action"] == "quarantined"
    assert (work/"chem.inp").exists()



@pytest.mark.skipif(os.name != "nt", reason="Windows environment setup")
@pytest.mark.parametrize("fault, expected", [
    ("wrong_bin", "environment_failed"),
    ("profile_changed", "environment_config_changed"),
    ("license_route_changed", "environment_config_changed"),
    ("version_conflict", "version_mismatch"),
])
def test_r2_environment_rejects_changed_bindings(tmp_path_factory, monkeypatch, fault, expected):
    root = tmp_path_factory.mktemp("b")
    work, runtime, binary, wrong = [root / x for x in ("s", "r", "b", "w")]
    for directory in (work, runtime, binary, wrong):
        directory.mkdir()
    setup = binary / "run_chemkin_env_setup.bat"
    setup.touch()
    (binary / "chem.exe").touch()
    (wrong / "chem.exe").touch()
    monkeypatch.setattr(protocol, "_installed", lambda *_: setup)
    snapshot = dict(os.environ)

    def launch(name, argv, env, outputs, **kwargs):
        env = dict(env)
        env.update(PATH=str(wrong if fault == "wrong_bin" else binary), CHEMKIN_VERS="2025 R2")
        if fault == "profile_changed":
            env["USERPROFILE"] = str(work)
        if fault == "license_route_changed":
            env["ANSYSLI_SERVERS"] = "fixture-only-unapproved-route"
        if fault == "version_conflict":
            env["CHEMKIN_VERSION"] = "2025 R1"
        text = "\r\n".join(f"{key}={value}" for key, value in env.items())
        (work / "runtime.env").write_text(text, encoding="utf-16-le")

    with pytest.raises(process.ProtocolError, match=expected):
        protocol._environment(SimpleNamespace(root=root), {"components": {}}, work, launch, runtime_tmp=runtime)
    assert not (work / "runtime.env").exists()
    assert dict(os.environ) == snapshot


def test_r2_fingerprint_drift_is_blocked_before_launch(tmp_path):
    executable = tmp_path / "chem.exe"
    executable.write_bytes(b"stub")
    digest = sha256(executable.read_bytes()).hexdigest()
    installation = SimpleNamespace(root=tmp_path, paths={"chem.exe": executable},
        report={"components":{"chem.exe":{"sha256":digest}}})
    runtime = {"components":{"chem.exe":digest}}
    assert protocol._installed(installation, "chem.exe", "preprocess", runtime) == executable
    executable.write_bytes(b"changed")
    with pytest.raises(process.ProtocolError, match="installation_changed"):
        protocol._installed(installation, "chem.exe", "preprocess", runtime)


def test_r2_native_stage_refuses_stale_report_even_with_success_marker(tmp_path):
    archive = tmp_path / "a"
    archive.mkdir()
    (tmp_path / "chem.out").write_text("NO ERRORS FOUND ON INPUT:\n")
    stages = {}
    with pytest.raises(process.ProtocolError, match="stale_output"):
        process.run_stage(tmp_path, archive, stages, "preprocess", [str(Path(os.__file__))], {},
                          ("chem.out",), time.monotonic()+1, None, report="chem.out",
                          required="NO ERRORS FOUND ON INPUT:")
    assert not stages
    assert not list(archive.iterdir())


def test_r2_runtime_unknown_file_is_retained(tmp_path):
    scratch, rt, target = [tmp_path / x for x in ("s", "r", "a")]
    for root in (scratch, rt, target):
        root.mkdir()
    (rt / "unexpected.bin").write_bytes(b"fixture")
    outcome = protocol._finish_scratch(scratch, rt, target, {}, ())
    assert outcome["runtime_tmp_state"] == "unexpected"
    assert outcome["scratch_action"] == "quarantined"
    assert scratch.is_dir() and (rt / "unexpected.bin").exists()



def test_r2_observer_priority_preserves_native_job_failure(tmp_path, monkeypatch):
    work, archive = [tmp_path / key for key in ("s", "a")]
    work.mkdir()
    archive.mkdir()
    stages = {}
    def invoke(argv, directory, env, stage, deadline, cancel, item):
        job = _good_job()
        job.update(forced=True, member_pids_before=[100, 101], worker_chain=[100])
        item.update(launched=True, exitcode=0, elapsed_seconds=.1, job=job)
        (work / "preprocess.stdout").touch()
        (work / "preprocess.stderr").touch()
        (work / "chem.out").write_text("NO ERRORS FOUND ON INPUT:\n")
        return 0

    def observer(stage, directory, item):
        raise process.ProtocolError("runtime_tmp_unexpected", stage)

    monkeypatch.setattr(process, "execute", invoke)
    with pytest.raises(process.ProtocolError, match="process_leak"):
        process.run_stage(work, archive, stages, "preprocess", [str(Path(os.__file__))], {},
                          ("chem.out",), time.monotonic()+10, None, report="chem.out",
                          required="NO ERRORS FOUND ON INPUT:", observer=observer)
    journal = json.loads((archive/"stage-preprocess.json").read_text())
    assert journal["state"] == "process_leak"
    assert journal["observer_error"] == "runtime_tmp_unexpected"
    assert work.is_dir()

