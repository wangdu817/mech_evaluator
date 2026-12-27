"""Validate retained HDF5 states and compact isolated histories to endpoints."""
import json
from pathlib import Path
import uuid

import h5py
import numpy as np


HISTORY_UNITS = {"time": "s", "grid": "m", "ignition_time": "s",
    "temperature": "K", "pressure": "Pa", "volume": "m3", "velocity": "m/s",
    "mole_fractions": "mole fraction", "mass_fractions": "mass fraction", "concentrations": "mol/m3"}
VECTORS = {"mole_fractions", "mass_fractions", "concentrations"}
LEVELS = {"full", "sampled", "endpoints", "absent"}


def history_level(stream):
    declared = stream.attrs.get("storage_mode")
    if declared is not None:
        if declared not in LEVELS - {"absent"}:
            raise ValueError("Unknown retained history level")
        return str(declared)
    return "sampled" if stream.attrs.get("trajectory_sampling_interval", 0) > 0 else "full"


def is_compact(path):
    with h5py.File(path, "r") as stream:
        return history_level(stream) == "endpoints"


def inspect_history(stream, case_id):
    """Check retained data in bounded blocks and describe the retained axes."""
    if stream.attrs.get("case_id") != case_id or not stream.attrs.get("complete", True):
        raise ValueError("History identity or completion marker differs")
    level = history_level(stream)
    embedded = json.loads(stream.attrs.get("case", "{}"))
    if embedded and embedded.get("id") != case_id:
        raise ValueError("Embedded history case differs")
    species = json.loads(stream.attrs.get("species_names", "[]"))
    if len(species) != len(set(species)) or (embedded and species != embedded["mechanism"]["species"]):
        raise ValueError("History species do not match the stored mechanism")
    units = json.loads(stream.attrs.get("units", "{}"))
    axis_name = "grid" if "grid" in stream else "time" if "time" in stream else None
    required = {"temperature", "mole_fractions"}
    if embedded:
        expected_axis = "grid" if embedded["kind"] in {"flame", "burner_profile"} else "time"
        if axis_name != expected_axis:
            raise ValueError(f"Missing expected history axis {expected_axis}")
        required |= {axis_name, "pressure"}
        if embedded.get("config", {}).get("_cache_backend"):
            required |= {"mass_fractions", "concentrations", "velocity" if axis_name == "grid" else "volume"}
    if "ignition_time" in stream or "ignition_signal" in stream:
        required |= {"ignition_time", "ignition_signal"}
    if level == "sampled":
        required.add("time")
    if not required.issubset(stream):
        raise ValueError(f"Missing history datasets: {sorted(required - set(stream))}")
    rows = len(stream["temperature"])
    if rows == 0 or (level == "endpoints" and rows > 2):
        raise ValueError("Invalid retained endpoint count")
    if "ignition_time" in stream and "time" in stream:
        signal, trajectory = stream["ignition_time"], stream["time"]
        if signal.shape[0] == 0 or not np.array_equal(
                [signal[0], signal[-1]], [trajectory[0], trajectory[-1]]):
            raise ValueError("Ignition signal and trajectory endpoints differ")
    axes = {}
    for name, dataset in stream.items():
        if not isinstance(dataset, h5py.Dataset) or dataset.dtype.kind not in "fiu":
            raise ValueError(f"Unsupported history dataset {name}")
        count = len(stream["ignition_time"]) if name.startswith("ignition_") else rows
        dimensions = 2 if name in VECTORS else 1
        if dataset.ndim != dimensions or dataset.shape[0] != count or count == 0:
            raise ValueError(f"Invalid history shape for {name}")
        if name in VECTORS and (dataset.shape[1] == 0 or (species and dataset.shape[1] != len(species))):
            raise ValueError(f"History species width differs for {name}")
        if (embedded or name in units) and name in HISTORY_UNITS and name != "ignition_time":
            if units.get(name) != HISTORY_UNITS[name]:
                raise ValueError(f"Unexpected history units for {name}")
        if name == "ignition_signal" and embedded:
            target = embedded["config"].get("ignition_type", {}).get("target")
            expected = ("Pa" if target in {"p", "P", "pressure"} else
                        "K" if target in {"T", "temperature"} else "mass fraction")
            if stream.attrs.get("ignition_signal_units") != expected:
                raise ValueError("Unexpected ignition signal units")
        is_axis = name in {"time", "grid", "ignition_time"}
        previous = None
        row_bytes = dataset.dtype.itemsize * (dataset.shape[1] if dimensions == 2 else 1)
        block_rows = max(1, min(4096, 1024 * 1024 // row_bytes))
        for start in range(0, count, block_rows):
            values = dataset[start:start + block_rows]
            if not np.all(np.isfinite(values)):
                raise ValueError(f"Nonfinite history values for {name}")
            if name in {"temperature", "pressure", "volume"} and np.any(values <= 0):
                raise ValueError(f"Nonpositive history values for {name}")
            if is_axis:
                if ((previous is not None and values[0] <= previous)
                        or np.any(values[1:] <= values[:-1])):
                    raise ValueError(f"History axis is not increasing: {name}")
                previous = values[-1]
        if is_axis:
            axes[name] = [float(dataset[0]), float(dataset[-1]), count]
    return level, axes, embedded


def compact_history(source, destination=None):
    source = Path(source)
    destination = Path(destination or source)
    temporary = destination.with_name(".compact-" + uuid.uuid4().hex + ".h5.tmp")
    try:
        with h5py.File(source, "r") as original, h5py.File(temporary, "w") as output:
            for key, value in original.attrs.items():
                output.attrs[key] = value
            output.attrs["storage_mode"] = "endpoints"
            output.attrs["trajectory_available"] = False
            for name, item in original.items():
                if not isinstance(item, h5py.Dataset):
                    raise ValueError("Unexpected nested history; compacting aborted")
                values = np.stack((item[0], item[-1])) if item.ndim and len(item) > 2 else item[()]
                dataset = output.create_dataset(name, data=values, compression="gzip" if np.ndim(values) else None)
                for key, value in item.attrs.items():
                    dataset.attrs[key] = value
            output.attrs["complete"] = original.attrs.get("complete", True)
        from .atomic_io import replace_file
        replace_file(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def retain_plot_result(result):
    if result.history_path and Path(result.history_path).is_file():
        compact_history(result.history_path)
        result.metadata = {**result.metadata, "storage_mode": "endpoints",
            "trajectory_available": False, "analysis_requires_reconstruction": True}
    return result
