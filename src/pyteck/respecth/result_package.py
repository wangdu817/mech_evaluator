"""Standalone result archives and their content-addressed, verified workspace copies."""
from contextlib import contextmanager
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import re
import shutil
import tempfile
import zipfile

from . import project_archive as archive
from .atomic_io import atomic_json
from .models import digest, file_hash
from .workspace_protocol import decode, public_data

FORMAT = "ptresult"
VERSION = 1
COMPLETENESS = {"complete", "lightweight", "partial"}
LEVELS = {"full", "sampled", "endpoints", "absent", "unknown"}
MEDIA = {".png", ".pdf", ".svg", ".csv", ".json"}
HEX = re.compile(r"[0-9a-f]{64}")
TOP = {"run", "inputs", "histories", "derived", "diagnostics"}
PENDING = {"pending", "queued", "running", "pending_at_snapshot", "indeterminate"}
BINDINGS = {"_cache_backend", "_cache_engine", "_cache_xml", "_cache_software",
            "history_receipt", "cache_identity"}


class ResultPackageError(ValueError):
    def __init__(self, head, capability=None):
        self.head = head
        self.capability = capability
        reason = head.get("capability_reasons", {}).get(capability) or head.get("diagnostic", {})
        super().__init__(reason.get("message", "Result package is unavailable"))


def is_package(path):
    path = Path(path)
    if path.name.lower().endswith(".ptresult.zip"):
        return True
    marker = path / "manifest.json"
    layout = (path.name.lower().endswith(".ptresult") or (path / "run").is_dir()
              or (path / "derived").is_dir())
    try:
        archive._regular(marker)
        with marker.open("rb") as stream:
            raw = stream.read(archive._MAX_MANIFEST + 1)
        if len(raw) > archive._MAX_MANIFEST:
            return layout or b'"ptresult"' in raw
        manifest = decode(raw)
        if isinstance(manifest, dict):
            if manifest.get("format") == FORMAT:
                return True
            if {"config", "cases", "results", "experiments"} <= manifest.keys():
                return False
    except (OSError, ValueError, RecursionError):
        pass
    # Route recognizable but malformed package directories to quarantine.
    return layout


def _quarantine(error):
    reason = str(error) if isinstance(error, ValueError) else "Unreadable or unsupported result package"
    return {"status": "quarantined", "diagnostic": {"code": "invalid_package", "message": reason},
            "capabilities": dict.fromkeys(("can_view", "can_score", "can_plot", "can_analyze", "can_rerun"), False)}


def _directory_entries(source, parent):
    entries, names, total = {}, {}, 0
    todo = [source]
    while todo:
        for path in todo.pop().iterdir():
            name = path.relative_to(source).as_posix()
            key = archive._safe_name(name)
            if key in names or len(names) >= archive._MAX_ITEMS:
                raise ValueError("Duplicate, conflicting or oversized result package inventory")
            names[key] = name
            if path.is_dir():
                archive._regular(path, directory=True)
                todo.append(path)
            else:
                info = archive._regular(path)
                if info.st_size > archive._MAX_MEMBER:
                    raise ValueError("Oversized result package member")
                total += info.st_size
                if total > archive._MAX_TOTAL:
                    raise ValueError("Result package expansion exceeds the limit")
                entries[name] = (info.st_size, lambda path=path: path.open("rb"))
    if shutil.disk_usage(parent).free < total + 1024 * 1024:
        raise ValueError("Result package expansion exceeds available space")
    return entries


@contextmanager
def _entries(source, parent):
    archive._check_ancestors(source.parent)
    if archive.repo._extended(source).is_dir():
        source = archive.repo._extended(source)
        archive._regular(source, directory=True)
        yield _directory_entries(source, parent)
    else:
        archive._regular(source)
        with zipfile.ZipFile(source) as zipped:
            members = archive._validate_entries(zipped, parent)
            yield {name: (info.file_size, lambda info=info: zipped.open(info))
                   for name, info in members.items()}


def _manifest(entries):
    size, opener = entries.pop("manifest.json", (0, None))
    if opener is None or not 0 < size <= archive._MAX_MANIFEST:
        raise ValueError("Result manifest is missing or oversized")
    with opener() as stream:
        document = decode(stream.read(size + 1))
    if (not isinstance(document, dict) or document.get("format") != FORMAT
            or type(document.get("schema_version")) is not int or document["schema_version"] != VERSION
            or document.get("completeness") not in COMPLETENESS
            or not isinstance(document.get("files"), dict)):
        raise ValueError("Unsupported result manifest or version")
    files = document["files"]
    if len(files) > archive._MAX_ITEMS or set(entries) - files.keys():
        raise ValueError("Result package contains undeclared members")
    canonical = set()
    declared = 0
    for name, record in files.items():
        key = archive._safe_name(name)
        suffix = Path(name).suffix.casefold()
        if (key in canonical or name.partition("/")[0] not in TOP or "/" not in name
                or suffix in {".htm", ".html", ".hta", ".jar", ".wasm", ".mjs", ".cjs", ".jsx"}
                or not isinstance(record, dict) or type(record.get("size")) is not int
                or not 0 <= record["size"] <= archive._MAX_MEMBER
                or not HEX.fullmatch(str(record.get("sha256", "")))):
            raise ValueError("Invalid result file declaration")
        canonical.add(key)
        declared += record["size"]
    prefixes = {}
    for name in files:
        for prefix in Path(name).parents:
            if prefix == Path("."):
                continue
            text = prefix.as_posix()
            key = archive._safe_name(text)
            if key in canonical or prefixes.setdefault(key, text) != text:
                raise ValueError("Result file declarations conflict in path or case")
    if declared > archive._MAX_TOTAL:
        raise ValueError("Declared result package expansion exceeds the limit")
    return document


def _copy_verified(opener, size, sha256, destination):
    checksum = hashlib.sha256()
    seen = 0
    destination.parent.mkdir(parents=True, exist_ok=True)
    with opener() as source, archive.repo._extended(destination).open("xb") as target:
        while chunk := source.read(1024 * 1024):
            seen += len(chunk)
            if seen > size:
                raise ValueError("Member expands beyond its declared size")
            target.write(chunk)
            checksum.update(chunk)
    if (seen, checksum.hexdigest()) != (size, sha256):
        raise ValueError("Member SHA-256 or length mismatch")


def package_json(path):
    with archive.repo._extended(path).open("rb") as stream:
        raw = stream.read(archive._MAX_MANIFEST + 1)
    if len(raw) > archive._MAX_MANIFEST:
        raise ValueError("Oversized result JSON document")
    return decode(raw)


def _self_contained_history(path):
    import h5py

    try:
        with h5py.File(path, "r") as stream:
            for name in stream:
                if not isinstance(stream.get(name, getlink=True), h5py.HardLink):
                    return False
                dataset = stream[name]
                if not isinstance(dataset, h5py.Dataset) or dataset.is_virtual or dataset.external:
                    return False
                properties = dataset.id.get_create_plist()
                for index in range(properties.get_nfilters()):
                    if properties.get_filter(index)[0] not in {1, 2, 3, 4, 5, 6, 32000}:
                        return False
    except (OSError, ValueError, RuntimeError):
        return False
    return True


def _head(stage, manifest, files):
    def healthy(ref):
        return files.get(ref, {}).get("status") == "verified"

    def read(ref):
        if not healthy(ref):
            return None
        try:
            value = package_json(stage / ref)
            if isinstance(value, dict):
                return value
        except (OSError, TypeError, ValueError, RecursionError):
            pass
        files[ref].update(status="damaged", diagnostic="Invalid JSON structure")
        return None

    def unavailable(code, message, refs=()):
        return {"code": code, "message": message, "files": list(refs)}

    plan, outcomes = read("run/plan.json"), read("run/outcomes.json")
    cases, experiments, results = [], [], []
    numerics = plan is not None and outcomes is not None
    if numerics:
        try:
            from .result_access import parse_frozen_models
            cases, experiments, results = parse_frozen_models(plan, outcomes)
        except (ValueError, KeyError, TypeError, AttributeError, IndexError):
            numerics = False
            files["run/outcomes.json"].update(status="damaged", diagnostic="Invalid frozen plan or outcomes")

    xml = [f"inputs/{exp.id}.xml" for exp in experiments]
    for exp, ref in zip(experiments, xml):
        if healthy(ref) and files[ref]["sha256"] != exp.sha256:
            files[ref].update(status="damaged", diagnostic="Frozen XML identity does not match")
    missing_xml = [ref for ref in xml if not healthy(ref)]
    has_targets = numerics and bool(experiments) and any(case.targets for case in cases)
    required_failed = [ref for ref in ("run/plan.json", "run/outcomes.json", *missing_xml)
                       if ref in files and not healthy(ref)]
    gaps = [ref for ref in ("run/plan.json", "run/outcomes.json") if not healthy(ref)] + missing_xml
    has_values = has_targets and bool(results)
    pending = max(0, len(cases) - sum(result.status not in PENDING for result in results))
    references = outcomes.get("histories", {}) if outcomes else {}
    if not isinstance(references, dict):
        references = {}
    histories = {}
    cases_by_id = {case.id: case for case in cases}
    for result in results:
        entry = references.get(result.case_id, {})
        if not isinstance(entry, dict):
            entry = {}
        level, ref = entry.get("level", "absent"), entry.get("file")
        level = level if isinstance(level, str) and level in LEVELS else "unknown"
        good = isinstance(ref, str) and ref.startswith("histories/") and healthy(ref)
        if good:
            from .recovery import result_quality
            from dataclasses import replace
            quality = (result_quality(asdict(replace(result, history_path=str(stage / ref))),
                                      cases_by_id.get(result.case_id))
                       if _self_contained_history(stage / ref) else
                       {"history_integrity": "invalid", "history_level": level})
            actual = quality["history_level"]
            good = quality["history_integrity"] in {"complete", "legacy_complete"} and level == actual
            if not good:
                files[ref].update(status="damaged", diagnostic="History scientific integrity check failed")
        source_missing = entry.get("source_missing") is True
        histories[result.case_id] = {
            "level": level, "file": ref if isinstance(ref, str) else None,
            "status": "verified" if good else ("absent" if level == "absent" and not ref and not source_missing
                                               else "damaged"),
        }
    full = any(item["level"] == "full" and item["status"] == "verified" for item in histories.values())
    matrices = []
    for ref in files:
        if healthy(ref) and ref.startswith("derived/analysis/") and ref.endswith(".h5"):
            if _self_contained_history(stage / ref):
                matrices.append(ref)
            else:
                files[ref].update(status="damaged", diagnostic="Analysis matrix has an external or unsupported payload")
    if not full:
        if any(item["status"] == "damaged" for item in histories.values()):
            analysis_reason = unavailable("history_damaged", "A required trajectory is damaged")
        elif any(item["level"] in {"sampled", "endpoints"} for item in histories.values()):
            analysis_reason = unavailable("full_history_required", "This action requires a verified full trajectory")
        else:
            analysis_reason = unavailable("history_absent", "No full history was included")

    rerun = plan.get("rerun", {}) if plan else {}
    if not isinstance(rerun, dict):
        rerun = {}
    dependencies = rerun.get("files", [])
    if not isinstance(dependencies, list) or any(not isinstance(ref, str) for ref in dependencies):
        dependencies = []
    rerunnable = (has_targets and bool(dependencies) and all(healthy(ref) for ref in dependencies)
                  and not missing_xml and rerun.get("identity_recorded") is True)
    can_score = bool(has_values and not gaps)
    reasons = {}
    for capability, enabled, fallback in (
        ("can_view", numerics or any(healthy(ref) and ref.startswith(("derived/", "diagnostics/")) for ref in files),
         unavailable("no_readable_content", "No verified result content is available")),
        ("can_score", can_score,
         unavailable("required_file_damaged" if required_failed else "scoring_data_absent",
                     "Frozen observations or targets for scoring are unavailable", gaps)),
        ("can_plot", bool(has_targets and any(healthy(ref) for ref in xml)),
         unavailable("required_file_damaged" if required_failed else "numeric_series_absent",
                     "Verified numeric series are unavailable", gaps)),
        ("can_analyze", full or bool(matrices), None if full or matrices else analysis_reason),
        ("can_rerun", bool(rerunnable), unavailable(
            "required_file_damaged" if any(ref in files and not healthy(ref) for ref in dependencies) or missing_xml
            else "rerun_inputs_absent", "Portable mechanism dependencies or recorded model identity are unavailable")),
    ):
        reasons[capability] = None if enabled else fallback
    plan_identity = manifest.get("plan_id")
    origins = manifest.get("origins", [])
    return {"format": FORMAT, "schema_version": VERSION,
            "status": "degraded" if (any(record["status"] != "verified" for record in files.values())
                                       or any(item["status"] == "damaged" for item in histories.values())) else "ready",
            "result_id": digest(manifest), "generation": digest([manifest, files]),
            "run_id": manifest.get("run_id"), "plan_id": plan_identity,
            "plan_digest": files.get("run/plan.json", {}).get("sha256"),
            "completeness": manifest["completeness"], "case_count": len(cases), "pending_cases": pending,
            "capabilities": {key: reason is None for key, reason in reasons.items()},
            "capability_reasons": reasons, "files": files, "histories": histories,
            "origins": origins if isinstance(origins, list) else [],
            "analysis_modes": {"verified_full_trajectory": full, "stored_matrices": matrices}}


@contextmanager
def validated_result(source, parent):
    """Stage verified members only. Member diagnostics are retained in the result head."""
    source, parent = Path(source).absolute(), Path(parent).absolute()
    archive._check_ancestors(parent)
    with tempfile.TemporaryDirectory(prefix="r-", dir=parent) as root:
        stage = Path(root)
        try:
            with _entries(source, parent) as entries:
                manifest = _manifest(entries)
                files = {}
                for name, record in manifest["files"].items():
                    size, opener = entries.get(name, (None, None))
                    copied = stage / name
                    files[name] = {"size": record["size"], "sha256": record["sha256"], "status": "verified", "diagnostic": None}
                    try:
                        if size != record["size"]:
                            raise ValueError("Declared member is missing or has a different length")
                        _copy_verified(opener, size, record["sha256"], copied)
                    except (ValueError, OSError, zipfile.BadZipFile, NotImplementedError, RuntimeError):
                        copied.unlink(missing_ok=True)
                        files[name].update(status="damaged", diagnostic="Missing, corrupt or unreadable member")
                head = _head(stage, manifest, files)
                atomic_json(stage / "manifest.json", manifest)
        except (ValueError, OSError, zipfile.BadZipFile, NotImplementedError, RuntimeError, TypeError) as error:
            yield None, _quarantine(error)
        else:
            yield stage, head


def inspect_result(source, *, staging_parent=None):
    with validated_result(source, staging_parent or tempfile.gettempdir()) as (_, head):
        return head


def import_result(source, library):
    """Publish a separate immutable object and return its health receipt."""
    from .project_repository import _publish_directory
    from .workspace_access import require_writer

    library = Path(library).absolute()
    require_writer(library)
    library.mkdir(parents=True, exist_ok=True)
    with validated_result(source, library) as (stage, head):
        if stage is None:
            return head
        destination = library / head["generation"]
        if not destination.exists():
            try:
                _publish_directory(stage, destination)
            except OSError:
                if not destination.is_dir():
                    raise
        return {**head, "directory": str(destination)}


def _portable(data, mapping):
    """Replace file fields while keeping T06's scientific bindings byte-equivalent."""
    if isinstance(data, dict):
        return {mapping.get(key, key): (item if key in BINDINGS else public_data(item)
                    if key in {"history_reason", "reason", "ranking_reason"} else _portable(item, mapping))
                for key, item in data.items() if key.casefold() not in {
                    "backend_runtime", "_backend_runtime", "runtime", "ansys_dir", "installation",
                    "environment", "env", "license", "license_file", "license_server", "adapter_sources",
                    "xml_text", "token", "credentials", "api_key", "secret", "password", "executable", "command"}}
    if isinstance(data, (list, tuple)):
        return [_portable(item, mapping) for item in data]
    if isinstance(data, str):
        if data in mapping:
            return mapping[data]
        if re.match(r"^(?:[A-Za-z]:[/\\]|[/\\])", data):
            return Path(data.replace("\\", "/")).name
    return data


def _put(source, stage, ref):
    archive._check_ancestors(source.parent)
    info = archive._regular(source)
    if info.st_size > archive._MAX_MEMBER:
        raise ValueError("Oversized result export member")
    destination = stage / ref
    checksum = file_hash(source)
    _copy_verified(lambda: source.open("rb"), info.st_size, checksum, destination)
    return {"size": info.st_size, "sha256": checksum}


def _mechanism_inputs(manifest, cases, stage, completeness):
    mapping, mechanism_files = {}, []
    configs = manifest.get("config", {}).get("mechanisms", [])
    configured = {item["id"]: item for item in configs}
    revisions = {(case.mechanism.id, case.mechanism.sha256): case.mechanism for case in cases}
    identity = bool(revisions) and all(case.config.get("_cache_backend", {}).get("versions")
                                       for case in cases)
    if completeness != "complete":
        return mapping, {"files": [], "identity_recorded": False}
    for (label, checksum), mechanism in revisions.items():
        settings = configured.get(label, {})
        path = settings.get("path") or mechanism.path
        native = [case for case in cases if case.config.get("backend") == "chemkin"
                  and (case.mechanism.id, case.mechanism.sha256) == (label, checksum)]
        if native:
            identity &= bool(settings.get("thermo"))
            if any(case.kind in {"flame", "burner_profile"} for case in native):
                identity &= bool(settings.get("transport"))
        for key in ("path", "thermo", "transport"):
            raw = path if key == "path" else settings.get(key)
            if not raw:
                continue
            source = Path(raw)
            if (source.suffix.lower() not in {".yaml", ".yml", ".inp", ".dat", ".txt", ".ck", ".therm", ".tran"}
                    or not source.is_absolute() or not source.is_file()):
                identity = False
                continue
            archive._check_ancestors(source.parent)
            archive._regular(source)
            content = file_hash(source)
            if key == "path" and source.suffix.lower() in {".yaml", ".yml"}:
                from .plan_inputs import FrozenFile, _yaml_references
                # A content-addressed main file cannot replay a relative include on its own.
                identity &= not any(_yaml_references(FrozenFile.read(str(source))))
            if key == "path" and content != checksum:
                identity = False
                continue
            ref = f"inputs/mechanisms/{content}{source.suffix.lower()}"
            archive._safe_name(ref)
            if not (stage / ref).exists():
                _put(source, stage, ref)
            mechanism_files.append(ref)
            mapping[raw] = ref
    return mapping, {"files": sorted(set(mechanism_files)), "identity_recorded": bool(identity)}


def _create_payload(source, stage, completeness, charts_only):
    from .result_access import load_frozen_run, offline_evaluation
    from .recovery import result_quality

    archive._check_ancestors(source)
    archive._regular(source / "manifest.json")
    manifest, experiments, cases, results = load_frozen_run(source, verify_xml=not charts_only)
    pending = any(result.status in PENDING for result in results) or len(results) != len(cases)
    if pending or charts_only:
        completeness = "partial"
    elif manifest.get("result_head", {}).get("completeness") == "lightweight":
        completeness = "lightweight"
    mapping, rerun = _mechanism_inputs(manifest, cases, stage, completeness) if not charts_only else ({}, {})
    if not charts_only:
        for exp in experiments:
            ref = f"inputs/{exp.id}.xml"
            archive._safe_name(ref)
            record = _put(source / ref, stage, ref)
            if record["sha256"] != exp.sha256:
                raise ValueError("Frozen XML changed during export")
            mapping[exp.path] = ref
        histories, source_quality, rows = {}, {}, []
        by_case = {case.id: case for case in cases}
        for result in results:
            if result.status in PENDING:
                continue
            entry = {"level": "absent", "file": None}
            row = asdict(result)
            source_quality[result.case_id] = (manifest.get("result_quality_at_export", {}).get(result.case_id)
                                              or result_quality(row, by_case.get(result.case_id)))
            history = Path(result.history_path) if result.history_path else None
            if completeness != "lightweight" and (history or (row["metadata"].get("history_receipt") or {}).get("sha256")):
                if history is None or not archive.repo._extended(history).is_file():
                    entry = {"level": source_quality[result.case_id]["history_level"],
                             "file": None, "source_missing": True}
            if history is not None and completeness != "lightweight" and archive.repo._extended(history).is_file():
                package_ref = f"histories/{digest(result.case_id)}.h5"
                _put(history, stage, package_ref)
                quality = result_quality({**row, "history_path": str(stage / package_ref)})
                entry = {"level": quality["history_level"], "file": package_ref}
            histories[result.case_id] = entry
            rows.append({**row, "history_path": entry["file"] or ""})
        plan = {"config": manifest.get("config", {}), "cases": [asdict(case) for case in cases],
                "experiments": [asdict(exp) for exp in experiments], "rerun": rerun,
                "source_status": manifest.get("status"), "created_utc": manifest.get("created_utc")}
        (stage / "run").mkdir()
        atomic_json(stage / "run/plan.json", _portable(plan, mapping))
        atomic_json(stage / "run/outcomes.json", _portable({"results": rows, "histories": histories, "source_quality": source_quality}, mapping))
        (stage / "derived").mkdir()
        scoring = manifest.get("config", {}).get("scoring", {})
        evaluation = offline_evaluation(manifest, experiments, cases, results, scoring)
        atomic_json(stage / "derived/evaluation.json", _portable(evaluation, mapping))
    allowed = ("figures",) if charts_only else ("figures", "analysis")
    for folder in allowed:
        directory = source / folder
        if not directory.is_dir():
            continue
        for item in directory.rglob("*"):
            if (item.is_file() and (item.suffix.lower() in MEDIA or
                    folder == "analysis" and item.suffix.lower() == ".h5") and ".previews" not in item.parts):
                ref = f"derived/{folder}/" + item.relative_to(directory).as_posix()
                archive._safe_name(ref)
                if item.suffix.lower() == ".json":
                    atomic_json(stage / ref, _portable(package_json(item), mapping))
                else:
                    _put(item, stage, ref)
    if not charts_only:
        atomic_json(stage / "diagnostics/stages.json", {
            "source_status": manifest.get("status"), "pending_cases": len(cases) - len(rows),
            "outcomes": [{"case_id": row["case_id"], "status": row["status"]} for row in rows]})
    return completeness, manifest


def _write_zip(stage, destination):
    from .project_repository import _publish_directory

    if destination.exists():
        raise FileExistsError("Result export destination already exists")
    archive._check_ancestors(destination.parent)
    with tempfile.TemporaryDirectory(prefix="z-", dir=destination.parent) as temporary:
        candidate = Path(temporary) / "result.zip"
        with zipfile.ZipFile(candidate, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=3) as zipped:
            for path in sorted(stage.rglob("*")):
                if path.is_file():
                    info = zipfile.ZipInfo(path.relative_to(stage).as_posix())
                    info.compress_type = zipfile.ZIP_DEFLATED
                    info.file_size = path.stat().st_size
                    info.external_attr = 0o100600 << 16
                    with path.open("rb") as source, zipped.open(info, "w", force_zip64=info.file_size >= 2**31) as target:
                        shutil.copyfileobj(source, target, length=1024 * 1024)
        _publish_directory(candidate, destination)


def export_result(source, destination, *, completeness="complete", charts_only=False):
    """Create a new ZIP or directory. In-place export is forbidden."""
    from .project_repository import _publish_directory
    from .workspace_access import require_writer

    source, destination = Path(source).absolute(), Path(destination).absolute()
    if completeness not in COMPLETENESS:
        raise ValueError("Unsupported result completeness")
    if destination.resolve().is_relative_to(source.resolve()) or destination.exists():
        raise ValueError("Result export requires a new independent destination")
    require_writer(destination)
    archive._check_ancestors(destination.parent)
    with tempfile.TemporaryDirectory(prefix="r-", dir=destination.parent) as temporary:
        stage = Path(temporary)
        if is_package(source):
            with validated_result(source, destination.parent) as (verified, head):
                if verified is None or head["status"] != "ready":
                    raise ResultPackageError(head)
                if charts_only or (completeness != "complete" and completeness != head["completeness"]):
                    raise ValueError("Create a working result copy before changing the package's completeness")
                shutil.copytree(archive.repo._extended(verified), archive.repo._extended(stage), dirs_exist_ok=True)
        else:
            completeness, origin = _create_payload(source, stage, completeness, charts_only)
            files = {path.relative_to(stage).as_posix(): {"size": path.stat().st_size, "sha256": file_hash(path)}
                     for path in sorted(stage.rglob("*")) if path.is_file()}
            if not files:
                raise ValueError("Result export contains no published objects")
            atomic_json(stage / "manifest.json", {"format": FORMAT, "schema_version": VERSION,
                        "completeness": completeness, "run_id": origin.get("run_id"),
                        "plan_id": origin.get("plan_id"), "origins": [{"source": source.name,
                        "generation": origin.get("snapshot", {}).get("generation")}], "files": files})
        with validated_result(stage, destination.parent) as (verified, trial):
            if verified is None:
                raise ResultPackageError(trial)
        if destination.name.lower().endswith(".ptresult.zip"):
            _write_zip(stage, destination)
        else:
            _publish_directory(stage, destination)
    return inspect_result(destination, staging_parent=destination.parent)

