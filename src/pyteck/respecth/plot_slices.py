"""Generation-bound plotting series, compatibility and bounded numeric previews."""
from collections import Counter, defaultdict
from dataclasses import replace
import math
import re

from .backend_identity import ignition_criterion
from .evaluation import comparison_rows
from .models import digest
from .units import FACTORS, from_si, to_si
from .workspace_protocol import MAX_BODY, encode, public_data

SCHEMA_VERSION = 1
ID = re.compile(r"[0-9a-f]{64}")
AXIS_UNITS = {"temperature": "K", "pressure": "Pa", "time": "s",
              "residence time": "s", "distance": "m", "volume": "m3", "equivalence ratio": "unitless"}


def display_unit(series, config):
    defaults = {"ignition delay": "us", "laminar burning velocity": "cm/s"}
    if series.quantity in {"composition", "concentration"} and series.units not in {"mol/m3", "mol/cm3"}:
        defaults[series.quantity] = config.get("composition_unit", "ppm")
    return config.get("units", {}).get(series.quantity, defaults.get(series.quantity, series.units))


def series_identity(experiment, series, *, generation=None, physical_group=None, role="experiment",
                    mechanism_revision=None, model=None, criterion=None):
    selection = {"generation": generation, "experiment_id": experiment.id, "xml_sha256": getattr(experiment, "sha256", None),
                 "group_id": series.group_id, "physical_group": physical_group, "observation_series_id": series.id,
                 "property_id": series.property_id, "instrument": series.instrument, "quantity": series.quantity,
                 "species": series.species, "criterion": (ignition_criterion(experiment.ignition_type)
                     if criterion is None and experiment.kind == "ignition" else criterion),
                 "role": role, "mechanism_revision": mechanism_revision, "model_instance_id": model}
    return digest(selection), selection


def validate_plot_union(current, additions, *, mode="smart", require_known=False):
    """Check all series on a shared axis before returning any candidate or drawing."""
    if mode not in {"smart", "free", "mechanism", "condition"}:
        raise ValueError("Unknown plot mode")
    cohort = [*current, *additions]
    if not cohort:
        return
    first = cohort[0]
    dimensions = set()
    criteria = set()
    for item in cohort:
        if any(item.get(key) != first.get(key) for key in ("quantity", "scan", "species", "origin", "transform")):
            raise ValueError("Incompatible physical quantity, species or axis definition")
        unit = item["unit"]
        to_si(1.0, unit, item["quantity"])
        dimensions.add(FACTORS[unit][0])
        if item["quantity"] == "ignition delay":
            criterion = ignition_criterion(item.get("criterion"))
            if (require_known or len(cohort) > 1) and not all(criterion.get(key) for key in ("target", "type")):
                raise ValueError("Unknown ignition criterion")
            criteria.add(digest(criterion))
    if len(dimensions) > 1:
        raise ValueError("Incompatible plot unit dimensions")
    if len(criteria) > 1:
        raise ValueError("Incompatible ignition criterion")


def finite(value):
    if type(value) not in {int, float}:
        return None
    try:
        converted = float(value)
    except OverflowError:
        return None
    return converted if math.isfinite(converted) else None


def safe_text(value, limit=384):
    if isinstance(value, dict):
        return {safe_text(key): safe_text(item) for key, item in value.items()}
    if isinstance(value, list):
        return [safe_text(item) for item in value]
    if not isinstance(value, str):
        return value
    return public_data(value[:limit]).replace("<", "‹").replace(">", "›")


def _coordinates(x, scan, config, quantity):
    x = finite(x)
    reciprocal = scan == "temperature" and quantity == "ignition delay" and config.get("reciprocal_temperature", True)
    return (1000 / x if x is not None and x > 0 else None) if reciprocal else x


def _series_data(run, generation, config):
    from .reporting import _fixed_condition_key

    _, experiments, cases, results = run
    case_map = {case.id: case for case in cases}
    outcomes = {result.case_id: result for result in results}
    observed = {(exp.id, series.id): (exp, series) for exp in experiments for series in exp.observations}
    rows = comparison_rows(experiments, cases, [replace(result, history_path="") for result in results])
    criteria = {}
    indices = {}
    output = {}
    denominator = set()
    for row in rows:
        if row["role"] == "scoring":
            denominator.add((row["experiment_id"], row["series_id"], row["point_index"]))
    for row in rows:
        case = case_map[row["case_id"]]
        exp, series = observed[(row["experiment_id"], row["series_id"])]
        group = _fixed_condition_key(case.condition, series.scan_name) if exp.kind in {"ignition", "flame"} else None
        criterion = row["ignition_criterion"]
        criteria.setdefault((exp.id, series.id, row["point_index"]), (case.id, row, group))
        role = row["role"]
        sid, identity = series_identity(exp, series, generation=generation, physical_group=group,
                                        role="diagnostic" if role == "diagnostic" else "prediction",
                                        criterion=criterion, mechanism_revision=case.mechanism.sha256,
                                        model=row["model_instance_id"])
        series_data = output.setdefault(sid, _series_header(sid, identity, series, config))
        targets = indices.setdefault(case.id, defaultdict(list))
        if not targets:
            for target in case.targets:
                key = target.get("series_id", target["key"])
                for point in target["point_indices"] if target.get("role", case.role) == "scoring" else [-1]:
                    targets[(key, point)].append(target["key"])
        key = (series.id, row["point_index"])
        choices = targets.get(key, [])
        index = indices.setdefault((case.id, key), 0)
        indices[(case.id, key)] = index + 1
        target_key = choices[index] if index < len(choices) else None
        pos = row["point_index"]
        original = series.x[series.point_indices.index(pos)] if pos in series.point_indices else row["scan_value"]
        status = row["status"] if case.id in outcomes else "not_committed"
        if status in {"pending", "queued", "running", "pending_at_snapshot"}:
            status = "not_committed"
        series_data["points"].append(_point(series_data, case.id, target_key, [pos] if pos >= 0 else case.point_indices,
            original, row["scan_value"], row["experimental"], row["predicted"],
            row["uncertainty"], status, row["reason"] if status != "not_committed" else "Not committed",
            config, role=role, experimental_raw=row["experimental_raw"]))
    for (expid, seriesid), (exp, series) in observed.items():
        for index, point in enumerate(series.point_indices):
            item = criteria.get((expid, seriesid, point))
            case_id, row, group = item if item else (None, None, None)
            sid, identity = series_identity(exp, series, generation=generation, physical_group=group)
            series_data = output.setdefault(sid, _series_header(sid, identity, series, config))
            target_key = None
            if case_id is not None:
                choices = indices[case_id].get((seriesid, point), [])
                target_key = choices[0] if choices else None
            series_data["points"].append(_point(series_data, case_id, target_key, [point], series.x[index],
                row["scan_value"] if row else series.x[index], series.y[index], None, series.uncertainty[index],
                "observed", "", config, experimental_raw=series.raw_values[index]))
    return list(output.values()), len(denominator)


def _series_header(sid, identity, series, config):
    unit = display_unit(series, config)
    to_si(1.0, unit, series.quantity)
    if FACTORS[unit][0] != FACTORS[series.units][0]:
        raise ValueError("Incompatible display unit for observation series")
    reciprocal = (series.scan_name == "temperature" and series.quantity == "ignition delay"
                  and config.get("reciprocal_temperature", True))
    return {"series_id": sid, "identity": {key: safe_text(value) for key, value in identity.items()},
            "scan": series.scan_name, "unit": unit,
            "units": {"original_x": AXIS_UNITS.get(series.scan_name), "display_x": "K⁻¹" if reciprocal else AXIS_UNITS.get(series.scan_name),
                      "observed_y": series.units, "display_y": unit,
                      "numeric_y": {"time": "s", "speed": "m/s", "fraction": "mole fraction",
                                    "concentration": "mol/m3"}.get(FACTORS[series.units][0], series.units)},
            "transform": {"x": "1000/T" if reciprocal else "identity",
                          "y_scale": config.get("yscale", "log" if series.quantity == "ignition delay" else "linear")},
            "points": []}


def _point(series, case_id, key, positions, x, effective_x, measured, prediction, uncertainty, status, reason, config,
           *, role=None, experimental_raw=None):
    identity = series["identity"]
    unit = series["unit"]
    def displayed(value):
        value = finite(value)
        return from_si(value, unit) if value is not None else None
    return {"case_id": safe_text(case_id), "series_id": series["series_id"], "target": {"key": safe_text(key)},
            "property_id": identity["property_id"], "instrument": identity["instrument"],
            "group_id": identity["group_id"], "point_indices": positions, "role": role or identity["role"],
            "original": {"x": finite(x), "effective_x": finite(effective_x),
                         "experimental": finite(measured), "experimental_raw": finite(experimental_raw),
                         "prediction": finite(prediction)},
            "display": {"x": _coordinates(effective_x, series["scan"], config, identity["quantity"]),
                        "experimental": displayed(measured),
                        "prediction": displayed(prediction) if status == "success" else None},
            "experimental": finite(measured), "prediction": finite(prediction),
            "uncertainty": finite(uncertainty), "display_uncertainty": displayed(uncertainty),
            "status": safe_text(status), "failure_reason": safe_text(reason) if reason else None,
            "ignition_criterion": identity["criterion"]}


def _extrema(points, budget):
    """Keep segment/gap boundaries, then deterministic per-bin extrema."""
    if len(points) <= budget:
        return points
    compulsory = {0, len(points) - 1}
    segments, start = [], 0
    def value(point):
        display = point["display"]
        return display["experimental"] if point["role"] == "experiment" else display["prediction"]
    def valid(point):
        return value(point) is not None and point["display"]["x"] is not None
    for index in range(1, len(points) + 1):
        if index == len(points) or valid(points[index]) != valid(points[start]):
            compulsory.update((start, index - 1))
            if valid(points[start]):
                segments.append((start, index))
            start = index
    if len(compulsory) > budget:
        raise ValueError("Too many visible gap boundaries; narrow the preview viewport or page the full data")
    spare = budget - len(compulsory)
    if spare >= 2:
        valid_count = sum(end - start for start, end in segments)
        for start, end in segments:
            bins = max(1, (spare // 2) * (end - start) // valid_count)
            for block in range(bins):
                left = start + block * (end - start) // bins
                right = start + (block + 1) * (end - start) // bins
                if left == right:
                    continue
                block_ids = range(left, right)
                for index in (min(block_ids, key=lambda i: value(points[i])),
                              max(block_ids, key=lambda i: value(points[i]))):
                    if len(compulsory) < budget:
                        compulsory.add(index)
    return [points[index] for index in sorted(compulsory)]


def plot_definition(generation, series_ids, config, *, mode=None, viewport=None):
    return {"schema_version": 1, "generation": generation, "plot_version": config.get("plot_version", 1),
            "mode": mode or config.get("mode", "mechanism"), "anchor_group": config.get("anchor_group"),
            "species": config.get("species"), "series_ids": list(dict.fromkeys(series_ids)), "conditions": config.get("conditions"),
            "axis_transform": {"reciprocal_temperature": config.get("reciprocal_temperature", True),
                               "xscale": config.get("xscale"), "yscale": config.get("yscale")},
            "ranges": {"x": viewport if viewport is not None else config.get("xlim"), "y": config.get("ylim")},
            "facets": config.get("facets", []), "legend_map": config.get("legend_map", {}),
            "style_preset": {"schema_version": 1, "id": config.get("style_preset_id")},
            "plot_template": {"schema_version": 1, "id": config.get("plot_template_id")}}


def result_slice(run, generation, *, series_ids=None, window=None, pixel_width=400, offset=0,
                 plot_version=1, full_rows=False):
    if (type(pixel_width) is not int or not 1 <= pixel_width <= 2048 or type(offset) is not int or offset < 0
            or type(plot_version) is not int or plot_version < 1 or type(full_rows) is not bool):
        raise ValueError("Invalid numeric slice bounds")
    if series_ids is not None and (not isinstance(series_ids, list) or not 1 <= len(series_ids) <= 16
            or len(series_ids) != len(set(value for value in series_ids if isinstance(value, str)))
            or not all(isinstance(value, str) and ID.fullmatch(value) for value in series_ids)):
        raise ValueError("Expected up to 16 unique series identifiers")
    if window is not None and (not isinstance(window, list) or len(window) != 2
            or any(finite(value) is None for value in window) or window[0] >= window[1]):
        raise ValueError("Invalid numeric viewport")
    config = {**run[0].get("config", {}).get("figure", {}), "plot_version": plot_version}
    catalog, denominator = _series_data(run, generation, config)
    lookup = {item["series_id"]: item for item in catalog}
    if series_ids and any(sid not in lookup for sid in series_ids):
        raise ValueError("Unknown series in this generation")
    selected = [lookup[sid] for sid in series_ids] if series_ids else catalog
    if len(selected) > 16 and not series_ids:
        if full_rows:
            raise ValueError("Select exactly one series for full row paging")
        return {"schema_version": 1, "generation": generation, "plot_version": plot_version,
                "series": [], "catalog": [{key: item[key] for key in ("series_id", "identity", "scan", "units")}
                                         for item in selected[offset:offset+32]],
                "series_total": len(selected), "next_offset": offset + 32 if offset + 32 < len(selected) else None,
                "denominator": {"required_observations": denominator}}
    if (offset and not full_rows) or (full_rows and len(selected) != 1):
        raise ValueError("Select exactly one series for full row paging")
    budget = min(700 // max(1, len(selected)), pixel_width * 2)
    summaries = []
    for item in selected:
        points = [point for point in item["points"] if window is None or point["display"]["x"] is None
                  or window[0] <= point["display"]["x"] <= window[1]]
        points.sort(key=lambda pt: (pt["display"]["x"] is None, pt["display"]["x"] or 0))
        total = len(points)
        shown = points[offset:offset+budget] if full_rows else _extrema(points, budget)
        method = "full_rows_page" if full_rows else "segment_extrema" if len(shown) < total else "all"
        summaries.append({**item, "points": shown,
                          "sampling": {"displayed": len(shown), "total": total, "method": method,
                                       "next_offset": offset + len(shown) if full_rows and offset + len(shown) < total else None}})
    response = {"schema_version": 1, "generation": generation, "plot_version": plot_version,
                "definition": plot_definition(generation, [item["series_id"] for item in selected], config, viewport=window),
                "series": summaries, "denominator": {"required_observations": denominator},
                "preview_only": not full_rows}
    response = safe_text(response)
    if len(encode(response)) > MAX_BODY - 2048:
        raise ValueError("Numeric preview exceeds the transport budget; select fewer series or a narrower viewport")
    return response

