"""T10 tests: local neighborhood densification pure algorithm & physical constraints (SPEC §4, R14)."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import math
from pathlib import Path
import xml.etree.ElementTree as ET

import numpy as np
import pytest

from pyteck.respecth.cases import _dense, build_cases, prepare_mechanism
from pyteck.respecth.grid_controls import scan_grid
from pyteck.respecth.models import Condition, DataGroup, Experiment, ObservationSeries, Property, RunConfig
from pyteck.respecth.plan_service import compile_plan
from pyteck.respecth.reader import load_experiment
from pyteck.respecth.scope_selector import selector_from_rows

REPO = Path(__file__).resolve().parents[1]
EXAMPLES = REPO / "examples" / "respecth"
MECH_YAML = EXAMPLES / "mechanisms" / "h2o2.yaml"


def _make_mech(tmp_path: Path, mech_id: str = "A"):
    return prepare_mechanism({
        "id": mech_id,
        "path": str(MECH_YAML),
        "prepared_dir": str(tmp_path / "prepared"),
    })


def _make_pfr_experiment(
    xs: list[float],
    *,
    pressure: float = 101325.0,
    tau_fn=None,
    composition_fn=None,
    scan_name: str = "temperature",
    species_list: tuple[str, ...] = ("H2",),
    instruments: tuple[str, ...] = ("GC",),
    exp_id: str = "pfr-local",
    path: str = "pfr-local.xml",
    extra_conditions: list[Condition] | None = None,
    issues_at: dict[int, list[str]] | None = None,
) -> Experiment:
    tau_fn = tau_fn or (lambda _x: 0.05)
    composition_fn = composition_fn or (lambda _x: {"H2": 0.01, "O2": 0.01, "AR": 0.98})
    conditions = []
    for idx, x in enumerate(xs):
        temp = float(x) if scan_name == "temperature" else 900.0
        pres = float(x) if scan_name == "pressure" else float(pressure)
        rt = float(x) if scan_name == "residence time" else float(tau_fn(x))
        conditions.append(Condition(
            scan_name=scan_name,
            scan_value=float(x),
            temperature=temp,
            pressure=pres,
            composition=dict(composition_fn(x)),
            residence_time=rt,
            issues=list((issues_at or {}).get(idx, [])),
        ))
    if extra_conditions:
        conditions.extend(extra_conditions)
    points = [{scan_name: c.scan_value} for c in conditions]
    observations = []
    obs_idx = 0
    for inst in instruments:
        for sp in species_list:
            observations.append(ObservationSeries(
                id=f"obs{obs_idx}",
                group_id="dg1",
                property_id=f"p{obs_idx}",
                quantity="composition",
                species=sp,
                instrument=inst,
                units="mole fraction",
                source_type="reported",
                label=f"{sp} ({inst})",
                scan_name=scan_name,
                x=[c.scan_value for c in conditions],
                y=[0.005] * len(conditions),
                raw_values=[0.005] * len(conditions),
                point_indices=list(range(len(conditions))),
                uncertainty=[1e-4] * len(conditions),
            ))
            obs_idx += 1
    group = DataGroup("dg1", "dg1", [Property("x0", scan_name, "K" if scan_name == "temperature" else "")],
                      points, conditions, scan_name)
    return Experiment(
        id=exp_id,
        path=path,
        sha256="0" * 64,
        version="2.0",
        experiment_type="outlet concentration measurement",
        apparatus={"kind": "flow reactor"},
        bibliography={},
        common_properties=[],
        groups=[group],
        observations=observations,
    )


def _write_pfr_xml(path: Path, temps: list[float], *, pressures: list[float] | None = None,
                   taus: list[float] | None = None,
                   species: tuple[str, ...] = ("H2",),
                   instruments: tuple[str, ...] = ("GC",)) -> Path:
    pressures = pressures or [101325.0] * len(temps)
    taus = taus or [0.05] * len(temps)
    root = ET.Element("experiment")
    fv = ET.SubElement(root, "fileVersion")
    ET.SubElement(fv, "major").text = "1"
    ET.SubElement(fv, "minor").text = "0"
    rv = ET.SubElement(root, "ReSpecThVersion")
    ET.SubElement(rv, "major").text = "2"
    ET.SubElement(rv, "minor").text = "6"
    ET.SubElement(root, "experimentType").text = "outlet concentration measurement"
    ET.SubElement(ET.SubElement(root, "apparatus"), "kind").text = "flow reactor"
    common = ET.SubElement(root, "commonProperties")
    for name, val, unit in [("H2", "0.01", "mole fraction"), ("O2", "0.01", "mole fraction"), ("AR", "0.98", "mole fraction")]:
        prop = ET.SubElement(common, "property", name="initial composition", units=unit)
        ET.SubElement(prop, "speciesLink", preferredKey=name)
        ET.SubElement(prop, "value").text = val
    dg = ET.SubElement(root, "dataGroup", id="dg1")
    ET.SubElement(dg, "property", name="temperature", id="x1", units="K")
    ET.SubElement(dg, "property", name="pressure", id="x2", units="Pa")
    ET.SubElement(dg, "property", name="residence time", id="x3", units="s")
    obs_cols = []
    idx = 0
    for inst in instruments:
        for sp in species:
            pid = f"y{idx}"
            prop = ET.SubElement(dg, "property", name="composition", id=pid, units="mole fraction",
                                 instrument=inst, sourcetype="reported")
            ET.SubElement(prop, "speciesLink", preferredKey=sp)
            obs_cols.append(pid)
            idx += 1
    for t, p, tau in zip(temps, pressures, taus):
        dp = ET.SubElement(dg, "dataPoint")
        ET.SubElement(dp, "x1").text = repr(float(t))
        ET.SubElement(dp, "x2").text = repr(float(p))
        ET.SubElement(dp, "x3").text = repr(float(tau))
        for pid in obs_cols:
            ET.SubElement(dp, pid).text = "0.005"
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)
    return path


def _local_cfg(tmp_path: Path, exp_path: str, grid: dict, dataset_configs: dict | None = None,
               mech_id: str = "A") -> RunConfig:
    return RunConfig(
        datasets=[exp_path],
        mechanisms=[{"id": mech_id, "path": str(MECH_YAML)}],
        output=str(tmp_path / "out"),
        grid=grid,
        dataset_configs=dataset_configs or {},
    )


def _new_coords(xs, grid):
    return [float(v) for v in grid if not any(math.isclose(v, x, rel_tol=1e-12, abs_tol=1e-12) for x in xs)]


# --- 1. SPEC §4 exact coordinate examples ---

def test_spec_example_800_900_1300_k1_and_max_gap():
    xs = [800.0, 900.0, 1300.0]
    grid = scan_grid(xs, {"mode": "local", "extra_per_point": 1, "radius_fraction": 0.25}, "pfr", "temperature")
    assert _new_coords(xs, grid) == pytest.approx([825.0, 875.0, 1200.0])

    grid_gap = scan_grid(
        xs,
        {"mode": "local", "extra_per_point": 1, "radius_fraction": 0.25, "max_gap": 200.0},
        "pfr",
        "temperature",
    )
    assert _new_coords(xs, grid_gap) == pytest.approx([825.0, 875.0])

    grid_gap_map = scan_grid(
        xs,
        {"mode": "local", "extra_per_point": 1, "radius_fraction": 0.25, "max_gap": {"temperature": 200.0}},
        "pfr",
        "temperature",
    )
    assert _new_coords(xs, grid_gap_map) == pytest.approx([825.0, 875.0])


def test_spec_example_800_900_k2_and_single_endpoint():
    xs = [800.0, 900.0]
    grid = scan_grid(xs, {"mode": "local", "extra_per_point": 2, "radius_fraction": 0.25}, "pfr", "temperature")
    assert _new_coords(xs, grid) == pytest.approx([812.5, 825.0, 875.0, 887.5])

    single = scan_grid([800.0], {"mode": "local", "extra_per_point": 2, "radius_fraction": 0.25}, "pfr", "temperature")
    assert list(single) == [800.0]


def test_equidistant_tie_prefers_right_then_alternates():
    xs = [800.0, 900.0, 1000.0]
    g1 = scan_grid(xs, {"mode": "local", "extra_per_point": 1, "radius_fraction": 0.25}, "pfr", "temperature")
    assert _new_coords(xs, g1) == pytest.approx([825.0, 925.0, 975.0])
    g2 = scan_grid(xs, {"mode": "local", "extra_per_point": 2, "radius_fraction": 0.25}, "pfr", "temperature")
    assert _new_coords(xs, g2) == pytest.approx([812.5, 825.0, 875.0, 925.0, 975.0, 987.5])


def test_spec_example_cancelled_middle_row_no_bridge(tmp_path):
    xml = _write_pfr_xml(tmp_path / "span.xml", [800.0, 900.0, 1300.0])
    exp = load_experiment(xml)
    selected = selector_from_rows(
        [exp],
        {row for row in (
            __import__("pyteck.respecth.scope_selector", fromlist=["row_ref"]).row_ref(exp, "dg1", 0),
            __import__("pyteck.respecth.scope_selector", fromlist=["row_ref"]).row_ref(exp, "dg1", 2),
        )},
        ["A"],
    )
    cfg = RunConfig.from_dict({
        "schema_version": 2,
        "datasets": [str(xml)],
        "mechanisms": [{"id": "A", "path": str(MECH_YAML)}],
        "output": str(tmp_path / "out"),
        "grid": {"enabled": True, "mode": "local", "extra_per_point": 1, "radius_fraction": 0.25},
        "selector": selected,
    }, base=tmp_path)
    plan = compile_plan(cfg, edit_seq=1, expected_revision=0).to_dict()
    assert plan["totals"]["T"] == 2
    assert plan["totals"]["dense_coordinates"] == 0
    assert [t["condition_si"]["temperature"] for t in plan["tasks"]] == [800.0, 1300.0]


def test_spec_example_multi_instrument_species_budget_and_denominator(tmp_path):
    xml = _write_pfr_xml(
        tmp_path / "multi.xml",
        [800.0, 900.0, 1300.0],
        species=("H2", "O2", "H2O", "OH"),
        instruments=("GC", "IR"),
    )
    exp = load_experiment(xml)
    mech = _make_mech(tmp_path)
    cfg = _local_cfg(tmp_path, str(xml), {"enabled": True, "mode": "local"})
    cases, _ = build_cases([exp], cfg, [mech])
    scoring = [c for c in cases if c.role == "scoring"]
    plotting = [c for c in cases if c.role == "plotting"]
    assert len(scoring) == 3
    assert [c.condition.temperature for c in sorted(plotting, key=lambda c: c.condition.temperature)] == pytest.approx(
        [825.0, 875.0, 1200.0]
    )
    # 3 coords * 2 instruments * 4 species = 24 real observations
    obs_count = sum(len(t["point_indices"]) for c in scoring for t in c.targets)
    assert obs_count == 24
    # Plotting points have no measurements/errors/weights/scoring eligibility
    for c in plotting:
        for t in c.targets:
            assert t["point_indices"] == []
            assert "local_grid" in t
            assert t["local_grid"]["rule"] == "local"
            assert t["local_grid"]["anchor"] in {800.0, 900.0, 1300.0}
            assert t["local_grid"]["other_endpoint"] in {800.0, 900.0, 1300.0}
            assert t["local_grid"]["fraction"] == pytest.approx(0.25)
    # Scoring denominator unaffected by densification
    cfg_off = _local_cfg(tmp_path, str(xml), {"enabled": False})
    cases_off, _ = build_cases([exp], cfg_off, [mech])
    obs_off = sum(len(t["point_indices"]) for c in cases_off for t in c.targets)
    assert obs_count == obs_off == 24


def test_spec_example_3_and_30_points_vs_count_100():
    for n in (3, 30):
        xs = [800.0 + 10.0 * i for i in range(n)]
        local = scan_grid(xs, {"mode": "local"}, "pfr", "temperature")
        count = scan_grid(xs, {"mode": "count", "points": 100}, "pfr", "temperature")
        assert len(_new_coords(xs, local)) == n
        assert len(_new_coords(xs, count)) == 100 - n


# --- 2. Validation, budget, subsampling, limits ---

@pytest.mark.parametrize("bad", [-1, 9, 1.5, True, "1"])
def test_invalid_extra_per_point_rejected(bad):
    with pytest.raises(ValueError):
        scan_grid([800.0, 900.0], {"mode": "local", "extra_per_point": bad}, "pfr", "temperature")


@pytest.mark.parametrize("bad", [0, -0.1, 0.5001, float("nan"), float("inf"), True, "0.25"])
def test_invalid_radius_fraction_rejected(bad):
    with pytest.raises(ValueError):
        scan_grid([800.0, 900.0], {"mode": "local", "radius_fraction": bad}, "pfr", "temperature")


@pytest.mark.parametrize("bad", [-1, 1.5, True, "10"])
def test_invalid_max_extra_per_group_rejected(bad):
    with pytest.raises(ValueError):
        scan_grid([800.0, 900.0], {"mode": "local", "max_extra_per_group": bad}, "pfr", "temperature")


@pytest.mark.parametrize("bad", [0, -10, float("nan"), float("inf"), True, {"temperature": -1}])
def test_invalid_max_gap_rejected(bad):
    with pytest.raises(ValueError):
        scan_grid([800.0, 900.0], {"mode": "local", "max_gap": bad}, "pfr", "temperature")


def test_zero_budget_and_stratified_subsampling():
    from pyteck.respecth.grid_controls import plan_local_grid

    xs = [800.0, 900.0, 1300.0]
    g0 = plan_local_grid(xs, {"mode": "local", "extra_per_point": 0}, "temperature")
    assert g0["added_count"] == 0 and g0["loss_reasons"].get("extra_per_point_zero")

    gc0 = plan_local_grid(xs, {"mode": "local", "max_extra_per_group": 0}, "temperature")
    assert gc0["added_count"] == 0 and gc0["loss_reasons"].get("max_extra_per_group")

    # c=3 candidates [825, 875, 1200], b=2 -> floor((0+0.5)*3/2)=0 (825), floor((1+0.5)*3/2)=2 (1200)
    sub2 = plan_local_grid(xs, {"mode": "local", "extra_per_point": 1, "max_extra_per_group": 2}, "temperature")
    assert [c["coordinate"] for c in sub2["candidates"]] == pytest.approx([825.0, 1200.0])
    assert sub2["loss_reasons"].get("budget_cap") == 1

    # c=3, b=1 -> floor((0+0.5)*3/1)=1 (875)
    sub1 = plan_local_grid(xs, {"mode": "local", "extra_per_point": 1, "max_extra_per_group": 1}, "temperature")
    assert [c["coordinate"] for c in sub1["candidates"]] == pytest.approx([875.0])
    assert sub1["loss_reasons"].get("budget_cap") == 2


def test_group_limit_10000_enforced_without_truncation():
    from pyteck.respecth.grid_controls import plan_local_grid

    too_many = np.linspace(500.0, 1500.0, 10001)
    with pytest.raises(ValueError, match="10000"):
        scan_grid(too_many, {"mode": "local"}, "pfr", "temperature")

    at_limit = np.linspace(500.0, 1500.0, 10000)
    report = plan_local_grid(at_limit, {"mode": "local", "extra_per_point": 1}, "temperature")
    assert report["budget"] == 0
    assert report["added_count"] == 0
    assert report["loss_reasons"].get("group_limit")

    near_limit = np.linspace(500.0, 1500.0, 9998)
    report2 = plan_local_grid(near_limit, {"mode": "local", "extra_per_point": 1, "max_extra_per_group": 100}, "temperature")
    assert report2["budget"] == 2
    assert report2["added_count"] == 2


def test_order_invariance_duplicates_and_tolerance_dedup():
    from pyteck.respecth.grid_controls import plan_local_grid

    ref = plan_local_grid([800.0, 900.0, 1300.0], {"mode": "local", "extra_per_point": 2}, "temperature")
    for variant in (
        [1300.0, 900.0, 800.0],
        [900.0, 800.0, 800.0, 1300.0, 900.0, 800.0 + 1e-13],
    ):
        got = plan_local_grid(variant, {"mode": "local", "extra_per_point": 2}, "temperature")
        assert [c["coordinate"] for c in got["candidates"]] == pytest.approx([c["coordinate"] for c in ref["candidates"]])
        assert got["budget"] == ref["budget"]
        assert got["unique_count"] == 3

    # f=0.5 causes both endpoints to emit the same midpoint 850.0 -> dedup to 1
    mid = plan_local_grid([800.0, 900.0], {"mode": "local", "extra_per_point": 1, "radius_fraction": 0.5}, "temperature")
    assert [c["coordinate"] for c in mid["candidates"]] == pytest.approx([850.0])
    assert mid["loss_reasons"].get("duplicate_coordinate") == 1

    # Candidate within rel_tol=1e-12 of anchor collides and is dropped
    tiny = plan_local_grid([800.0, 800.0 + 2e-9], {"mode": "local", "extra_per_point": 1, "radius_fraction": 0.25}, "temperature")
    assert tiny["added_count"] == 0
    assert tiny["loss_reasons"].get("duplicate_coordinate", 0) >= 1

    # Extreme tiny step below float resolution / zero gap
    zero_gap = plan_local_grid([1e-14, 2e-14], {"mode": "local"}, "time")
    assert zero_gap["added_count"] == 0

    # Non-finite input rejected
    with pytest.raises(ValueError):
        scan_grid([800.0, float("nan"), 900.0], {"mode": "local"}, "pfr", "temperature")


# --- 3. Physical group isolation & linkage rules ---

def test_same_group_different_pressure_isolated_unscoped(tmp_path):
    extra = [
        Condition("temperature", 800.0, 800.0, 202650.0, {"H2": 0.01, "O2": 0.01, "AR": 0.98}, 0.05),
        Condition("temperature", 900.0, 900.0, 202650.0, {"H2": 0.01, "O2": 0.01, "AR": 0.98}, 0.05),
    ]
    exp = _make_pfr_experiment([800.0, 900.0], pressure=101325.0, extra_conditions=extra)
    dense, warnings = _dense(exp.groups[0], {"enabled": True, "mode": "local"}, {}, "pfr")
    by_p = {}
    for c in dense:
        by_p.setdefault(c.pressure, []).append(c.temperature)
    assert sorted(by_p[101325.0]) == pytest.approx([825.0, 875.0])
    assert sorted(by_p[202650.0]) == pytest.approx([825.0, 875.0])


def test_same_group_different_pressure_isolated_scoped(tmp_path):
    xml = _write_pfr_xml(
        tmp_path / "press.xml",
        [800.0, 900.0, 800.0, 900.0],
        pressures=[101325.0, 101325.0, 202650.0, 202650.0],
    )
    exp = load_experiment(xml)
    from pyteck.respecth.scope_selector import row_ref
    sel = selector_from_rows([exp], {row_ref(exp, "dg1", i) for i in range(4)}, ["A"])
    cfg = RunConfig.from_dict({
        "schema_version": 2,
        "datasets": [str(xml)],
        "mechanisms": [{"id": "A", "path": str(MECH_YAML)}],
        "output": str(tmp_path / "out"),
        "grid": {"enabled": True, "mode": "local"},
        "selector": sel,
    }, base=tmp_path)
    plan = compile_plan(cfg, edit_seq=1, expected_revision=0).to_dict()
    plots = [t for t in plan["tasks"] if t["role"] == "plotting"]
    by_p = {}
    for t in plots:
        by_p.setdefault(t["condition_si"]["pressure"], []).append(t["condition_si"]["temperature"])
    assert sorted(by_p[101325.0]) == pytest.approx([825.0, 875.0])
    assert sorted(by_p[202650.0]) == pytest.approx([825.0, 875.0])


def test_inverse_temperature_residence_time_rule_and_missing_rule(tmp_path):
    xml = _write_pfr_xml(
        tmp_path / "tau.xml",
        [800.0, 900.0, 1300.0],
        taus=[195.0 / 800.0, 195.0 / 900.0, 195.0 / 1300.0],
    )
    exp = load_experiment(xml)
    mech = _make_mech(tmp_path)

    # Without explicit rule -> 0 plotting points, warning mentions residence_time, scoring points intact
    cfg_no_rule = _local_cfg(tmp_path, str(xml), {"enabled": True, "mode": "local"})
    cases_no_rule, warns = build_cases([exp], cfg_no_rule, [mech])
    assert len([c for c in cases_no_rule if c.role == "scoring"]) == 3
    assert len([c for c in cases_no_rule if c.role == "plotting"]) == 0
    assert any("residence_time" in w for w in warns)

    # With explicit inverse_temperature rule (both unscoped and scoped!)
    cfg_rule = _local_cfg(
        tmp_path, str(xml), {"enabled": True, "mode": "local"},
        dataset_configs={str(xml): {"grid_rules": {"residence_time": {"kind": "inverse_temperature", "coefficient": 195}}}},
    )
    cases_rule, _ = build_cases([exp], cfg_rule, [mech])
    plots = sorted([c for c in cases_rule if c.role == "plotting"], key=lambda c: c.condition.temperature)
    assert [c.condition.temperature for c in plots] == pytest.approx([825.0, 875.0, 1200.0])
    for c in plots:
        assert c.condition.residence_time == pytest.approx(195.0 / c.condition.temperature)

    # Scoped mode with explicit tau=a/T rule must also keep the group intact and produce 3 points!
    from pyteck.respecth.scope_selector import row_ref
    sel = selector_from_rows([exp], {row_ref(exp, "dg1", i) for i in range(3)}, ["A"])
    cfg_scoped = RunConfig.from_dict({
        "schema_version": 2,
        "datasets": [str(xml)],
        "mechanisms": [{"id": "A", "path": str(MECH_YAML)}],
        "output": str(tmp_path / "out"),
        "grid": {"enabled": True, "mode": "local"},
        "dataset_configs": {str(xml): {"grid_rules": {"residence_time": {"kind": "inverse_temperature", "coefficient": 195}}}},
        "selector": sel,
    }, base=tmp_path)
    plan = compile_plan(cfg_scoped, edit_seq=1, expected_revision=0).to_dict()
    scoped_plots = sorted([t for t in plan["tasks"] if t["role"] == "plotting"], key=lambda t: t["condition_si"]["temperature"])
    assert [t["condition_si"]["temperature"] for t in scoped_plots] == pytest.approx([825.0, 875.0, 1200.0])
    for t in scoped_plots:
        assert t["condition_si"]["residence_time"] == pytest.approx(195.0 / t["condition_si"]["temperature"])

    # Wrong coefficient rejected
    dense_bad, warn_bad = _dense(
        exp.groups[0], {"enabled": True, "mode": "local"},
        {"grid_rules": {"residence_time": {"kind": "inverse_temperature", "coefficient": 100}}},
        "pfr",
    )
    assert dense_bad == []
    assert warn_bad


def test_equivalence_ratio_requires_composition_rule_never_copies_first_point():
    # Constant composition with varying phi labels must NEVER copy first point composition!
    exp_const = _make_pfr_experiment(
        [0.5, 1.0, 1.5],
        scan_name="equivalence ratio",
        composition_fn=lambda _phi: {"H2": 0.1, "O2": 0.2, "AR": 0.7},
    )
    dense, warns = _dense(exp_const.groups[0], {"enabled": True, "mode": "local"}, {}, "pfr")
    assert dense == []
    assert any("composition" in w for w in warns)

    # Even with linear rule, constant composition across varying phi is rejected
    dense2, warns2 = _dense(
        exp_const.groups[0], {"enabled": True, "mode": "local"},
        {"grid_rules": {"composition": "linear"}}, "pfr",
    )
    assert dense2 == []
    assert warns2

    # Missing species in composition rejected
    exp_missing_sp = _make_pfr_experiment(
        [0.5, 1.0],
        scan_name="equivalence ratio",
        composition_fn=lambda phi: {"H2": 0.1, "O2": 0.2, "AR": 0.7} if phi == 0.5 else {"H2": 0.2, "O2": 0.2, "N2": 0.6},
    )
    dense3, warns3 = _dense(
        exp_missing_sp.groups[0], {"enabled": True, "mode": "local"},
        {"grid_rules": {"composition": "linear"}}, "pfr",
    )
    assert dense3 == []
    assert any("species" in w for w in warns3)

    # Negative mole fraction or sum != 1 rejected
    exp_bad_sum = _make_pfr_experiment(
        [0.5, 1.0],
        scan_name="equivalence ratio",
        composition_fn=lambda phi: {"H2": 0.1 * phi, "O2": 0.2, "AR": 0.7},
    )
    dense4, warns4 = _dense(
        exp_bad_sum.groups[0], {"enabled": True, "mode": "local"},
        {"grid_rules": {"composition": "linear"}}, "pfr",
    )
    assert dense4 == []
    assert warns4

    # Valid varying composition with explicit linear rule works and sums to 1
    exp_valid = _make_pfr_experiment(
        [0.5, 1.0],
        scan_name="equivalence ratio",
        composition_fn=lambda phi: {"H2": 0.1 * phi, "O2": 0.2, "AR": 0.8 - 0.1 * phi},
    )
    dense_ok, _ = _dense(
        exp_valid.groups[0], {"enabled": True, "mode": "local"},
        {"grid_rules": {"composition": "linear"}}, "pfr",
    )
    assert [c.scan_value for c in dense_ok] == pytest.approx([0.625, 0.875])
    for c in dense_ok:
        assert all(v >= 0 for v in c.composition.values())
        assert math.isclose(sum(c.composition.values()), 1.0, abs_tol=1e-12)


# --- 4. Profile shares one trajectory (zero extra reactors) ---

def test_profile_local_adds_targets_zero_extra_reactors(tmp_path):
    xml = EXAMPLES / "synthetic-burner-profile.xml"
    exp = load_experiment(xml)
    mech = _make_mech(tmp_path)
    cfg_off = _local_cfg(tmp_path, str(xml), {"enabled": False})
    off_cases, _ = build_cases([exp], cfg_off, [mech])
    cfg_on = _local_cfg(tmp_path, str(xml), {"enabled": True, "mode": "local", "extra_per_point": 1})
    on_cases, _ = build_cases([exp], cfg_on, [mech])
    assert len(on_cases) == len(off_cases) == 1
    scoring_targets = [t for t in on_cases[0].targets if t["role"] == "scoring"]
    plotting_targets = [t for t in on_cases[0].targets if t["role"] == "plotting"]
    off_scoring_targets = [t for t in off_cases[0].targets if t["role"] == "scoring"]
    assert len(scoring_targets) == len(off_scoring_targets)
    assert plotting_targets
    assert all(t["point_indices"] == [] for t in plotting_targets)


# --- 5. Legacy modes unchanged ---

def test_old_modes_unchanged():
    xs = [800.0, 913.0, 1000.0]
    assert list(scan_grid(xs, {"mode": "none"}, "pfr", "temperature")) == xs
    assert list(scan_grid(xs, {"mode": "count", "points": 9}, "pfr", "temperature")) == pytest.approx(
        [800.0, 828.25, 856.5, 884.75, 913.0, 934.75, 956.5, 978.25, 1000.0]
    )
    assert list(scan_grid([800.0, 853.0, 905.0], {"mode": "step", "steps": {"temperature": 20}}, "pfr", "temperature")) == [
        800.0, 820.0, 840.0, 853.0, 860.0, 880.0, 900.0, 905.0
    ]
    assert list(scan_grid([800.0, 1000.0], {"mode": "legacy", "points": 5}, "pfr", "temperature")) == [
        800.0, 850.0, 900.0, 950.0, 1000.0
    ]


# --- 6. app.py removes folder-name implicit residence time rules, keeps explicit ---

def test_invalid_middle_row_breaks_local_span(tmp_path):
    xml = _write_pfr_xml(tmp_path / "invalid_mid.xml", [800.0, 900.0, 1300.0])
    # Make middle row pressure invalid (-1) so it carries a validation issue
    tree = ET.parse(xml)
    dps = tree.getroot().findall(".//dataPoint")
    dps[1].find("x2").text = "-1"
    tree.write(xml, encoding="utf-8", xml_declaration=True)
    exp = load_experiment(xml)
    mech = _make_mech(tmp_path)
    cfg = _local_cfg(tmp_path, str(xml), {"enabled": True, "mode": "local"})
    cases, warns = build_cases([exp], cfg, [mech])
    assert len([c for c in cases if c.role == "plotting"]) == 0
    assert len([c for c in cases if c.role == "scoring"]) == 3


def test_linkage_rule_dimension_and_coefficient_validation():
    exp = _make_pfr_experiment([800.0, 900.0], tau_fn=lambda t: 195.0 / t)
    for bad_coeff in (0, -10, float("nan"), float("inf"), True, "195"):
        dense, warns = _dense(
            exp.groups[0], {"enabled": True, "mode": "local"},
            {"grid_rules": {"residence_time": {"kind": "inverse_temperature", "coefficient": bad_coeff}}},
            "pfr",
        )
        assert dense == []
        assert warns

    # inverse_temperature is invalid for composition or pressure
    exp_phi = _make_pfr_experiment([0.5, 1.0], scan_name="equivalence ratio",
                                   composition_fn=lambda phi: {"H2": 0.1 * phi, "O2": 0.2, "AR": 0.8 - 0.1 * phi})
    dense_dim, warns_dim = _dense(
        exp_phi.groups[0], {"enabled": True, "mode": "local"},
        {"grid_rules": {"composition": {"kind": "inverse_temperature", "coefficient": 100}}},
        "pfr",
    )
    assert dense_dim == []
    assert warns_dim


def test_app_removes_folder_name_implicit_grid_rules(tmp_path):
    source = (REPO / "src" / "pyteck" / "respecth" / "app.py").read_text(encoding="utf-8")
    for name in ("exp1", "exp5", "exp6", "exp7"):
        assert f"'{name}'" not in source and f'"{name}"' not in source

    # Behavioral check on _apply_inputs with exp1/exp5/exp6/exp7 paths & preserved explicit rule
    import pyteck.respecth.app as app_mod
    from pyteck.respecth.ui_data_selection import ExperimentSelection

    p_exp1 = tmp_path / "exp1" / "a.xml"
    p_exp5 = tmp_path / "exp5" / "b.xml"
    p_exp1.parent.mkdir(parents=True)
    p_exp5.parent.mkdir(parents=True)
    _write_pfr_xml(p_exp1, [800.0, 900.0])
    _write_pfr_xml(p_exp5, [800.0, 900.0])
    rel1 = str(p_exp1.resolve())
    rel5 = str(p_exp5.resolve())
    explicit_rule = {"grid_rules": {"residence_time": {"kind": "inverse_temperature", "coefficient": 123.0}}}
    fake_state = {
        "selection_editing": {
            "config": {
                "datasets": [rel1, rel5],
                "mechanisms": [{"id": "A", "path": str(MECH_YAML)}],
                "output": str(tmp_path / "out"),
                "dataset_configs": {rel5: explicit_rule},
            },
            "selector": {
                "table": [rel1, rel5],
                "manual": [],
                "mechanism_ids": ["A"],
            },
        }
    }
    orig_st = app_mod.st
    orig_edit = app_mod.edit_selection
    orig_apply = app_mod.apply_selection
    try:
        app_mod.st = type("FakeSt", (), {"session_state": fake_state})()
        captured = {}
        app_mod.edit_selection = lambda state, config, selection, mech_ids, root=None: captured.update(config=config)
        app_mod.apply_selection = lambda state, root=None: None
        app_mod._apply_inputs(tmp_path)
    finally:
        app_mod.st = orig_st
        app_mod.edit_selection = orig_edit
        app_mod.apply_selection = orig_apply
    ds_cfg = captured["config"]["dataset_configs"]
    assert "grid_rules" not in ds_cfg[rel1]
    assert ds_cfg[rel5]["grid_rules"] == explicit_rule["grid_rules"]
