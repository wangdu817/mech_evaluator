"""Resumable per-case process execution with atomic manifests."""
from __future__ import annotations
from concurrent.futures import wait, FIRST_COMPLETED
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path
import json
import os
import threading
import platform
import importlib.metadata
import importlib
import psutil
import math
import shutil
import uuid
import time
from contextlib import ExitStack
from collections import Counter

import cantera as ct
import yaml

from .models import CaseResult, RunConfig, result_from_dict
from .task_executor import SubmissionClosed, TaskExecutor
from .reader import load_experiment
from .cases import build_cases, prepare_mechanism
from .solvers import simulate_case
from .atomic_io import atomic_json
from .evaluation import evaluate_results
from .._version import __version__
from ..path_io import absolute_path
from .yaml_io import load_yaml


def project_root():
    from .workspace_access import owned_root
    if owned_root() is not None:
        return owned_root()
    workspace = os.environ.get('PYTECK_WORKSPACE')
    if workspace:
        return Path(workspace).expanduser().resolve()
    for path in [Path(__file__).resolve(), *Path(__file__).resolve().parents]:
        if path.is_dir() and (path / "UPSTREAM.json").exists():
            return path
    return Path.cwd().resolve()


def load_config(path):
    path = absolute_path(path)
    return RunConfig.from_dict(load_yaml(path.read_text(encoding="utf-8-sig")), path.parent)


def _safe_output(config):
    output = Path(config.output).resolve()
    if not output.is_relative_to(project_root()):
        raise ValueError("Output must remain inside the new pyteck-respecth project directory")
    if output == project_root():
        raise ValueError("Use a results subdirectory rather than the project root")
    from .workspace_access import require_writer
    require_writer(output)
    output.mkdir(parents=True, exist_ok=True)
    return output


def _require_production_backend(config):
    if config.solver.get('backend') == 'chemkin_cli':
        raise ValueError('Chemkin CLI production is HOLD until T14 qualification')


def _slot_scratch(output):
    from .workspace_identity import scratch_directory
    from .workspace_protocol import WorkspaceError
    root = os.environ.get('PYTECK_SCRATCH_ROOT') or None
    if root and Path(root).resolve().is_relative_to(Path(output).resolve()):
        raise WorkspaceError('NotAvailable', phase='scratch',
                             reason={'code': 'OverlapsOutput', 'field': 'scratch_root'})
    return scratch_directory(prefix='r-', root=root,
                             internal_path='r-12345678/0123456789abcdef0123456789abcdef/cache/'
                                           '0123456789abcdef0123456789abcdef0123456789abcdef.h5.tmp')


def _stage_slot_history(result, scratch_work, journal_work):
    from .models import file_hash
    from .atomic_io import replace_file
    from tempfile import mkstemp

    if not result.history_path:
        return result
    source = Path(result.history_path)
    if (not source.resolve(strict=True).is_relative_to(scratch_work.resolve(strict=True))
            or source.is_symlink()):
        raise ValueError('Slot returned history outside its private scratch')
    expected = file_hash(source)
    receipt = result.metadata.get('history_receipt')
    if receipt and receipt['sha256'] != expected:
        raise ValueError('Slot history differs from the worker receipt')
    target = journal_work / 'history.h5'
    descriptor, filename = mkstemp(prefix='h-', suffix='.tmp', dir=journal_work)
    temporary = Path(filename)
    try:
        with os.fdopen(descriptor, 'wb') as out, source.open('rb') as stream:
            shutil.copyfileobj(stream, out)
            out.flush()
            os.fsync(out.fileno())
        if file_hash(temporary) != expected:
            raise ValueError('Destination staging history differs from scratch')
        replace_file(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return replace(result, history_path=str(target))


def prepare_run(config, progress=None):
    _require_production_backend(config)
    native = config.solver.get('backend') == 'chemkin'
    separate_grids = any('grid' in mechanism for mechanism in config.mechanisms)
    total = (1 + len(config.datasets) + len(config.mechanisms) * (2 if native else 1)
             + (len(config.mechanisms) if separate_grids else 1))
    completed = 0
    def report(message, *, finished=False):
        nonlocal completed
        if finished:
            completed += 1
        if progress:
            progress(completed, total, message)
    report('检查运行配置 · 后端可用性、求解参数与输出目录')
    from .backends.config import validate_backend_config
    config.solver = validate_backend_config(config.solver, config.dataset_configs)
    if config.solver.get('backend') == 'chemkin':
        from .backends.environment import doctor
        environment = doctor(config.solver.get('chemkin', {}))
        if not environment.get('available'):
            raise ValueError('Chemkin environment precheck failed [' +
                             environment.get('reason_code', 'unknown') + ']: ' +
                             environment.get('reason', 'Unknown initialization failure'))
        config.solver['_backend_runtime'] = environment
    output = _safe_output(config)
    report('运行配置检查完成', finished=True)
    experiments = []
    for path in config.datasets:
        report(f'解析实验 XML · 工况、组分与单位 · {Path(path).name}')
        experiments.append(load_experiment(path))
        report(f'实验读取完成 · {Path(path).name}', finished=True)
    ids = [e.id for e in experiments]
    if len(ids) != len(set(ids)):
        raise ValueError("Same experiment selected more than once")
    for name in ("rtol", "atol", "steady_threshold", "steady_floor", "width", "validation_relative"):
        if name in config.solver and config.solver[name] <= 0:
            raise ValueError(f"solver.{name} must be positive")
    mechanisms = []
    for mechanism in config.mechanisms:
        report(f'准备机理 · 读取或转换文件，校验相、物种与热力学数据 · {mechanism["id"]}')
        mechanisms.append(prepare_mechanism({**mechanism, 'prepared_dir': str(output / 'prepared')}))
        report(f'机理准备完成 · {mechanism["id"]}', finished=True)
    if config.solver.get('backend') == 'chemkin':
        from .backends.mechanism import prepare_chemkin_mechanism
        prepared = []
        for mechanism in mechanisms:
            report(f'正在准备 Chemkin 机理 · {mechanism.id}')
            prepared.append(prepare_chemkin_mechanism(mechanism, config.solver['chemkin'], output / 'prepared'))
            report(f'Chemkin 机理准备完成 · {mechanism.id}', finished=True)
        mechanisms = prepared
    # Per-mechanism grids change generated conditions, not numerical identities
    # of unchanged experimental points or unchanged existing curve points.
    if any('grid' in m for m in config.mechanisms):
        cases, warnings = [], []
        for entry, mechanism in zip(config.mechanisms, mechanisms):
            report(f'检查计算工况 · 匹配物种、生成加密点并核对模型条件 · {mechanism.id}')
            selected = replace(config, grid=entry.get('grid', config.grid))
            generated, notes = build_cases(experiments, selected, [mechanism])
            cases.extend(generated)
            warnings.extend(f'{mechanism.id}: {note}' for note in notes)
            report(f'工况检查完成 · {mechanism.id}', finished=True)
    else:
        report('检查计算工况 · 匹配物种、生成加密点并核对模型条件')
        cases, warnings = build_cases(experiments, config, mechanisms)
        report(f'工况检查完成 · 共 {len(cases)} 个工况', finished=True)
    return experiments, cases, warnings


def _restore_initial(case, predecessor):
    if predecessor.status != "success":
        return False
    import h5py
    with h5py.File(predecessor.history_path, "r") as history:
        names = json.loads(history.attrs["species_names"])
        fractions = history["mole_fractions"][-1]
        case.config["initial_X"] = {name: float(value) for name, value in zip(names, fractions)}
    return True


def _publish_progress(output, manifest, done, active, pending):
    """Small live snapshot; histories and full input library stay on disk."""
    experiments = {e['id']: e['path'] for e in manifest['experiments']}
    active_records = [{'id':c.id, 'XML':experiments[c.experiment_id], 'group_id':c.group_id,
        'point_indices':c.point_indices, 'mechanism':c.mechanism.id, 'kind':c.kind,
        'condition':asdict(c.condition), 'model':c.config,
        **(asdict(future.identity) if hasattr(future, 'identity') else {})}
        for future, c in active.items()]
    latest = next(reversed(done.values()), None)
    snapshot = {'schema_version':1, 'status':manifest['status'], 'created_utc':manifest['created_utc'],
        'supports_case_skip': True,
        'finished_utc':manifest.get('finished_utc'), 'updated_utc':datetime.now(timezone.utc).isoformat(),
        'total_cases':len(manifest['cases']), 'completed_cases':len(done),
        'status_counts':dict(Counter(r.status for r in done.values())), 'active':active_records,
        'pending_cases':pending, 'workers':manifest['workers'], 'output':str(output),
        'mechanisms':sorted({c['mechanism']['id'] for c in manifest['cases']}),
        'xml_count':len(manifest['experiments']),
        'cache_hits':len(manifest.get('cache_hits', [])), 'submitted_cases':len(manifest.get('submitted_cases', [])),
        'worker_recycle_count':len(manifest.get('execution', {}).get('worker_recycles', []))
                               + manifest.get('execution', {}).get('individual_worker_recycles', 0),
        'worker_recycle_pending':manifest.get('execution', {}).get('worker_recycle_pending', ''),
        'latest_result': {'case_id':latest.case_id,'status':latest.status,'reason':latest.reason} if latest else None}
    for name in ('run_id', 'attempt_id'):
        if name in manifest:
            snapshot[name] = manifest[name]
    atomic_json(output/'progress.json', snapshot)


def run_project(config, progress=None, cancel_event: threading.Event | None = None, *, force_rerun=False, discard_previous=False,
                run_id=None, attempt_id=None, frozen_plan=None, event=None):
    if discard_previous and not force_rerun:
        raise ValueError('Deleting previous results requires an explicit full rerun')
    if not isinstance(config, RunConfig):
        config = RunConfig.from_dict(config)
    _require_production_backend(config)
    output = _safe_output(config)
    from .workspace_locks import acquire, run_lock
    from .workspace_access import owned_root
    lock_path = run_lock(owned_root(), output) if owned_root() else output / ".attempts" / "owner.lck"
    guard = acquire(lock_path, "exclusive", time.monotonic())
    failure = None
    try:
        return _run_owned(config, output, progress, cancel_event, force_rerun,
                          discard_previous, run_id, attempt_id, frozen_plan, event)
    except BaseException as error:
        failure = error
        raise
    finally:
        try:
            guard.close()
        except Exception as secondary:
            if failure is None:
                raise
            failure.add_note(f'Secondary output lock failure: {secondary}')


def _run_owned(config, output, progress, cancel_event, force_rerun, discard_previous,
               run_id, attempt_id, frozen_plan, event):
    from .run_ownership import run_owner
    lock = output / "run.lock"
    if lock.exists() and not run_owner(output)['active']:
        lock.unlink(missing_ok=True)
    birth = psutil.Process().create_time()
    descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    failure = None
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as owner_file:
            json.dump({"pid": os.getpid(), "thread": threading.get_ident(), "born": birth}, owner_file)
        return _run(config, output, progress, cancel_event, force_rerun=force_rerun,
                    discard_previous=discard_previous, run_id=run_id, attempt_id=attempt_id,
                    frozen_plan=frozen_plan, event=event)
    except BaseException as error:
        failure = error
        try:
            record_run_failure(output, str(error))
        except Exception as secondary:
            error.add_note(f'Secondary manifest update failure: {secondary}')
        raise
    finally:
        try:
            lock.unlink(missing_ok=True)
        except OSError as secondary:
            if failure is None:
                raise
            failure.add_note(f'Secondary owner marker cleanup failure: {secondary}')


def record_run_failure(output, reason):
    """Commit truthful interrupted state, retaining independently written caches."""
    output=Path(output)
    from .workspace_access import require_writer
    require_writer(output)
    path=output/'manifest.json'
    if not path.exists():
        return
    manifest=json.loads(path.read_text(encoding='utf-8'))
    if manifest.get('status')!='running':
        return
    from .recovery import reconcile_results
    results = reconcile_results(output, manifest)
    manifest.update(status='interrupted',reason=reason,active_cases=[],
        pending_cases=len(manifest['cases'])-len(results),
        results=[results[c['id']] for c in manifest['cases'] if c['id'] in results],
        finished_utc=datetime.now(timezone.utc).isoformat())
    atomic_json(path,manifest)
    if 'workers' in manifest:
        _publish_progress(output,manifest,{k:result_from_dict(v) for k,v in results.items()},{},manifest['pending_cases'])


def archive_previous_batch(output):
    """Retain completed batch metadata before another selection replaces it."""
    source = output / 'manifest.json'
    if not source.is_file():
        return None
    previous = json.loads(source.read_text(encoding='utf-8'))
    if previous.get('status') == 'running' or not previous.get('results'):
        return None
    destination = output / 'saved-batches' / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S') + '-' + uuid.uuid4().hex[:8])
    destination.mkdir(parents=True)
    for name in ('manifest.json', 'config.yaml', 'evaluation.json', 'run_summary.json'):
        if (output / name).is_file():
            shutil.copy2(output / name, destination / name)
    if (output / 'inputs').is_dir():
        shutil.copytree(output / 'inputs', destination / 'inputs')
    return destination


def _run(config, output, progress, cancel_event, *, force_rerun=False, discard_previous=False,
         run_id=None, attempt_id=None, frozen_plan=None, event=None):
    from .recovery import DispatchJournal, accepts_exact_result, indeterminate_result, latest_dispatch_results, seal_result
    from .run_ownership import register_executor
    from .workspace_protocol import identifier
    run_id = uuid.uuid4().hex if run_id is None else run_id
    attempt_id = uuid.uuid4().hex if attempt_id is None else attempt_id
    if not identifier(run_id) or not identifier(attempt_id):
        raise ValueError('Invalid calculation attempt identity')
    if frozen_plan is not None:
        _require_production_backend(config)
    journal = DispatchJournal(output)
    if journal.attempt(run_id, attempt_id).exists():
        from .workspace_protocol import WorkspaceError
        raise WorkspaceError('AttemptStale', phase='dispatch')
    removed = []
    if discard_previous:
        # Validate new inputs before deleting existing output, under owner lock.
        experiments, cases, warnings = prepare_run(config)
        from .result_cleanup import discard_output_results
        removed = discard_output_results(output)
    # The exclusive owner lock is already held. Preserve the previous crashed
    # batch before new selections can replace its input snapshots and manifest.
    old_manifest = output/'manifest.json'
    source_results = {}
    if old_manifest.exists() and frozen_plan is not None:
        from .recovery import reconcile_results
        source_results = reconcile_results(output, json.loads(old_manifest.read_text(encoding="utf-8")))
    if old_manifest.exists() and json.loads(old_manifest.read_text(encoding='utf-8')).get('status') == 'running':
        record_run_failure(output, 'Previous owner stopped; committed results preserved before resume')
    archived = archive_previous_batch(output)
    input_bytes = {}
    planned = {}
    if frozen_plan is not None:
        from .models import file_hash
        from .reader import parse_experiment

        source_bytes = {item.path: item.payload for item in frozen_plan.inputs.files}
        datasets = ([item["path"] for item in config.selector["datasets"]]
                    if config.selector is not None else config.datasets)
        experiments = [parse_experiment(path, source_bytes[path]) for path in datasets]
        input_bytes = {e.id: source_bytes[e.path] for e in experiments}
        artifacts = output / "p" / frozen_plan.plan_id[:16]
        artifacts.mkdir(parents=True, exist_ok=True)
        for item in frozen_plan.artifacts:
            target = (artifacts / item.path).resolve()
            if not target.is_relative_to(artifacts.resolve()):
                raise ValueError("Frozen artifact escapes preparation directory")
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists():
                target.write_bytes(item.payload)
            if file_hash(target) != item.sha256:
                raise ValueError("Frozen artifact digest differs")
        cases = [task.case(artifacts) for task in frozen_plan.tasks]
        planned = {task.case_id: task for task in frozen_plan.tasks}
        warnings = list(frozen_plan.warnings)
    elif not discard_previous:
        experiments, cases, warnings = prepare_run(config)
    from .workload import reusable_results
    from .case_reuse import reuse_successful_cases, engine_identity
    reusable = dict(reusable_results(config, force=force_rerun))
    if frozen_plan is None:
        cases = reuse_successful_cases(cases, config, reusable, force=force_rerun)
    backup = ''
    if force_rerun and not discard_previous:
        cache = output / 'cache'
        previous = []
        for case in cases:
            case_json = cache / f'{case.id}.json'
            history = cache / f'{case.id}.h5'
            if case_json.is_file():
                previous.append((case_json, case_json.name))
                try:
                    source = json.loads(case_json.read_text(encoding='utf-8')).get('history_path')
                    if source and Path(source).resolve().is_relative_to(cache):
                        history = Path(source).resolve()
                except (OSError, ValueError):
                    pass
            if history.is_file():
                previous.append((history, f'{case.id}.h5'))
        if previous or (output/'manifest.json').is_file():
            destination = output/'rerun-backups'/(datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')+'-'+uuid.uuid4().hex[:8])
            (destination/'cache').mkdir(parents=True)
            for path, name in previous:
                shutil.copy2(path, destination / 'cache' / name)
            source = archived or output
            for name in ('manifest.json','config.yaml','evaluation.json','run_summary.json'):
                if (source/name).is_file():shutil.copy2(source/name,destination/name)
            if (source/'inputs').is_dir():shutil.copytree(source/'inputs',destination/'inputs')
            # Backed-up manifests must reference the preserved histories, not files about to be replaced.
            for manifest_path in [destination/'manifest.json', *(([archived/'manifest.json']) if archived else [])]:
                if not manifest_path.exists(): continue
                saved=json.loads(manifest_path.read_text(encoding='utf-8'))
                for result in saved.get('results',[]):
                    retained=destination/'cache'/f"{result['case_id']}.h5"
                    if retained.is_file(): result['history_path']=str(retained)
                atomic_json(manifest_path,saved)
            backup = str(destination)
    # Freeze the source XML used for this run; redraw does not depend on later source edits.
    frozen = output / "inputs"
    frozen.mkdir(exist_ok=True)
    for experiment in experiments:
        blob = input_bytes[experiment.id] if frozen_plan else Path(experiment.path).read_bytes()
        (frozen / f"{experiment.id}.xml").write_bytes(blob)
    config_record = config.to_dict()
    (output / "config.yaml").write_text(yaml.safe_dump(config_record, allow_unicode=True, sort_keys=False), encoding="utf-8")
    manifest = {"schema_version": 1, "created_utc": datetime.now(timezone.utc).isoformat(),
                "status": "running", "run_id": run_id, "attempt_id": attempt_id,
                "cantera": ct.__version__, "config": config_record,
                "backend": config.solver.get('backend', 'cantera'),
                "backend_runtime": config.solver.get('_backend_runtime', {}),
                "software": {"pyteck": __version__, "python": platform.python_version(), **{
                    name: importlib.metadata.version(name) for name in ("numpy", "scipy", "matplotlib", "h5py", "streamlit")}},
                "experiments": [asdict(e) for e in experiments], "cases": [asdict(c) for c in cases],
                "warnings": warnings, "results": []}
    manifest['execution'] = {'dispatch_protocol':1,'force_rerun':bool(force_rerun),'cache_backup':backup,
                             'discard_previous':bool(discard_previous),'removed_result_paths':removed,
                             'previous_batch': str(archived) if archived else ''}
    if frozen_plan is not None:
        manifest["plan_id"] = frozen_plan.plan_id
        manifest["config_digest"] = frozen_plan.config_digest
        manifest["plan_tasks"] = {task.case_id: task.task_id for task in frozen_plan.tasks}
    manifest['case_identity_engine'] = engine_identity(scoped=frozen_plan is not None)
    manifest['backend_fingerprints'] = {c.config.get('backend', 'cantera'): c.config['_cache_backend']
                                        for c in cases if '_cache_backend' in c.config}
    from .project_storage import result_ownership
    manifest.update(result_ownership(output))
    workers = config.workers or min(4, max(1, (os.cpu_count() or 1)-1))
    if config.solver.get('backend') == 'chemkin':
        workers = min(workers, config.solver['chemkin']['max_workers'])
    manifest["workers"] = workers
    manifest["active_cases"] = []
    remaining = list(cases)
    done, active = {}, {}
    from .workload import cached_result, accepts_cached, reusable_results
    manifest["reused_cases"] = []
    manifest['cache_hits'] = []
    manifest['submitted_cases'] = []
    manifest['pending_cases'] = len(remaining)
    journal.begin(run_id, attempt_id)
    atomic_json(output / 'manifest.json', manifest)
    dispatches = {} if force_rerun else latest_dispatch_results(output, {case.id for case in cases})
    # Account for every reusable result before submitting new work, so live
    # progress starts at the existing processed count rather than at zero.
    pending = []
    committed_dispatches = 0
    for case in remaining:
        previous_dispatch = dispatches.get(case.id)
        if previous_dispatch and previous_dispatch.status == 'indeterminate':
            done[case.id] = previous_dispatch
            continue
        cached = cached_result(case, output, reusable, force=force_rerun, dispatches=dispatches if frozen_plan else None)
        if cached and cached.status == 'success' and not accepts_exact_result(case, cached):
            cached = None
        if cached is None and accepts_cached(previous_dispatch, config.retry_failed):
            if previous_dispatch.status != 'success' or accepts_exact_result(case, previous_dispatch):
                cached = previous_dispatch
        task = planned.get(case.id)
        if task is not None and task.action == "Q":
            cached = None
        if task is not None and task.action == "F" and task.cache_origin == "source-attempt":
            source_manifest = source_results.get(case.id)
            done[case.id] = (result_from_dict(source_manifest) if source_manifest else
                             CaseResult(case.id, "pending", reason="Outside failed-task retry scope"))
            continue
        if task is not None and task.action in {"H", "F"}:
            if not accepts_cached(cached, config.retry_failed) or (task.action == "H" and cached.status != "success"):
                raise ValueError(f"Accepted cache evidence is unavailable for {task.task_id}")
            if task.cache_reuse:
                cached.metadata = {**cached.metadata, 'cache_reuse': task.cache_reuse}
        if accepts_cached(cached, config.retry_failed):
            if case.id in reusable and cached.metadata.get('reused_from') == reusable[case.id][1]:
                projection = output / 'cache' / f'{case.id}.json'
                if Path(reusable[case.id][1]).resolve() != output.resolve() and not projection.exists():
                    atomic_json(projection, asdict(cached))
                manifest['reused_cases'].append({'case_id':case.id,'source':cached.metadata['reused_from']})
            manifest['cache_hits'].append({'case_id':case.id,'status':cached.status,
                'source':cached.metadata.get('reused_from', str(output))})
            done[case.id] = cached
        else:
            pending.append(case)
    remaining = pending
    manifest['workload'] = {'H': [], 'F': [], 'B': [], 'Q': []}
    for case in cases:
        task = planned.get(case.id)
        action = (task.action if task else
                  'B' if case.issues else
                  'H' if case.id in done and done[case.id].status == 'success' else
                  'F' if case.id in done else 'Q')
        manifest['workload'][action].append(case.id)
    manifest['results'] = [asdict(done[c.id]) for c in cases if c.id in done]
    manifest['pending_cases'] = len(remaining)
    atomic_json(output/'manifest.json', manifest)
    _publish_progress(output, manifest, done, active, len(remaining))
    if progress:
        progress(len(done), len(cases), '', 'cached')
    cancelled = False
    published_state = None
    last_checkpoint = time.monotonic()
    batch_submitted = 0
    recycle_requested = ''
    manifest['execution']['worker_memory_policy'] = 'System available physical/commit memory below 1 GiB triggers protection; no per-worker memory limit; committed results retained'
    entry = importlib.import_module("pyteck.respecth.process_entry").execute_case

    def prepare(identity, case_id):
        journal_work = journal.intent(identity, case_id)
        work = scratch / identity.task_id
        work.mkdir()
        marker = work / 'CANCEL'

        def record(event):
            journal.event(identity, event)
            if event == 'started':
                # Keep the journal-side readiness marker for existing local observers.
                (journal_work / 'ready').touch(exist_ok=False)

        return (str(work), str(marker)), marker, record

    manifest['execution']['task_timeout_seconds'] = config.task_timeout_seconds
    with ExitStack() as stack:
        from .slot_worker import slot_scratch_scope
        scratch = Path(stack.enter_context(_slot_scratch(output))) if remaining else None
        manifest['execution']['slot_scratch'] = 'preflight_passed' if scratch else 'not_needed'
        stack.enter_context(slot_scratch_scope(scratch))
        pool = stack.enter_context(TaskExecutor(
            workers, timeout_seconds=config.task_timeout_seconds, run_id=run_id,
            attempt_id=attempt_id, record_control=lambda command, identity, case_id:
            journal.control(run_id, attempt_id, command, identity, case_id)))
        stack.enter_context(register_executor(output, pool))
        while remaining or active:
            from .memory_control import pool_pressure, pool_recycle_reason, stop_owned_pool, memory_snapshot
            if cancel_event and cancel_event.is_set():
                pool.cancel(run_id=run_id, attempt_id=attempt_id)
            cancelled = not pool.accepting
            memory_reason = pool_pressure(pool) if not cancelled else ''
            if memory_reason:
                manifest['warnings'].append(memory_reason+'; committed results retained; resume when memory is available')
                manifest['execution']['memory_stop_reason'] = memory_reason
                manifest['execution']['memory_stop_snapshot'] = memory_snapshot()
                stop_owned_pool(pool)
                cancelled = True
            pool.expire_tasks()
            if not cancelled and batch_submitted and not recycle_requested:
                recycle_requested = pool_recycle_reason(pool)
                if recycle_requested:
                    manifest['execution']['worker_recycle_pending'] = recycle_requested
            if not active and not cancelled and recycle_requested:
                pool.recycle_idle()
                manifest['execution'].setdefault('worker_recycles', []).append({
                    'completed_cases': len(done), 'reason': recycle_requested,
                    'memory_after_shutdown': memory_snapshot()})
                manifest['execution'].pop('worker_recycle_pending', None)
                batch_submitted = 0
                recycle_requested = ''
            if not cancelled and not recycle_requested:
                available_flames = config.flame_workers - sum(c.kind in {"flame", "burner_profile"} for c in active.values())
                for case in list(remaining):
                    if len(active) >= workers or not pool.capacity or not pool.accepting:
                        break
                    if case.kind in {"flame", "burner_profile"} and available_flames <= 0:
                        continue
                    if case.predecessor and case.predecessor not in done:
                        continue
                    cache = output / "cache" / f"{case.id}.json"
                    if case.issues:
                        result = simulate_case(case, output)
                        done[case.id] = result
                        atomic_json(cache, asdict(result))
                        remaining.remove(case)
                        if progress:
                            progress(len(done),len(cases),case.id,result.status)
                        continue
                    if planned.get(case.id) is not None and planned[case.id].action == "B" and not case.predecessor:
                        result = CaseResult(case.id, "solver_failed", reason=planned[case.id].reason)
                        done[case.id] = result
                        remaining.remove(case)
                        continue
                    if case.predecessor and not _restore_initial(case, done[case.predecessor]):
                        if done[case.predecessor].status == 'skipped':
                            result = CaseResult(case.id, 'skipped',
                                reason='连续求解所需的前置工况已跳过。',
                                metadata={'reason_code': 'predecessor_skipped',
                                          'predecessor': case.predecessor})
                        else:
                            result = CaseResult(case.id, "solver_failed", reason="Continuation predecessor did not succeed")
                        done[case.id] = result
                        atomic_json(cache, asdict(result))
                        remaining.remove(case)
                        continue
                    try:
                        future = pool.submit(entry, asdict(case),
                                             prepare=lambda identity: prepare(identity, case.id))
                    except SubmissionClosed:
                        break
                    batch_submitted += 1
                    manifest['execution']['individual_worker_recycles'] = pool.recycles
                    manifest['submitted_cases'].append(case.id)
                    active[future] = case
                    remaining.remove(case)
                    if event:
                        event("TaskDispatched", future.identity, case.id, len(done), len(cases))
                    if progress:
                        progress(len(done), len(cases), case.id, "running")
                    if case.kind in {"flame", "burner_profile"}:
                        available_flames -= 1
            cancelled = not pool.accepting
            if cancelled:
                for case in remaining:
                    done[case.id] = CaseResult(case.id, "cancelled", reason="Cancelled before submission")
                remaining.clear()
            if active:
                completed, _ = wait(active, timeout=.25, return_when=FIRST_COMPLETED)
                for future in completed:
                    case = active.pop(future)
                    try:
                        result = future.result()
                    except Exception as exc:
                        result = CaseResult(case.id, "solver_failed", reason=f"Worker error: {exc}")
                    if result.metadata.get('reason_code') == 'worker_crash':
                        manifest['execution'].setdefault('worker_crashes', []).append({
                            'case_id': case.id, 'reason': result.reason,
                            'exitcodes': result.metadata.get('worker_exitcodes', [])})
                    if result.metadata.get('indeterminate'):
                        result = indeterminate_result(case.id, {'identity': asdict(future.identity)},
                                                      {**result.metadata, 'worker_error': result.reason})
                    else:
                        if result.status == 'success' and result.metadata.get('backend'):
                            try:
                                result = seal_result(result, case)
                            except (OSError, ValueError, KeyError) as error:
                                result = replace(result, status='unverified', reason=str(error))
                        if result.history_path:
                            scratch_source = Path(result.history_path)
                            result = _stage_slot_history(
                                result, scratch / future.identity.task_id,
                                journal.task(future.identity) / 'work')
                        else:
                            scratch_source = None
                        result = journal.commit(future.identity, result)
                        if scratch_source is not None:
                            try:
                                scratch_source.unlink()
                            except OSError:
                                # The run-owned scratch is cleaned after all Jobs drain.
                                pass
                        committed_dispatches += 1
                    done[case.id] = result
                    if event:
                        event("TaskCommitted" if result.status != "indeterminate" else "TaskIndeterminate",
                              future.identity, case.id, len(done), len(cases), result)
                    if progress:
                        progress(len(done), len(cases), case.id, result.status)
            elif remaining and not cancelled:
                # If no task can advance, do not spin forever on a broken continuation graph.
                ready = any(not c.predecessor or c.predecessor in done for c in remaining)
                if not ready:
                    raise RuntimeError("Unresolvable continuation dependency")
                pool._cleanup_retired()
            state = (len(done), tuple(c.id for c in active.values()), len(remaining), cancelled)
            if state != published_state:
                manifest["active_cases"] = list(state[1])
                manifest["pending_cases"] = len(remaining)
                _publish_progress(output, manifest, done, active, len(remaining))
                if time.monotonic()-last_checkpoint >= 30:
                    manifest["results"] = [asdict(done[c.id]) for c in cases if c.id in done]
                    atomic_json(output / "manifest.json", manifest)
                    last_checkpoint = time.monotonic()
                published_state = state
    manifest['committed_dispatches'] = committed_dispatches
    manifest['execution']['slot_retirements'] = pool.retirement_evidence
    manifest['execution']['individual_worker_recycles'] = pool.recycles
    results = [done[c.id] for c in cases]
    manifest.update(results=[asdict(r) for r in results], cases=[asdict(c) for c in cases],
                    status="cancelled" if cancelled else "completed", active_cases=[], pending_cases=0,
                    finished_utc=datetime.now(timezone.utc).isoformat())
    atomic_json(output / "manifest.json", manifest)
    _publish_progress(output, manifest, done, {}, 0)
    if manifest['execution'].get('memory_stop_reason'):
        # Defer large scoring tables and image generation until memory recovers.
        return manifest
    if event:
        event("Scoring", None, None, len(results), len(cases))
    evaluation = evaluate_results(experiments, results, config.scoring, cases)
    atomic_json(output / "evaluation.json", evaluation)
    from .reporting import export_results, render_figures, export_run_summary
    export_run_summary(manifest)
    export_results({"output": str(output), "evaluation": evaluation, "cases": cases})
    if event:
        event("Plotting", None, None, len(results), len(cases))
    render_figures(experiments, {"cases": cases, "results": results}, {**config.figure, "output": str(output / "figures")})
    return manifest


def load_run(output):
    from .models import case_from_dict
    output = Path(output).resolve()
    if not output.is_relative_to(project_root()):
        raise ValueError("Saved result directory must be inside the project")
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get('snapshot_mechanisms'):
        for case in manifest['cases']:
            reference = case.pop('_snapshot_mechanism')
            case['mechanism'] = manifest['snapshot_mechanisms'][reference]
    from .recovery import reconcile_results
    from .run_ownership import run_owner
    if manifest["status"] == "running":
        if run_owner(output)["active"]:
            raise ValueError('Run is still active; wait for completion or cancel before post-processing')
        manifest.update(status="interrupted", active_cases=[])
        records = reconcile_results(output, manifest)
        manifest["results"] = [records[c["id"]] for c in manifest["cases"] if c["id"] in records]
        manifest["pending_cases"] = len(manifest["cases"]) - len(manifest["results"])
    elif (manifest.get("execution", {}).get("dispatch_protocol") == 1
          and not manifest["execution"].get("dispatch_projection")
          and manifest.get("status") != "snapshot"):
        records = reconcile_results(output, manifest)
        manifest["results"] = [records[c["id"]] for c in manifest["cases"] if c["id"] in records]
    experiments = []
    for record in manifest["experiments"]:
        frozen = output / 'inputs' / f"{record['id']}.xml"
        from .models import file_hash
        if record.get('sha256') and file_hash(frozen) != record['sha256']:
            raise ValueError(f'Frozen XML does not match saved input hash: {frozen}; original results retained')
        experiment = load_experiment(frozen)
        # Restore original identity/provenance after reading the frozen bytes under a different name.
        experiment.id, experiment.path = record["id"], record["path"]
        for series, original in zip(experiment.observations, record["observations"]):
            series.id = original["id"]
        experiments.append(experiment)
    cases = [case_from_dict(c) for c in manifest["cases"]]
    from .recovery import completed_result, result_quality
    results = [result_from_dict(completed_result(r)) for r in manifest["results"]]
    from .models import clean_obsolete_options
    import h5py
    by_id={r.case_id:r for r in results}
    retired='Concentration basis requires explicit wet/dry confirmation'
    for case in cases:
        result=by_id.get(case.id)
        if case.config.get('concentration_basis')=='dry' and result and result.status=='success':
            try:
                with h5py.File(result.history_path,'r') as history:
                    if str(history.attrs.get('case_id',''))!=case.id:
                        raise ValueError('Stored history identity mismatch')
                    names=json.loads(history.attrs['species_names'])
                    predictions=dict(result.predictions)
                    for target in case.targets:
                        if not target.get('species'): continue
                        species=case.mechanism.species_map.get(target['species'],target['species'])
                        field='concentrations' if target['units'] in {'mol/m3','mol/cm3'} else 'mole_fractions'
                        predictions[target['key']]=float(history[field][-1,names.index(species)])
                    result.metadata={**result.metadata,'legacy_reported_predictions':result.predictions,
                        'prediction_view':'actual stored reactor mole fractions/concentrations'}
                    result.predictions=predictions
            except (OSError,KeyError,ValueError) as error:
                result.status='unverified'
                result.reason=f'Cannot recover actual concentrations from legacy history: {error}'
        case.config=clean_obsolete_options(case.config)
        case.issues=[i for i in case.issues if i!=retired]
        if result and retired in result.reason:
            result.metadata={**result.metadata,'legacy_reason':result.reason}
            result.reason='旧版本输入限制导致未计算；新版已取消此限制，请重新运行该工况'
    cases_by_id = {case.id: case for case in cases}
    for result in results:
        quality = result_quality(asdict(result), cases_by_id.get(result.case_id))
        if result.status == 'success' and (quality['history_integrity'] == 'invalid'
                                           or quality['numerical_verification'] in {'failed', 'unknown'}):
            result.status = 'unverified'
            result.reason = quality['history_reason'] or 'Independent numerical verification did not pass'
    manifest['config']=clean_obsolete_options(manifest['config'])
    manifest['cases']=[asdict(c) for c in cases]
    manifest['results']=[asdict(r) for r in results]
    return manifest, experiments, cases, results
