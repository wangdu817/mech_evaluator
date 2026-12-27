"""PyChemkin adapters. Invoke only inside the isolated native process.

The module itself never loads the commercial library. All returned state arrays
use project SI units and the canonical mechanism species order.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict
import importlib
import importlib.metadata
import ctypes
import json
import os
from pathlib import Path
import time

import numpy as np

ADAPTER_VERSION = "1"
MODEL_CLASSES = {
    "pfr": ("batchreactors.batchreactor", "GivenPressureBatchReactorFixedTemperature"),
    "ignition": ("batchreactors.batchreactor", "GivenVolumeBatchReactorEnergyConservation"),
    "profile": ("batchreactors.batchreactor", "GivenVolumeBatchReactorEnergyConservation"),
    "jsr": ("stirreactors.transient_PSR", "TransientPSRSetResTimeFixedTemperature"),
    "flame": ("premixedflames.premixedflame", "FreelyPropagating"),
    "burner_profile": ("premixedflames.premixedflame", "BurnedStabilizedGivenTemperature"),
}


class NativeError(RuntimeError):
    def __init__(self, message, code=None):
        super().__init__(message)
        self.native_return_code = code


def _load():
    from .compatibility import load_gas_core
    return load_gas_core()


def _class(kind):
    module, name = MODEL_CLASSES[kind]
    return getattr(importlib.import_module("ansys.chemkin.core." + module), name)


@contextmanager
def _working(directory):
    previous = Path.cwd()
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    os.chdir(directory)
    try:
        yield directory
    finally:
        os.chdir(previous)


def _status(code, action):
    if code not in (None, 0):
        raise NativeError(f"Chemkin {action} failed: native return code {code}", int(code))


def probe():
    """Initialize the actual library and inspect required model capabilities."""
    ck = _load()
    try:
        capabilities = {}
        for kind in MODEL_CLASSES:
            try:
                _class(kind)
                capabilities[kind] = True
            except (ImportError, AttributeError):
                capabilities[kind] = False
        restrictions = runtime_restrictions(int(ck.chemkin_version()))
        for kind in restrictions:
            capabilities[kind] = False
        return {"available": any(capabilities.values()), "package_version": importlib.metadata.version('ansys-chemkin-core'),
                "chemkin_version": str(ck.chemkin_version()), "installation": str(ck.ansys_dir),
                "capabilities": capabilities,
                "compatibility": ck._pyteck_compatibility,
                "capability_reasons": restrictions,
                "reason_code": "" if all(capabilities.values()) else "partial_support",
                "reason": "" if all(capabilities.values()) else "Some gas models are blocked; see capability_reasons"}
    finally:
        ck.done()


def runtime_restrictions(version):
    restrictions = {}
    if version < 261:
        restrictions['burner_profile'] = 'PyChemkin imposed-temperature profile API requires Chemkin 261 or newer'
    if version == 252:
        restrictions['jsr'] = 'Transient PSR produced a native access violation on v252; blocked pending compatible runtime validation'
    return restrictions


def _input_path(inputs, key):
    value = inputs.get(key, "")
    if isinstance(value, dict):
        value = value["path"]
    return str(Path(value).resolve()) if value else ""


def _chemistry(ck, inputs):
    chemistry = ck.Chemistry(chem=_input_path(inputs, "chem"),
                             therm=_input_path(inputs, "therm"),
                             tran=_input_path(inputs, "tran"), label="pyteck")
    _status(chemistry.preprocess(), "mechanism preprocessing")
    if chemistry.verify_surface_mechanism():
        raise NativeError("Surface chemistry is outside the supported gas-phase model")
    return chemistry


def preprocess(inputs, directory):
    """Preprocess snapshots and return metadata without returning native objects."""
    ck = _load()
    try:
        with _working(directory):
            chemistry = _chemistry(ck, inputs)
            return {"species": list(chemistry.species_symbols),
                    "n_reactions": int(chemistry.ii_gas),
                    "transport": bool(chemistry.verify_transport_data()),
                    "summaryfile": str(Path(chemistry.summaryfile).resolve())}
    finally:
        ck.done()


def species_order(native_names, canonical_names):
    """Require a bijection, rather than relying on the parser's species order."""
    if (len(set(native_names)) != len(native_names)
            or len(set(canonical_names)) != len(canonical_names)
            or set(native_names) != set(canonical_names)):
        raise ValueError("Chemkin species names do not match the prepared mechanism")
    indices = {name: i for i, name in enumerate(native_names)}
    return np.asarray([indices[name] for name in canonical_names])


def mixture_si(mixture, order, volume=True):
    """Convert documented CGS mixture properties to SI, checking the EOS."""
    x = np.asarray(mixture.x, dtype=float)[order]
    y = np.asarray(mixture.y, dtype=float)[order]
    temperature, pressure = float(mixture.temperature), float(mixture.pressure) / 10.
    concentrations = np.asarray(mixture.concentration, dtype=float)[order] * 1e6
    expected = x * pressure / (8.31446261815324 * temperature)
    if not np.allclose(concentrations, expected, rtol=2e-5, atol=1e-12):
        raise ValueError("Chemkin concentrations violate the SI ideal-gas conversion")
    result = {"temperature": temperature, "pressure": pressure,
              "mole_fractions": x.copy(), "mass_fractions": y.copy(),
              "concentrations": concentrations.copy()}
    if volume:
        result["volume"] = float(mixture.volume) * 1e-6
    return result


def interpolate(history, coordinate, field, index=None):
    axis = np.asarray(history["grid" if "grid" in history else "time"])
    tolerance = max(1e-15, abs(float(axis[-1])) * 1e-12)
    if coordinate < axis[0] - tolerance or coordinate > axis[-1] + tolerance:
        raise ValueError("Observation outside the computed domain; extrapolation forbidden")
    values = np.asarray(history[field])
    if index is not None:
        values = values[:, index]
    return float(np.interp(coordinate, axis, values))


def _history(model, order, flame=False):
    if not flame:
        return _gas_history(model, order)
    _status(model.process_solution(), "solution processing")
    axis_name = "distance" if flame else "time"
    axis = np.asarray(model.get_solution_variable_profile(axis_name), dtype=float)
    if axis.ndim != 1 or len(axis) < 1 or np.any(np.diff(axis) <= 0):
        raise NativeError("Chemkin returned an empty or nonmonotonic solution axis")
    states = []
    for i in range(len(axis)):
        mixture = (model.get_solution_stream_at_grid(i) if flame else
                   model.get_solution_mixture_at_index(i))
        state = mixture_si(mixture, order, volume=not flame)
        if flame:
            state["velocity"] = float(mixture.mass_flowrate) / float(mixture.rho) / 100.
        states.append(state)
    result = {name: np.asarray([state[name] for state in states]) for name in states[0]}
    result["grid" if flame else "time"] = axis / 100. if flame else axis
    if any(not np.all(np.isfinite(v)) for v in result.values()):
        raise NativeError("Chemkin returned nonfinite history")
    for name in ("mole_fractions", "mass_fractions", "concentrations"):
        if np.min(result[name]) < -1e-12:
            raise NativeError(f"Chemkin returned negative {name}")
    return result


def _gas_history(model, order):
    """Read native gas states without optional HRR/thermicity diagnostics.

    PyChemkin process_solution() computes those extra diagnostics even when
    callers only request states. Their API symbols are absent in v252.
    """
    from ansys.chemkin.core import chemkin_wrapper
    reactors, points = model.get_solution_size()
    if reactors != 1 or points < 1:
        raise NativeError('Invalid native gas solution dimensions')
    arrays = [np.zeros(points, dtype=np.double) for _ in range(4)]
    time_axis, temperature, pressure, volume = arrays
    fractions = np.zeros((model.numbspecies, points), dtype=np.double, order='F')
    _status(chemkin_wrapper.chemkin.KINAll0D_GetGasSolnResponse(
        ctypes.c_int(reactors), ctypes.c_int(points), ctypes.c_int(model.numbspecies),
        time_axis, temperature, pressure, volume, fractions), 'gas solution extraction')
    if not np.all(np.isfinite(fractions)) or np.min(fractions) < -1e-12:
        raise NativeError('Chemkin returned invalid native mass fractions')
    if np.any(np.diff(time_axis) <= 0):
        raise NativeError('Chemkin returned nonmonotonic gas solution times')
    states = []
    mixture = model.reactormixture
    for i in range(points):
        mixture.temperature = float(temperature[i])
        mixture.pressure = float(pressure[i])
        mixture.y = fractions[:, i].copy()
        mixture.volume = float(volume[i])
        states.append(mixture_si(mixture, order))
    result = {name: np.asarray([s[name] for s in states]) for name in states[0]}
    result['time'] = time_axis
    if any(not np.all(np.isfinite(v)) for v in result.values()):
        raise NativeError('Chemkin returned nonfinite gas history')
    for name in ('mole_fractions', 'mass_fractions', 'concentrations'):
        if np.min(result[name]) < -1e-12:
            raise NativeError(f'Chemkin returned negative {name}')
    return result


def _recipe(composition, mapping):
    merged = {}
    for species, value in composition.items():
        name = mapping.get(species, species)
        merged[name] = merged.get(name, 0.) + value
    return list(merged.items())


def _mixture(ck, chemistry, case, stream=False):
    if stream:
        from ansys.chemkin.core.inlet import Stream
        mixture = Stream(chemistry, label="inlet")
    else:
        mixture = ck.Mixture(chemistry)
    mixture.temperature = case.condition.temperature
    mixture.pressure = case.condition.pressure * 10.
    mixture.x = _recipe(case.condition.composition, case.mechanism.species_map)
    mixture.volume = (case.condition.volume or 1.) * 1e6
    return mixture


def _predictions(case, history, extra):
    result = {}
    for target in case.targets:
        if target["quantity"] == "ignition delay":
            value = extra["ignition_delay"]
        elif target["quantity"] == "laminar burning velocity":
            value = extra["flame_speed"]
        else:
            name = case.mechanism.species_map.get(target["species"], target["species"])
            index = case.mechanism.species.index(name)
            field = "concentrations" if target["units"] in {"mol/m3", "mol/cm3"} else "mole_fractions"
            coordinate = (target.get("coordinate", case.condition.scan_value)
                          if case.kind in {"profile", "burner_profile"} else history["time"][-1])
            value = interpolate(history, coordinate, field, index)
        if not np.isfinite(value) or value < -1e-12:
            raise NativeError("Nonfinite or negative predicted observable")
        result[target["key"]] = float(value)
    return result


def steady_endpoint(history, tau, config, pressure, temperature):
    """Find the first of three consecutive converged residence-time windows."""
    axis = history["time"]
    previous = np.asarray([interpolate(history, 0., "mole_fractions", i)
                           for i in range(history["mole_fractions"].shape[1])])
    consecutive = 0
    for endpoint in np.arange(tau, axis[-1] + tau * 1e-10, tau):
        current = np.asarray([interpolate(history, endpoint, "mole_fractions", i)
                              for i in range(len(previous))])
        residual = float(np.max(abs(current-previous) / np.maximum(abs(current), config["steady_floor"])))
        pressure_error = abs(interpolate(history, endpoint, "pressure") / pressure - 1)
        temperature_error = abs(interpolate(history, endpoint, "temperature") / temperature - 1)
        consecutive = consecutive + 1 if max(residual, pressure_error, temperature_error) < config["steady_threshold"] else 0
        if consecutive >= 3:
            return float(endpoint), residual
        previous = current
    raise NativeError(f"JSR did not reach three-window steady state by {axis[-1]:g} s")


def _truncate(history, endpoint):
    axis = history["time"]
    keep = axis < endpoint
    result = {}
    for name, data in history.items():
        if data.ndim == 1:
            last = np.interp(endpoint, axis, data)
        else:
            last = np.asarray([np.interp(endpoint, axis, data[:, i]) for i in range(data.shape[1])])
        result[name] = np.concatenate((data[keep], np.asarray([last])), axis=0)
    return result


def _transient(ck, chemistry, case, factor):
    config, kind = case.config, case.kind
    order = species_order(list(chemistry.species_symbols), case.mechanism.species)
    inlet = _mixture(ck, chemistry, case, stream=kind == "jsr")
    model = _class(kind)(inlet, label="pyteck-" + kind)
    extra = {}
    if kind == "jsr":
        tau = case.condition.residence_time
        # dm/dt=0, m=mdot*tau in the native normalization. Thus the
        # species equation has the same inlet coefficient 1/tau as the
        # project's fixed-volume reactor with mdot=rho*V/tau.
        inlet.mass_flowrate = float(inlet.rho) * case.condition.volume * 1e6 / tau
        model.residence_time = tau
        model.set_inlet(inlet)
        if config.get("initial_X"):
            model.reset_initial_composition(_recipe(config["initial_X"], {}), mode="mole")
        end = config.get("max_time", max(100*tau, 10.))
        step = tau / (10. * factor)
    else:
        end = (case.condition.residence_time if kind == "pfr" else config["time_end"] if kind == "ignition"
               else max([t.get("coordinate", case.condition.scan_value) for t in case.targets],
                        default=case.condition.scan_value))
        count = config.get("ignition_min_intervals", 1000) if kind == "ignition" else config.get("history_min_intervals", 100)
        step = end / (count * factor) if end else 0.
    model.volume = (case.condition.volume or 1.) * 1e6
    requested = (config["atol"]/factor, config["rtol"]/factor)
    model.tolerances = requested
    extra["tolerances_requested"] = list(requested)
    extra["tolerances_effective"] = list(model.tolerances)
    extra["saving_interval"] = step
    if end == 0:
        state = mixture_si(inlet, order)
        history = {name: np.asarray([value]) for name, value in state.items()}
        history["time"] = np.asarray([0.])
        extra["no_positive_time_integration"] = True
    else:
        model.time = float(end)
        model.timestep_for_saving_solution = step
        model.set_solver_max_timestep_size(step)
        _status(model.run(), "reactor integration")
        history = _history(model, order)
        if history["time"][0] > 1e-15 or history["time"][-1] < end - max(1e-15, end*1e-12):
            raise NativeError("Chemkin history does not cover the requested time interval")
        history = _truncate(history, float(end))
    if kind == "jsr":
        endpoint, residual = steady_endpoint(history, tau, config, case.condition.pressure, case.condition.temperature)
        history = _truncate(history, endpoint)
        extra.update(native_reference_volume=history["volume"].tolist(),
                     normalization="constant native mass, fixed physical V; equivalent isothermal ideal-gas species RHS",
                     residence_time_definition="reactor_mass/mdot", steady_residual=residual)
        history["volume"][:] = case.condition.volume
        # density from the Chemkin-computed X and the native molecular masses
        weights = np.asarray(chemistry.wt)[order] / 1000.
        density = (history["mole_fractions"] @ weights) * history["pressure"] / (8.31446261815324*history["temperature"])
        extra["mdot"] = float(density[-1]*case.condition.volume/tau)
    if kind == "ignition":
        from ..solvers import extract_ignition
        definition = config["ignition_type"]
        target = definition["target"]
        if target in {"T", "temperature"}:
            signal = history["temperature"]
        elif target in {"p", "P", "pressure"}:
            signal = history["pressure"]
        else:
            name = case.mechanism.species_map.get(target, target)
            signal = history["mass_fractions"][:, case.mechanism.species.index(name)]
        try:
            extra["ignition_delay"] = extract_ignition(history["time"], signal, definition["type"], config)
        except RuntimeError as exc:
            exc.history = history
            raise
        extra.update(ignition_definition_used=dict(definition), ignition_substitution=config.get("ignition_substitution"))
    extra["physical_model"] = {"pfr": "pfr_isothermal_constant_pressure_lagrangian",
                               "profile": "adiabatic_constant_volume", "ignition": "adiabatic_constant_volume",
                               "jsr": "isothermal_constant_pressure_residence_time"}[kind]
    return history, extra


def _flame(ck, chemistry, case, width, gradient, curvature):
    config = case.config
    order = species_order(list(chemistry.species_symbols), case.mechanism.species)
    inlet = _mixture(ck, chemistry, case, stream=True)
    inlet.flowarea = 1.
    if case.kind == "burner_profile":
        massflux = config.get("burner_mass_flux")
        if massflux is None:
            massflux = float(inlet.rho)*1000.*config["burner_inlet_velocity"]
        inlet.mass_flowrate = massflux * .1
    else:
        inlet.velocity = 50.  # numerical initial guess [cm/s], not a prescribed solution
    model = _class(case.kind)(inlet, label="pyteck-" + case.kind)
    model.end_position = width * 100.
    model.set_max_grid_points(2000)
    model.set_solution_quality(gradient=gradient, curvature=curvature)
    model.steady_state_tolerances = (config["atol"], config["rtol"])
    model.time_stepping_tolerances = (config["atol"], config["rtol"])
    transport = config["transport_model"]
    if transport == "mixture-averaged":
        model.use_mixture_averaged_transport()
    elif transport == "multicomponent":
        model.use_multicomponent_transport()
    else:
        raise ValueError("Unsupported Chemkin flame transport model: " + transport)
    model.use_thermal_diffusion(mode=bool(config["soret"]))
    model.set_species_boundary_types(mode="flux" if case.kind == "burner_profile" else "comp")
    if case.kind == "burner_profile":
        profile = config["temperature_profile"]
        positions = np.asarray(profile["distance"])
        points = np.unique(np.r_[positions[positions < width], width])
        _status(model.set_temperature_profile(points*100., np.interp(points, positions, profile["temperature"])), "temperature profile")
        model.use_tpro_grids(True)
    else:
        model.set_numb_grid_points(35)
        model.automatic_temperature_profile_estimate(True)
    _status(model.run(), "flame integration")
    history = _history(model, order, flame=True)
    extra = {"physical_model": "burner_imposed_temperature" if case.kind == "burner_profile" else "freely_propagating_premixed",
             "nodes": len(history["grid"]), "width": width,
             "steady_tolerances_effective": list(model.steady_state_tolerances),
             "time_stepping_tolerances_effective": list(model.time_stepping_tolerances)}
    if case.kind == "flame":
        extra["flame_speed"] = float(model.get_flame_speed()) / 100.
        if not np.isfinite(extra["flame_speed"]) or extra["flame_speed"] <= 0:
            raise NativeError("Chemkin returned nonpositive flame speed")
    return history, extra


def run_case(case_dict, directory):
    """Solve one case, returning the existing serializable contract."""
    from ..models import case_from_dict, CaseResult
    from ..solvers import _save_history, NoIgnition
    case = case_from_dict(case_dict)
    directory = Path(directory).resolve()
    start = time.monotonic()
    ck = _load()
    history = None
    extra = {}
    metadata = {"backend": "chemkin", "adapter_version": ADAPTER_VERSION,
                "compatibility": ck._pyteck_compatibility,
                "package_version": importlib.metadata.version('ansys-chemkin-core'), "chemkin_version": str(ck.chemkin_version()),
                "config": case.config, "predecessor": case.predecessor}
    inputs = case.mechanism.provenance["backend_inputs"]["chemkin"]
    metadata["input_hashes"] = {k: v.get("sha256") for k, v in inputs.items() if isinstance(v, dict) and "sha256" in v}

    def solve(label, factor=1, width=None, gradient=None, curvature=None):
        with _working(directory / label):
            chemistry = _chemistry(ck, inputs)
            if case.kind in {"flame", "burner_profile"}:
                return _flame(ck, chemistry, case, width, gradient, curvature)
            return _transient(ck, chemistry, case, factor)

    try:
        restrictions = runtime_restrictions(int(ck.chemkin_version()))
        if case.kind in restrictions:
            from .compatibility import UnsupportedNativeAPI
            raise UnsupportedNativeAPI(restrictions[case.kind])
        if case.kind in {"flame", "burner_profile"}:
            burner = case.kind == "burner_profile"
            width = case.config["burner_width" if burner else "width"]
            history, extra = solve("baseline", width=width, gradient=.1 if burner else .06, curvature=.15 if burner else .1)
        else:
            history, extra = solve("baseline")
        predictions = _predictions(case, history, extra)
        if not predictions or any(not np.isfinite(value) for value in predictions.values()):
            raise ValueError('Solver returned missing or nonfinite predictions')
        validation = {"requested": False, "passed": True, "method": "solver_completion"}
        path = directory / f"{case.id}.h5"
        _save_history(path, history, case, validation)
        import h5py
        with h5py.File(path, "a") as store:
            for name in ("backend", "adapter_version", "package_version", "chemkin_version"):
                store.attrs[name] = metadata[name]
            store.attrs["physical_model"] = extra.get("physical_model", "")
            store.attrs['chemkin_compatibility'] = json.dumps(metadata['compatibility'])
        metadata.update(elapsed_seconds=time.monotonic()-start, solver=extra)
        result = asdict(CaseResult(case.id, "success", predictions, "", str(path), validation, metadata))
        from ..recovery import verified_history
        if not verified_history(result):
            raise ValueError('Solver result history is incomplete or contains invalid values')
        return result
    except NoIgnition as exc:
        history = getattr(exc, "history", history)
        path = directory / f"{case.id}.h5"
        if history is not None:
            _save_history(path, history, case, {"passed": False})
        return asdict(CaseResult(case.id, "no_ignition", reason=str(exc),
                                history_path=str(path) if history is not None else "", metadata=metadata))
    except (Exception, SystemExit) as exc:
        metadata.update(reason_code=getattr(exc, 'reason_code', 'native_failure'), native_return_code=getattr(exc, "native_return_code", None),
                        elapsed_seconds=time.monotonic()-start)
        return asdict(CaseResult(case.id, "solver_failed", reason=str(exc), metadata=metadata))
    finally:
        ck.done()
