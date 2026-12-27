"""Read-only result checks and recovery from independently committed cases."""
from pathlib import Path
from datetime import datetime, timezone
from dataclasses import asdict, replace
import json
import math
import os
import shutil

import h5py

from .atomic_io import atomic_json
from .backend_identity import backend_fingerprint, cache_key, observed_backend, runtime_versions
from .compact_storage import inspect_history, LEVELS
from .models import digest, file_hash


def _verification(validation):
    if not validation or validation.get("method") == "solver_completion":
        return "not_run"
    if validation.get("requested") is False:
        return "not_run"
    passed = validation.get("passed")
    if passed is False:
        return "failed"
    if passed is True:
        return "passed" if validation.get("method") or validation.get("requested") else "legacy_pass_recorded"
    return "unknown"


def numerical_verification(result, history_validation=None):
    metadata = result.get("metadata", {})
    records = [result.get("validation"), history_validation,
               metadata.get("previous_numerical_validation")]
    states = {_verification(record) for record in records}
    if metadata.get("solver", {}).get("verification_passed") is False or "failed" in states:
        return "failed"
    if "passed" in states:
        return "passed"
    if "unknown" in states:
        return "unknown"
    return "legacy_pass_recorded" if "legacy_pass_recorded" in states else "not_run"


def _prediction_digest(result, targets):
    return digest({"case_id": result["case_id"], "predictions": result["predictions"],
                   "validation": result.get("validation", {}), "targets": targets})


def _check_targets(result, targets):
    values = result.get("predictions", {})
    if not values or set(values) != set(targets) or not all(
            isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
            for value in values.values()):
        raise ValueError("Stored predictions do not cover the required finite targets")


def result_quality(result, case=None):
    """Report solve completion, retained-history integrity and independent checks."""
    metadata = result.get("metadata", {})
    receipt = metadata.get("history_receipt")
    fingerprint = metadata.get("cache_identity")
    path = result.get("history_path")
    verification = numerical_verification(result)
    completed = result.get("status") == "success" or (
        result.get("status") == "unverified" and bool(result.get("predictions")))
    level = metadata.get("storage_mode", "absent" if not path else "unknown")
    actual_backend = observed_backend(metadata)
    try:
        if completed and result.get("validation", {}).get("method") == "solver_completion":
            if result["validation"].get("passed") is not True:
                raise ValueError("Stored solver-completion record did not pass")
        embedded = {}
        if path:
            with h5py.File(path, "r") as stream:
                stored_validation = json.loads(stream.attrs.get("validation", "{}"))
                verification = numerical_verification(result, stored_validation)
                actual_level, axes, embedded = inspect_history(stream, result["case_id"])
                if level not in {actual_level, "unknown"}:
                    raise ValueError("Declared and retained history levels differ")
                level = actual_level
                if completed and (receipt or embedded) and not stored_validation:
                    raise ValueError("Missing stored validation metadata")
                if completed and stored_validation and stored_validation != result.get("validation", {}):
                    if metadata.get("previous_numerical_validation") != stored_validation:
                        raise ValueError("Result and history validation metadata differ")
                if embedded:
                    config = embedded["config"]
                    if (config.get("_cache_backend") and level == "endpoints"
                            and result.get("status") == "success" and not (receipt and fingerprint)):
                        raise ValueError("Committed endpoints lack a history receipt or cache fingerprint")
                    if actual_backend and actual_backend["backend"] != config.get("backend", "cantera"):
                        raise ValueError("Stored history backend differs from result")
                    if config.get("backend") == "chemkin" and actual_backend:
                        if any(str(stream.attrs.get(key)) != value for key, value in actual_backend["versions"].items()):
                            raise ValueError("Native history version differs from result")
                    if fingerprint and config.get("_cache_backend") != fingerprint.get("backend"):
                        raise ValueError("Stored history backend fingerprint differs")
                    if fingerprint and (config.get("backend") == "chemkin"
                            and stream.attrs.get("adapter_version") != fingerprint.get("adapter_version")):
                        raise ValueError("Native history adapter version differs from result")
                targets = [item["key"] for item in embedded.get("targets", [])]
            endpoint = metadata.get("solver", {}).get("endpoint")
            if endpoint is not None and ("time" not in axes or not math.isclose(
                    axes["time"][1], endpoint, rel_tol=1e-8, abs_tol=1e-12)):
                raise ValueError("History does not reach the recorded solver endpoint")
            if receipt and (receipt["sha256"] != file_hash(path) or receipt["axes"] != axes):
                raise ValueError("Stored history differs from committed content")
        else:
            if level != "absent" or not receipt or receipt.get("sha256") is not None:
                raise ValueError("Required history is missing and no prediction-only receipt exists")
            targets = receipt["targets"]
        if case is not None:
            visible = {target["key"] for target in case.targets}
            if targets and not visible.issubset(targets):
                raise ValueError("Required result targets differ from the stored case")
            targets = targets or sorted(visible)
        if completed and (targets or "predictions" in result):
            _check_targets(result, targets or list(result.get("predictions", {})))
        if receipt:
            if (receipt["schema"] != 1 or receipt["level"] != level
                    or receipt["prediction_digest"] != _prediction_digest(result, sorted(set(targets)))):
                raise ValueError("History receipt does not match the result or required targets")
        if fingerprint:
            if fingerprint.get("schema") != 2 or fingerprint.get("case_id") != result["case_id"]:
                raise ValueError("Stored cache fingerprint does not belong to this case")
            if not actual_backend or fingerprint["backend"]["versions"] != actual_backend["versions"]:
                raise ValueError("Actual solver version differs from the cache fingerprint")
            if fingerprint["backend"]["backend"] != actual_backend["backend"]:
                raise ValueError("Actual solver backend differs from the cache fingerprint")
            if case is not None and (not embedded or set(targets) == {target["key"] for target in case.targets}):
                if (case.id != result["case_id"]
                        or cache_key(case, case.config["_cache_xml"], case.config["_cache_engine"],
                                     predecessor=case.predecessor) != fingerprint.get("exact")):
                    raise ValueError("Stored cache fingerprint differs from the result's scientific inputs")
        return {"solve_completed": completed, "history_level": level,
                "history_integrity": "complete" if receipt else "legacy_complete",
                "numerical_verification": verification, "history_reason": ""}
    except (OSError, KeyError, ValueError, TypeError, IndexError, AttributeError) as error:
        return {"solve_completed": completed, "history_level": level, "history_integrity": "invalid",
                "numerical_verification": verification, "history_reason": str(error)}


def _complete_history(result):
    return result_quality(result)["history_integrity"] in {"complete", "legacy_complete"}


def completed_result(result):
    """Project an explicitly disabled old check without rewriting its record."""
    validation = result.get("validation", {})
    if (result.get("status") == "unverified"
            and result.get("reason") == "Numerical validation disabled or not passed"
            and validation.get("requested") is False):
        quality = result_quality(result)
        if (quality["numerical_verification"] == "not_run"
                and quality["history_integrity"] in {"complete", "legacy_complete"}):
            return {**result, "status": "success", "reason": "",
                    "validation": {"requested": False, "passed": True, "method": "solver_completion"},
                    "metadata": {**result.get("metadata", {}), "previous_numerical_validation": validation}}
    return result


def verified_history(result):
    """Compatibility predicate for usable trajectories, independent of re-solving."""
    quality = result_quality(result)
    return (result.get("status") == "success" and quality["history_level"] in LEVELS - {"absent"}
            and quality["history_integrity"] in {"complete", "legacy_complete"}
            and quality["numerical_verification"] not in {"failed", "unknown"})


def seal_result(result, case, *, absent=False):
    """Bind newly produced output before publication. The HDF5 is read-only here."""
    if result.status != "success":
        return result
    record = asdict(result)
    targets = sorted({target["key"] for target in case.targets})
    _check_targets(record, targets)
    path = result.history_path
    if absent:
        if path:
            raise ValueError("A prediction-only result cannot reference a retained history")
        level, axes, checksum = "absent", {}, None
    else:
        with h5py.File(path, "r") as stream:
            level, axes, _ = inspect_history(stream, result.case_id)
        checksum = file_hash(path)
    metadata = {**result.metadata, "storage_mode": level, "history_receipt": {
        "schema": 1, "sha256": checksum, "level": level, "axes": axes, "targets": targets,
        "prediction_digest": _prediction_digest(record, targets)}}
    fingerprint = case.config.get("_cache_backend")
    if fingerprint:
        if fingerprint != backend_fingerprint(case.config):
            raise ValueError("Solver adapter differs from the frozen cache identity")
        if case.config.get("_cache_software") != runtime_versions():
            raise ValueError("Python numerical runtime differs from the frozen cache identity")
        actual = observed_backend(metadata)
        if (not actual or actual["versions"] != fingerprint["versions"]
                or actual["backend"] != fingerprint["backend"]):
            raise ValueError("Actual backend version is missing or differs from the frozen solver")
        metadata["cache_identity"] = {"schema": 2, "case_id": case.id, "backend": fingerprint,
            "adapter_version": metadata.get("adapter_version"),
            "exact": cache_key(case, case.config["_cache_xml"], case.config["_cache_engine"],
                               predecessor=case.predecessor)}
    sealed = replace(result, metadata=metadata)
    if result_quality(asdict(sealed), case)["history_integrity"] != "complete":
        raise ValueError("New result could not be sealed")
    return sealed


def accepts_exact_result(case, result):
    """Require a matching seal for v2 successes on both preview and dispatch."""
    record = asdict(result)
    if not verified_history(record):
        return False
    if not case.config.get("_cache_backend"):
        return result.case_id == case.id
    evidence = result.metadata.get("cache_identity", {})
    return (result.case_id == case.id and bool(result.metadata.get("history_receipt"))
            and evidence.get("schema") == 2 and evidence.get("case_id") == case.id
            and evidence.get("backend") == case.config["_cache_backend"]
            and evidence.get("exact") == cache_key(case, case.config["_cache_xml"], case.config["_cache_engine"],
                                                  predecessor=case.predecessor))



def recover_interrupted_run(output):
    from .runner import project_root, _publish_progress
    from .models import result_from_dict
    output=Path(output).resolve()
    if not output.is_relative_to(project_root()):
        raise ValueError('Recovery output must be inside the project')
    if (output/'run.lock').exists():
        raise ValueError('Run owner lock exists; recovery must wait until the owner has stopped')
    manifest=json.loads((output/'manifest.json').read_text(encoding='utf-8'))
    if manifest['status'] != 'running':
        return manifest
    destination=output/'recovery-backups'/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')
    destination.mkdir(parents=True)
    shutil.copy2(output/'manifest.json', destination/'manifest.json')
    records = reconcile_results(output, manifest)
    recovered = []
    for case in manifest['cases']:
        value=records.get(case['id'])
        if value and value['status']=='success' and not verified_history(value):
            value={**value, 'status':'unverified', 'reason':'Recovery found missing or inconsistent committed history'}
        if value is None:
            value={'case_id':case['id'],'status':'cancelled','predictions':{},
                   'reason':'Interrupted batch: no committed result; resume to compute this case',
                   'history_path':'','validation':{},'metadata':{}}
        recovered.append(value)
    manifest.update(results=recovered,status='cancelled',active_cases=[],pending_cases=0,
                    finished_utc=datetime.now(timezone.utc).isoformat(),
                    recovery={'original_manifest':str(destination/'manifest.json'),
                              'source':'Committed per-case JSON and HDF5; uncommitted cases cancelled'})
    atomic_json(output/'manifest.json', manifest)
    _publish_progress(output,manifest,{r['case_id']:result_from_dict(r) for r in recovered},{},0)
    return manifest

def _read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def _digest(path):
    from .models import file_hash
    return file_hash(path)


class DispatchJournal:
    """L2-owned intent, acknowledgement and commit records for slot work."""

    def __init__(self, output):
        self.output = Path(output).resolve()

    def attempt(self, run_id, attempt_id):
        from hashlib import sha256
        digest = sha256((run_id + '\0' + attempt_id).encode('utf-8')).hexdigest()[:24]
        return self.output / '.attempts' / digest

    def begin(self, run_id, attempt_id):
        directory = self.attempt(run_id, attempt_id)
        directory.mkdir(parents=True, exist_ok=False)
        atomic_json(directory / 'attempt.json', {'run_id': run_id, 'attempt_id': attempt_id})

    def task(self, identity):
        if not identity.task_id.isascii() or not identity.task_id.isalnum():
            raise ValueError('Invalid dispatch task identity')
        return self.attempt(identity.run_id, identity.attempt_id) / identity.task_id

    def intent(self, identity, case_id):
        from dataclasses import asdict
        import time
        directory = self.task(identity)
        directory.mkdir(parents=True, exist_ok=False)
        atomic_json(directory / 'intent.json', {
            'identity': asdict(identity), 'case_id': case_id, 'created_ns': time.time_ns()})
        work = directory / 'work'
        work.mkdir()
        return work

    def event(self, identity, event):
        from dataclasses import asdict
        if event not in {'received', 'started'}:
            raise ValueError('Invalid worker event')
        directory = self.task(identity)
        if event == 'started' and not (directory / 'received.json').is_file():
            raise ValueError('Worker start without receipt of its request')
        atomic_json(directory / (event + '.json'),
                    dict(identity=asdict(identity), utc=datetime.now(timezone.utc).isoformat()))

    def control(self, run_id, attempt_id, command, identity, case_id):
        from dataclasses import asdict
        directory = self.task(identity) if identity else self.attempt(run_id, attempt_id)
        atomic_json(directory / (command + '.json'),
                    dict(run_id=run_id, attempt_id=attempt_id, case_id=case_id,
                         identity=asdict(identity) if identity else None,
                         utc=datetime.now(timezone.utc).isoformat()))

    def commit(self, identity, result):
        from dataclasses import asdict, replace
        import math
        from .atomic_io import replace_file
        directory = self.task(identity)
        intent = _read_json(directory / 'intent.json')
        if result.case_id != intent['case_id'] or asdict(identity) != intent['identity']:
            raise ValueError('Result does not match its dispatch intent')
        if (Path(result.case_id).name != result.case_id
                or result.case_id in ('', '.', '..') or ':' in result.case_id):
            raise ValueError('Invalid case artifact name')
        code = result.metadata.get('reason_code')
        supervisor = {'user_skipped', 'user_cancelled', 'memory_stop', 'task_timeout',
                      'binding_or_startup_failure', 'shutdown'}
        if code not in supervisor:
            for name in ('received', 'started'):
                if _read_json(directory / (name + '.json'))['identity'] != intent['identity']:
                    raise ValueError('Worker acknowledgement does not match dispatch intent')
        source = Path(result.history_path) if result.history_path else None
        if source is not None and (
                source.is_symlink() or not source.resolve().is_relative_to(directory / 'work')
                or (result.status != 'success' and not _complete_history(asdict(result)))):
            raise ValueError('Slot history is incomplete or outside its staging directory')
        if (result.status == 'success' and
                (source is None or not result.predictions
                 or not all(math.isfinite(v) for v in result.predictions.values())
                 or not verified_history(asdict(result)))):
            raise ValueError('Successful result has missing or invalid predictions or history')
        cache = self.output / 'cache'
        cache.mkdir(exist_ok=True)
        history_digest = None
        if source is not None:
            with source.open('r+b') as stream:
                os.fsync(stream.fileno())
            history_digest = _digest(source)
            histories = cache / 'history'
            histories.mkdir(exist_ok=True)
            target = histories / f'{identity.task_id}.h5'
            replace_file(source, target)
            if _digest(target) != history_digest:
                raise ValueError('Published history digest differs from staging')
            result = replace(result, history_path=str(target))
        case_json = directory / 'case.json'
        atomic_json(case_json, asdict(result))
        record = _read_json(case_json)
        if record['case_id'] != intent['case_id'] or record['status'] != result.status:
            raise ValueError('Case JSON failed reopen verification')
        atomic_json(directory / 'receipt.json', {
            **intent, 'case_sha256': _digest(case_json), 'history_sha256': history_digest,
            'result': record, 'committed_utc': datetime.now(timezone.utc).isoformat()})
        # Existing readers use the per-case cache as a projection. Keep the
        # previous projection visible until this generation has a receipt.
        atomic_json(cache / f'{result.case_id}.json', record)
        return result

    def attempts(self):
        for path in (self.output / '.attempts').glob('*/*/intent.json'):
            intent = _read_json(path)
            yield intent, path.parent

    def receipt(self, intent, directory):
        try:
            receipt = _read_json(directory / 'receipt.json')
            if any(receipt[key] != value for key, value in intent.items()):
                return None
            result = receipt['result']
            if result['case_id'] != intent['case_id']:
                return None
            case_file = directory / 'case.json'
            if (_digest(case_file) != receipt['case_sha256'] or _read_json(case_file) != result):
                return None
            if result['history_path']:
                sealed = result.get('metadata', {}).get('history_receipt')
                checksum = sealed.get('sha256') if sealed else _digest(Path(result['history_path']))
                if checksum != receipt['history_sha256']:
                    return None
            if result['status'] == 'success':
                if not verified_history(result):
                    return None
            elif result['history_path'] and not _complete_history(result):
                return None
            return result
        except (OSError, ValueError, TypeError, KeyError):
            return None


def indeterminate_result(case_id, intent, details=None):
    from .models import CaseResult
    return CaseResult(case_id, 'indeterminate',
                      reason='Dispatch has no verifiable commit receipt; explicit retry required.',
                      metadata={**(details or {}), 'reason_code': 'indeterminate',
                                'dispatch': intent['identity']})


def latest_dispatch_results(output, case_ids=None):
    """Read the newest dispatch per case and validate its committed artifacts."""
    from .models import result_from_dict
    journal = DispatchJournal(output)
    latest = {}
    for intent, directory in journal.attempts():
        case_id = intent['case_id']
        if case_ids is not None and case_id not in case_ids:
            continue
        if case_id not in latest or intent['created_ns'] > latest[case_id][0]['created_ns']:
            latest[case_id] = (intent, directory)
    results = {}
    for case_id, (intent, directory) in latest.items():
        record = journal.receipt(intent, directory)
        results[case_id] = result_from_dict(record) if record else indeterminate_result(case_id, intent)
    return results


def unresolved_cases(output):
    return {case_id: result for case_id, result in latest_dispatch_results(output).items()
            if result.status == 'indeterminate'}


def reconcile_results(output, manifest):
    """Legacy batches use case files. Controlled dispatches require a receipt."""
    journal = DispatchJournal(output)
    records = {r['case_id']: r for r in manifest.get('results', [])}
    if manifest.get('execution', {}).get('dispatch_protocol') == 1:
        from dataclasses import asdict
        for intent, directory in journal.attempts():
            identity = intent['identity']
            if (identity['run_id'], identity['attempt_id']) != (manifest['run_id'], manifest['attempt_id']):
                continue
            case_id = intent['case_id']
            records[case_id] = (journal.receipt(intent, directory)
                                or asdict(indeterminate_result(case_id, intent)))
        return records
    for case in manifest['cases']:
        cache = Path(output) / 'cache' / f"{case['id']}.json"
        try:
            result = _read_json(cache)
            if result['case_id'] == case['id']:
                records[case['id']] = result
        except (OSError, ValueError, KeyError):
            pass
    return records
