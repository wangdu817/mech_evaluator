"""Scientific YAML keeps NO as a species while true/false remain booleans."""
import re
import yaml


class ScientificLoader(yaml.SafeLoader):
    pass


ScientificLoader.yaml_implicit_resolvers = {
    key: [(tag, pattern) for tag, pattern in rules if tag != 'tag:yaml.org,2002:bool']
    for key, rules in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
ScientificLoader.add_implicit_resolver('tag:yaml.org,2002:bool',
    re.compile(r'^(?:true|True|TRUE|false|False|FALSE)$'), list('tTfF'))


def load_yaml(text):
    return yaml.load(text, Loader=ScientificLoader)

_SETTINGS_FIELDS = {"backend", "model", "models", "solver", "grid", "scope"}
_NUMERICAL_FIELDS = set(("rtol atol steady_threshold steady_floor width burner_width burner_inlet_velocity "
                         "burner_mass_flux time_end max_time max_time_step ignition_write_interval "
                         "flame_max_rounds history_min_intervals ignition_min_intervals max_err_test_fails "
                         "max_order max_steps linear_solver cache_reuse transport_model soret_enabled "
                         "energy_enabled ratio slope curve prune loglevel refine_grid ignition_method "
                         "ignition_species ignition_definition backend model").split())
_GRID_FIELDS = set(("mode count step k step_unit include_experimental max_points min_spacing "
                    "max_points_per_group max_rounds ratio enabled temperature pressure phi "
                    "temperature_step pressure_step phi_step global per_mechanism overrides").split())
_OPTION_TOKEN = re.compile(r"[A-Za-z0-9_.:+ -]{1,120}")
_SCOPE_TOKEN = re.compile(r"[A-Za-z0-9_.:@-]{1,128}")


def _settings_data(settings, *, strict):
    from math import isfinite

    def options(values, path, keys=None, depth=0):
        if depth > 8 or not isinstance(values, dict):
            raise ValueError(f"{path}: expected settings mapping")
        result = {}
        for key, value in values.items():
            if not isinstance(key, str) or not _SCOPE_TOKEN.fullmatch(key):
                raise ValueError(f"{path}: invalid key")
            if keys is not None and key not in keys:
                if strict:
                    raise ValueError(f"{path}.{key}: unsupported settings field")
                continue
            field = f"{path}.{key}"
            if isinstance(value, dict) and path != "solver":
                if key not in {"global", "per_mechanism", "overrides", "temperature", "pressure", "phi"} and depth == 0:
                    raise ValueError(f"{field}: unsupported mapping")
                child_keys = None if key in {"per_mechanism", "overrides"} else _GRID_FIELDS
                result[key] = options(value, field, child_keys, depth + 1)
            elif isinstance(value, list) and path == "grid" and key in {"temperature", "pressure", "phi"}:
                if any(type(item) not in {int, float} or not isfinite(item) for item in value):
                    raise ValueError(f"{field}: expected finite numeric list")
                result[key] = value
            elif (value is None or type(value) is bool or
                  (type(value) in {int, float} and isfinite(value)) or
                  (isinstance(value, str) and _OPTION_TOKEN.fullmatch(value) and ":" not in value)):
                result[key] = value
            else:
                raise ValueError(f"{field}: invalid settings value")
        return result

    if not isinstance(settings, dict) or strict and settings.keys() - _SETTINGS_FIELDS:
        raise ValueError("Invalid settings fields")
    out = {}
    for name in ("backend", "model", "models"):
        if name in settings:
            values = settings[name] if name == "models" else [settings[name]]
            if not isinstance(values, list) or any(not isinstance(v, str) or not _SCOPE_TOKEN.fullmatch(v)
                                                   or ":" in v for v in values):
                raise ValueError(f"Invalid {name}")
            if name == "backend" and values[0] not in {"cantera", "chemkin", "chemkin_cli"}:
                raise ValueError("Unknown settings backend")
            out[name] = settings[name]
    for field, keys in (("solver", _NUMERICAL_FIELDS), ("grid", _GRID_FIELDS)):
        if field in settings:
            out[field] = options(settings[field], field, keys)
    if "scope" in settings:
        scope = settings["scope"]
        if not isinstance(scope, list) or any(not isinstance(ref, str) or not _SCOPE_TOKEN.fullmatch(ref)
                                              or ":" in ref for ref in scope):
            raise ValueError("Settings scope requires opaque references")
        out["scope"] = list(dict.fromkeys(scope))
    return out


def dump_settings(settings):
    """Write v1 settings only. Runtime choices and data are outside this format."""
    return yaml.safe_dump({"format": "ptsettings", "schema_version": 1,
                           **_settings_data(settings, strict=False)}, allow_unicode=True, sort_keys=False)


def preview_settings(text, current, *, bindings=()):
    """Preview the overlay and report unresolved scope references."""
    if not isinstance(text, str) or len(text.encode("utf-8")) > 1024 * 1024:
        raise ValueError("Settings document exceeds its size limit")
    try:
        if any(isinstance(token, (yaml.AliasToken, yaml.AnchorToken, yaml.TagToken))
               for token in yaml.scan(text)):
            raise ValueError("Settings references and tags are not allowed")
        data = load_yaml(text)
    except (yaml.YAMLError, RecursionError) as error:
        raise ValueError("Malformed settings YAML") from error
    if (not isinstance(data, dict) or data.pop("format", None) != "ptsettings"
            or type(data.get("schema_version")) is not int or data.pop("schema_version") != 1):
        raise ValueError("Unsupported settings YAML")
    settings = _settings_data(data, strict=True)
    differences = []

    def compare(before, after, prefix=""):
        for key, value in after.items():
            field = prefix + key
            old = before.get(key)
            if isinstance(value, dict):
                compare(old if isinstance(old, dict) else {}, value, field + ".")
            elif value != old:
                differences.append({"field": field, "before": old, "after": value})

    compare(current, settings)
    available = set(bindings)
    return {"settings": settings, "differences": differences,
            "unmapped_references": [ref for ref in settings.get("scope", ()) if ref not in available]}

