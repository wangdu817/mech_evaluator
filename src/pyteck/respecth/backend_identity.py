"""Frozen scientific cache identity and observed backend provenance."""
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
import json
import platform

import cantera as ct
import numpy as np
import scipy

from .models import digest, file_hash


# Changing output sampling, the integration algorithm, or qualification
# thresholds changes the contract even when the physical model is unchanged.
NUMERICAL_OPTIONS = frozenset({"rtol", "atol", "steady_threshold", "steady_floor"})

_NATIVE_ADAPTER = ("native.py", "process.py", "compatibility.py", "config.py",
                   "environment.py", "mechanism.py")
# T12a extends shared config.py only for the independent CLI backend. Preserve
# the exact PyChemkin adapter component already sealed into historical receipts.
_PYCHEMKIN_CONFIG_SHA256 = "881fef81a68a9927ceaf341250aed5661a6d19470a803e785569d37d523941f6"


def backend_fingerprint(settings):
    backend = settings.get("backend", "cantera")
    source = Path(__file__).parent
    if backend == "cantera":
        versions = {"cantera_version": ct.__version__}
        adapter = {name: file_hash(source / name) for name in ("solvers.py", "history_io.py")}
    elif backend == "chemkin":
        runtime = settings.get("_backend_runtime", {})
        versions = {name: str(runtime[name]) if runtime.get(name) else None
                    for name in ("package_version", "chemkin_version")}
        adapter = {name: file_hash(source / "backends" / name)
                   for name in _NATIVE_ADAPTER if name != "config.py"}
        adapter["config.py"] = _PYCHEMKIN_CONFIG_SHA256
        adapter["capabilities"] = runtime.get("capabilities")
        adapter["compatibility"] = runtime.get("compatibility")
    elif backend == "chemkin_cli":
        from .backends.chemkin_cli.identity import cli_fingerprint

        return cli_fingerprint(settings.get("_backend_runtime", {}))
    else:
        versions, adapter = {}, {}
    return {"backend": backend, "versions": versions, "adapter": adapter}


def engine_identity(*, scoped=False):
    source = Path(__file__).parent
    identity = digest({name: file_hash(source / name) for name in (
        "models.py", "units.py", "reader.py", "cases.py", "solvers.py",
        "history_io.py", "../gas_io.py", "../detect_peaks.py")})
    aliases = json.loads((source / "cache_compatibility.json").read_text(encoding="utf-8"))
    identity = aliases.get("aliases", {}).get(identity, identity)
    if scoped:
        return digest({"base": identity, "scope": {name: file_hash(source / name) for name in
            ("scope_selector.py", "profile_inputs.py", "grid_controls.py")}})
    return identity


def solver_identity(settings, *, relaxed=False):
    backend = settings.get("backend", "cantera")
    excluded = {"_cancel_file", "output", "chemkin", "chemkin_cli", "_backend_runtime",
                "_cache_backend", "_cache_engine", "_cache_xml", "_cache_software", "cache_reuse"}
    if relaxed:
        excluded |= NUMERICAL_OPTIONS
    identity = {key: deepcopy(value) for key, value in settings.items() if key not in excluded}
    identity["backend"] = backend
    identity["backend_fingerprint"] = deepcopy(settings.get("_cache_backend") or backend_fingerprint(settings))
    return identity


def runtime_versions():
    return {"numpy": np.__version__, "python": platform.python_version(), "scipy": scipy.__version__}


def cache_key(case, xml_hash, engine, *, relaxed=False, predecessor=None):
    mechanism = case.mechanism
    solver = solver_identity(case.config, relaxed=relaxed)
    if case.predecessor:
        # An inlet reconstructed from the predecessor's committed outlet is
        # bound by that predecessor, which has its own scientific identity.
        solver.pop("initial_X", None)
    return digest({"schema": 2, "xml": xml_hash, "kind": case.kind,
        "mechanism": {"sha256": mechanism.sha256, "phase": mechanism.phase,
            "species_map": mechanism.species_map, "species": mechanism.species,
            "transport": mechanism.transport,
            "backend_inputs": mechanism_backend_identity(mechanism, solver["backend"])},
        "condition": asdict(case.condition), "solver": solver, "targets": case.targets,
        "role": case.role, "issues": case.issues, "predecessor": predecessor,
        "engine": engine, "software": case.config.get("_cache_software") or runtime_versions()})


def observed_backend(metadata):
    """Actual worker versions. Never fill historical gaps from this interpreter."""
    backend = metadata.get("backend")
    if backend == "cantera":
        keys = ("cantera_version",)
    elif backend == "chemkin":
        keys = ("package_version", "chemkin_version")
    elif backend == "chemkin_cli":
        keys = ("chemkin_version",)
    else:
        return {}
    versions = {key: str(metadata[key]) for key in keys if metadata.get(key)}
    return {"backend": backend, "versions": versions} if len(versions) == len(keys) else {}


def ignition_criterion(value):
    if not value:
        return {}
    target = str(value.get("target", ""))
    target = {"p": "pressure", "P": "pressure", "T": "temperature"}.get(target, target)
    return {"target": target, "type": str(value.get("type", ""))}


def model_instance(case, result=None):
    """Separate scientific models while allowing tolerances to vary across runs."""
    backend = observed_backend(result.metadata) if result else {}
    if not backend:
        configured = case.config.get("_cache_backend", {})
        backend = {"backend": case.config.get("backend", "cantera"),
                   "versions": {key: str(value) for key, value in configured.get("versions", {}).items() if value}}
    definition = case.config.get("ignition_type", {}) if case.kind == "ignition" else {}
    actual = result.metadata.get("solver", {}).get("ignition_definition_used") if result else None
    criterion = ignition_criterion(actual or definition)
    model = {"label": case.mechanism.id, "sha256": case.mechanism.sha256,
             "phase": case.mechanism.phase, "species_map": case.mechanism.species_map,
             "native_inputs": mechanism_backend_identity(case.mechanism, backend["backend"]),
             "physical_model": {key: case.config[key] for key in
                 ("energy", "profile_model", "transport_model", "soret", "reactor_type",
                  "heat_loss", "width", "burner_width", "burner_inlet_velocity", "burner_mass_flux")
                 if key in case.config},
             **backend, "ignition_criterion": criterion}
    return digest(model), model


def mechanism_backend_identity(mechanism, backend):
    if backend == 'chemkin_cli':
        inputs = mechanism.provenance.get('backend_inputs', {}).get('chemkin_cli', {})
        return deepcopy(inputs.get('scientific_identity', {}))
    if backend != 'chemkin':
        return {}
    inputs = mechanism.provenance.get('backend_inputs', {}).get('chemkin', {})
    if 'scientific_identity' in inputs:
        return deepcopy(inputs['scientific_identity'])

    def hashes(value):
        if isinstance(value, dict):
            return {k: hashes(v) for k, v in value.items()
                    if k not in {'path', 'directory', 'log', 'summary', 'installation',
                                 'conversion_log', 'summaryfile', '_execution'}
                    and not k.endswith('_path')}
        if isinstance(value, list):
            return [hashes(v) for v in value]
        if isinstance(value, str) and '\n' not in value and len(value) < 1000:
            try:
                if Path(value).is_file():
                    return {'sha256': file_hash(value)}
            except OSError:
                pass
        return value

    return hashes(inputs)
