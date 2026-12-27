"""Public smoke tests for the two HDF5 consumers and experiment paths."""

import importlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest


def legacy_roundtrip(directory):
    import cantera as ct
    import numpy as np
    import tables

    from pyteck.simulation import HomogeneousReactorSimulation

    gas = ct.Solution("h2o2.yaml")
    gas.TPX = 1200, ct.one_atm, "H2:2,O2:1,AR:7"
    path = directory / "legacy.h5"
    properties = SimpleNamespace(ignition_target="temperature", ignition_type="d/dt max", rcm_data=None)
    simulation = HomogeneousReactorSimulation(
        "ignition delay", "shock tube", {"id": "t00", "save-file": path}, properties
    )
    simulation.reac = ct.IdealGasReactor(gas, clone=True)
    simulation.reac_net = ct.ReactorNet([simulation.reac])
    simulation.time_end = .005
    simulation.run_case()
    simulation.process_results()
    delay = simulation.meta["simulated-ignition-delay"].magnitude
    assert 0 < delay < simulation.time_end

    with tables.open_file(path, "r") as store:
        table = store.root.simulation
        assert table.colnames == ["time", "temperature", "pressure", "volume", "mass_fractions"]
        times = table.col("time")
        temperatures = table.col("temperature")
        fractions = table.col("mass_fractions")
        assert times[0] == 0 and times[-1] >= simulation.time_end and np.all(np.diff(times) > 0)
        assert temperatures[0] == 1200 and temperatures[-1] > 1250
        np.testing.assert_allclose(fractions.sum(axis=1), 1, atol=1e-8)
        return {
            "path": str(path), "rows": len(times), "columns": table.colnames,
            "ignition_delay_s": float(delay), "final_time_s": float(times[-1]),
        }


def respecth_roundtrip(directory):
    import h5py
    import numpy as np

    from pyteck.respecth.models import Condition, Mechanism, SimulationCase, file_hash
    from pyteck.respecth.recovery import verified_history
    from pyteck.respecth.solvers import _save_history

    path = directory / "history.h5"
    species = ["H2", "AR"]
    case = SimulationCase(
        "t00", "fixture", "dg1", [0], "profile",
        Condition("time", .001, 1000, 101325, {"H2": .2, "AR": .8}),
        Mechanism("synthetic", "", "gas", "", {}, species, False), {}, [],
    )
    history = {
        "time": [0., .001], "temperature": [1000., 1001.], "pressure": [101325., 101326.],
        "mole_fractions": [[.2, .8], [.19, .81]],
    }
    validation = {"passed": True}
    _save_history(path, history, case, validation)
    digest = file_hash(path)
    assert verified_history({
        "case_id": case.id, "status": "success", "validation": validation, "history_path": str(path),
    })
    with h5py.File(path, "r") as store:
        assert store.attrs["case_id"] == case.id
        assert json.loads(store.attrs["species_names"]) == species
        assert json.loads(store.attrs["units"])["time"] == "s"
        assert all(store[name].compression == "gzip" for name in history)
        for name, expected in history.items():
            np.testing.assert_array_equal(store[name][:], expected)
    assert file_hash(path) == digest
    return {"path": str(path), "rows": len(history["time"]), "datasets": sorted(history), "sha256": digest}


def import_order(first, second, directory):
    assert not {"tables", "h5py"}.intersection(sys.modules)
    for name in (first, second):
        importlib.import_module(name)
    import h5py
    import pyteck
    import tables

    return {
        "order": [first, second],
        "executable": sys.executable,
        "pyteck": pyteck.__file__,
        "tables": {"path": tables.__file__, "version": tables.__version__, "hdf5": tables.hdf5_version},
        "h5py": {"path": h5py.__file__, "version": h5py.__version__, "hdf5": h5py.version.hdf5_version,
                 "hdf5_built_against": list(h5py.version.hdf5_built_version_tuple)},
        "legacy": legacy_roundtrip(directory),
        "history": respecth_roundtrip(directory),
    }


@pytest.mark.parametrize(("first", "second"), [("tables", "h5py"), ("h5py", "tables")])
def test_hdf5_import_order_and_roundtrips(first, second, tmp_path_factory):
    directory = tmp_path_factory.mktemp("h5")
    process = subprocess.run(
        [sys.executable, "-B", __file__, first, second, str(directory)],
        capture_output=True, encoding="utf-8", timeout=90,
    )
    assert process.returncode == 0, process.stdout + process.stderr
    receipt = json.loads((directory / "roundtrip.json").read_text(encoding="utf-8"))
    assert receipt["order"] == [first, second]
    assert receipt["legacy"]["rows"] > 1 and receipt["history"]["rows"] == 2


@pytest.mark.parametrize("long_path", [False, True], ids=["short", "unicode-long"])
def test_read_public_xml_under_test_path(long_path, tmp_path_factory):
    from pyteck.respecth.models import file_hash
    from pyteck.respecth.reader import discover_experiments, load_experiment

    root = Path(__file__).resolve().parents[1]
    source = root / "examples/respecth/synthetic-jsr.xml"
    directory = tmp_path_factory.mktemp("path")
    if long_path:
        component = "中文 路径 " + "x" * 48
        directory = directory / component
        tail_length = 230 - len(str(directory / "input.xml")) - 1
        directory = directory / ("长路径 " + "x" * (tail_length - 4))
        directory.mkdir(parents=True)
    xml = directory / "input.xml"
    shutil.copyfile(source, xml)
    assert not long_path or len(str(xml)) >= 230
    assert discover_experiments(directory) == [xml]
    experiment = load_experiment(xml)
    assert experiment.sha256 == file_hash(source)
    assert experiment.kind == "jsr" and experiment.groups and experiment.observations
    assert not experiment.issues


if __name__ == "__main__":
    first, second, path = sys.argv[1:]
    directory = Path(path)
    receipt = import_order(first, second, directory)
    (directory / "roundtrip.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
