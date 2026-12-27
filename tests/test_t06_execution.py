"""T06 execution receipts, retained history levels and diagnostics."""
from dataclasses import asdict, replace
import json
from pathlib import Path

import h5py
import numpy as np
import pytest

from pyteck.respecth import recovery
from pyteck.respecth.compact_storage import compact_history
from pyteck.respecth.models import RunConfig
from pyteck.respecth.runner import prepare_run
from pyteck.respecth.workspace_client import WorkspaceClient
from pyteck.respecth.workspace_entry import check_config, submit, wait_attempt
from pyteck.respecth.workspace_service import WorkspaceService

from tests.test_t05c_business import config, root
from tests.test_t06_contract import COMPLETION, DEMO, record, saved


@pytest.mark.parametrize("level", ["full", "sampled", "endpoints", "absent"])
def test_storage_grades_are_distinct(saved, level):
    _, experiments, cases, source, _ = saved
    case = cases[0]
    original = Path(source.history_path)
    result = replace(source, metadata={key: value for key, value in source.metadata.items()
                                      if key in {"backend", "cantera_version"}})
    if level == "sampled":
        with h5py.File(original, "r+") as stream:
            stream.attrs["trajectory_sampling_interval"] = .0025
    elif level == "endpoints":
        compact_history(original)
    elif level == "absent":
        result = replace(result, history_path="")
    result = recovery.seal_result(result, case, absent=level == "absent")
    quality = recovery.result_quality(asdict(result), case)
    assert quality == {"solve_completed": True, "history_level": level, "history_integrity": "complete",
                       "numerical_verification": "not_run", "history_reason": ""}
    assert recovery.verified_history(asdict(result)) == (level != "absent")
    if level == "absent":
        assert not recovery.accepts_exact_result(case, result)
        from pyteck.respecth.evaluation import evaluate_results
        row = evaluate_results(experiments, [result], cases=[case])["rows"][0]
        assert row["ranking_status"] == "success"
        result.predictions[next(iter(result.predictions))] += .01
        assert recovery.result_quality(asdict(result), case)["history_integrity"] == "invalid"
    else:
        original.unlink()
        assert recovery.result_quality(asdict(result), case)["history_integrity"] == "invalid"


@pytest.mark.parametrize("damage", ["shape", "units", "nonfinite_middle", "nonmonotonic", "bad_endpoint",
                                    "missing_validation", "history_validation_failure", "fingerprint"])
def test_history_schema_rejects_damaged_commits(saved, damage):
    _, _, cases, source, _ = saved
    with h5py.File(source.history_path, "r+") as stream:
        if damage == "shape":
            del stream["mass_fractions"]
            stream.create_dataset("mass_fractions", data=np.zeros((5, 2)))
        elif damage == "units":
            units = json.loads(stream.attrs["units"])
            units["pressure"] = "atm"
            stream.attrs["units"] = json.dumps(units)
        elif damage == "nonfinite_middle":
            stream["pressure"][2] = np.inf
        elif damage == "nonmonotonic":
            stream["time"][2] = stream["time"][1]
        elif damage == "bad_endpoint":
            stream["temperature"][-1] = -100
        elif damage == "missing_validation":
            del stream.attrs["validation"]
        elif damage == "history_validation_failure":
            stream.attrs["validation"] = json.dumps({"requested": True, "passed": False})
        else:
            embedded = json.loads(stream.attrs["case"])
            embedded["config"]["_cache_backend"]["versions"]["cantera_version"] = "other"
            stream.attrs["case"] = json.dumps(embedded)
    quality = recovery.result_quality(asdict(source), cases[0])
    assert quality["solve_completed"] is True
    assert quality["history_integrity"] == "invalid"
    assert not recovery.verified_history(asdict(source))
    if damage == "history_validation_failure":
        assert quality["numerical_verification"] == "failed"


def test_real_execution_default_single_solve_and_frozen_relaxed_hit(root, config):
    from pyteck.respecth.models import file_hash
    with WorkspaceService(root):
        client = WorkspaceClient(root, timeout=90)
        first = check_config(client, config, simulation_id="t06")
        first_result = wait_attempt(client, submit(client, first, key="t06-single"))
        assert first_result["phase"] == "completed", first_result
        assert first_result["submitted"] == first_result["committed"] == first["totals"]["Q"] == 2
        output = Path(config["output"])
        manifest_path = output / "manifest.json"
        cold = json.loads(manifest_path.read_text(encoding="utf-8"))
        assert {key: len(value) for key, value in cold["workload"].items()} == {"H": 0, "F": 0, "B": 0, "Q": 2}
        assert len(cold["submitted_cases"]) == len(set(cold["submitted_cases"])) == 2
        assert all(result["validation"] == COMPLETION for result in cold["results"])
        histories = {Path(result["history_path"]): result["metadata"]["history_receipt"]["sha256"]
                     for result in cold["results"]}
        assert histories == {path: file_hash(path) for path in histories}
        intents = list((output / ".attempts").glob("*/*/intent.json"))
        assert len(intents) == 2
        source_files = [*(output / ".attempts").glob("*/*/*.json"), *(output / "cache").glob("*.json")]
        before_source = {path: file_hash(path) for path in source_files}

        exact = check_config(client, config, simulation_id="t06")
        assert exact["totals"]["H"] == 2 and exact["totals"]["Q"] == 0
        hit = wait_attempt(client, submit(client, exact, key="t06-exact"))
        assert hit["submitted"] == hit["committed"] == 0

        strict = check_config(client, {**config, "solver": {"rtol": 2e-9, "cache_reuse": "exact"}},
                              simulation_id="t06-strict")
        assert strict["totals"]["H"] == 0 and strict["totals"]["Q"] == 2
        relaxed = check_config(client, {**config, "solver": {"rtol": 2e-9}}, simulation_id="t06")
        assert relaxed["totals"]["H"] == 2 and relaxed["totals"]["Q"] == 0
        reused = wait_attempt(client, submit(client, relaxed, key="t06-relaxed"))
        assert reused["phase"] == "completed", reused
        assert reused["submitted"] == reused["committed"] == 0
        warm = json.loads(manifest_path.read_text(encoding="utf-8"))
        assert all(row["metadata"]["cache_reuse"]["numerical_options"]["rtol"] ==
                   {"requested": 2e-9, "effective": cold["cases"][0]["config"]["rtol"]} for row in warm["results"])
        assert list((output / ".attempts").glob("*/*/intent.json")) == intents
        assert histories == {path: file_hash(path) for path in histories}
        assert before_source == {path: file_hash(path) for path in before_source}


def test_explicit_flame_qualification_is_opt_in(tmp_path, monkeypatch):
    from pyteck.respecth.solvers import FlameSimulation
    monkeypatch.setenv("PYTECK_WORKSPACE", str(tmp_path))
    config = RunConfig.from_dict({"datasets": [str(DEMO / "synthetic-flame.xml")],
        "mechanisms": [{"id": "gas", "path": str(DEMO / "mechanisms/gri30.yaml")}],
        "output": str(tmp_path / "run"), "grid": {"enabled": False}}, tmp_path)
    _, cases, _ = prepare_run(config)
    case = cases[0]
    calls = []

    class CountedFlame:
        def __init__(self, flame):
            object.__setattr__(self, "flame", flame)

        def __getattr__(self, name):
            return getattr(self.flame, name)

        def __setattr__(self, name, value):
            setattr(self.flame, name, value)

        def solve(self, *args, **kwargs):
            calls.append(kwargs["auto"])
            return self.flame.solve(*args, **kwargs)

    def fresh_simulation():
        simulation = FlameSimulation(case)
        simulation.setup_case(path=str(tmp_path))
        new_flame = simulation._new_flame
        monkeypatch.setattr(simulation, "_new_flame", lambda width: CountedFlame(new_flame(width)))
        return simulation

    _, ordinary = fresh_simulation().solve()
    assert calls == [True] and "flame_checks" not in ordinary
    calls.clear()
    _, qualified = fresh_simulation().solve(verify_reference=True)
    assert calls == [True, False, False]
    assert "flame_checks" in qualified


def test_fixed_time_temperature_is_diagnostic_not_idt(tmp_path, monkeypatch):
    from pyteck.respecth.analysis import compute_temperature_sensitivity
    from pyteck.respecth.evaluation import evaluate_results

    monkeypatch.setenv("PYTECK_WORKSPACE", str(tmp_path))
    config = RunConfig.from_dict({"datasets": [str(DEMO / "synthetic-ignition.xml")],
        "mechanisms": [{"id": "gas", "path": str(DEMO / "mechanisms/h2o2.yaml")}],
        "output": str(tmp_path / "run"), "grid": {"enabled": False}}, tmp_path)
    experiments, cases, _ = prepare_run(config)
    case = cases[0]
    original = record(case, tmp_path / "original.h5")
    calls = []

    def coefficients(*args):
        calls.append(args[3])
        return 900., [.003], {"all_species_path": "synthetic"}

    monkeypatch.setattr("pyteck.respecth.analysis._native_temperature", coefficients)
    diagnostic = compute_temperature_sensitivity(case, original, [0], .005, isolated=False)
    assert calls == [1]
    assert diagnostic["target_key"] == "temperature_at_fixed_time"
    assert diagnostic["definition"].startswith("S_T=(1/T)*dT/dln(m) at a fixed time")
    assert diagnostic["rows"][0]["derivative"] == pytest.approx(2.7)
    target = case.targets[0]
    replacement = {**target, "series_id": target["key"], "key": diagnostic["target_key"]}
    proxy = replace(case, targets=[replacement])
    result = record(proxy, tmp_path / "proxy.h5")
    report = evaluate_results(experiments, [result], cases=[proxy])
    assert report["rows"][0]["quantity"] == "temperature_at_fixed_time"
    assert report["rows"][0]["role"] == "diagnostic"
    assert report["formal"]["boards"] == []
