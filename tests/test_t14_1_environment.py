"""Regression for the release string emitted by the Windows v252 setup script."""
from types import SimpleNamespace

import pytest

from pyteck.respecth.backends.chemkin_cli import protocol
from pyteck.respecth.backends.chemkin_cli.process import ProtocolError


@pytest.mark.parametrize("version, accepted", [("2025 R2", True), ("25.2", True),
                                                  ("2025 R1", False), ("2026 R2", False)])
def test_v252_setup_release_banner(tmp_path_factory, monkeypatch, version, accepted):
    tmp_path = tmp_path_factory.mktemp("e")
    if protocol.os.name != "nt":
        pytest.skip("v252 setup uses Windows cmd.exe")
    work = tmp_path / "work"
    work.mkdir()
    runtime = tmp_path / "rt"
    runtime.mkdir()
    setup = tmp_path / "run_chemkin_env_setup.bat"
    (tmp_path / "chem.exe").touch()
    monkeypatch.setattr(protocol, "_installed", lambda *args: setup)

    def launch(*args, **kwargs):
        env = args[2]
        capture = "\r\n".join([*(f"{k}={v}" for k, v in env.items() if k != "PATH"),
                                f"CHEMKIN_VERS={version}", f"PATH={tmp_path}"])
        (work / "runtime.env").write_bytes(capture.encode("utf-16-le"))

    installation = SimpleNamespace(root=tmp_path)
    if accepted:
        assert protocol._environment(installation, {"components": {}}, work, launch, runtime_tmp=runtime)["CHEMKIN_VERS"] == version
    else:
        with pytest.raises(ProtocolError, match="version_mismatch"):
            protocol._environment(installation, {"components": {}}, work, launch, runtime_tmp=runtime)
    assert not (work / "runtime.env").exists()

