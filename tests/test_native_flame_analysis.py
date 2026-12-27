from pathlib import Path
import json
import math

import pytest

from pyteck.respecth.analysis import compute_sensitivity, _solve_observable
from pyteck.respecth.runner import load_config, prepare_run
from pyteck.respecth.solvers import FlameSimulation, simulate_case


def test_native_flame_adjoint_against_independent_difference(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.setenv("PYTECK_WORKSPACE", str(tmp_path))
    config = load_config(root / "examples/respecth/demo.yaml")
    config.output = str(tmp_path / "prepared")
    _, cases, _ = prepare_run(config)
    case = next(c for c in cases if c.kind == "flame" and c.condition.scan_value == 1
                and c.mechanism.id == "h2o2")

    calls = []
    checks = []
    solve = FlameSimulation.solve

    def track_solve(self, *, verify_reference=False):
        calls.append(verify_reference)
        history, extra = solve(self, verify_reference=verify_reference)
        if verify_reference:
            checks.append(extra["flame_checks"])
        return history, extra

    monkeypatch.setattr(FlameSimulation, "solve", track_solve)
    result = simulate_case(case, tmp_path / "flame")
    assert result.status == "success", result.reason
    assert calls == [False]

    target = case.targets[0]["key"]
    index = 10
    output = compute_sensitivity(case, result, target, [index], tmp_path, isolated=False)
    assert output["method"] == "Cantera flame-speed adjoint"
    assert output["planned_perturbed_solves"] == 0
    assert output["rows"][0]["status"] == "success"

    step = 1e-3
    multipliers = [math.exp(h) for h in (step, -step)]
    values = [_solve_observable(case, target, tmp_path, index, multiplier)
              for multiplier in multipliers]
    assert calls == [False, True, True]
    for check, value in zip(checks, values, strict=True):
        coarse, refined, wide = check["speeds_m_per_s"]
        widths = check["widths_m"]
        nodes = check["nodes"]
        assert nodes[0] < nodes[1] < nodes[2]
        assert widths[1] == pytest.approx(widths[0])
        assert widths[2] == pytest.approx(2 * widths[1])
        assert check["grid_change_m_per_s"] == abs(refined - coarse) <= check["allowance_m_per_s"]
        assert check["domain_change_m_per_s"] == abs(wide - refined) <= check["allowance_m_per_s"]
        assert value == wide

    reference = (values[0] - values[1]) / (2 * step * output["baseline"])
    coefficient = output["rows"][0]["coefficient"]
    (tmp_path / "flame-reference.json").write_text(json.dumps({
        "reaction_index": index, "step": step, "multipliers": multipliers,
        "baseline_m_per_s": output["baseline"], "checks": checks,
        "reference": reference, "adjoint": coefficient,
    }, indent=2), encoding="utf-8")
    assert coefficient == pytest.approx(reference, rel=.03, abs=1e-4)
