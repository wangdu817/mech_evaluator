"""Reusable Matplotlib templates and traceable CSV/media exports."""
from __future__ import annotations
from collections import defaultdict, Counter
from pathlib import Path
import csv
import json
import math
import hashlib
import textwrap
from dataclasses import replace

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from .evaluation import comparison_rows
from .atomic_io import atomic_json
from .units import from_si, to_si
from .plot_slices import AXIS_UNITS, display_unit, plot_definition, safe_text, series_identity, validate_plot_union


def summarize_run(manifest):
    """Physical case outcomes, independent of measurement basis and scoring."""
    from .models import case_from_dict
    from .recovery import completed_result, result_quality
    results = [completed_result(result) for result in manifest['results']]
    cases = {c['id']: c for c in manifest['cases']}
    experiments = {e['id']: e['path'] for e in manifest['experiments']}
    failures, quality_rows = [], []
    by_type, by_dataset = defaultdict(Counter), defaultdict(Counter)
    for result in results:
        case = cases[result['case_id']]
        status = result['status']
        case_model = case_from_dict(case) if 'config' in case else None
        quality = result_quality(result, case_model)
        quality_rows.append({'case_id': result['case_id'], 'status': status, **quality,
                             'backend_evidence': result.get('metadata', {}).get('cache_identity'),
                             'cache_reuse': result.get('metadata', {}).get('cache_reuse')})
        by_type[case['kind']][status] += 1
        by_dataset[experiments[case['experiment_id']]][status] += 1
        if status != 'success':
            failures.append({'case_id': case['id'], 'XML': experiments[case['experiment_id']],
                'dataGroup': case['group_id'], 'point_indices': case['point_indices'],
                'mechanism': case['mechanism']['id'], 'kind': case['kind'], **case['condition'],
                'status': status, 'reason': result.get('reason', '')})
    counts = dict(Counter(r['status'] for r in results))
    workload = manifest.get('workload')
    submitted = manifest.get('submitted_cases')
    workload_counts = {key: len(workload[key]) if workload is not None else None for key in ('H', 'F', 'B', 'Q')}
    workload_counts['S'] = len(submitted) if submitted is not None else None
    return {'rules_version': 2, 'status': manifest['status'], 'total_cases': len(cases),
            'workload': workload_counts, 'case_quality': quality_rows,
            'history_levels': dict(Counter(row['history_level'] for row in quality_rows)),
            'history_integrity': dict(Counter(row['history_integrity'] for row in quality_rows)),
            'numerical_verification': dict(Counter(row['numerical_verification'] for row in quality_rows)),
            'solver_completed_cases': sum(row['solve_completed'] for row in quality_rows),
            'completed_cases': len(results), 'status_counts': counts,
            'successful_cases': counts.get('success', 0),
            'numerically_verified': sum(row['numerical_verification'] == 'passed' for row in quality_rows),
            'by_type': [{'kind': k, 'total': sum(v.values()), **dict(v)} for k,v in by_type.items()],
            'by_dataset': [{'XML': k, 'total': sum(v.values()), **dict(v)} for k,v in by_dataset.items()],
            'failures': failures, 'backend': manifest.get('config', {}).get('solver', {}).get('backend', 'cantera'),
            'backend_versions': manifest.get('backend', manifest.get('software', {})),
            'output': manifest['config']['output']}


def export_run_summary(manifest):
    summary = summarize_run(manifest)
    directory = Path(summary['output'])
    from .workspace_access import require_writer
    require_writer(directory)
    atomic_json(directory/'run_summary.json', summary)
    _csv(directory/'failed_cases.csv', summary['failures'])
    _csv(directory/'dataset_status.csv', summary['by_dataset'])
    _csv(directory/'case_quality.csv', summary['case_quality'])
    return summary


def _csv(path, rows):
    if not rows:
        Path(path).write_text("", encoding="utf-8-sig")
        return
    columns = list(dict.fromkeys(k for row in rows for k in row))
    with Path(path).open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v
                             for k, v in row.items()})


def export_results(run):
    directory = Path(run["output"])
    from .workspace_access import require_writer
    require_writer(directory)
    directory.mkdir(parents=True, exist_ok=True)
    evaluation = run["evaluation"]
    rows = []
    for original in evaluation["rows"]:
        row = dict(original)
        row["predicted_display"] = from_si(row["predicted"], row["units"]) if row["predicted"] is not None else None
        row["experimental_display"] = row["experimental_raw"]
        row["residual_display"] = from_si(row["residual"], row["units"]) if row["residual"] is not None else None
        rows.append(row)
    _csv(directory / "comparison.csv", rows)
    _csv(directory / "curve_scores.csv", evaluation["formal"]["curves"])
    _csv(directory / "mechanism_scores.csv", evaluation["formal"]["mechanisms"])
    _csv(directory / "formal_rankings.csv", [
        {"board_id": board["board_id"], **entry} for board in evaluation["formal"].get("boards", [])
        for entry in board["ranking"]])
    _csv(directory / "criterion_substitutions.csv", evaluation.get("criterion_substitutions", []))
    _csv(directory / "common_success_scores.csv", evaluation["common_success"]["mechanisms"])
    _csv(directory / "cases.csv", [{"case_id": c.id, "mechanism": c.mechanism.id,
        "experiment_id": c.experiment_id, "group_id": c.group_id, "kind": c.kind,
        "backend": c.config.get("backend", "cantera"),
        "role": c.role, "condition": c.condition.__dict__, "solver_config": c.config,
        "predecessor": c.predecessor, "issues": c.issues} for c in run["cases"]])
    return [str(p) for p in directory.glob("*.csv")]


def _x(values, scan, transformed):
    values = np.asarray(values, dtype=float)
    return 1000 / values if scan == "temperature" and transformed else values


def condition_annotation(experiment, cases, *, exclude_fields=(), composition_species=None, offline=False):
    """Describe actual scoring inputs; never infer an unrecorded feed or formula."""
    selected = [c for c in cases if c.experiment_id == experiment.id and c.role == 'scoring']
    conditions = [c.condition for c in selected]
    if not conditions:
        conditions = [c for group in experiment.groups for c in group.conditions]
    if not conditions:
        return 'Conditions: unavailable in XML'
    def interval(values, factor=1):
        values = [v*factor for v in values if v is not None and math.isfinite(v)]
        if not values:
            return 'not recorded'
        lo, hi = min(values), max(values)
        return f'{lo:.6g}' if math.isclose(lo, hi, rel_tol=1e-9, abs_tol=1e-12) else f'{lo:.6g}–{hi:.6g}'
    pressure = next((p for p in experiment.common_properties if p.name=='pressure'), None)
    parts = [f"P = {interval([c.pressure for c in conditions], 1/101325)} atm" +
             (' (estimated)' if pressure and pressure.source_type=='estimated' else '')]
    if 'pressure' in exclude_fields:
        parts = []
    from .inlet_properties import inlet_equivalence_ratio
    try:
        phis=[inlet_equivalence_ratio(c.condition,None if offline else getattr(c,'mechanism',None)) for c in selected] if selected else [inlet_equivalence_ratio(c) for c in conditions]
        if 'composition' not in exclude_fields:
            parts.append(f'φ = {interval(phis)} (inlet elemental ratio)')
    except (ValueError,OSError,KeyError) as error:
        if 'composition' not in exclude_fields:
            parts.append(f'φ unavailable: {error}')
    if experiment.kind != 'ignition' and 'temperature' not in exclude_fields:
        temperature_label = 'T_inlet' if experiment.kind == 'burner_profile' else 'T0' if experiment.kind == 'profile' else 'T'
        parts.append(f"{temperature_label} = {interval([c.temperature for c in conditions])} K")
    times = [c.residence_time for c in conditions if c.residence_time is not None]
    if times and 'residence_time' not in exclude_fields:
        rules = [c.config.get('grid_rules', {}).get('residence_time', {}) for c in selected]
        coefficients = {r.get('coefficient') for r in rules if r.get('kind')=='inverse_temperature'}
        coefficient = next(iter(coefficients)) if len(coefficients)==1 else None
        matches = coefficient is not None and len(rules)==len(conditions) and all(
            r.get('kind')=='inverse_temperature' for r in rules) and all(
            c.temperature and c.residence_time is not None and
            math.isclose(c.residence_time*c.temperature, coefficient, rel_tol=1e-7, abs_tol=1e-8) for c in conditions)
        parts.append(f'τ (s) = {coefficient:g} / T(K)' if matches else f"τ = {interval(times)} s")
    if experiment.kind=='jsr' and 'volume' not in exclude_fields:
        parts.append(f"V = {interval([c.volume for c in conditions], 1e6)} cm³")
    if experiment.kind == 'profile': parts.append('adiabatic constant-volume shock-tube time profile')
    if experiment.kind == 'burner_profile': parts.append('burner-stabilized flame; imposed measured T(z)')
    if experiment.kind == 'burner_profile' and selected:
        cfg = selected[0].config
        parts.append(f"T(z) = {interval(cfg['temperature_profile']['temperature'])} K")
        if 'burner_mass_flux' in cfg: parts.append(f"mass flux = {cfg['burner_mass_flux']:g} kg/m²/s")
    if any(c.config.get('ignition_substitution') for c in selected):
        parts.append('IDT surrogate: time of maximum dT/dt; original literature definition retained in results')
    species = list(dict.fromkeys(s for c in conditions for s in c.composition))
    if composition_species is not None:
        species = [s for s in species if s in composition_species]
    varying = any(not all(math.isclose(c.composition.get(s, 0), conditions[0].composition.get(s, 0),
                          rel_tol=1e-9, abs_tol=1e-12) for c in conditions) for s in species)
    feed, balance = [], []
    for name in species:
        values = [c.composition.get(name, 0) for c in conditions]
        unit, factor = ('%',100) if max(values) >= .01 else ('ppm',1e6)
        amount = f'{interval(values, factor)} {unit} {name}'
        if name.upper() in {'N2','AR','HE'} and min(values) > .5:
            balance.append(f'balance {name} ({interval(values,100)}%)')
        else:
            if name=='H2O' and max(values)==0 and any('trace' in comment.lower() for comment in experiment.comments):
                amount += ' (XML represents trace as zero)'
            feed.append(amount)
    initial = next((p for p in experiment.common_properties if p.name=='initial composition'), None)
    qualifier = ' (varies across points)' if varying else ''
    if initial and initial.source_type=='estimated':
        qualifier += ' (XML estimated)'
    lines = ['Conditions: '+ '; '.join(parts)]
    if 'composition' not in exclude_fields or species and composition_species is not None:
        lines.append('Inlet composition'+(' (shared components)' if 'composition' in exclude_fields else qualifier)+': '+ ', '.join(feed+balance))
    return '\n'.join(lines)


def _annotate_conditions(fig, texts, config, top=.96):
    if not config.get('conditions', True):
        fig.tight_layout(rect=(0,.025,1,top))
        return
    fontsize = float(config.get('conditions_fontsize', 8))
    if not math.isfinite(fontsize) or not 5 <= fontsize <= 20:
        raise ValueError('conditions_fontsize must be between 5 and 20')
    position = config.get('conditions_position', 'bottom')
    if position not in {'bottom','top','upper right','upper left'}:
        raise ValueError('Unsupported conditions_position')
    width, height = fig.get_size_inches()
    if position in {'upper right','upper left'}:
        width *= fig.axes[0].get_position().width
    columns = max(25, int(width*72/(fontsize*.52)))
    wrapped = '\n'.join('\n'.join(textwrap.wrap(line, width=columns, break_long_words=False, break_on_hyphens=False))
                        for text in texts for line in text.splitlines())
    if position in {'upper right','upper left'}:
        ax = fig.axes[0]
        ax.text(.98 if position=='upper right' else .02, .98, wrapped,
                ha='right' if position=='upper right' else 'left', va='top', transform=ax.transAxes,
                fontsize=fontsize, bbox={'facecolor':'white','alpha':.85,'edgecolor':'none'})
        fig.tight_layout(rect=(0,.025,1,top))
        return
    reserved = (wrapped.count('\n')+1)*fontsize*1.5/72+.2
    fig.set_size_inches(width,height+reserved)
    fraction = reserved/(height+reserved)
    if position=='bottom':
        fig.text(.02,.02,wrapped,va='bottom',ha='left',fontsize=fontsize)
        fig.tight_layout(rect=(0,fraction,1,top))
    else:
        fig.text(.02,top-.01,wrapped,va='top',ha='left',fontsize=fontsize)
        fig.tight_layout(rect=(0,.025,1,top-fraction))


def _style_axis(ax, quantity, scan, config):
    xlabel = "1000/T (K⁻¹)" if scan == "temperature" and quantity == "ignition delay" and config.get("reciprocal_temperature", True) else {
        "temperature": "Temperature (K)", "pressure": "Pressure (Pa)",
        "equivalence ratio": "Equivalence ratio", "residence time": "Residence time (s)",
        "time": "Time (s)", "distance": "Distance above burner (m)"}.get(scan, scan)
    ax.set_xlabel(xlabel)
    ax.grid(alpha=.2)
    if quantity == "ignition delay" or config.get("yscale") == "log":
        ax.set_yscale("log")
    if config.get("yscale") == "linear":
        ax.set_yscale("linear")
    if config.get("xscale"):
        ax.set_xscale(config["xscale"])
    if config.get("xlim"):
        ax.set_xlim(config["xlim"])
    if config.get("ylim"):
        ax.set_ylim(config["ylim"])


def _plot_series(ax, experiment, series, rows, colors, config, condition_style="-", condition_label="", condition_color=None):
    if '_rows_by_series' in config:
        rows = config['_rows_by_series'].get(series.id, [])
    rows = [row for row in rows if row.get("experiment_id", experiment.id) == experiment.id
            and row.get("role") != "diagnostic"]
    quantity = series.quantity
    unit = display_unit(series, config)
    reciprocal = quantity == "ignition delay" and config.get("reciprocal_temperature", True)
    resolved_coordinates = {r["point_index"]: r["scan_value"] for r in rows
                            if r["series_id"] == series.id and r["role"] == "scoring"}
    x = _x([resolved_coordinates.get(i, value) for i, value in zip(series.point_indices, series.x)],
           series.scan_name, reciprocal)
    try:
        to_si(1., series.units, quantity)
        to_si(1., unit, quantity)
        measured = np.array([from_si(v, unit) for v in series.y])
    except ValueError:
        ax.text(.5, .5, f"Cannot display {series.species or quantity}: unsupported unit {unit!r}",
                transform=ax.transAxes, ha="center", wrap=True)
        return
    uncertainty = np.array([from_si(v, unit) if v is not None else np.nan for v in series.uncertainty])
    marker_map = config.get("markers", {})
    all_series = [s.id for e in config.get("_experiments", [experiment]) for s in e.observations]
    marker = marker_map.get(series.id, ["o", "s", "^", "D", "v", "P", "X"][all_series.index(series.id) % 7])
    label = condition_label + (" " + series.instrument if series.instrument else "")
    suffix = ' · ' + condition_label if config.get('_legend_conditions') and condition_label else ''
    identity_args = {"generation": config.get("_generation"), "physical_group": config.get("_physical_group")}
    sid, identity = series_identity(experiment, series, **identity_args)
    if not hasattr(ax, "_series_legend"):
        ax._series_legend = {}
    units = {"x": "K⁻¹" if reciprocal and series.scan_name == "temperature" else AXIS_UNITS.get(series.scan_name),
             "original_x": AXIS_UNITS.get(series.scan_name), "y": unit, "original_y": series.units}
    series_denominator = config.get("_series_denominators", {}).get((experiment.id, series.id))
    def reference(row):
        return {"case_id": row.get("case_id"), "point_index": row.get("point_index"),
                "role": row["role"], "retained_prediction_si": row.get("predicted"),
                "target": config.get("_target_keys", {}).get((row.get("case_id"), series.id, row.get("point_index"),
                                                               row["scan_value"] if row["role"] == "plotting" else None)),
                "ignition_criterion": row.get("ignition_criterion")}
    if sid not in ax._series_legend:
        known = bool(np.isfinite(uncertainty).any())
        handle = ax.errorbar(x, measured, yerr=uncertainty if known else None,
                    fmt=marker, markersize=4, linestyle="none", color=condition_color if condition_color is not None else "black",
                    alpha=.65, capsize=2, label='Exp.' + suffix)
        ax._series_legend[sid] = (handle, 'Exp.' + suffix)
        observations = defaultdict(list)
        for row in rows:
            if row["series_id"] == series.id and row["role"] == "scoring":
                observations[row["point_index"]].append(reference(row))
        _record_plot_points(ax, experiment, series, label.strip() or "Experiment", x, measured,
            details={"series_id": sid, "identity": identity, "units": units,
                     "required_observations": series_denominator, "roles": [["observed"] for _ in x],
                     "original_x": list(series.x), "original_y": list(series.raw_values), "si_y": list(series.y),
                     "point_indices": list(series.point_indices),
                     "uncertainty": [None if value is None else from_si(value, unit) for value in series.uncertainty],
                     "point_references": [observations[point] for point in series.point_indices],
                     "status": ["observed"] * len(x)})
    styles = ["-", "--", "-.", ":", (0, (5, 1)), (0, (3, 1, 1, 1, 1, 1))]
    for mechanism_index, (mechanism, color) in enumerate(colors.items()):
        grouped = defaultdict(list)
        for row in rows:
            if row["series_id"] == series.id and row["mechanism"] == mechanism:
                model = row.get("model_instance_id", mechanism)
                grouped[model].append(row)
        for model, records in grouped.items():
            criterion = records[0].get("ignition_criterion")
            revision = config.get("_mechanism_revisions", {}).get(records[0].get("case_id"))
            sid, identity = series_identity(experiment, series, role="prediction", model=model,
                                            mechanism_revision=revision, criterion=criterion, **identity_args)
            if sid in ax._series_legend:
                continue
            coordinates = defaultdict(list)
            for record in records:
                coordinates[record["scan_value"]].append(record)
            xs, ys, reasons, statuses, refs, raw_values = [], [], [], [], [], []
            coordinates = {coord: batch for coord, batch in coordinates.items() if coord is not None}
            for coordinate, batch in coordinates.items():
                accepted = all(row["status"] == "success" for row in batch)
                value = batch[0]["predicted"] if accepted else None
                xs.append(coordinate)
                raw_values.append(value)
                ys.append(from_si(value, unit) if value is not None else np.nan)
                reasons.append([safe_text(row.get("reason")) for row in batch if row.get("reason")])
                statuses.append([row["status"] for row in batch])
                refs.append([reference(row) for row in batch])
            if not xs:
                continue
            plotted = _x(xs, series.scan_name, reciprocal)
            order = np.argsort(plotted)
            legend = mechanism + (" / " + condition_label if condition_label else "")
            text = f'Predicted ({mechanism})' + suffix
            if np.any(np.isfinite(ys)):
                handle, = ax.plot(plotted[order], np.asarray(ys)[order],
                    color=condition_color if condition_color is not None else color,
                    linestyle=styles[config.get("_mechanism_indices", {}).get(mechanism, mechanism_index) % len(styles)] if condition_color is not None else condition_style,
                    marker="None", linewidth=config.get("linewidth", 1.5), label=text)
                ax._series_legend[sid] = (handle, text)
            markers = [i for i, group in enumerate(refs)
                       if math.isfinite(ys[i]) and any(item["role"] == "plotting" for item in group)]
            failures = [i for i, value in enumerate(ys) if not math.isfinite(value)]
            marker_color = color if condition_color is None else condition_color
            if markers:
                ax.scatter(plotted[markers], np.asarray(ys)[markers], marker="D", s=12, color=marker_color, zorder=3)
            if failures:
                ax.scatter(plotted[failures], np.full(len(failures), .025), transform=ax.get_xaxis_transform(),
                           marker="x", s=16, color=marker_color, zorder=3)
            _record_plot_points(ax, experiment, series, legend, plotted[order], np.asarray(ys)[order],
                details={"series_id": sid, "identity": identity, "units": units,
                         "required_observations": series_denominator,
                         "roles": [sorted({"densified" if item["role"] == "plotting" else item["role"]
                                           for item in refs[i]}) for i in order],
                         "original_x": [xs[i] for i in order],
                         "original_y": [from_si(raw_values[i], series.units) if raw_values[i] is not None else None for i in order],
                         "si_y": [raw_values[i] for i in order],
                         "point_references": [refs[i] for i in order], "failure_reason": [reasons[i] for i in order],
                         "status": [statuses[i] for i in order], "uncertainty": [None] * len(order)})
    unit_label = {"us": "µs", "percent": "%"}.get(unit, unit)
    ax.set_ylabel(f"{series.species or quantity} ({unit_label})")
    _style_axis(ax, quantity, series.scan_name, config)
    if config.get("legend", True) and ax._series_legend:
        counts = Counter(text for _, text in ax._series_legend.values())
        handles, labels = [], []
        for sid, (handle, text) in ax._series_legend.items():
            handles.append(handle)
            labels.append(f"{text} [{sid[:8]}]" if counts[text] > 1 else text)
        ax.legend(handles, labels, fontsize=7, frameon=False, loc=config.get("legend_location", "best"))


def plot_availability(experiments, cases, results, datasets, mechanisms, selected_series, *, rows=None):
    """Describe exactly which selected curves have usable saved predictions."""
    experiment_ids={e.id for e in experiments}
    if rows is None:
        rows=comparison_rows(experiments,[c for c in cases if c.experiment_id in experiment_ids],results)
    selected=set(selected_series)
    grouped=defaultdict(list)
    for row in rows:
        if row['series_id'] in selected and row['mechanism'] in mechanisms:
            grouped[(row['experiment_id'],row['mechanism'],row['series_id'])].append(row)
    output=[]
    for experiment in experiments:
        if experiment.id not in datasets: continue
        for mechanism in mechanisms:
            records=[]; points=0; lines=0
            for series in experiment.observations:
                if series.id not in selected: continue
                curve=grouped[(experiment.id,mechanism,series.id)]
                records.extend(curve)
                coordinates=defaultdict(list)
                for row in curve: coordinates[row['scan_value']].append(row)
                usable=[]
                for coordinate,batch in sorted(coordinates.items(),key=lambda item:float('inf') if item[0] is None else item[0]):
                    value=batch[0]['predicted']
                    usable.append(all(r['status'] == 'success' for r in batch)
                        and coordinate is not None and math.isfinite(coordinate)
                        and value is not None and math.isfinite(value))
                points+=sum(usable)
                lines+=any(a and b for a,b in zip(usable,usable[1:]))
            reasons=Counter(r['reason'] for r in records if r['status'] != 'success')
            reason='；'.join(reasons) if records else '该批次没有这个 XML 的机理计算记录'
            if points and not lines: reason='仅有孤立成功点，不能跨失败区间连线；'+reason
            output.append({'XML':Path(experiment.path).stem,'机理':mechanism,
                '可绘制预测点':points,'可连线曲线':lines,'说明':reason or '已有可绘制模拟结果'})
    return output


def _fixed_condition_key(condition, scan):
    """Exact non-scan conditions. Phi-dependent feed is compared as a curve."""
    aliases = {'temperature': 'temperature', 'pressure': 'pressure',
               'residence time': 'residence_time', 'residence_time': 'residence_time'}
    excluded = aliases.get(scan)
    fields = {name: getattr(condition, name, None) for name in
              ('temperature', 'pressure', 'residence_time', 'volume') if name != excluded}
    if scan not in {'equivalence ratio', 'equivalence_ratio'}:
        fields['composition'] = condition.composition
    return json.dumps(fields, sort_keys=True, default=str)


def macro_set_catalog(experiments, cases, config=None):
    """Index physical sets, retaining instruments and exact point provenance."""
    config = config or {}
    selected, allowed = config.get('series'), config.get('experiments')
    grouped = defaultdict(list)
    case_index = defaultdict(list)
    for case in cases:
        case_index[(case.experiment_id, case.group_id)].append(case)
    for experiment in experiments:
        if experiment.kind not in {'ignition', 'flame'} or (allowed is not None and experiment.id not in allowed):
            continue
        group_map = {group.id: group for group in experiment.groups}
        for series in experiment.observations:
            if selected is not None and series.id not in selected:
                continue
            group = group_map.get(series.group_id)
            source_cases = case_index[(experiment.id, series.group_id)]
            conditions = {}
            for case in source_cases:
                if case.role == 'scoring':
                    for point in case.point_indices:
                        conditions.setdefault(point, case.condition)
            if group is not None:
                for point, condition in enumerate(group.conditions):
                    conditions.setdefault(point, condition)
            partitions = defaultdict(list)
            for offset, point in enumerate(series.point_indices):
                condition = conditions.get(point)
                key = _fixed_condition_key(condition, series.scan_name) if condition else f'unknown:{experiment.id}:{series.group_id}'
                partitions[key].append(offset)
            for fixed_key, offsets in partitions.items():
                points = [series.point_indices[i] for i in offsets]
                subset = replace(series, **{name: [getattr(series, name)[i] for i in offsets]
                    for name in ('point_indices', 'x', 'y', 'raw_values')},
                    uncertainty=[series.uncertainty[i] if i < len(series.uncertainty) else None for i in offsets])
                trajectory = None
                if series.scan_name in {'equivalence ratio', 'equivalence_ratio'}:
                    # Instruments may measure different subsets of the same
                    # set. Compare its full physical feed trajectory so their
                    # sampling grids do not turn one set into several figures.
                    trajectory = sorted(((condition.scan_value, condition.composition)
                        for condition in conditions.values()
                        if _fixed_condition_key(condition, series.scan_name) == fixed_key), key=lambda value: value[0])
                signature = (experiment.kind, series.scan_name,
                             json.dumps(trajectory, sort_keys=True),
                             json.dumps(experiment.ignition_type, sort_keys=True))
                if fixed_key.startswith('unknown:'):
                    signature += (fixed_key,)
                matching_cases = [case for case in source_cases if
                    _fixed_condition_key(case.condition, series.scan_name) == fixed_key]
                if trajectory is not None:
                    lo, hi = min(subset.x), max(subset.x)
                    matching_cases = [case for case in matching_cases if lo <= case.condition.scan_value <= hi]
                grouped[signature].append({'experiment': experiment, 'series': subset,
                    'point_indices': points, 'cases': matching_cases,
                    'set': (experiment.id, series.group_id, fixed_key), 'fixed_conditions': fixed_key,
                    'conditions': [conditions[point] for point in points if point in conditions]})
    catalog = {}
    for signature, entries in grouped.items():
        for entry in entries:
            from .inlet_properties import inlet_mixture_signature
            try:
                entry['mixture'] = inlet_mixture_signature(entry['conditions'][0],
                    entry['cases'][0].mechanism if not config.get('_offline') and entry['cases'] and hasattr(entry['cases'][0], 'mechanism') else None)
            except (ValueError, OSError, KeyError, IndexError):
                entry['mixture'] = None
            identity = hashlib.sha256(json.dumps((signature, entry['set']), sort_keys=True).encode()).hexdigest()[:20]
            if identity not in catalog:
                fixed = entry['fixed_conditions']
                fields = json.loads(fixed) if not fixed.startswith('unknown:') else {'unknown_source': fixed}
                if signature[2] != 'null':
                    fields['composition'] = json.loads(signature[2])
                fields['ignition_definition'] = json.loads(signature[3])
                catalog[identity] = {'id': identity, 'kind': signature[0], 'scan': signature[1],
                    'entries': [], 'sets': [entry['set']], 'fixed_conditions': fields,
                    'comparison_variables': [], 'comparison_variable': None,
                    'composition_trajectory': json.loads(signature[2]), 'composite': False,
                    'mixture': entry['mixture']}
            catalog[identity]['entries'].append(entry)
    return catalog


def macro_comparison_variables(jobs):
    fields = list(dict.fromkeys(key for job in jobs for key in job['fixed_conditions']))
    variables = [key for key in fields if len({json.dumps(job['fixed_conditions'].get(key), sort_keys=True)
                                                for job in jobs}) > 1]
    if 'composition' in variables and _macro_phi_comparable(jobs):
        variables[variables.index('composition')] = 'equivalence_ratio'
    return variables


def _macro_phi_comparable(jobs):
    if any(job['scan'] in {'equivalence ratio', 'equivalence_ratio'} or not job.get('mixture') for job in jobs):
        return False
    mixtures = [job['mixture'] for job in jobs]
    def same(values):
        if isinstance(values[0], dict):
            keys = set().union(*(value.keys() for value in values))
            return all(same([value.get(key, 0.) for value in values]) for key in keys)
        return all(math.isclose(value, values[0], rel_tol=1e-8, abs_tol=1e-12) for value in values)
    if not all(same([mixture[key] for mixture in mixtures]) for key in ['fuel_blend', 'diluent_blend', 'other']):
        return False
    if same([mixture['phi'] for mixture in mixtures]):
        return False
    return any(all(mixture[key] > 0 for mixture in mixtures)
               and same([mixture[key] for mixture in mixtures]) for key in ['oxygen', 'fuel'])


def _macro_semantics(jobs, rows=None, config=None):
    config = config or {}
    from .backend_identity import ignition_criterion
    descriptors = {}
    for job in jobs:
        for entry in job["entries"]:
            series, experiment = entry["series"], entry["experiment"]
            ids = {case.id for case in entry["cases"]}
            criterion = ignition_criterion(experiment.ignition_type)
            actual = [row.get("ignition_criterion") for row in (rows or {}).get(series.id, [])
                      if row["case_id"] in ids and row["role"] != "diagnostic"
                      and (not config.get("mechanisms") or row["mechanism"] in config["mechanisms"])]
            if rows is None:
                actual = [ignition_criterion(case.config.get("ignition_type"))
                          for case in entry["cases"] if hasattr(case, "config") and case.config.get("ignition_type")]
            for definition in actual or [criterion]:
                value = {"quantity": series.quantity, "scan": series.scan_name, "species": series.species,
                         "criterion": definition if series.quantity == "ignition delay" else None,
                         "unit": series.units}
                descriptors[json.dumps(value, sort_keys=True)] = value
    return list(descriptors.values())


def macro_composite_candidates(catalog, selected, mode='smart'):
    """Check differences across the entire cohort, not just against its anchor."""
    if mode not in {'smart', 'free'}:
        raise ValueError('Unknown composite mode')
    chosen = [catalog[key] for key in selected if key in catalog]
    if not chosen:
        return list(catalog)
    candidates = []
    for key, job in catalog.items():
        if any((job['kind'], job['scan']) != (other['kind'], other['scan']) for other in chosen):
            continue
        cohort = [*chosen, job]
        try:
            validate_plot_union([], _macro_semantics(cohort), mode=mode,
                                require_known=len({other['id'] for other in cohort}) > 1)
        except ValueError:
            continue
        if mode == 'smart':
            variables = macro_comparison_variables(cohort)
            if len(variables) > 1 or 'ignition_definition' in variables:
                continue
            if any('unknown_source' in other['fixed_conditions'] for other in cohort) and any(other['id'] != key for other in chosen):
                continue
        candidates.append(key)
    return candidates


def macro_figure_groups(experiments, cases, config):
    """Always export individual sets, followed by explicitly saved composites."""
    catalog = macro_set_catalog(experiments, cases, config)
    jobs = list(catalog.values())
    for definition in config.get('macro_composites', []):
        identities = list(dict.fromkeys(definition['set_ids']))
        # A changed dataset/series filter temporarily hides compositions that
        # cannot be reproduced in full, without changing their saved definition.
        if any(key not in catalog for key in identities):
            if config.get("_offline"):
                raise ValueError("The frozen plot references a group outside the verified result generation")
            continue
        if len(identities) < 2:
            raise ValueError('合成图至少需要两个 set')
        mode = definition.get('mode', 'smart')
        if any(key not in macro_composite_candidates(catalog, identities, mode) for key in identities):
            raise ValueError('合成图的 set 不符合所选组合方式：须同类、同扫描变量，智能筛选只允许一个差异变量')
        selected = [catalog[key] for key in identities]
        variables = macro_comparison_variables(selected)
        first = selected[0]
        jobs.append({**first, 'id': macro_composite_id(definition),
            'name': definition.get('name', '合成图'), 'composite': True,
            'entries': [entry for job in selected for entry in job['entries']],
            'sets': [key for job in selected for key in job['sets']],
            'fixed_conditions': {k: v for k, v in first['fixed_conditions'].items()
                                 if k not in variables and not (k == 'composition' and 'equivalence_ratio' in variables)},
            'comparison_variables': variables, 'comparison_variable': variables[0] if len(variables) == 1 else None})
    return jobs


def macro_composite_id(definition):
    identities = list(dict.fromkeys(definition['set_ids']))
    return hashlib.sha256(json.dumps((definition.get('mode', 'smart'), identities)).encode()).hexdigest()[:20]


def remove_composite_figure(directory, definition):
    """Remove one composition's exports without drawing or touching other plots."""
    directory = Path(directory)
    stem = 'composite-' + macro_composite_id(definition)
    source = directory / 'figure_sources.json'
    records = json.loads(source.read_text(encoding='utf-8')) if source.exists() else []
    for extension in ('png', 'pdf', 'svg', 'csv', 'points.json'):
        (directory / f'{stem}.{extension}').unlink(missing_ok=True)
    atomic_json(source, [record for record in records if record['figure'] != stem])


def _macro_value_label(variable, value):
    if variable == 'composition':
        if isinstance(value, list):
            species = sorted({name for _, feed in value for name in feed})
            ranges = []
            for name in species:
                amounts = [feed.get(name, 0) for _, feed in value]
                lo, hi = min(amounts), max(amounts)
                ranges.append(f'X({name})=' + (f'{lo:.6g}' if lo == hi else f'{lo:.6g}–{hi:.6g}'))
            return 'feed trajectory: ' + (', '.join(ranges) or 'not recorded')
        return ', '.join(f'X({name})={amount:g}' for name, amount in sorted(value.items()))
    if variable == 'ignition_definition':
        return 'IDT: ' + json.dumps(value, sort_keys=True)
    if variable == 'unknown_source':
        return 'conditions unavailable'
    factors = {'pressure': (1/101325, 'atm'), 'temperature': (1, 'K'),
               'residence_time': (1, 's'), 'volume': (1e6, 'cm³')}
    factor, unit = factors[variable]
    return f'{value * factor:.6g} {unit}' if value is not None else 'not recorded'


def macro_set_label(job):
    entry = job['entries'][0]
    source = Path(entry['experiment'].path).stem + ' / ' + entry['series'].group_id
    values = [_macro_value_label(k, v) for k, v in job['fixed_conditions'].items()
              if k in {'pressure', 'temperature', 'residence_time', 'volume'} and v is not None]
    if job.get('mixture') and job['scan'] not in {'equivalence ratio', 'equivalence_ratio'}:
        values.append(f"φ={job['mixture']['phi']:.6g}")
    if 'composition' in job['fixed_conditions']:
        values.append(_macro_value_label('composition', job['fixed_conditions']['composition']))
    if 'unknown_source' in job['fixed_conditions']:
        values.append('conditions unavailable')
    return source + (' · ' + ', '.join(values) if values else '')


def _macro_condition_label(entry, variables, *, composition_species=None):
    if isinstance(variables, str):
        variables = [variables]
    source = Path(entry['experiment'].path).stem + ' / ' + entry['series'].group_id
    fixed = json.loads(entry['fixed_conditions']) if not entry['fixed_conditions'].startswith('unknown:') else {}
    if not variables:
        return source
    labels = []
    for field in variables:
        if field == 'equivalence_ratio':
            labels.append(f"φ={entry['mixture']['phi']:.6g}")
            continue
        value = fixed.get(field)
        if field == 'ignition_definition':
            value = entry['experiment'].ignition_type
        if field == 'composition' and value is None:
            value = sorted(((c.scan_value, c.composition) for c in entry['conditions']), key=lambda v: v[0])
        if field == 'composition' and composition_species is not None:
            if isinstance(value, dict):
                value = {name: amount for name, amount in value.items() if name in composition_species}
            else:
                value = [(x, {name: amount for name, amount in feed.items() if name in composition_species}) for x, feed in value]
        text = _macro_value_label(field, value)
        if field == 'composition' and entry['series'].scan_name not in {'equivalence ratio', 'equivalence_ratio'}:
            from .inlet_properties import inlet_equivalence_ratio
            try:
                phis = [inlet_equivalence_ratio(c) for c in entry['conditions']]
                if phis and all(math.isclose(phi, phis[0], rel_tol=1e-9, abs_tol=1e-12) for phi in phis):
                    text = f'φ={phis[0]:.6g}, ' + text
            except (ValueError, OSError, KeyError):
                pass
        labels.append(text)
    return ', '.join(labels)


def _macro_shared_species(job):
    conditions = [condition for entry in job['entries'] for condition in entry['conditions']]
    if not conditions:
        return set()
    return {species for species in set.union(*(set(c.composition) for c in conditions))
            if len({c.composition.get(species, 0) for c in conditions}) == 1}


def _macro_annotation(job, *, offline=False):
    entries = job['entries']
    first = entries[0]['experiment']
    conditions = [condition for entry in entries for condition in entry['conditions']]
    experiment = replace(first, groups=[replace(first.groups[0], conditions=conditions)])
    cases = [replace(case, experiment_id=first.id) for entry in entries for case in entry['cases']]
    variables = job.get('comparison_variables', [job.get('comparison_variable')])
    if 'equivalence_ratio' in variables:
        variables = [*variables, 'composition']
    annotation = condition_annotation(experiment, cases, exclude_fields=variables, offline=offline,
        composition_species=_macro_shared_species(job) if 'composition' in variables else None)
    if 'equivalence_ratio' in variables:
        shared = _macro_shared_species(job)
        mixture = job.get('mixture') or {}
        for field, title in [('fuel_blend', 'Fuel blend'), ('diluent_blend', 'Diluent blend')]:
            blend = mixture.get(field, {})
            if blend and not set(blend).issubset(shared):
                description = ', '.join(name if len(blend) == 1 else f'{name}:{amount:.6g}' for name, amount in blend.items())
                annotation += '\n' + title + ': ' + description
    return annotation


def render_figures(experiments, results, figure_config=None, *, progress=None, scope='all'):
    from .runner import project_root
    config = dict(figure_config or {})
    if scope not in {'all', 'composites'}:
        raise ValueError('Figure scope must be all or composites')
    if config.get('macro_layout','overlay') not in {'overlay','subplots'}:
        raise ValueError('macro_layout must be overlay or subplots')
    directory = Path(config.pop("output", project_root()/"results/figures"))
    from .workspace_access import require_writer
    require_writer(directory)
    directory.mkdir(parents=True, exist_ok=True)
    selected=config.get('series')
    allowed_experiments=config.get('experiments')
    eligible=[e for e in experiments if (allowed_experiments is None or e.id in allowed_experiments)
              and any(selected is None or s.id in selected for s in e.observations)]
    macro_jobs = macro_figure_groups(experiments, results['cases'], config)
    if scope == 'composites':
        macro_jobs = [job for job in macro_jobs if job['composite']]
        if len(macro_jobs) != len(config.get('macro_composites', [])):
            raise ValueError('当前筛选未包含该合成图的全部 set，请重新选择。')
        selected_experiments = {entry['experiment'].id for job in macro_jobs for entry in job['entries']}
        experiments = [experiment for experiment in experiments if experiment.id in selected_experiments]
        eligible = []
    total=sum(e.kind in {'pfr','jsr','profile','burner_profile'} for e in eligible)+len(macro_jobs)
    done=0
    def notify(message):
        if progress is not None: progress(done,total,message)
    notify('正在整理实验—模拟对应数据…')
    config["_experiments"] = experiments
    cases, case_results = results["cases"], results["results"]
    row_cases = [case for case in cases if scope == 'all' or case.experiment_id in selected_experiments]
    rows = comparison_rows(experiments, row_cases, case_results)
    indexed=defaultdict(list)
    for row in rows: indexed[row['series_id']].append(row)
    config['_rows_by_series']=indexed
    config['_mechanism_revisions'] = {case.id: case.mechanism.sha256 for case in cases}
    target_keys = {}
    frozen_observations = defaultdict(set)
    for case in cases:
        for target in case.targets:
            series_id, role = target.get("series_id", target["key"]), target.get("role", case.role)
            if role == "scoring" and target["key"] != "temperature_at_fixed_time":
                for point in target["point_indices"]:
                    target_keys[case.id, series_id, point, None] = target["key"]
                    frozen_observations[case.experiment_id, series_id].add(point)
            elif role == "plotting":
                target_keys[case.id, series_id, -1, target.get("coordinate", case.condition.scan_value)] = target["key"]
    config["_target_keys"] = target_keys
    config["_series_denominators"] = {key: len(value) for key, value in frozen_observations.items()}
    config["_required_observations"] = sum(config["_series_denominators"].values())
    for job in macro_jobs:
        semantics = _macro_semantics([job], indexed, config)
        validate_plot_union([], semantics, mode="free", require_known=job["composite"])
    mechanisms = sorted({c.mechanism.id for c in cases})
    config["_mechanism_indices"] = {m:i for i,m in enumerate(mechanisms)}
    palette = plt.get_cmap("tab10")
    allowed_mechanisms = config.get("mechanisms")
    if allowed_mechanisms is not None and set(allowed_mechanisms) - set(mechanisms):
        raise ValueError("Unknown mechanism selected for plotting")
    colors = {m: config.get("colors", {}).get(m, palette(i % 10)) for i, m in enumerate(mechanisms)
              if allowed_mechanisms is None or m in allowed_mechanisms}
    selected = config.get("series")
    allowed_experiments = config.get("experiments")
    paths = []
    metadata = []
    with plt.rc_context({"font.family": "DejaVu Sans", "axes.spines.top": True,
                         "axes.spines.right": True, "xtick.direction": "in", "ytick.direction": "in",
                         "xtick.top": True, "ytick.right": True, "svg.fonttype": "none"}):
        for experiment in experiments:
            if experiment.kind not in {"pfr", "jsr", "profile", "burner_profile"}:
                continue
            if allowed_experiments is not None and experiment.id not in allowed_experiments:
                continue
            series_list = [s for s in experiment.observations if selected is None or s.id in selected]
            panels = list(dict.fromkeys((s.species, s.scan_name, "molar" if s.units in {"mol/m3", "mol/cm3"} else "fraction") for s in series_list))
            species_order = config.get("species_order", [])
            panels.sort(key=lambda p: species_order.index(p[0]) if p[0] in species_order else len(species_order))
            if not panels:
                continue
            title=Path(experiment.path).name
            notify(f'正在绘制 {title}（{len(panels)} 个物种子图）')
            columns = max(1, min(int(config.get("columns", 3)), len(panels)))
            nrows = math.ceil(len(panels)/columns)
            fig, axes = plt.subplots(nrows, columns, figsize=config.get("figsize", [4*columns, 3*nrows]), squeeze=False)
            for ax, panel in zip(axes.flat, panels):
                notify(f'正在绘制 {title} / {panel[0] or panel[1]}')
                for s in series_list:
                    if (s.species, s.scan_name, "molar" if s.units in {"mol/m3", "mol/cm3"} else "fraction") == panel:
                        _plot_series(ax, experiment, s, rows, colors, config)
            for ax in list(axes.flat)[len(panels):]:
                ax.set_visible(False)
            availability=plot_availability([experiment],cases,case_results,[experiment.id],list(colors),[s.id for s in series_list],rows=rows)
            experiment_only=not any(r['可绘制预测点'] for r in availability)
            fig.suptitle(Path(experiment.path).stem + ('\nExperimental data only — no valid saved simulation results' if experiment_only else ''))
            annotation = condition_annotation(experiment, cases, offline=config.get('_offline', False))
            _annotate_conditions(fig, [annotation], config)
            stem = f"species-{experiment.id}"
            config['_export_progress']=lambda extension:notify(f'正在导出 {title} / {extension.upper()}')
            paths.extend(_save_figure(fig, directory, stem, config))
            metadata.append({"figure": stem, "experiment": experiment.id, "source": experiment.path,
                             "dataset_names": [Path(experiment.path).stem],
                             "series": [s.id for s in series_list], "conditions": [annotation], "mechanisms": list(colors)})
            plt.close(fig)
            done+=1
            notify(f'已完成 {title}')
        for job_index, job in enumerate(macro_jobs):
            kind, scan, entries = job['kind'], job['scan'], job['entries']
            title=f'{kind} / {scan} / {job_index+1}'
            notify(f'正在绘制 {title}（{len(job["sets"])} 个 set）')
            split=not job['composite'] and config.get('macro_layout','overlay')=='subplots'
            panel_keys=job['sets'] if split else [None]
            columns=min(max(1,int(config.get('columns',3))),len(panel_keys))
            nrows=math.ceil(len(panel_keys)/columns)
            fig, axes = plt.subplots(nrows,columns,figsize=config.get('macro_figsize',[7*columns,5*nrows]),squeeze=False)
            variables = job['comparison_variables']
            differing_species = None
            if 'composition' in variables:
                differing_species = {name for entry in entries for c in entry['conditions'] for name in c.composition} - _macro_shared_species(job)
            labels = {entry['set']: _macro_condition_label(entry, variables, composition_species=differing_species) for entry in entries}
            condition_palette = plt.get_cmap('tab20' if len(job['sets']) <= 20 else 'hsv')
            for entry in entries:
                experiment, series = entry['experiment'], entry['series']
                notify(f'正在绘制 {title} / {Path(experiment.path).name} / {series.group_id}')
                ax=axes.flat[panel_keys.index(entry['set']) if split else 0]
                label = labels[entry['set']]
                eligible_ids = {case.id for case in entry['cases']}
                filtered_rows = [row for row in indexed.get(series.id, []) if
                    row.get('case_id') in eligible_ids or
                    (row.get('point_index') in entry['point_indices'] and not eligible_ids)]
                local_config = {**config, '_rows_by_series': {series.id: filtered_rows},
                                '_legend_conditions':job['composite'] and bool(variables), '_physical_group': entry['set'][2]}
                physical_sets = list(dict.fromkeys(key[2] for key in job['sets']))
                color_index = physical_sets.index(entry['set'][2])
                _plot_series(ax, experiment, series, filtered_rows, colors, local_config,
                             condition_label=label,
                             condition_color=config.get('condition_colors', {}).get(experiment.id,
                                 condition_palette(color_index if len(job['sets']) <= 20 else color_index/max(len(job['sets']), 1))))
                if split: ax.set_title(label)
            for ax in list(axes.flat)[len(panel_keys):]: ax.set_visible(False)
            annotations = [_macro_annotation(job, offline=config.get('_offline', False))]
            _annotate_conditions(fig, annotations, config, top=1)
            stem = f"composite-{job['id']}" if job['composite'] else f"{kind}-{scan.replace(' ', '-')}-group-{job_index+1:03d}"
            config['_export_progress']=lambda extension:notify(f'正在导出 {title} / {extension.upper()}')
            paths.extend(_save_figure(fig, directory, stem, config))
            metadata.append({'figure': stem, 'series': [entry['series'].id for entry in entries],
                'dataset_names': list(dict.fromkeys(Path(entry['experiment'].path).stem for entry in entries)),
                'sources': list(dict.fromkeys(entry['experiment'].path for entry in entries)),
                'conditions': annotations, 'mechanisms': list(colors), 'sets': [list(key) for key in job['sets']],
                'point_indices': [{'series':entry['series'].id,'points':entry['point_indices']} for entry in entries],
                'fixed_conditions': job['fixed_conditions'], 'composition_trajectory': job['composition_trajectory'],
                'composite': job['composite'], 'name': job.get('name', ''),
                'comparison_variables': job['comparison_variables'],
                'comparison_variable': job['comparison_variable'],
                'macro_layout':'subplots' if split else 'overlay',
                'panels':[list(key) for key in panel_keys if key is not None]})
            plt.close(fig)
            done+=1
            notify(f'已完成 {title}')
    # Remove only files tracked by the previous render, after a successful new
    # render. Deselected curves must not leave stale figures in the UI/export.
    previous = directory / "figure_sources.json"
    if previous.exists():
        old_metadata = json.loads(previous.read_text(encoding="utf-8"))
        old_stems = {item["figure"] for item in old_metadata}
        if scope == 'composites':
            changed = {item['figure'] for item in metadata}
            old_stems &= changed
            metadata = [item for item in old_metadata if item['figure'] not in changed] + metadata
        current = {Path(p).name for p in paths}
        for stem in old_stems:
            for extension in ("png", "pdf", "svg", "csv", "points.json"):
                old = directory / f"{stem}.{extension}"
                keep = old.name in current or (extension in {'csv', 'points.json'} and stem in {item['figure'] for item in metadata})
                if not keep and old.resolve().parent == directory.resolve():
                    old.unlink(missing_ok=True)
    atomic_json(previous, metadata)
    notify('图表绘制与导出完成' if total else '没有可绘制的曲线')
    return paths


def _record_plot_points(ax, experiment, series, label, x, y, *, details=None):
    """Capture displayed coordinates after unit conversion, without error bars."""
    if not hasattr(ax, '_plot_points'):
        ax._plot_points = []
    ax._plot_points.append((Path(experiment.path).name, series.group_id, series.id, label, x, y))
    if not hasattr(ax, '_plot_contract'):
        ax._plot_contract = []
    ax._plot_contract.append(details or {"series_id": series.id})


def _save_plot_points(fig, path):
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['子图', 'XML', 'set', '曲线ID', '曲线', 'X轴（含单位）', 'Y轴（含单位）', 'X', 'Y',
                         '系列身份', '角色', '目标键', '点火判据', '系列评分分母'])
        for panel, ax in enumerate(fig.axes, 1):
            if not ax.get_visible():
                continue
            for record, details in zip(getattr(ax, '_plot_points', []), getattr(ax, '_plot_contract', [])):
                source, group, series, label, xs, ys = record
                references, roles = details.get("point_references"), details.get("roles")
                for index, (x, y) in enumerate(zip(xs, ys)):
                    if math.isfinite(x) and math.isfinite(y):
                        refs = references[index] if references else []
                        targets = sorted({item["target"] for item in refs if item["target"]})
                        writer.writerow([panel, source, group, series, label,
                                         ax.get_xlabel(), ax.get_ylabel(), float(x), float(y),
                                         details["series_id"], "|".join(roles[index]) if roles else "",
                                         "|".join(targets), json.dumps(details.get("identity", {}).get("criterion"),
                                                                         ensure_ascii=False),
                                         details.get("required_observations")])


def _save_figure(fig, directory, stem, config):
    paths = []
    width,height=fig.get_size_inches()
    if width*height*300**2>25_000_000:
        plt.close(fig)
        raise ValueError('300 dpi 图像超过 2500 万像素，请增加子图列数或减小 figsize。')
    for extension in config.get("formats", ["png"]):
        if extension not in {"png", "pdf", "svg"}:
            raise ValueError("Only PNG/PDF/SVG export is supported")
        path = directory / f"{stem}.{extension}"
        if config.get('_export_progress'): config['_export_progress'](extension)
        fig.savefig(path, dpi=300, bbox_inches="tight")
        paths.append(str(path))
    _save_plot_points(fig, directory / f'{stem}.csv')
    panels = []
    series_ids = []
    for index, axis in enumerate(fig.axes, 1):
        if not axis.get_visible():
            continue
        curves = []
        for record, details in zip(getattr(axis, '_plot_points', []), getattr(axis, '_plot_contract', [])):
            source, group, series, label, xs, ys = record
            curves.append({"source": source, "group_id": group, "observation_series_id": series, "label": label,
                           "display_x": [float(x) if math.isfinite(x) else None for x in xs],
                           "display_y": [float(y) if math.isfinite(y) else None for y in ys], **details})
            series_ids.append(details["series_id"])
        panels.append({"panel": index, "x_label": axis.get_xlabel(), "y_label": axis.get_ylabel(),
                       "x_scale": axis.get_xscale(), "y_scale": axis.get_yscale(),
                       "legend": [item.get_text() for item in axis.get_legend().get_texts()] if axis.get_legend() else [],
                       "series": curves})
    atomic_json(directory / f'{stem}.points.json',
                {"schema_version": 1, "definition": plot_definition(config.get("_generation"), series_ids, config),
                 "denominator": {"required_observations": config.get("_required_observations")},
                 "panels": panels})
    return paths
