"""Validated v1 project and simulation packages with isolated extraction."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import shutil
import stat
import tempfile
import unicodedata
import uuid
import zipfile

from . import project_repository as repo
from . import project_v3 as v3
from .workspace_access import require_writer
from .workspace_identity import _windows_reserved_name
from .workspace_protocol import decode, encode

_MODES = {"inputs_and_simulations_only", "with_selected_batches", "with_all_saved_batches"}
_EXECUTABLE = {".exe", ".dll", ".com", ".bat", ".cmd", ".ps1", ".msi", ".scr", ".vbs", ".js",
               ".jse", ".wsf", ".lnk", ".url", ".py", ".pyd", ".sh", ".so", ".dylib", ".app"}
_MAX_ITEMS = 20000
_MAX_MEMBER = 8 * 1024 ** 3
_MAX_TOTAL = 64 * 1024 ** 3
_MAX_MANIFEST = 16 * 1024 ** 2


def _safe_name(name):
    parts = name.split("/")
    if any(not part or part in {".", ".."} or part.endswith((" ", "."))
           or _windows_reserved_name(part) or any(ord(c) < 32 or c in '<>:"\\|?*' for c in part)
           for part in parts):
        raise ValueError("Unsafe archive path")
    if any(Path(part).suffix.casefold() in _EXECUTABLE for part in parts):
        raise ValueError("Executable archive member is forbidden")
    return unicodedata.normalize("NFC", name).casefold()


def _regular(path, *, directory=False):
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if (not expected(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400
            or (not directory and info.st_nlink != 1)):
        raise ValueError("Archive resource contains a link or a special file")
    return info


def _check_ancestors(path):
    for item in (path.absolute(), *path.absolute().parents):
        _regular(item, directory=True)


def _validate_entries(archive, parent):
    members = {}
    canonical = {}
    total = 0
    entries = archive.infolist()
    if len(entries) > _MAX_ITEMS:
        raise ValueError("Archive has too many members")
    for info in entries:
        if info.orig_filename != info.filename:
            raise ValueError("Unsafe archive path")
        name = info.filename
        key = _safe_name(name)
        if (info.is_dir() or stat.S_IFMT(info.external_attr >> 16) not in {0, stat.S_IFREG}
                or info.external_attr & 0x410 or info.flag_bits & 1):
            raise ValueError("Archive contains a link, reparse point or unsupported member type")
        if key in canonical or info.file_size > _MAX_MEMBER:
            raise ValueError("Archive has a duplicate name or oversized member")
        canonical[key] = name
        members[name] = info
        total += info.file_size
    prefixes = {}
    for key, name in canonical.items():
        parts = name.split("/")
        for i in range(1, len(parts)):
            prefix = "/".join(parts[:i])
            canonical_prefix = _safe_name(prefix)
            if canonical_prefix in canonical or prefixes.setdefault(canonical_prefix, prefix) != prefix:
                raise ValueError("Archive contains paths with conflicting case or types")
    if total > _MAX_TOTAL or shutil.disk_usage(parent).free < total + 1024 * 1024:
        raise ValueError("Archive expansion exceeds the limit or available space")
    return members


@contextmanager
def validated_archive(package, staging_parent):
    """Validate all members before opening any payload for extraction."""
    package, parent = Path(package), Path(staging_parent)
    _regular(package)
    _regular(parent, directory=True)
    _check_ancestors(parent)
    _check_ancestors(package.parent)
    try:
        with zipfile.ZipFile(package) as archive:
            members = _validate_entries(archive, parent)
            manifest_info = members.pop("manifest.json", None)
            if manifest_info is None or manifest_info.file_size > _MAX_MANIFEST:
                raise ValueError("Archive manifest is missing or too large")
            manifest = decode(archive.read(manifest_info))
            if (not isinstance(manifest, dict) or type(manifest.get("schema_version")) is not int
                    or manifest["schema_version"] != 1 or manifest.get("format") not in {"ptproj", "ptsim"}
                    or not isinstance(manifest.get("files"), dict)
                    or set(manifest["files"]) != set(members)):
                raise ValueError("Archive manifest does not declare the exact member set")
            with tempfile.TemporaryDirectory(prefix=".unpack-", dir=parent) as temporary:
                stage = Path(temporary)
                for name, info in members.items():
                    record = manifest["files"][name]
                    if (not isinstance(record, dict) or type(record.get("size")) is not int
                            or record["size"] != info.file_size):
                        raise ValueError("Archive member size differs from its declaration")
                    path = stage.joinpath(*name.split("/"))
                    path.parent.mkdir(parents=True, exist_ok=True)
                    digest = hashlib.sha256()
                    total = 0
                    with archive.open(info) as source, repo._extended(path).open("xb") as target:
                        while chunk := source.read(1024 * 1024):
                            total += len(chunk)
                            if total > info.file_size:
                                raise ValueError("Archive expands beyond the declared size")
                            target.write(chunk)
                            digest.update(chunk)
                        target.flush()
                        os.fsync(target.fileno())
                    if total != record["size"] or digest.hexdigest() != record.get("sha256"):
                        raise ValueError("Archive member SHA-256 or size mismatch")
                yield stage, manifest
    except (zipfile.BadZipFile, NotImplementedError) as error:
        raise ValueError("Invalid or unsupported ZIP archive") from error


def _cancelled(cancel):
    if cancel is not None and cancel():
        raise InterruptedError("Archive operation cancelled")


def _attachment_plan(revision, mode, selected):
    if mode not in _MODES:
        raise ValueError("Unsupported project archive mode")
    available = repo._attachment_ids(revision)
    if mode == "inputs_and_simulations_only":
        return set()
    if mode == "with_all_saved_batches":
        return available
    chosen = {repo._attachment_path(item) for item in selected}
    runs = {item for item in available if item.startswith("runs/")}
    if not chosen <= runs:
        raise ValueError("Unknown saved batch")
    aliases = {}
    for item in runs:
        path = revision / item / "manifest.json"
        data = repo._read_metadata(path) if path.is_file() else {}
        aliases[item] = {item, "@revision/" + item} | {value for key in ("run_id", "result_id", "generation")
                        if isinstance(value := data.get(key), str) and value}
        aliases[item].update((data.get("snapshot", {}).get("generation"),))
        aliases[item].discard(None)

    def identities(value):
        if isinstance(value, str):
            yield from (item for item, values in aliases.items()
                        if any(value == ref or value.startswith(ref + "/") for ref in values))
        elif isinstance(value, dict):
            for key, item in value.items():
                if key not in repo._BINDINGS:
                    yield from identities(item)
        elif isinstance(value, list):
            for item in value:
                yield from identities(item)

    for item in available - runs:
        related = {run for path in repo._metadata_files(revision / item)
                   for run in identities(repo._read_metadata(path))}
        if related and related <= chosen:
            chosen.add(item)
    return chosen


def preview_project(project, *, mode="inputs_and_simulations_only", selected=()):
    with repo.pin_revision(project, with_metadata=True) as (revision, meta):
        keep = _attachment_plan(revision, mode, selected)
        available = repo._attachment_ids(revision)
        files = {name: item[0] for name, item in repo._inventory(revision).items()
                 if not any(name.startswith(ref + "/") for ref in available - keep)}
        return {"project_id": meta["project_id"], "revision": repo._logical_revision(meta),
                "mode": mode, "attachments": sorted(keep), "file_count": len(files),
                "estimated_bytes": sum(files.values())}


def _prepare_project(source, staging, meta, *, project_id, name, mode, selected, cancel):
    keep = _attachment_plan(source, mode, selected)
    _cancelled(cancel)
    excluded = repo._attachment_ids(source) - keep
    for path in source.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(source).as_posix()
        if relative == "revision.json" or any(relative.startswith(ref + "/")
                                              for ref in excluded):
            continue
        _cancelled(cancel)
        target = staging / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        repo._copy_file(path, target)
    draft = staging / "draft.yaml"
    if (staging / v3.STATE_FILE).is_file():
        state = repo._read_metadata(staging / v3.STATE_FILE)
    else:
        config = repo._read_metadata(draft) if draft.is_file() else {}
        state = v3.legacy_state(config, sorted(keep), meta["project_id"])
        captured, missing = v3.capture(staging, state, v3.config_files(config), portable_ref=True)
        state["simulations"][0].update(required_inputs=sorted(set(captured.values())), missing_inputs=missing)
    state["attachments"] = sorted(keep)
    repo.atomic_json(staging / v3.STATE_FILE, state)
    repo._prune_dependencies(staging)
    inventory = repo._inventory(staging)
    external = repo._external_references(staging)
    missing = [item for sim in state["simulations"] for item in v3.missing_references(state, sim)]
    stamp = datetime.now(timezone.utc).isoformat()
    prior = repo.revision_info(source)
    revision = "r000001"
    info = {"schema_version": 3, "project_id": project_id, "revision_id": revision, "created_utc": stamp,
            "components": sorted(p.name for p in staging.iterdir()), "attachments": sorted(keep),
            "attachment_sources": {key: value for key, value in prior.get("attachment_sources", {}).items()
                                   if key in keep},
            "removed_attachment_sources": prior.get("removed_attachment_sources", []),
            "file_sizes": {key: row[0] for key, row in inventory.items()},
            "fingerprint": {key: row[1] for key, row in inventory.items()}, "missing_inputs": missing,
            "ready": not missing, "portable": not (external or missing)}
    repo.atomic_json(staging / "revision.json", info)
    repo._verify_revision(staging, revision, project_id, verify_references=True)
    pointer = {"schema_version": 3, "project_id": project_id, "name": name, "created_utc": stamp,
               "revision": revision, "latest_revision": revision, "logical_revision": revision,
               "revisions": [{"id": revision, "directory": "revisions/" + revision, "created_utc": stamp,
                              "components": info["components"]}], **state}
    return pointer, info


def _project_stage(root, source, meta, *, name, mode, selected, cancel, transaction):
    project_id = uuid.uuid4().hex
    with repo._repository_write(root, new_id=project_id):
        name = repo._safe_name(name)
        repo._check_name(root, name)
        project = repo._projects(root) / project_id
        project.mkdir(parents=True)
        placed = False
        try:
            with tempfile.TemporaryDirectory(prefix=".saving-", dir=project) as temporary:
                staging = Path(temporary)
                pointer, _ = _prepare_project(source, staging, meta, project_id=project_id,
                                              name=name, mode=mode, selected=selected, cancel=cancel)
                _cancelled(cancel)
                target = project / "revisions" / pointer["revision"]
                target.parent.mkdir()
                repo._publish_directory(staging, target)
                repo._queue_pointer(root, project, pointer, transaction, placed=target, new_project=True)
                placed = True
        finally:
            if not placed:
                repo._rmtree(project, ignore_errors=True)
    return project


def save_project_as(root, source, name, *, mode="with_all_saved_batches", selected=(),
                    transaction=None, cancel=None):
    require_writer(root)
    with repo.pin_revision(source, with_metadata=True) as (revision, meta):
        return _project_stage(root, revision, meta, name=name, mode=mode, selected=selected,
                              cancel=cancel, transaction=transaction)


def _zip_tree(stage, destination, kind, data, *, cancel=None):
    destination = Path(destination).absolute()
    if destination.exists():
        raise FileExistsError(destination)
    _regular(destination.parent, directory=True)
    _check_ancestors(destination.parent)
    fd, temporary = tempfile.mkstemp(prefix=".archive-", suffix=".tmp", dir=destination.parent)
    os.close(fd)
    temp = Path(temporary)
    try:
        with zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            rows = {}
            for path in sorted(stage.rglob("*")):
                if path.is_dir():
                    continue
                _cancelled(cancel)
                _regular(path)
                name = path.relative_to(stage).as_posix()
                _safe_name(name)
                size, digest = repo._file_record(path)
                rows[name] = {"size": size, "sha256": digest}
                archive.write(repo._extended(path), name)
            archive.writestr("manifest.json", encode({"format": kind, "schema_version": 1, "files": rows, **data}))
        repo._sync_file(temp)
        with validated_archive(temp, destination.parent):
            _cancelled(cancel)
        with repo._repository_guard(destination.parent):
            if destination.exists():
                raise FileExistsError(destination)
            repo._publish_directory(temp, destination)
    finally:
        temp.unlink(missing_ok=True)
    return destination


def export_project(project, destination, *, mode="inputs_and_simulations_only", selected=(), cancel=None):
    destination = Path(destination).absolute()
    if destination.is_relative_to(Path(project).resolve()):
        raise ValueError("Archive destination must be outside the project")
    with repo.pin_revision(project, with_metadata=True) as (source, meta):
        with tempfile.TemporaryDirectory(prefix=".export-", dir=destination.parent) as temporary:
            root = Path(temporary)
            stage = root / "revisions" / "r000001"
            stage.mkdir(parents=True)
            pointer, info = _prepare_project(source, stage, meta, project_id=meta["project_id"],
                                             name=meta["name"], mode=mode, selected=selected, cancel=cancel)
            repo.atomic_json(root / "project.json", pointer)
            return _zip_tree(root, destination, "ptproj", {"mode": mode, "portable": info["portable"],
                             "missing_inputs": info["missing_inputs"]}, cancel=cancel)


def import_project(root, package, name, *, transaction=None, cancel=None):
    require_writer(root)
    with validated_archive(package, root) as (stage, manifest):
        if manifest["format"] != "ptproj":
            raise ValueError("Expected a project archive")
        meta = repo._read_metadata(stage / "project.json")
        if meta.get("schema_version") != 3:
            raise ValueError("Unsupported archived project version")
        revision = repo._revision_path(stage, meta, None)
        info = repo._verify_revision(revision, revision.name, meta["project_id"], verify_references=True)
        if sorted(manifest["files"]) != sorted(["project.json", f"revisions/{revision.name}/revision.json",
                                                *(f"revisions/{revision.name}/{name}" for name in info["fingerprint"])]):
            raise ValueError("Project archive contains unexpected files")
        return _project_stage(root, revision, meta, name=name, mode="with_all_saved_batches", selected=(),
                              cancel=cancel, transaction=transaction)


def export_simulation(project, simulation_id, destination, *, cancel=None):
    destination = Path(destination).absolute()
    if destination.is_relative_to(Path(project).resolve()):
        raise ValueError("Archive destination must be outside the project")
    with repo.pin_revision(project, with_metadata=True) as (source, meta):
        repo._require_v3(meta)
        state = repo._read_metadata(source / v3.STATE_FILE)
        sim = next(item for item in state["simulations"] if item["simulation_id"] == simulation_id)
        requested = set(v3.required_references(sim))
        relevant = [item for item in state["input_catalog"] if item["input_id"] in requested]
        missing = v3.missing_references(state, sim)
        with tempfile.TemporaryDirectory(prefix=".sim-", dir=destination.parent) as temporary:
            stage = Path(temporary)
            for item in relevant:
                rel = item["portable_ref"]
                (stage / rel).parent.mkdir(parents=True, exist_ok=True)
                repo._copy_file(source / rel, stage / rel)
            definition = v3.definition_only(sim)
            # Legacy draft references are kept with the simulation, when present.
            paths = {path for key in ("draft", "applied") for _, path in v3.config_files(definition.get(key))
                     if path.startswith("@revision/")}
            for ref in sorted(paths):
                original = repo._portable_file(source, ref)
                target = repo._portable_file(stage, ref)
                if not target.exists():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    repo._copy_file(original, target)
            return _zip_tree(stage, destination, "ptsim", {"simulation": definition, "input_catalog": relevant,
                             "portable": not missing, "missing_inputs": missing}, cancel=cancel)


def import_simulation(root, project, package, *, expected_revision, transaction=None):
    require_writer(root)
    with validated_archive(package, root) as (stage, manifest):
        if manifest["format"] != "ptsim":
            raise ValueError("Expected a simulation archive")
        sim = v3.definition_only(manifest["simulation"])
        state = {**v3.state(), "simulations": [sim], "active_simulation_id": sim["simulation_id"],
                 "input_catalog": manifest["input_catalog"]}
        v3.validate(state, stage)
        if v3.missing_references(state, sim) or manifest["portable"] is not True:
            raise ValueError("Simulation package has missing inputs")
        config = sim.get("applied") or sim.get("draft")
        if config:
            config = repo._rewrite_paths(config, [("@revision", str(stage))])
            if not all(Path(path).is_relative_to(stage) and Path(path).is_file()
                       for _, path in v3.config_files(config)):
                raise ValueError("Simulation package has unbound configuration inputs")
            for key in ("draft", "applied"):
                sim[key] = None
        sim.pop("simulation_id")
        sim.pop("revision")
        sim.pop("missing_inputs", None)
        inputs = {}
        for item in manifest["input_catalog"]:
            for kind in item.get("kinds", [item["kind"]]):
                inputs.setdefault(kind, []).append(stage / item["portable_ref"])
        return repo.save_revision(root, project=project, expected_revision=expected_revision,
                                  simulation=sim, config=config, inputs=inputs, transaction=transaction)
