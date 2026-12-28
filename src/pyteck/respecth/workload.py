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


GRID_ACTIONS = ("T", "H", "F", "B", "Q")


def grid_change(config, change):
    """Validate one grid edit and preserve the full settings block on inheritance."""
    from dataclasses import replace
    from .grid_controls import SCANS, validate_local_options

    if not isinstance(change, dict) or change.keys() != {"mechanism_id", "options"}:
        raise ValueError("Expected a scope and a grid change")
    mechanism_id, patch = change["mechanism_id"], change["options"]
    entries = {entry["id"]: entry for entry in config.mechanisms}
    if mechanism_id is not None and (not isinstance(mechanism_id, str) or mechanism_id not in entries):
        raise ValueError("Unknown mechanism")
    if patch is None and mechanism_id is not None:
        return replace(config, mechanisms=[{k: v for k, v in entry.items() if k != "grid"}
                                          if entry["id"] == mechanism_id else entry
                                          for entry in config.mechanisms])

    fields = {"enabled", "mode", "points", "step", "extra_per_point",
              "radius_fraction", "max_extra_per_group", "max_gap"}
    if not isinstance(patch, dict) or not patch or patch.keys() - fields:
        raise ValueError("Unsupported grid settings")
    options = {**entries.get(mechanism_id, {}).get("grid", config.grid), **patch}
    if type(options.get("enabled", False)) is not bool:
        raise ValueError("grid.enabled must be a boolean")
    mode = options.get("mode", "legacy")
    if mode not in ("none", "legacy", "count", "step", "local"):
        raise ValueError("Unknown grid mode")
    if mode == "local":
        gap = options.get("max_gap")
        scans = {name for name, *_ in SCANS} | {"distance"}
        if isinstance(gap, dict) and gap.keys() - scans:
            raise ValueError("grid.max_gap includes an unknown scan name")
        validate_local_options(options, "")
    if mode in ("legacy", "count") and "points" in options:
        if type(options["points"]) is not int or not 2 <= options["points"] <= 10000:
            raise ValueError("grid.points must be an integer from 2 to 10000")
    if mode == "step" and ("step" in patch or options.get("enabled") and not options.get("steps")):
        step = options.get("step")
        if type(step) not in (int, float) or not math.isfinite(step) or step <= 0:
            raise ValueError("grid.step must be a positive finite SI interval")
    if mechanism_id is None:
        return replace(config, grid=options)
    return replace(config, mechanisms=[{**entry, "grid": options} if entry["id"] == mechanism_id else entry
                                      for entry in config.mechanisms])


def _local_audit(group, selected, issues_for, options, settings, kind):
    """Obtain the actual T10 report for the same legal spans as the scoped plan."""
    from itertools import groupby
    from .cases import _SCAN_ATTRS, _local_grid_physical_key, _validate_linkage_rule, build_local_dense
    from .grid_controls import dedupe_coordinates

    rules = {name: rule for name, rule in (settings.get("grid_rules", options.get("rules", {})) or {}).items()
             if _validate_linkage_rule(name, rule, group.scan_name) is None}
    physical = {}
    for index, condition in enumerate(group.conditions):
        if math.isfinite(condition.scan_value) and not any(
                issue.startswith("Missing scan coordinate:") for issue in condition.issues):
            key = _local_grid_physical_key(condition, rules, _SCAN_ATTRS.get(group.scan_name))
            physical.setdefault(key, []).append(index)
    spans = {}
    breaks = duplicate_anchors = 0
    for key, indices in sorted(physical.items()):
        if selected.isdisjoint(indices):
            continue
        ordered = sorted(indices, key=lambda index: group.conditions[index].scan_value)
        usable_buckets = []
        for _, rows in groupby(ordered, lambda index: group.conditions[index].scan_value):
            bucket = list(rows)
            chosen = [index for index in bucket if index in selected]
            valid = chosen and all(not issues_for(group.id, index) and not group.conditions[index].issues
                                   for index in chosen)
            usable_buckets.append(chosen if valid else [])
        legal_spans = [[index for bucket in buckets for index in bucket]
                       for usable, buckets in groupby(usable_buckets, bool) if usable]
        breaks += max(0, len(legal_spans) - 1)
        if legal_spans:
            spans[key] = legal_spans
            duplicate_anchors += sum(len(span) - len(dedupe_coordinates(group.conditions[index].scan_value
                                                                        for index in span))
                                     for span in legal_spans)
    _, messages, reports = build_local_dense(group, options, settings, kind, span_indices=spans)
    reasons = Counter({name: count for name, count in (("selection_break", breaks),
                                                       ("duplicate_anchors", duplicate_anchors)) if count})
    rounds = {}
    for report in reports:
        reasons.update(report["loss_reasons"])
        for item in report["rounds"]:
            counts = rounds.setdefault(item["round"], Counter())
            counts.update({key: item[key] for key in ("generated", "deduped", "kept")})
    budget = sum(report["budget"] for report in reports)
    emitted = sum(report["added_count"] for report in reports)
    return {"status": "reported" if reports else "unavailable", "physical_groups": len(reports),
            "anchors": sum(report["unique_count"] for report in reports),
            "budget": budget, "unused_budget": budget - emitted, "emitted": emitted, "reasons": dict(reasons),
            "rounds": [{"round": number, **dict(counts)} for number, counts in sorted(rounds.items())],
            "messages": list(messages[:3])}


def _grid_plan_rows(plan, config):
    from dataclasses import replace
    from .cases import _issue_lookup, _selected_experiment, dataset_config
    from .grid_controls import dedupe_coordinates
    from .reader import parse_experiment, resolve_condition, validate_experiment
    from .scope_selector import fixed_condition_id
    from .plot_slices import safe_text

    rows, observations = {}, set()
    by_id = {entry["id"]: entry.get("grid", config.grid) for entry in config.mechanisms}
    for task in plan.tasks:
        case = task.case()
        fixed = fixed_condition_id(case.condition)
        targets = task.targets
        group_ids = {row.group_id for row in task.source_rows} | {target["group_id"] for target in targets}
        for group_id in group_ids:
            group = rows.setdefault((task.mechanism_id, task.experiment_id, group_id),
                                    {"scoring": {}, "plotting": {}, "tasks": {}})
            group["tasks"][task.task_id] = task.action
        for target in targets:
            group = rows[task.mechanism_id, task.experiment_id, target["group_id"]]
            coordinate = target["coordinate"]
            if coordinate is not None and math.isfinite(coordinate):
                group[target["role"]].setdefault(fixed, set()).add(coordinate)
            if target["role"] == "scoring":
                observations.update((task.experiment_id, target.get("series_id", target["key"]), point)
                                    for point in target["point_indices"])

    datasets = set(config.datasets)
    experiments = {experiment.id: experiment for item in plan.inputs.files if item.path in datasets
                   for experiment in (parse_experiment(item.path, item.payload),)}
    answer = {}
    for _, mechanism, exp_id, source in plan.scopes:
        experiment = experiments[exp_id]
        selected = {}
        for row in source:
            selected.setdefault(row.group_id, set()).add(row.point_index)
        filtered = _selected_experiment(experiment, selected)
        settings = dataset_config(filtered, config)
        validation_input = replace(filtered, ignition_type=settings["ignition_type"]) if filtered.kind == "ignition" else filtered
        issues_for = _issue_lookup(validate_experiment(validation_input, settings, selected_rows=selected), True)
        options = by_id[mechanism]
        mode = options.get("mode", "legacy") if options.get("enabled") else "off"
        for group in filtered.groups:
            if not selected.get(group.id):
                continue
            key = mechanism, exp_id, group.id
            record = rows.get(key, {"scoring": {}, "plotting": {}, "tasks": {}})
            before = sum(len(dedupe_coordinates(xs)) for xs in record["scoring"].values())
            after = sum(len(dedupe_coordinates(xs | record["plotting"].get(fixed, set())))
                        for fixed, xs in record["scoring"].items())
            after += sum(len(dedupe_coordinates(xs)) for fixed, xs in record["plotting"].items()
                         if fixed not in record["scoring"])
            tasks = Counter(record["tasks"].values())
            audit = None
            if mode == "local":
                resolved = replace(group, conditions=[resolve_condition(c, settings) for c in group.conditions])
                audit = _local_audit(resolved, selected[group.id], issues_for, options, settings, filtered.kind)
                audit["messages"] = safe_text(audit["messages"])
            answer[key] = {"mechanism_id": mechanism, "experiment_id": exp_id,
                           "dataset": Path(experiment.path).name, "group_id": group.id, "scan": group.scan_name,
                           "mode": mode, "selected_rows": len(selected[group.id]), "points_before": before,
                           "points_after": after, "added": after - before,
                           "totals": {"T": len(record["tasks"]), **{action: tasks[action] for action in GRID_ACTIONS[1:]}},
                           "audit": audit}
    return answer, observations


def compare_grid_workload(config, proposed, *, edit_seq, expected_revision, simulation_id):
    """Plan-only counterfactuals with a shared exact-cache lookup. Never submit."""
    from .plan_service import _cache_reader, compile_plan

    read = _cache_reader(config)
    cache = {}

    def lookup(task):
        if task.case_id not in cache:
            cache[task.case_id] = read(task)
        return cache[task.case_id]

    before, after = [compile_plan(candidate, edit_seq=edit_seq, expected_revision=expected_revision,
                                  simulation_id=simulation_id, cache_lookup=lookup)
                     for candidate in (config, proposed)]
    if before.inputs != after.inputs or before.runtime_digest != after.runtime_digest:
        raise ValueError("Inputs or runtime changed during the workload comparison")
    old, old_observations = _grid_plan_rows(before, config)
    new, new_observations = _grid_plan_rows(after, proposed)
    if old_observations != new_observations:
        raise ValueError("Grid change altered the observed scoring denominator")
    old_tasks, new_tasks = [{task.task_id: task.action for task in plan.tasks} for plan in (before, after)]
    removed, added = old_tasks.keys() - new_tasks.keys(), new_tasks.keys() - old_tasks.keys()
    old_totals, new_totals = [{"T": len(tasks), **{key: actions[key] for key in GRID_ACTIONS[1:]}}
                              for tasks in (old_tasks, new_tasks) for actions in (Counter(tasks.values()),)]
    return {"schema_version": 1, "cache_policy": "shared_exact", "before": old_totals, "after": new_totals,
            "delta_q": new_totals["Q"] - old_totals["Q"], "required_observations": len(old_observations),
            "membership": {"added": len(added), "removed": len(removed),
                           "action_changed": sum(old_tasks[key] != new_tasks[key] for key in old_tasks.keys() & new_tasks.keys())},
            "groups": [{"before": old.get(key), "after": new.get(key)} for key in sorted(old.keys() | new.keys())]}
