"""Portable project definitions stored alongside each immutable revision."""
from copy import deepcopy
from pathlib import Path
import re
import uuid

from .workspace_protocol import WorkspaceError

SCHEMA = 3
STATE_FILE = "project-v3.json"
FIELDS = ("input_catalog", "simulations", "attachments", "active_simulation_id")
KINDS = {"mechanism", "thermo", "transport", "xml"}
SIM_FIELDS = {"name", "selection", "settings", "grid_overrides", "result_policy",
              "draft", "applied", "checked", "required_inputs"}
_LOCAL_KEYS = {"installation", "installation_id", "ansys_dir", "license", "license_file",
               "license_server", "executable", "credentials", "token", "runtime", "_backend_runtime",
               "prepared_dir", "output", "reuse_results", "workers", "flame_workers",
               "task_timeout_seconds", "scratch_root", "execution_authorization", "max_workers",
               "timeout_seconds", "api_key", "secret", "password", "auth", "command", "install_path"}
_RUNTIME_ID = {"run_id", "attempt_id", "plan_id", "result_id", "generation", "checked",
               "simulation_id", "revision", "history_receipt", "cache_identity"}


def portable_data(value):
    if isinstance(value, dict):
        return {key: portable_data(item) for key, item in value.items()
                if key.casefold() not in _LOCAL_KEYS}
    if isinstance(value, list):
        return [portable_data(item) for item in value]
    return deepcopy(value)


def definition_only(value, *, top=True):
    if isinstance(value, dict):
        return {key: definition_only(item, top=False) for key, item in value.items()
                if key not in _RUNTIME_ID or top and key in {"simulation_id", "revision"}}
    if isinstance(value, list):
        return [definition_only(item, top=False) for item in value]
    return value


def simulation(values=None):
    return {"simulation_id": uuid.uuid4().hex, "revision": 1, "name": "Simulation",
            "selection": {"status": "unknown"}, "settings": {}, "grid_overrides": {},
            "result_policy": {}, "draft": None, "applied": None, "checked": None,
            "required_inputs": [], **(values or {})}


def state(previous=None):
    return deepcopy(previous) if previous is not None else {
        "input_catalog": [], "simulations": [], "attachments": [], "active_simulation_id": None}


def legacy_definition(config):
    config = config or {}
    # v1 datasets are a library in old project saves. Only an actual selector
    # supplies evidence of the applied range.
    selector = config.get("selector")
    project_scope = config.get("project_selection")
    applied = config if isinstance(selector, dict) else None
    if isinstance(project_scope, dict) and project_scope.get("unknown") is not True:
        scope = project_scope.get("applied")
        if isinstance(scope, dict) and isinstance(scope.get("selector"), dict):
            selector, applied = scope["selector"], scope.get("config")
    selection = ({"status": "known", **portable_data(selector)} if isinstance(selector, dict)
                 else {"status": "unknown"})
    return {"selection": selection, "settings": portable_data(config.get("solver", {})),
            "grid_overrides": portable_data(config.get("grid", {})),
            "draft": portable_data(config),
            "applied": portable_data(applied)}


def legacy_state(config, attachments, project_id):
    item = simulation(legacy_definition(config))
    item["simulation_id"] = uuid.uuid5(uuid.NAMESPACE_URL, f"pyteck:project:{project_id}").hex
    return {**state(), "simulations": [item], "active_simulation_id": item["simulation_id"],
            "attachments": deepcopy(attachments)}


def update(document, values, expected, *, activate=True):
    values = portable_data(values)
    if not isinstance(values, dict) or set(values) - (SIM_FIELDS | {"simulation_id"}):
        raise ValueError("Invalid simulation fields")
    sim_id = values.pop("simulation_id", None)
    if sim_id is None:
        if expected is not None:
            raise WorkspaceError("RevisionConflict", phase="simulation", field="simulation_revision")
        current = simulation(values)
        document["simulations"].append(current)
    else:
        current = next((item for item in document["simulations"] if item["simulation_id"] == sim_id), None)
        actual = current["revision"] if current else None
        if actual is None or type(expected) is not int or actual != expected:
            raise WorkspaceError("RevisionConflict", phase="simulation", field="simulation_revision",
                                 differences=[{"field": "simulation_revision", "actual": actual,
                                               "expected": expected}])
        if any(current.get(key) != value for key, value in values.items()):
            invalidates = bool(values.keys() - {"name", "result_policy", "checked"})
            current.update(values, revision=actual + 1)
            if invalidates and "checked" not in values:
                current["checked"] = None
    if activate:
        document["active_simulation_id"] = current["simulation_id"]
    return current


def config_files(config):
    for path in (config or {}).get("datasets", []):
        yield "xml", path
    for mechanism in (config or {}).get("mechanisms", []):
        for key, kind in (("path", "mechanism"), ("thermo", "thermo"), ("transport", "transport")):
            if mechanism.get(key):
                yield kind, mechanism[key]


def capture(staging, document, inputs=(), *, portable_ref=False):
    from .project_repository import _copy_file, _file_record, _portable_file
    index = {item["sha256"]: item for item in document["input_catalog"]}
    refs, missing = {}, []
    for kind, path in inputs:
        if kind not in KINDS:
            raise ValueError(f"Unsupported input kind: {kind}")
        ref = str(path)
        if portable_ref and ref.startswith("@revision/"):
            path = _portable_file(staging, ref)
        else:
            path = Path(path)
        if not path.is_file():
            missing.append({"kind": kind, "reference": path.name})
            continue
        record = _file_record(path)
        digest = record[1]
        if digest in index:
            item = index[digest]
            kinds = sorted(set(item.get("kinds", [item["kind"]])) | {kind})
            if len(kinds) > 1:
                item["kinds"] = kinds
        else:
            suffix = path.suffix.lower()
            suffix = suffix if re.fullmatch(r"\.[a-z0-9]{1,12}", suffix) else ""
            target = staging / "objects" / (digest + suffix)
            target.parent.mkdir(exist_ok=True)
            _copy_file(path, target)
            if _file_record(target) != record:
                raise ValueError("Input changed during capture")
            item = {"input_id": digest, "kind": kind, "original_name": path.name, "sha256": digest,
                    "portable_ref": target.relative_to(staging).as_posix(), "byte_length": record[0],
                    "provenance": {"source": "frozen_project_input"}}
            document["input_catalog"].append(item)
            index[digest] = item
        refs[ref] = item["input_id"]
    return refs, missing


def required_references(sim):
    return sorted(set(sim.get("required_inputs", ())) | set(sim["selection"].get("input_ids", ())))


def missing_references(document, item):
    ids = {entry["input_id"] for entry in document["input_catalog"]}
    return [*item.get("missing_inputs", []),
            *({"input_id": ref} for ref in required_references(item) if ref not in ids)]


def validate(document, staging):
    from .project_repository import _file_record, _portable_file
    if not isinstance(document, dict) or set(document) != set(FIELDS):
        raise ValueError("Invalid v3 revision state")
    catalog_ids, digests = set(), set()
    for entry in document["input_catalog"]:
        digest = entry["sha256"]
        if (entry["input_id"] in catalog_ids or digest in digests or
                not re.fullmatch(r"[0-9a-f]{64}", digest) or entry["kind"] not in KINDS
                or not set(entry.get("kinds", ())) <= KINDS or not entry["portable_ref"].startswith("objects/")
                or Path(entry["original_name"]).name != entry["original_name"]):
            raise ValueError("Invalid or duplicate catalog input")
        catalog_ids.add(entry["input_id"])
        digests.add(digest)
        if _file_record(_portable_file(staging, entry["portable_ref"])) != (entry["byte_length"], digest):
            raise ValueError("Catalog input SHA-256 or size mismatch")
    ids = set()
    for item in document["simulations"]:
        identity = item["simulation_id"]
        if (not re.fullmatch(r"[0-9a-f]{32}", identity) or identity in ids
                or type(item["revision"]) is not int or item["revision"] < 1
                or not isinstance(item["name"], str) or not item["name"].strip()
                or not isinstance(item["selection"], dict) or not isinstance(item["settings"], dict)
                or not isinstance(item["grid_overrides"], dict) or not isinstance(item["result_policy"], dict)
                or item != portable_data(item)):
            raise ValueError("Invalid simulation")
        if any(not isinstance(ref, str) for ref in required_references(item)):
            raise ValueError("Invalid simulation input references")
        ids.add(identity)
    if document["active_simulation_id"] not in ids and (ids or document["active_simulation_id"] is not None):
        raise ValueError("Active simulation is missing")

