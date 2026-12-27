"""Native-independent numerical boundary tests for the Chemkin adapter."""
from types import SimpleNamespace
import ast
from pathlib import Path

import numpy as np
import pytest

from pyteck.respecth.backends.native import (
    NativeError, MODEL_CLASSES, _predictions, _truncate,
    interpolate, mixture_si, species_order, steady_endpoint,
)


def test_cgs_state_conversion_and_reversed_species():
    x = np.array([.25, .75])
    native = SimpleNamespace(x=x, y=np.array([.1, .9]), temperature=300.,
                             pressure=1013250., volume=1.,
                             concentration=x*101325./(8.31446261815324*300.)/1e6)
    state = mixture_si(native, species_order(["B", "A"], ["A", "B"]))
    assert state["pressure"] == 101325.
    assert state["volume"] == 1e-6
    np.testing.assert_allclose(state["mole_fractions"], [.75, .25])
    np.testing.assert_allclose(state["concentrations"], np.array([.75, .25])*np.float64(101325./(8.31446261815324*300.)))


def test_concentration_unit_mistake_is_rejected():
    native = SimpleNamespace(x=np.array([1.]), y=np.array([1.]), temperature=300.,
                             pressure=1013250., volume=1., concentration=np.array([40.]))
    with pytest.raises(ValueError, match="SI ideal-gas"):
        mixture_si(native, [0])


@pytest.mark.parametrize("names", [["A", "A"], ["A", "C"], ["A"]])
def test_species_mapping_requires_bijection(names):
    with pytest.raises(ValueError, match="species names"):
        species_order(names, ["A", "B"])


def test_interpolation_never_extrapolates_and_keeps_duplicate_targets():
    history = {"time": np.array([0., 1.]), "mole_fractions": np.array([[.1], [.3]])}
    mechanism = SimpleNamespace(species=["A"], species_map={"observed": "A"})
    targets = [{"key": key, "quantity": "composition", "species": "observed",
                "units": "mole fraction", "coordinate": .5} for key in ["instrument-1", "instrument-2"]]
    case = SimpleNamespace(kind="profile", targets=targets, mechanism=mechanism,
                           condition=SimpleNamespace(scan_value=1.))
    assert _predictions(case, history, {}) == {"instrument-1": .2, "instrument-2": .2}
    assert interpolate(history, 0., "mole_fractions", 0) == .1
    with pytest.raises(ValueError, match="extrapolation"):
        interpolate(history, 1.1, "mole_fractions", 0)


def test_jsr_three_windows_and_truncation():
    history = {"time": np.arange(6.), "mole_fractions": np.array([[.1], [.2], [.2], [.2], [.2], [.2]]),
               "temperature": np.full(6, 500.), "pressure": np.full(6, 101325.)}
    settings = {"steady_floor": 1e-8, "steady_threshold": 1e-6}
    endpoint, residual = steady_endpoint(history, 1., settings, 101325., 500.)
    assert endpoint == 4. and residual == 0.
    cropped = _truncate(history, 3.5)
    np.testing.assert_array_equal(cropped["time"], [0., 1., 2., 3., 3.5])
    unstable = {**history, "mole_fractions": np.arange(6.)[:, None]}
    with pytest.raises(NativeError, match="three-window"):
        steady_endpoint(unstable, 1., settings, 101325., 500.)


def test_jsr_residence_time_species_rhs_is_scale_invariant():
    # At fixed ideal-gas T/P with no wall sources, native fixed m and physical
    # fixed V give the same dilution and chemistry term after division by m.
    y, yin, tau, volume, rho = .2, .8, .01, 2e-5, .6
    source = .04
    physical_mass = rho*volume
    physical_mdot = physical_mass/tau
    native_mdot = 4e-4
    native_mass = native_mdot*tau
    physical = physical_mdot/physical_mass*(yin-y)+source/rho
    native = native_mdot/native_mass*(yin-y)+source/rho
    assert physical == pytest.approx(native)


def test_adapter_class_names_exist_in_installed_official_sources():
    # Reading sources does not import the native DLL or consume a licence.
    import sysconfig
    root = Path(sysconfig.get_paths()["purelib"])/"ansys/chemkin/core"
    if not root.is_dir():
        pytest.skip("Optional official PyChemkin source not installed")
    for module, name in MODEL_CLASSES.values():
        tree = ast.parse((root/Path(*module.split("."))).with_suffix(".py").read_text(encoding="utf-8"))
        assert name in {node.name for node in tree.body if isinstance(node, ast.ClassDef)}
