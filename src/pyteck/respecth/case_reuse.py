"""Resolve explicitly permitted tolerance changes against sealed results."""
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path

from .backend_identity import NUMERICAL_OPTIONS, backend_fingerprint, cache_key, engine_identity
from .models import case_from_dict, digest, file_hash, result_from_dict
from .recovery import accepts_exact_result


def cache_directories(config):
    output = Path(config.output)
    originals = (output, *(Path(path) for path in config.reuse_results))
    directories = list(originals)
    for directory in originals:
        for name in ("saved-batches", "rerun-backups", "recovery-backups"):
            directories.extend(p.parent for p in sorted((directory / name).glob("*/manifest.json")))
    return dict.fromkeys(directory.resolve() for directory in directories)


def _source_case(record, manifest):
    if "_snapshot_mechanism" in record:
        record = dict(record)
        record["mechanism"] = manifest["snapshot_mechanisms"][record.pop("_snapshot_mechanism")]
    return case_from_dict(record)


def _model_intact(mechanism):
    provenance = mechanism.provenance
    try:
        resolved = Path(mechanism.path).read_text(encoding="utf-8")
        if mechanism.sha256 != digest({"inputs": provenance["inputs"], "resolved": resolved,
                "phase": mechanism.phase, "cantera": provenance["cantera"], "map": mechanism.species_map}):
            return False
        native = provenance.get("backend_inputs", {}).get("chemkin", {})
        return all(file_hash(item["path"]) == item["sha256"]
                   for key, item in native.items() if key in {"chem", "therm", "tran"})
    except (KeyError, OSError, ValueError):
        return False


def _verified_xml_hashes(directory, records):
    verified = {}
    for item in records:
        frozen = directory / "inputs" / f"{item['id']}.xml"
        path = frozen if frozen.is_file() else Path(item["path"])
        try:
            if file_hash(path) == item["sha256"]:
                verified[item["id"]] = item["sha256"]
        except OSError:
            continue
    return verified


def tolerance_changes(requested, source):
    return {key: {"requested": requested.config.get(key), "effective": source.config.get(key)}
            for key in sorted(NUMERICAL_OPTIONS)
            if requested.config.get(key) != source.config.get(key)}


def relaxed_candidates(cases, config):
    """Return requested case ID -> (actual case, actual result, source directory)."""
    requested = [case for case in cases if getattr(case, "config", {}).get("_cache_backend") and not case.issues
                 and case.config.get("cache_reuse", "relaxed") == "relaxed"]
    if not requested:
        return {}
    current = backend_fingerprint(config.solver if config.solver.get("_backend_runtime")
        else requested[0].config)
    source_index = {}
    exact_ids = set()
    for directory in cache_directories(config):
        try:
            manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
            if manifest.get("status") == "running" or "saved_comparison" in manifest:
                continue
            source_cases = {record["id"]: _source_case(record, manifest) for record in manifest["cases"]}
            results = {item["case_id"]: result_from_dict(item) for item in manifest["results"]}
            xml_hashes = _verified_xml_hashes(directory, manifest["experiments"])
        except (OSError, ValueError, TypeError, KeyError):
            continue
        verified, models = {}, {}
        for identity, result in results.items():
            source = source_cases.get(identity)
            if not source or source.issues or source.config.get("_cache_backend") != current:
                continue
            if source.config.get("_cache_xml") != xml_hashes.get(source.experiment_id):
                continue
            model_key = (source.mechanism.path, source.mechanism.sha256)
            if model_key not in models:
                models[model_key] = _model_intact(source.mechanism)
            if models[model_key] and accepts_exact_result(source, result):
                verified[identity] = (source, result)
                exact_ids.add(identity)
        source_keys = _relaxed_keys({identity: pair[0] for identity, pair in verified.items()})
        for identity, key in source_keys.items():
            source_index.setdefault(key, []).append((*verified[identity], str(directory)))

    if not source_index:
        return {}
    keys = _relaxed_keys({case.id: case for case in requested})
    matches = {}
    for case in requested:
        if case.id in exact_ids:
            continue
        for source, result, origin in source_index.get(keys.get(case.id), ()):
            if case.id == source.id or not tolerance_changes(case, source):
                continue
            if case.config["_cache_backend"] != current:
                continue
            # A downstream history can only be reused together with the exact
            # predecessor state that originally initialized it.
            predecessor = matches.get(case.predecessor)
            expected = predecessor[0].id if predecessor else case.predecessor
            if expected != source.predecessor:
                continue
            matches[case.id] = (source, result, origin)
            break
    return matches


def _relaxed_keys(cases):
    """Only build a continuation key once its predecessor key is available."""
    keys = {}
    pending = list(cases.values())
    while pending:
        ready = [case for case in pending if not case.predecessor or case.predecessor in keys]
        if not ready:
            break
        for case in ready:
            keys[case.id] = cache_key(case, case.config["_cache_xml"], case.config["_cache_engine"],
                                      relaxed=True, predecessor=keys.get(case.predecessor))
        pending = [case for case in pending if case.id not in keys]
    return keys


def reused_result(requested, source, result, origin):
    return replace(result, metadata={**result.metadata, "reused_from": origin,
        "cache_reuse": {"mode": "relaxed", "requested_case_id": requested.id,
                        "effective_case_id": source.id, "numerical_options": tolerance_changes(requested, source)}})


def reuse_successful_cases(cases, config, reusable, *, force=False, matches=None):
    """Preserve original case IDs, settings, receipt and history for each hit."""
    if force:
        return cases
    matches = relaxed_candidates(cases, config) if matches is None else matches
    if not matches:
        return cases
    output = []
    for case in cases:
        predecessor = matches.get(case.predecessor)
        match = matches.get(case.id)
        if match:
            source, result, origin = match
            reusable[source.id] = (reused_result(case, source, result, origin), origin)
            output.append(replace(case, id=source.id, config=deepcopy(source.config),
                mechanism=replace(source.mechanism, id=case.mechanism.id), predecessor=source.predecessor))
        elif predecessor:
            # This solve now depends on a different exact outlet. Give it a
            # distinct identity instead of publishing it under the requested ID.
            output.append(replace(case, id=digest({"base": case.id, "predecessor": predecessor[0].id}),
                                  predecessor=predecessor[0].id))
        else:
            output.append(case)
    return output
