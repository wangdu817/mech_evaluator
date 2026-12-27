"""Mechanism preparation, physical prechecks, and explicit curve grids."""
from __future__ import annotations
from dataclasses import asdict, replace
from bisect import bisect_left
from itertools import groupby
from pathlib import Path
import contextlib
import io
import math
import re
import json
import yaml

import cantera as ct
import numpy as np

from .models import DEFAULT_SOLVER, Mechanism, SimulationCase, digest, file_hash, clean_obsolete_options
from .reader import validate_experiment, resolve_condition
from .gas_io import load_gas

SUPPORTED_IGNITION = {"max", "d/dt max", "1/2 max", "d/dt max extrapolated"}


def prepare_mechanism(config, *, source_inputs=None):
    source = Path(config["path"]).resolve()
    phase = config.get("phase", "")
    inputs = source_inputs or {"path": {"path": str(source), "sha256": file_hash(source)}}
    directory = Path(config.get("prepared_dir", "prepared")).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    log = ""
    conversion_options = {}
    if source.suffix.lower() == ".inp":
        from cantera.ck2yaml import convert
        permissive = config.get('permissive', True)
        if not isinstance(permissive, bool):
            raise ValueError('CHEMKIN permissive must be true or false')
        conversion_options = {'permissive': permissive}
        for key in ("thermo", "transport"):
            if source_inputs is None and config.get(key):
                p = Path(config[key]).resolve()
                inputs[key] = {"path": str(p), "sha256": file_hash(p)}
        if "thermo" not in inputs:
            raise ValueError("CHEMKIN requires explicit thermo input")
        conversion_id = digest({'inputs': inputs, 'options': conversion_options, 'cantera': ct.__version__,
                                'species_map': config.get('species_map', {}), 'phase': phase})
        converted = directory / f"converted-{conversion_id}.yaml"
        cache_file = directory / f"mechanism-{conversion_id}.json"
        if cache_file.is_file():
            try:
                cached = json.loads(cache_file.read_text(encoding='utf-8'))
                cached_path = Path(cached['path'])
                if (cached.get('requested_phase') == phase and cached_path.is_file()
                        and cached.get('file_sha256') == file_hash(cached_path)):
                    return Mechanism(config["id"], str(cached_path), cached['phase'], cached['sha256'],
                                     config.get("species_map", {}), cached['species'],
                                     bool(cached['transport']), cached['provenance'])
            except (OSError, ValueError, KeyError, TypeError):
                pass
        stream = io.StringIO()
        stream.write(f'ck2yaml conversion options: permissive={permissive}, quiet=False\n')
        if not converted.exists():
            try:
                with contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream):
                    convert(input_file=str(source), thermo_file=config["thermo"],
                            transport_file=config.get("transport"), out_name=str(converted),
                            permissive=permissive, quiet=False)
            finally:
                log = stream.getvalue()
                (directory / f"conversion-{conversion_id}.log").write_text(log, encoding="utf-8")
        gas = load_gas(converted, phase)
    else:
        gas = load_gas(source, phase)
    # Resolve external YAML species/reaction references to one self-contained phase.
    # Retain Cantera's YAML 1.2 serialization: a YAML 1.1 parser would turn
    # species names such as NO into booleans and corrupt nitrogen mechanisms.
    serialization_note = ""
    try:
        serialized = gas.write_yaml(precision=17)
    except IndexError:
        # Cantera 3.2 may fail on user annotation strings in a valid mechanism.
        # Its documented option strips only non-model user data; original input
        # remains read-only, hashed and referenced for annotation provenance.
        serialized = gas.write_yaml(precision=17, skip_user_defined=True)
        serialization_note = "Cantera annotation serialization failed; derived YAML omits user annotations only. Original source and hash retained."
    resolved = re.sub(r"^(date|generator|cantera-version|git-commit):[^\n]*\n", "", serialized, flags=re.MULTILINE)
    identity = digest({"inputs": inputs, "resolved": resolved, "phase": gas.name,
                       "cantera": ct.__version__, "map": config.get("species_map", {})})
    destination = directory / f"{identity}.yaml"
    destination.write_text(resolved, encoding="utf-8")
    transport = gas.transport_model not in {"none", "None", ""}
    if transport:
        try:
            gas.TP = 300, 101325
            _ = gas.mix_diff_coeffs
        except ct.CanteraError:
            transport = False
    mechanism = Mechanism(config["id"], str(destination), gas.name, identity,
                     config.get("species_map", {}), gas.species_names, transport,
                     {"inputs": inputs, "cantera": ct.__version__, "conversion_log": log,
                      "conversion_options": conversion_options,
                      "serialization_note": serialization_note})
    try:
        cache_file = directory / f"mechanism-{conversion_id if source.suffix.lower()=='.inp' else identity}.json"
        from .atomic_io import atomic_json
        atomic_json(cache_file, {'path': str(destination), 'phase': gas.name,
            'requested_phase': phase, 'file_sha256': file_hash(destination),
            'sha256': identity, 'species': list(gas.species_names), 'transport': transport,
            'provenance': mechanism.provenance})
    except OSError:
        pass
    return mechanism


def dataset_config(experiment, config):
    from .backends.config import validate_backend_config
    settings = dict(DEFAULT_SOLVER)
    settings.update(validate_backend_config(config.solver, config.dataset_configs))
    # Keys may be absolute path, basename, or explicit experiment ID.
    for key in (Path(experiment.path).name, experiment.path, experiment.id):
        settings.update(config.dataset_configs.get(key, {}))
    if experiment.kind in {'flame', 'burner_profile'}:
        # ReactorNet controls apply to time-integrated reactors in mixed batches.
        from .models import REACTOR_NET_DEFAULTS
        for key in ('linear_solver', *REACTOR_NET_DEFAULTS):
            settings.pop(key, None)
    if experiment.kind == "ignition":
        delays = [v for s in experiment.observations for v in s.y if v > 0 and math.isfinite(v)]
        settings.setdefault("time_end", max(10 * max(delays, default=0), .01))
        if "ignition_type" in settings:
            from .backend_identity import ignition_criterion

            explicit = settings["ignition_type"]
            if (not isinstance(explicit, dict) or set(explicit) != {"target", "type"}
                    or not isinstance(explicit["target"], str) or not explicit["target"].strip()
                    or not isinstance(explicit["type"], str) or explicit["type"] not in SUPPORTED_IGNITION):
                raise ValueError("Explicit ignition_type requires a target and a supported type")
            settings["ignition_fallback"] = "none"
            if ignition_criterion(explicit) != ignition_criterion(experiment.ignition_type):
                settings["ignition_substitution"] = {"original": dict(experiment.ignition_type),
                    "effective": dict(explicit), "reason": "Explicit criterion selected in the plan"}
        else:
            settings["ignition_type"] = experiment.ignition_type
    if experiment.kind in {'profile', 'burner_profile'}:
        from .profile_inputs import profile_settings
        settings = profile_settings(experiment, settings)
    settings['verify'] = False
    return clean_obsolete_options(settings)


def _physical_key(condition):
    c = asdict(condition)
    if condition.scan_name in {'time', 'distance'}:
        c['profile_coordinate'] = condition.scan_value
    c.pop("scan_name")
    c.pop("scan_value")
    c.pop("extras")
    c.pop("issues")
    return digest(c)


_SCAN_ATTRS = {
    "temperature": "temperature",
    "pressure": "pressure",
    "residence time": "residence_time",
    "equivalence ratio": None,
}
_LINKAGE_ATTRS = ("temperature", "pressure", "residence_time", "volume", "composition")


def _validate_linkage_rule(attribute, rule, scan_name):
    """Validate explicit linkage rule dimension and parameters (SPEC §4)."""
    if attribute not in _LINKAGE_ATTRS:
        return f"unsupported linkage attribute: {attribute}"
    if rule == "linear":
        return None
    if isinstance(rule, dict) and rule.get("kind") == "inverse_temperature":
        if attribute != "residence_time":
            return f"inverse_temperature rule is only valid for residence_time, not {attribute}"
        coeff = rule.get("coefficient")
        if (not isinstance(coeff, (int, float)) or isinstance(coeff, bool)
                or not math.isfinite(coeff) or coeff <= 0):
            return "inverse_temperature coefficient must be a positive finite number"
        return None
    return f"unsupported rule for {attribute}: {rule!r}"


def _local_grid_physical_key(condition, rules, scan_attr):
    """Physical boundary key for local densification, excluding ruled scan-coupled attrs."""
    fields = {"scan_name": condition.scan_name}
    for attr in _LINKAGE_ATTRS:
        if attr == scan_attr or attr in rules:
            continue
        value = getattr(condition, attr)
        if attr == "composition":
            fields[attr] = tuple(sorted((value or {}).items()))
        else:
            fields[attr] = value
    if "temperature_model" in (condition.extras or {}):
        fields["temperature_model"] = condition.extras["temperature_model"]
    return digest(fields)


def _check_composition_dict(comp):
    if not isinstance(comp, dict) or not comp:
        return "empty composition"
    for sp, val in comp.items():
        if not isinstance(val, (int, float)) or isinstance(val, bool) or not math.isfinite(val) or val < 0:
            return f"invalid/negative mole fraction for {sp}"
    if abs(sum(comp.values()) - 1.0) > 1e-6:
        return "composition mole fractions must sum to 1 ± 1e-6"
    return None


def _validate_span_linkage(span_conds, span_xs, rules, scan_attr, scan_name):
    """Validate all linkage rules over one contiguous span before emitting candidates."""
    unresolved = []
    if scan_name == "equivalence ratio":
        rule = rules.get("composition")
        if rule != "linear":
            unresolved.append("composition (equivalence ratio requires valid composition rule)")
            return unresolved, {}
    applied = {}
    for attribute in _LINKAGE_ATTRS:
        if attribute == scan_attr:
            continue
        samples = [getattr(c, attribute) for c in span_conds]
        varies = not all(v == samples[0] for v in samples)
        must_check = varies or (scan_name == "equivalence ratio" and attribute == "composition")
        if not must_check:
            continue
        rule = rules.get(attribute)
        if rule is None:
            unresolved.append(attribute)
            continue
        err = _validate_linkage_rule(attribute, rule, scan_name)
        if err:
            unresolved.append(err)
            continue
        if attribute == "residence_time" and isinstance(rule, dict) and rule.get("kind") == "inverse_temperature":
            coeff = float(rule["coefficient"])
            for c in span_conds:
                if c.temperature is None or not math.isfinite(c.temperature) or c.temperature <= 0:
                    unresolved.append("residence_time inverse_temperature requires positive finite temperature")
                    break
                if c.residence_time is not None:
                    if (not math.isfinite(c.residence_time) or c.residence_time <= 0
                            or not math.isclose(c.residence_time * c.temperature, coeff, rel_tol=1e-6, abs_tol=1e-8)):
                        unresolved.append(
                            f"residence_time does not match explicit tau={coeff:g}/T rule"
                        )
                        break
            applied[attribute] = {"kind": "inverse_temperature", "coefficient": coeff}
        elif rule == "linear":
            if attribute == "composition":
                species = sorted(set().union(*(c.keys() for c in samples if isinstance(c, dict))))
                if any(not isinstance(c, dict) or set(c) != set(species) for c in samples):
                    unresolved.append("composition species differ")
                    continue
                comp_err = next((e for c in samples if (e := _check_composition_dict(c)) is not None), None)
                if comp_err:
                    unresolved.append(comp_err)
                    continue
                if scan_name == "equivalence ratio" and not varies and len(span_xs) >= 2:
                    unresolved.append("composition cannot remain constant across distinct equivalence ratios")
                    continue
            else:
                if any(v is None or isinstance(v, bool) or not math.isfinite(v) for v in samples):
                    unresolved.append(attribute)
                    continue
            applied[attribute] = "linear"
    return unresolved, applied


def _eval_local_condition(x, cand_meta, span_conds, span_xs, rules, applied, scan_attr, scan_name):
    """Build one validated local plotting condition with full provenance."""
    anchor_cond = next(
        (c for c in span_conds if math.isclose(c.scan_value, cand_meta["anchor"], rel_tol=1e-12, abs_tol=1e-12)),
        span_conds[0],
    )
    condition = replace(
        anchor_cond,
        scan_value=float(x),
        composition=dict(anchor_cond.composition),
        extras=dict(anchor_cond.extras),
        issues=list(anchor_cond.issues),
    )
    if scan_attr:
        setattr(condition, scan_attr, float(x))
    if not (span_xs[0] <= x <= span_xs[-1]):
        return None, "extrapolation forbidden"
    for attribute, rule in applied.items():
        if attribute == "residence_time" and isinstance(rule, dict) and rule.get("kind") == "inverse_temperature":
            if condition.temperature is None or not math.isfinite(condition.temperature) or condition.temperature <= 0:
                return None, "residence_time inverse_temperature requires positive finite temperature"
            val = float(rule["coefficient"]) / float(condition.temperature)
            if not math.isfinite(val) or val <= 0:
                return None, "invalid generated residence_time"
            condition.residence_time = val
        elif rule == "linear":
            samples = [getattr(c, attribute) for c in span_conds]
            if attribute == "composition":
                species = sorted(samples[0].keys())
                comp = {s: float(np.interp(x, span_xs, [v[s] for v in samples])) for s in species}
                comp_err = _check_composition_dict(comp)
                if comp_err:
                    return None, comp_err
                condition.composition = comp
            else:
                val = float(np.interp(x, span_xs, samples))
                if not math.isfinite(val) or val <= 0:
                    return None, f"invalid generated {attribute}"
                setattr(condition, attribute, val)
    provenance = {
        "anchor": cand_meta["anchor"],
        "other_endpoint": cand_meta["other_endpoint"],
        "side": cand_meta["side"],
        "round": cand_meta["round"],
        "side_step": cand_meta["side_step"],
        "radius_fraction": cand_meta["radius_fraction"],
        "fraction": cand_meta["fraction"],
        "rule": "local",
        "linkage_rules": dict(applied),
        "coordinate": float(x),
    }
    condition.extras = {
        **condition.extras,
        "grid_rules": rules,
        "scan_generated": True,
        "local_grid": provenance,
    }
    condition.extras["properties"] = {**condition.extras.get("properties", {}), scan_name: float(x)}
    return condition, None


def _condition_is_invalid(cond, kind):
    if not math.isfinite(cond.scan_value) or cond.issues:
        return True
    if kind in {"profile", "burner_profile"} and cond.scan_value < 0:
        return True
    for attr in ("temperature", "pressure", "residence_time", "volume"):
        val = getattr(cond, attr)
        if val is not None and (isinstance(val, bool) or not math.isfinite(val) or val <= 0):
            return True
    if cond.composition and _check_composition_dict(cond.composition) is not None:
        return True
    return False


def build_local_dense(group, options, settings, kind, *, span_indices=None, issues_for=None):
    """Build deterministic local dense conditions with physical isolation and audit reports.

    Returns (new_conditions, warnings, reports). When `span_indices` is provided
    (from `_scoped_group`), it maps a physical key to lists of contiguous selected
    valid row indices already split at unselected/invalid raw rows.
    """
    from .grid_controls import COORD_ABS_TOL, COORD_REL_TOL, plan_local_grid, validate_local_options

    validate_local_options(options, group.scan_name)
    rules = settings.get("grid_rules", options.get("rules", {})) or {}
    scan_attr = _SCAN_ATTRS.get(group.scan_name)
    warnings = []
    for attr, rule in rules.items():
        err = _validate_linkage_rule(attr, rule, group.scan_name)
        if err:
            warnings.append(f"{group.id}: dense grid skipped; invalid linkage rule ({err})")
            return [], warnings, []

    if group.scan_name == "equivalence ratio" and rules.get("composition") != "linear":
        warnings.append(
            f"{group.id}: dense grid skipped; explicit rules needed: composition"
        )
        return [], warnings, []

    if span_indices is None:
        invalid_xs = []
        valid_by_key = {}
        for idx, cond in enumerate(group.conditions):
            row_issues = issues_for(group.id, idx) if issues_for is not None else ()
            if row_issues or _condition_is_invalid(cond, kind):
                if math.isfinite(cond.scan_value):
                    invalid_xs.append(float(cond.scan_value))
                else:
                    warnings.append(f"{group.id}: invalid non-finite scan coordinate at row {idx}; span broken")
                continue
            pkey = _local_grid_physical_key(cond, rules, scan_attr)
            valid_by_key.setdefault(pkey, []).append(idx)
        grouped_spans = {}
        for pkey, indices in valid_by_key.items():
            ordered = sorted(indices, key=lambda i: group.conditions[i].scan_value)
            if not invalid_xs:
                grouped_spans[pkey] = [ordered]
                continue
            spans, current = [], []
            for i in ordered:
                xi = float(group.conditions[i].scan_value)
                if any(math.isclose(xi, inv, rel_tol=COORD_REL_TOL, abs_tol=COORD_ABS_TOL) for inv in invalid_xs):
                    if current:
                        spans.append(current)
                        current = []
                    continue
                if current:
                    prev_x = float(group.conditions[current[-1]].scan_value)
                    if any(prev_x < inv < xi for inv in invalid_xs):
                        spans.append(current)
                        current = []
                current.append(i)
            if current:
                spans.append(current)
            grouped_spans[pkey] = spans
        singleton_keys = [pk for pk, sp_list in grouped_spans.items()
                          if sum(len(s) for s in sp_list) == 1]
        if len(singleton_keys) >= 2:
            sing_conds = [group.conditions[grouped_spans[pk][0][0]] for pk in singleton_keys]
            distinct_xs = {c.scan_value for c in sing_conds}
            if len(distinct_xs) >= 2:
                missing_attrs = []
                for attr in _LINKAGE_ATTRS:
                    if attr == scan_attr or attr in rules:
                        continue
                    vals = [getattr(c, attr) for c in sing_conds]
                    if not all(v == vals[0] for v in vals):
                        by_x = {}
                        for c in sing_conds:
                            key_v = tuple(sorted((c.composition or {}).items())) if attr == "composition" else getattr(c, attr)
                            by_x.setdefault(c.scan_value, set()).add(key_v)
                        if all(len(s) == 1 for s in by_x.values()):
                            missing_attrs.append(attr)
                if missing_attrs:
                    warnings.append(
                        f"{group.id}: dense grid skipped; explicit rules needed: {', '.join(missing_attrs)}"
                    )
    else:
        grouped_spans = span_indices

    new_conditions = []
    reports = []
    for pkey in sorted(grouped_spans):
        spans = [s for s in grouped_spans[pkey] if s]
        if not spans:
            continue
        span_xs_list = []
        span_conds_list = []
        span_unresolved = False
        span_applied_map = {}
        for span_pos, idxs in enumerate(spans):
            ordered = sorted(idxs, key=lambda i: group.conditions[i].scan_value)
            bucket_xs, bucket_conds = [], []
            for i in ordered:
                c = group.conditions[i]
                if not bucket_xs or not math.isclose(c.scan_value, bucket_xs[-1], rel_tol=COORD_REL_TOL, abs_tol=COORD_ABS_TOL):
                    bucket_xs.append(float(c.scan_value))
                    bucket_conds.append(c)
            if len(bucket_xs) >= 2:
                unresolved, applied = _validate_span_linkage(bucket_conds, bucket_xs, rules, scan_attr, group.scan_name)
                if unresolved:
                    warnings.append(
                        f"{group.id}: dense grid skipped; explicit rules needed: {', '.join(dict.fromkeys(unresolved))}"
                    )
                    span_unresolved = True
                    continue
                span_applied_map[span_pos] = applied
            span_xs_list.append(bucket_xs)
            span_conds_list.append(bucket_conds)
        if span_unresolved and not span_applied_map:
            reports.append({
                "group_id": group.id,
                "physical_key": pkey,
                "scan_name": group.scan_name,
                "unique_count": len({x for xs in span_xs_list for x in xs}),
                "budget": 0,
                "added_count": 0,
                "loss_reasons": {"missing_or_invalid_rule": 1},
                "rounds": [],
                "candidates": [],
                "grid": sorted({x for xs in span_xs_list for x in xs}),
            })
            continue
        usable_xs = [xs for pos, xs in enumerate(span_xs_list) if len(xs) < 2 or pos in span_applied_map]
        plan = plan_local_grid([], options, group.scan_name, spans=usable_xs)
        emitted = []
        for cand in plan["candidates"]:
            x = cand["coordinate"]
            matched = None
            for pos, xs in enumerate(span_xs_list):
                if pos not in span_applied_map:
                    continue
                if any(math.isclose(cand["anchor"], v, rel_tol=COORD_REL_TOL, abs_tol=COORD_ABS_TOL) for v in xs) and                    any(math.isclose(cand["other_endpoint"], v, rel_tol=COORD_REL_TOL, abs_tol=COORD_ABS_TOL) for v in xs):
                    matched = (xs, span_conds_list[pos], span_applied_map[pos])
                    break
            if matched is None:
                plan["loss_reasons"]["span_lookup_failed"] = plan["loss_reasons"].get("span_lookup_failed", 0) + 1
                continue
            xs, conds, applied = matched
            cond, err = _eval_local_condition(x, cand, conds, xs, rules, applied, scan_attr, group.scan_name)
            if err:
                warnings.append(f"{group.id}: local dense point {x:g} dropped ({err})")
                plan["loss_reasons"]["linkage_constraint"] = plan["loss_reasons"].get("linkage_constraint", 0) + 1
                continue
            emitted.append(cond)
        new_conditions.extend(emitted)
        report = {
            "group_id": group.id,
            "physical_key": pkey,
            **plan,
            "added_count": len(emitted),
        }
        reports.append(report)
        if plan["loss_reasons"]:
            summary = ", ".join(f"{k}={v}" for k, v in sorted(plan["loss_reasons"].items()))
            warnings.append(f"{group.id}: local grid budget={plan['budget']}, added={len(emitted)}, losses: {summary}")
    return new_conditions, list(dict.fromkeys(warnings)), reports


def _dense(group, options, settings, kind):
    if not options.get("enabled", False) or len(group.conditions) < 2:
        return [], []
    if options.get("mode") == "local":
        dense, warnings, _ = build_local_dense(group, options, settings, kind)
        return dense, warnings
    values = np.array([c.scan_value for c in group.conditions])
    if not np.all(np.isfinite(values)) or np.ptp(values) == 0:
        return [], []
    order = np.argsort(values)
    old = [group.conditions[i] for i in order]
    xs = values[order]
    if any(c.issues for c in old):
        return [], [f"{group.id}: dense grid skipped because source conditions have validation issues"]
    for x in np.unique(xs):
        states = {_physical_key(c) for c in old if c.scan_value == x}
        if len(states) > 1:
            return [], [f"{group.id}: dense grid skipped; repeated coordinates have different physical conditions"]
    from .grid_controls import scan_grid
    grid = scan_grid(xs, options, kind, group.scan_name)
    new, warnings = [], []
    rules = settings.get("grid_rules", options.get("rules", {}))
    scan_attr = _SCAN_ATTRS.get(group.scan_name)
    for x in grid:
        if any(math.isclose(x, v, rel_tol=1e-12, abs_tol=1e-12) for v in xs):
            continue
        condition = replace(old[0], scan_value=float(x), composition=dict(old[0].composition),
                            extras=dict(old[0].extras), issues=list(old[0].issues))
        if scan_attr:
            setattr(condition, scan_attr, float(x))
        unresolved = []
        for attribute in ("temperature", "pressure", "residence_time", "volume", "composition"):
            if attribute == scan_attr:
                continue
            samples = [getattr(c, attribute) for c in old]
            if all(v == samples[0] for v in samples):
                continue
            rule = rules.get(attribute)
            if attribute == "residence_time" and isinstance(rule, dict) and rule.get("kind") == "inverse_temperature":
                condition.residence_time = float(rule["coefficient"]) / condition.temperature
            elif rule == "linear":
                if attribute == "composition":
                    species = sorted(set().union(*(c.keys() for c in samples)))
                    if any(set(c) != set(species) for c in samples):
                        unresolved.append("composition species differ")
                    else:
                        condition.composition = {s: float(np.interp(x, xs, [v[s] for v in samples])) for s in species}
                else:
                    if any(v is None for v in samples):
                        unresolved.append(attribute)
                    else:
                        setattr(condition, attribute, float(np.interp(x, xs, samples)))
            else:
                unresolved.append(attribute)
        if unresolved:
            warnings.append(f"{group.id}: dense grid skipped; explicit rules needed: {', '.join(unresolved)}")
            return [], list(dict.fromkeys(warnings))
        condition.extras = {**condition.extras, "grid_rules": rules, "scan_generated": True}
        condition.extras["properties"] = {**condition.extras.get("properties", {}), group.scan_name: float(x)}
        new.append(condition)
    return new, warnings


def _mechanism_source(mechanism):
    return mechanism.provenance.get('inputs', {}).get('path', {}).get('path', mechanism.path)


def _check_configured_aliases(entries, prepared):
    # The runner builds a slice at a time when a mechanism has its own grid.
    # The selected configuration still lists the whole batch in each slice.
    if len(entries) < 2:
        return
    phases = {mechanism.id: mechanism.phase for mechanism in prepared}
    groups = {}
    for entry in entries:
        sources = {key: str(Path(entry[key]).resolve()) for key in ('path', 'thermo', 'transport')
                   if entry.get(key)}
        key = digest({'sources': sources, 'phase': phases.get(entry['id'], entry.get('phase', '')),
                      'species_map': entry.get('species_map', {})})
        groups.setdefault(key, []).append(f"{entry['id']} ({sources.get('path', '')})")
    conflicts = [' / '.join(group) for group in groups.values() if len(group) > 1]
    if conflicts:
        raise ValueError('Mechanism alias conflict (duplicate case_id risk): ' + '; '.join(conflicts))


def ensure_unique_case_ids(cases):
    """Reject duplicate destinations and physical mechanism aliases across plan slices."""
    from .backend_identity import mechanism_backend_identity

    by_id = {}
    mechanisms = {}
    for case in cases:
        by_id.setdefault(case.id, []).append(case)
        backend = case.config.get('backend', 'cantera')
        mechanisms[case.mechanism.id, backend] = case.mechanism
    conflicts = []
    for identity, group in by_id.items():
        if len(group) > 1:
            sources = ', '.join(f'{case.mechanism.id} ({_mechanism_source(case.mechanism)}, '
                                f'XML {case.experiment_id})' for case in group)
            conflicts.append(f'duplicate case_id {identity}: {sources}')
    if conflicts:
        raise ValueError('; '.join(conflicts))
    physical = {}
    if len(mechanisms) > 1:
        for (alias, backend), mechanism in mechanisms.items():
            try:
                resolved = file_hash(mechanism.path)
            except OSError:
                resolved = mechanism.sha256
            key = digest({'resolved': resolved, 'phase': mechanism.phase,
                          'species_map': mechanism.species_map, 'backend': backend,
                          'backend_inputs': mechanism_backend_identity(mechanism, backend)})
            physical.setdefault(key, []).append(f'{alias} ({_mechanism_source(mechanism)})')
    conflicts = [' / '.join(group) for group in physical.values() if len(group) > 1]
    if conflicts:
        raise ValueError('Physical mechanism alias conflict: ' + '; '.join(conflicts))


def _issue_lookup(issues, scoped):
    globals_, local = [], {}
    pattern = r"^(.+):(\d+|\*): " if scoped else r"^([^:]+):(\d+|\*): "
    for position, message in enumerate(issues):
        match = re.match(pattern, message)
        if match is None:
            globals_.append((position, message))
        else:
            group, index = match.groups()
            local.setdefault((group, index), []).append((position, message))

    def for_row(group, index):
        entries = [*globals_, *local.get((group, "*"), ()), *local.get((group, str(index)), ())]
        return [message for _, message in sorted(entries)]

    return for_row


def _scoped_group(group, selected, issues_for, grid, settings, kind):
    """Return only selected observations and grid candidates within contiguous spans."""
    from .scope_selector import fixed_condition_id

    fixed = {i: fixed_condition_id(group.conditions[i]) for i in sorted(selected)}
    members = {key: [] for key in fixed.values()}
    predecessors, unplaced, points, notes = {}, {}, [], []
    for index, key in fixed.items():
        points.append(("scoring", index, group.conditions[index], (), (key, None)))
    if not points:
        return points, predecessors, unplaced, notes
    for i, condition in enumerate(group.conditions):
        key = fixed.get(i) or fixed_condition_id(condition)
        if key in members:
            members[key].append(i)
    local_mode = grid.get("enabled") and grid.get("mode") == "local"
    for key, indices in members.items():
        unknown = tuple(i for i in indices if not math.isfinite(group.conditions[i].scan_value)
                        or any(issue.startswith("Missing scan coordinate:") for issue in group.conditions[i].issues))
        unknown_set = set(unknown)
        ordered = sorted((i for i in indices if i not in unknown_set), key=lambda i: group.conditions[i].scan_value)
        if unknown:
            unplaced.update({i: unknown for i in ordered})
        coordinates = [tuple(bucket) for _, bucket in groupby(ordered, lambda i: group.conditions[i].scan_value)]
        if settings.get("scan_direction") == "descending":
            coordinates.reverse()
        for previous, current in zip(coordinates, coordinates[1:]):
            for index in current:
                predecessors[index] = previous

        if not grid.get("enabled") or unknown or local_mode:
            continue
        # Raw rows locate gaps but never enter the grid generator as anchors.
        valid = {i for i in selected.intersection(indices) if not issues_for(group.id, i)
                 and not group.conditions[i].issues}
        for span, (usable, buckets) in enumerate(groupby(coordinates, lambda bucket: not valid.isdisjoint(bucket))):
            if not usable:
                continue
            anchors = {group.conditions[bucket[0]].scan_value: tuple(i for i in bucket
                       if i in valid) for bucket in buckets}
            xs = sorted(anchors)
            span_group = replace(group, conditions=[group.conditions[anchors[x][0]] for x in xs])
            dense, messages = _dense(span_group, grid, settings, kind)
            notes.extend(messages)
            for condition in dense:
                right = bisect_left(xs, condition.scan_value)
                if 0 < right < len(xs):
                    source = (*anchors[xs[right - 1]], *anchors[xs[right]])
                    points.append(("plotting", None, condition, source, (key, span)))
    if local_mode:
        rules = settings.get("grid_rules", grid.get("rules", {})) or {}
        scan_attr = _SCAN_ATTRS.get(group.scan_name)
        valid_rules = {k: v for k, v in rules.items()
                       if _validate_linkage_rule(k, v, group.scan_name) is None}
        raw_by_pkey = {}
        selected_pkeys = set()
        for i, cond in enumerate(group.conditions):
            if not math.isfinite(cond.scan_value) or any(
                issue.startswith("Missing scan coordinate:") for issue in cond.issues
            ):
                continue
            pkey = _local_grid_physical_key(cond, valid_rules, scan_attr)
            raw_by_pkey.setdefault(pkey, []).append(i)
            if i in selected:
                selected_pkeys.add(pkey)
        span_indices = {}
        span_anchor_maps = {}
        for pkey in sorted(selected_pkeys):
            raw_rows = sorted(raw_by_pkey.get(pkey, ()), key=lambda i: group.conditions[i].scan_value)
            coordinates = [tuple(bucket) for _, bucket in groupby(raw_rows, lambda i: group.conditions[i].scan_value)]
            valid_selected = {
                i for i in selected.intersection(raw_rows)
                if not issues_for(group.id, i) and not group.conditions[i].issues
            }
            invalid_selected = {
                i for i in selected.intersection(raw_rows)
                if issues_for(group.id, i) or group.conditions[i].issues
            }
            spans = []
            for span_pos, (usable, buckets) in enumerate(groupby(
                coordinates,
                lambda bucket: (not valid_selected.isdisjoint(bucket)) and invalid_selected.isdisjoint(bucket),
            )):
                if not usable:
                    continue
                bucket_list = list(buckets)
                anchors = {
                    group.conditions[bucket[0]].scan_value: tuple(i for i in bucket if i in valid_selected)
                    for bucket in bucket_list
                }
                span_rows = [i for bucket in bucket_list for i in bucket if i in valid_selected]
                spans.append(span_rows)
                span_anchor_maps.setdefault(pkey, []).append((span_pos, sorted(anchors), anchors))
            if spans:
                span_indices[pkey] = spans
        dense, messages, _ = build_local_dense(group, grid, settings, kind, span_indices=span_indices)
        notes.extend(messages)
        for condition in dense:
            meta = condition.extras.get("local_grid", {})
            pkey = _local_grid_physical_key(condition, valid_rules, scan_attr)
            source = ()
            chain_id = (pkey, 0)
            for span_pos, xs, anchors in span_anchor_maps.get(pkey, ()):
                right = bisect_left(xs, condition.scan_value)
                if 0 < right < len(xs):
                    left_x, right_x = xs[right - 1], xs[right]
                    if math.isclose(meta.get("anchor", left_x), left_x, rel_tol=1e-12, abs_tol=1e-12) or                        math.isclose(meta.get("other_endpoint", left_x), left_x, rel_tol=1e-12, abs_tol=1e-12):
                        source = (*anchors[left_x], *anchors[right_x])
                        chain_id = (pkey, span_pos)
                        break
            points.append(("plotting", None, condition, source, chain_id))
    return points, predecessors, unplaced, notes


def _selected_experiment(experiment, rows):
    observations = []
    for series in experiment.observations:
        indices = [i for i, raw in enumerate(series.point_indices) if raw in rows.get(series.group_id, ())]
        if indices:
            observations.append(replace(series, **{
                name: [getattr(series, name)[i] for i in indices]
                for name in ('point_indices', 'x', 'y', 'raw_values', 'uncertainty')
                if getattr(series, name)}))
    # Full group points remain available to profile_settings as model boundaries.
    return replace(experiment, observations=observations)


def _scope_chains(shared, case_keys, row_keys, predecessors, unplaced, sources, missing, settings):
    """Link selected JSR states to the immediate raw predecessor coordinate."""
    for key, case in sorted(shared.items(), key=lambda pair: pair[1].condition.scan_value,
                            reverse=settings.get("scan_direction") == "descending"):
        if case.role != "scoring":
            continue
        indices = sources[key]
        unknown = next((unplaced[case.group_id, i] for i in indices if (case.group_id, i) in unplaced), None)
        if unknown:
            missing[key] = unknown
            case.issues.append(f"{case.group_id}: invalid continuation coordinates in rows {list(unknown)}. "
                               "Correct the input or use independent initialization")
            case.id = digest({"base": case.id, "unplaced": unknown})
            continue
        prior = next((predecessors[case.group_id, i] for i in indices
                      if (case.group_id, i) in predecessors), None)
        if prior is None:
            continue
        candidates = [shared[row_keys[case.group_id, i]] for i in prior if (case.group_id, i) in row_keys]
        physical = {_physical_key(candidate.condition) for candidate in candidates}
        if not candidates or len(physical) != 1:
            missing[key] = tuple(prior)
            case.issues.append(f"{case.group_id}: required predecessor rows {list(prior)} are "
                               f"{'ambiguous' if candidates else 'unselected'}. Explicitly include the required "
                               "predecessor or use independent initialization")
        else:
            previous = next((candidate for candidate in candidates if not candidate.issues), candidates[0])
            case.predecessor = previous.id
        case.id = digest({"base": case.id, "predecessor": case.predecessor, "missing": missing.get(key, ())})
    plot_chains = {}
    for key, case in shared.items():
        if case.role == "plotting":
            plot_chains.setdefault(case_keys[key], []).append(case)
    for chain in plot_chains.values():
        chain.sort(key=lambda case: case.condition.scan_value,
                   reverse=settings.get("scan_direction") == "descending")
        for previous, case in zip(chain, chain[1:]):
            case.predecessor = previous.id
            case.id = digest({"base": case.id, "predecessor": previous.id})


def build_cases(experiments, run_config, mechanisms=None, *, row_scope=None, case_rows=None):
    from .backend_identity import backend_fingerprint, cache_key, engine_identity, runtime_versions
    if run_config.schema_version != 1 and row_scope is None:
        raise ValueError("Configuration v2 requires the frozen plan service")
    if row_scope is not None and case_rows is None:
        raise ValueError("Scoped cases require a row provenance destination")
    scoped = row_scope is not None
    engine_fingerprint = engine_identity(scoped=scoped)
    fingerprint = backend_fingerprint(run_config.solver)
    software = runtime_versions()
    if run_config.solver.get("cache_reuse", "relaxed") not in {"exact", "relaxed"}:
        raise ValueError("solver.cache_reuse must be exact or relaxed")
    if scoped:
        from .scope_selector import row_ref

        if mechanisms is None:
            raise ValueError("Scoped cases require prepared frozen mechanisms")
    if mechanisms is None:
        mechanisms = [prepare_mechanism({**m, "prepared_dir": str(Path(run_config.output) / "prepared")})
                      for m in run_config.mechanisms]
    mechanisms = tuple(mechanisms)
    _check_configured_aliases(run_config.mechanisms, mechanisms)
    cases, warnings = [], []
    for experiment in experiments:
        selected = row_scope[experiment.id] if scoped else None
        boundary_groups = set()
        if scoped:
            if not any(selected.values()):
                continue
            if experiment.kind == "burner_profile":
                observed_groups = {series.group_id for series in experiment.observations}
                boundary_groups = {group.id for group in experiment.groups
                                   if group.id not in observed_groups and
                                   {"distance", "temperature"}.issubset(p.name for p in group.properties)}
            experiment = _selected_experiment(experiment, selected)
        settings = dataset_config(experiment, run_config)
        validation_experiment = (replace(experiment, ignition_type=settings["ignition_type"])
                                 if experiment.kind == "ignition" else experiment)
        issues = validate_experiment(validation_experiment, settings, selected_rows=selected)
        runtime = settings.get('_backend_runtime', {})
        if settings.get('backend') == 'chemkin' and runtime.get('capabilities', {}).get(experiment.kind) is False:
            issues.append(runtime.get('capability_reasons', {}).get(experiment.kind,
                          'Selected Chemkin runtime does not support this model'))
        for key in ("rtol", "atol", "width", "steady_threshold", "steady_floor", "validation_relative"):
            if not isinstance(settings.get(key), (int, float)) or not math.isfinite(settings[key]) or settings[key] <= 0:
                issues.append(f"Invalid positive solver parameter: {key}")
        for key in ("time_end", "max_time"):
            if key in settings and (not math.isfinite(settings[key]) or settings[key] <= 0):
                issues.append(f"Invalid positive solver parameter: {key}")
        if settings.get("linear_solver", "dense") not in {"dense", "adaptive_preconditioned"}:
            issues.append("Unsupported linear solver")
        if experiment.kind in {"flame", "burner_profile"} and settings.get("linear_solver", "dense") == "adaptive_preconditioned":
            issues.append("Unsupported ReactorNet preconditioner for flame solver")
        if settings.get("initialization") not in {"independent", "continuation"}:
            issues.append("Invalid JSR initialization policy")
        issues_for = _issue_lookup(issues, scoped)
        for mechanism in mechanisms:
            from .profile_inputs import ignition_settings
            case_settings = ignition_settings(settings, mechanism) if experiment.kind == 'ignition' else dict(settings)
            if case_settings.get('ignition_substitution'):
                change = case_settings["ignition_substitution"]
                criterion = change["effective"]
                warnings.append(f'{experiment.id} / {mechanism.id}: ignition criterion {criterion["target"]}'
                                f' / {criterion["type"]} ({change["reason"]})')
            shared = {}
            source_indices, anchor_indices, case_keys = {}, {}, {}
            row_keys, predecessors, unplaced, missing = {}, {}, {}, {}
            continuation = experiment.kind == "jsr" and settings["initialization"] == "continuation"
            for group in experiment.groups:
                group = replace(group, conditions=[resolve_condition(c, settings) for c in group.conditions])
                series = [s for s in experiment.observations if s.group_id == group.id]
                if not series and (not scoped or group.id in boundary_groups or not selected.get(group.id)):
                    continue
                if scoped:
                    points, prior, unknown, notes = _scoped_group(
                        group, selected.get(group.id, frozenset()), issues_for,
                        run_config.grid, settings, experiment.kind)
                    predecessors.update({(group.id, i): rows for i, rows in prior.items()})
                    unplaced.update({(group.id, i): rows for i, rows in unknown.items()})
                else:
                    if run_config.grid.get("enabled") and run_config.grid.get("mode") == "local":
                        dense, notes, _ = build_local_dense(
                            group, run_config.grid, settings, experiment.kind, issues_for=issues_for
                        )
                    else:
                        dense, notes = _dense(group, run_config.grid, settings, experiment.kind)
                    points = [(role, index, condition, (), ()) for role, conditions in
                              (("scoring", group.conditions), ("plotting", dense))
                              for index, condition in enumerate(conditions)]
                warnings.extend(f"{experiment.id}: {n}" for n in notes)
                index_sets = {s.id: set(s.point_indices) for s in series}
                for role, index, condition, anchors, chain_key in points:
                    profile = experiment.kind in {'profile', 'burner_profile'}
                    targets = []
                    for s in series:
                        if role == "scoring" and index not in index_sets[s.id]:
                            continue
                        if scoped and role == "plotting" and index_sets[s.id].isdisjoint(anchors):
                            continue
                        target = {"key": s.id, "quantity": s.quantity, "species": s.species,
        "units": s.units, "group_id": group.id,
                                        "point_indices": [index] if role == "scoring" else []}
                        if scoped:
                            target.update(property_id=s.property_id, instrument=s.instrument,
                                          coordinate=condition.scan_value, role=role)
                        if anchors:
                            target["anchor_rows"] = [asdict(row_ref(experiment, group.id, i)) for i in anchors]
                        if role == "plotting" and condition.extras.get("local_grid"):
                            target["local_grid"] = dict(condition.extras["local_grid"])
                        if profile:
                            # One prediction per series/coordinate, with raw measurement identity
                            # retained separately. Repeated observations share this prediction.
                            target.update(series_id=s.id, coordinate=condition.scan_value, role=role)
                            target['key'] = digest({'series': s.id, 'coordinate': condition.scan_value, 'role': role})
                        targets.append(target)
                    # Scoped XML/condition failures must not block valid points in another group.
                    case_issues = issues_for(group.id, index if role == "scoring" else None)
                    case_issues.extend(condition.issues)
                    if scoped and not targets:
                        case_issues.append("Selected row has no supported observation")
                    required = set(condition.composition)
                    required.update(t["species"] for t in targets if t["species"])
                    ignition = case_settings.get("ignition_type", {})
                    if experiment.kind == "ignition":
                        target = ignition.get("target", "")
                        if target not in {"p", "P", "pressure", "T", "temperature"}:
                            required.add(target)
                        if ignition.get("type") not in SUPPORTED_IGNITION:
                            case_issues.append("Unsupported ignition definition")
                    missing_species = [s for s in required if mechanism.species_map.get(s, s) not in mechanism.species]
                    if missing_species:
                        case_issues.append(f"Missing species (no implicit substitution): {sorted(missing_species)}")
                    if experiment.kind in {"flame", "burner_profile"} and not mechanism.transport:
                        case_issues.append("Flame requires complete transport data")
                    # A time or axial coordinate is an observation location, not a
                    # new initial/boundary condition. Share the complete trajectory
                    # across species, instruments, dataGroups and plotting points.
                    physical = replace(condition, scan_name='', scan_value=0.) if profile else condition
                    key = (_physical_key(physical), 'profile' if profile else role)
                    if scoped:
                        key += (tuple(dict.fromkeys(case_issues)),)
                        if continuation:
                            key += (group.id, chain_key, condition.scan_value)
                        case_keys[key] = (group.id, chain_key)
                        if role == "scoring":
                            row_keys[group.id, index] = key
                            source_indices.setdefault(key, []).append((group.id, index))
                        else:
                            anchor_indices.setdefault(key, set()).update((group.id, i) for i in anchors)
                    if key in shared:
                        existing = shared[key]
                        if index is not None and index not in existing.point_indices:
                            existing.point_indices.append(index)
                        for target in targets:
                            same = next((t for t in existing.targets if t["key"] == target["key"]
                                         and (not scoped or (t["role"], t["coordinate"]) ==
                                              (target["role"], target["coordinate"]))), None)
                            if same:
                                same["point_indices"].extend(target["point_indices"])
                            else:
                                existing.targets.append(target)
                        existing.issues = list(dict.fromkeys(existing.issues + case_issues))
                        if profile:
                            existing.condition = replace(existing.condition,
                                scan_value=max(existing.condition.scan_value, condition.scan_value))
                            if role == 'scoring': existing.role = 'scoring'
                    else:
                        shared[key] = SimulationCase("", experiment.id, group.id, [index] if index is not None else [],
                            experiment.kind, condition, mechanism, dict(case_settings), targets,
                            role, list(dict.fromkeys(case_issues)))
            # Assign keys only after merged target identities are known.
            for case in shared.values():
                case.config.update(_cache_backend=fingerprint, _cache_engine=engine_fingerprint,
                                   _cache_xml=experiment.sha256, _cache_software=software)
                case.id = cache_key(case, experiment.sha256, engine_fingerprint)
            if scoped and continuation:
                for key, case in shared.items():
                    case.id = digest({"base": case.id, "chain": case_keys[key]})
                scoring_indices = {key: [index for _, index in pairs] for key, pairs in source_indices.items()}
                _scope_chains(shared, case_keys, row_keys, predecessors, unplaced, scoring_indices, missing, settings)
            elif continuation:
                # Chains never mix dataGroups or plotting/scoring roles.
                for role in ("scoring", "plotting"):
                    for group in experiment.groups:
                        chain = sorted((c for c in shared.values() if c.role == role and c.group_id == group.id),
                                       key=lambda c: c.condition.scan_value,
                                       reverse=settings.get("scan_direction") == "descending")
                        for previous, case in zip(chain, chain[1:]):
                            case.predecessor = previous.id
                            case.id = digest({"base": case.id, "predecessor": previous.id})
            if scoped:
                for key, case in shared.items():
                    case_rows[case.id] = (
                        tuple(row_ref(experiment, group, i)
                              for group, i in sorted(source_indices.get(key, ()))),
                        tuple(row_ref(experiment, group, i)
                              for group, i in sorted(anchor_indices.get(key, ()))),
                        tuple(row_ref(experiment, case.group_id, i) for i in missing.get(key, ())),
                    )
            cases.extend(shared.values())
    ensure_unique_case_ids(cases)
    return cases, list(dict.fromkeys(warnings))
