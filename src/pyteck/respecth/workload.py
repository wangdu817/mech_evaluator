"""Read-only workload accounting using the executor's cache acceptance rules."""
from dataclasses import asdict
from pathlib import Path
from collections import Counter
import json
import math


# Loading archived manifests validates every cached history file and can be
# expensive for a large project. Keep the result of that read-only scan until
# one of its manifests changes.
_REUSABLE_CACHE = {}

from .models import result_from_dict
from .recovery import verified_history, completed_result


def cached_result(case, output, reusable=None, *, force=False, dispatches=None):
    if force:
        return None
    if dispatches is not None and case.id in dispatches:
        verified = dispatches[case.id]
        if verified.status != "success" or all(t["key"] in verified.predictions and
                math.isfinite(verified.predictions[t["key"]]) for t in case.targets):
            return verified
        return None
    result = None
    path = Path(output) / 'cache' / f'{case.id}.json'
    try:
        value = result_from_dict(completed_result(json.loads(path.read_text(encoding='utf-8'))))
        if value.case_id != case.id:
            value = None
        elif value.status == 'solver_failed' and value.reason.startswith('Worker error:') and 'process pool' in value.reason:
            value = None  # Infrastructure failure: retry even in continue mode.
        elif value.status == 'success' and (not verified_history(asdict(value)) or
                any(t['key'] not in value.predictions or not math.isfinite(value.predictions[t['key']]) for t in case.targets)):
            value = None
        elif value.status in {'success', 'unverified', 'no_ignition'} and not Path(value.history_path).is_file():
            value = None
        result = value
    except (OSError, ValueError, TypeError, KeyError):
        pass
    if (result is None or result.status != 'success') and case.id in (reusable or {}):
        prior, origin = reusable[case.id]
        if (prior.case_id == case.id and verified_history(asdict(prior))
                and all(t['key'] in prior.predictions and math.isfinite(prior.predictions[t['key']])
                        for t in case.targets)):
            result = result_from_dict(asdict(prior))
            result.metadata = {**result.metadata, 'reused_from': origin}
    return result


def reusable_results(config, *, force=False):
    from .runner import load_run
    reusable = {}
    if force:
        directories=[]
    else:
        # Historical batches are archived automatically when a new selection
        # replaces the output manifest. They are valid reuse sources too; the
        # old UI only considered explicitly typed directories, which made the
        # workload preview report every case as a new solve.
        output=Path(config.output).resolve()
        historical=[]
        for parent_name in ('saved-batches', 'rerun-backups', 'recovery-backups'):
            parent=output/parent_name
            if parent.is_dir():
                historical.extend(sorted((p for p in parent.iterdir() if p.is_dir()),
                                         key=lambda p:p.stat().st_mtime_ns, reverse=True))
        directories=list(config.reuse_results or []) + historical
    seen_directories=set()
    unique_directories=[]
    for directory in directories:
        directory=Path(directory).resolve()
        if str(directory) not in seen_directories and directory != Path(config.output).resolve():
            seen_directories.add(str(directory))
            unique_directories.append(directory)
    cache_key=[]
    for directory in unique_directories:
        manifest=directory/'manifest.json'
        try:
            cache_key.append((str(directory), manifest.stat().st_mtime_ns, manifest.stat().st_size))
        except OSError:
            cache_key.append((str(directory), 0, 0))
    cache_key=tuple(cache_key)
    if not force and cache_key in _REUSABLE_CACHE:
        return _REUSABLE_CACHE[cache_key]
    for directory in unique_directories:
        try:
            _, _, _, results = load_run(directory)
        except (OSError, ValueError, KeyError, TypeError):
            # A historical snapshot may have been created before cache
            # histories were copied or may no longer have valid history paths.
            # Skip that snapshot and continue checking the remaining sources.
            continue
        for result in results:
            if verified_history(asdict(result)):
                reusable.setdefault(result.case_id, (result, str(directory)))
    if not force:
        _REUSABLE_CACHE.clear()
        _REUSABLE_CACHE[cache_key] = reusable
    return reusable


def accepts_cached(result, retry_failed):
    return bool(result and (result.status == 'success' or
                            (not retry_failed and result.status not in {'cancelled', 'skipped'})))


def preview_workload(cases, config, *, force=False, progress=None):
    total = len(cases) + 1
    if progress:
        progress(0, total, '正在扫描当前批次与历史缓存')
    reusable = dict(reusable_results(config, force=force))
    from .case_reuse import reuse_successful_cases
    cases = reuse_successful_cases(cases, config, reusable, force=force)
    if progress:
        progress(1, total, '历史缓存扫描完成，正在逐项核对工况')
    from .recovery import latest_dispatch_results
    dispatches = {} if force else latest_dispatch_results(config.output, {case.id for case in cases})
    rows = {}
    for index, case in enumerate(cases):
        row = rows.setdefault(case.mechanism.id, Counter(total=0, processed=0, success=0,
            retained_failed=0, pending=0, blocked=0, new_solves=0, scoring=0, dense=0, indeterminate=0))
        row['total'] += 1
        row['scoring' if case.role == 'scoring' else 'dense'] += 1
        result = cached_result(case, config.output, reusable, force=force, dispatches=dispatches)
        if result and result.status == "indeterminate":
            row["indeterminate"] += 1
            row["pending"] += 1
        elif accepts_cached(result, config.retry_failed):
            row['processed'] += 1
            row['success' if result.status == 'success' else 'retained_failed'] += 1
        else:
            row['pending'] += 1
            row['blocked' if case.issues else 'new_solves'] += 1
        if progress and ((index + 1) % 25 == 0 or index + 1 == len(cases)):
            progress(index + 2, total, f'正在核对可复用结果 · {case.mechanism.id}')
    totals = Counter()
    for row in rows.values():
        totals.update(row)
    return {'mechanisms': [{'mechanism': name, **dict(row)} for name, row in rows.items()],
            'totals': dict(totals)}
