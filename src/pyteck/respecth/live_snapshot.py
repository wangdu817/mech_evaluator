"""Freeze one generation of committed cases without changing the run owner."""
from datetime import datetime, timezone
from pathlib import Path
import hashlib
import json
import os
import shutil
import tempfile
import time

from .atomic_io import atomic_json
from .models import file_hash
from .recovery import completed_result, verified_history
from .runner import project_root


class NoCommittedResults(ValueError):
    """A live batch has nothing to attach yet."""


def _records(source, manifest):
    """Capture commit receipts before copying any potentially large histories."""
    cutoff = time.time_ns()
    try:
        started = int(datetime.fromisoformat(manifest['created_utc']).timestamp() * 1e9)
    except (KeyError, ValueError):
        started = 0  # Legacy manifests used date-only or opaque batch IDs.
    pending = {None, '', 'running', 'queued', 'pending', 'pending_at_snapshot'}
    records = {r['case_id']: r for r in manifest.get('results', []) if r.get('status') not in pending}
    if (manifest.get("execution", {}).get("dispatch_protocol") == 1
            and not manifest["execution"].get("dispatch_projection")
            and manifest.get("status") != "snapshot"):
        from .recovery import reconcile_results
        return reconcile_results(source, manifest)
    if manifest.get('status') != 'running':
        return records
    for case in manifest.get('cases', []):
        identity = case['id']
        cache = source / 'cache' / f'{identity}.json'
        if not cache.resolve().is_relative_to(source / 'cache'):
            raise ValueError('快照工况路径越界')
        try:
            before = cache.stat()
            if not started <= before.st_mtime_ns <= cutoff:
                continue
            candidate = json.loads(cache.read_text(encoding='utf-8'))
            after = cache.stat()
            if (before.st_mtime_ns, before.st_size, before.st_ino) != (after.st_mtime_ns, after.st_size, after.st_ino):
                continue
            if identity not in records and candidate.get('case_id') == identity and candidate.get('status') not in pending:
                records[identity] = candidate
        except (OSError, ValueError):
            continue
    return records


def _retain_history(value, destination):
    """Use an optional hard link as a stable source, then verify independent bytes."""
    original = Path(value['history_path'])
    link = destination.with_suffix('.link')
    try:
        try:
            os.link(original, link)
        except OSError:
            readable = original
        else:
            readable = link
        expected = readable.stat().st_size, file_hash(readable)
        shutil.copyfile(readable, destination)
        if (destination.stat().st_size, file_hash(destination)) != expected or not verified_history(
                {**value, 'history_path': str(destination)}):
            raise ValueError('History changed during snapshot copy; refresh the snapshot')
    finally:
        link.unlink(missing_ok=True)


def create_completed_snapshot(output, *, workspace=None, destination_root=None):
    from .project_repository import _copy_tree, _fingerprint, _publish_directory, _rmtree

    source = Path(output).resolve()
    workspace = Path(workspace).resolve() if workspace is not None else project_root().resolve()
    if not source.is_relative_to(workspace):
        raise ValueError('Snapshot source must be inside the project')
    marker = source / 'manifest.json'
    if not marker.is_file():
        raise ValueError('该目录暂无运行结果，请先运行工况')
    manifest = json.loads(marker.read_text(encoding='utf-8'))
    records = _records(source, manifest)
    if not records:
        raise NoCommittedResults('暂无完整提交的工况结果，请稍后再载入快照')
    created = manifest.get('created_utc', '')
    token = hashlib.sha256(f'{source}\0{created}'.encode()).hexdigest()[:12]
    root = workspace / 'results/live-snapshots' / token
    for parent in source.parents:
        if parent.parent in {workspace / '.cache/sessions', workspace / 'sessions'} and (parent / 'session.json').is_file():
            root = parent / 'snapshots' / token
            break
    if destination_root is not None:
        root = Path(destination_root).resolve() / token
        if not root.is_relative_to(workspace) or root.is_relative_to(source):
            raise ValueError("Snapshot must have a separate workspace destination")
    from .workspace_access import require_writer
    require_writer(root)
    root.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix='.saving-', dir=root))
    try:
        view = staging / 'view'
        view.mkdir()
        if (source / 'inputs').is_dir():
            _copy_tree(source / 'inputs', view / 'inputs')
        results, pending = [], 0
        for case in manifest['cases']:
            identity = case['id']
            value = records.get(identity)
            if value and value.get("status") == "indeterminate":
                pending += 1
                value = {**value, "history_path": ""}
            elif value and value.get("status") not in {"pending", "queued", "running", "pending_at_snapshot"}:
                value = completed_result(value)
                if value.get('status') == 'success' and verified_history(value):
                    relative = 'h/' + hashlib.sha256(identity.encode()).hexdigest()[:24] + '.h5'
                    history = view / relative
                    history.parent.mkdir(exist_ok=True)
                    from .workspace_access import owned_root
                    owner = owned_root()
                    if owner is not None and not Path(value["history_path"]).resolve().is_relative_to(owner):
                        raise ValueError("Saved history is outside the controlled workspace")
                    _retain_history(value, history)
                    value = {**value, 'history_path': relative}
                elif value.get('status') == 'success':
                    value = {**value, 'status': 'unverified', 'history_path': '',
                             'reason': 'Snapshot found missing or inconsistent committed history'}
                else:
                    value = {**value, 'history_path': ''}
            else:
                pending += 1
                value = {'case_id': identity, 'status': 'pending_at_snapshot', 'predictions': {},
                         'history_path': '', 'validation': {}, 'metadata': {'snapshot_pending': True},
                         'reason': 'Snapshot: this case has not yet committed a result; refresh after completion'}
            results.append(value)
        committed = len(results) - pending
        if not committed:
            raise NoCommittedResults('暂无完整提交的工况结果，请稍后再载入快照')
        if json.loads(marker.read_text(encoding='utf-8')).get('created_utc', '') != created:
            raise ValueError('运行代次已变化，请刷新后重新生成快照')
        # Keep the legacy loader marker and expose completeness separately.
        snapshot = {'source': str(source), 'source_status': manifest['status'],
                    'committed_cases': committed, 'pending_cases': pending,
                    'completeness': 'partial' if pending else 'complete'}
        generation_data = {'created_utc': created, 'snapshot': snapshot, 'cases': manifest['cases'],
                           'config': manifest.get('config', {}), 'results': results, 'files': _fingerprint(view)}
        generation = hashlib.sha256(json.dumps(generation_data, sort_keys=True).encode()).hexdigest()[:24]
        published = root / generation
        directory = published / 'view'
        if directory.is_dir():
            return directory
        for result in results:
            if result['history_path']:
                result['history_path'] = str(directory / result['history_path'])
        if manifest.get("execution", {}).get("dispatch_protocol") == 1:
            manifest["execution"]["dispatch_projection"] = "snapshot"
        manifest.update(status='snapshot', results=results, active_cases=[], pending_cases=pending,
                        snapshot={**snapshot, 'generation': generation,
                                  'captured_utc': datetime.now(timezone.utc).isoformat()})
        # Store large mechanism definitions once, rather than once per case.
        catalog = {}
        compact = []
        for case in manifest['cases']:
            mechanism = case['mechanism']
            key = hashlib.sha256(json.dumps(mechanism, sort_keys=True).encode()).hexdigest()
            catalog[key] = mechanism
            compact.append({**case, 'mechanism': {'id': mechanism['id']}, '_snapshot_mechanism': key})
        manifest['cases'] = compact
        manifest['snapshot_mechanisms'] = catalog
        manifest['config'] = {**manifest.get('config', {}), 'output': str(directory)}
        atomic_json(view / 'manifest.json', manifest)
        try:
            _publish_directory(staging, published)
        except OSError:
            if not (directory / 'manifest.json').is_file():
                raise
        return directory
    finally:
        _rmtree(staging, ignore_errors=True)
