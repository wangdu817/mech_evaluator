"""Serializable backend configuration, without native-library imports."""
from copy import deepcopy
from pathlib import Path
import math
import os
import re


def backend_name(config):
    if hasattr(config, 'config'):
        config = config.config
    elif hasattr(config, 'solver'):
        config = config.solver
    if not isinstance(config, dict):
        raise ValueError('solver must be a mapping')
    name = config.get('backend', 'cantera')
    if name not in {'cantera', 'chemkin', 'chemkin_cli'}:
        raise ValueError(f'Unsupported solver backend: {name}')
    return name


def validate_backend_config(solver, dataset_configs=None, base=None):
    solver = deepcopy(solver)
    name = backend_name(solver)
    # Validate shared numerical controls before case identities or native calls.
    positive = {
        'rtol', 'atol', 'validation_relative',
        'steady_threshold', 'steady_floor', 'width', 'burner_width',
        'burner_inlet_velocity', 'burner_mass_flux', 'time_end', 'max_time',
    }
    nonnegative = {'validation_absolute', 'max_time_step', 'ignition_write_interval'}
    integer_positive = {'flame_max_rounds', 'history_min_intervals', 'ignition_min_intervals',
                        'max_err_test_fails', 'max_order', 'max_steps'}
    for key in positive:
        if key not in solver:
            continue
        value = solver[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise ValueError(f'solver.{key} must be finite and positive')
    for key in nonnegative:
        if key not in solver:
            continue
        value = solver[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            raise ValueError(f'solver.{key} must be finite and nonnegative')
    for key in integer_positive:
        if key not in solver:
            continue
        value = solver[key]
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f'solver.{key} must be a positive integer')
    if solver.get('max_order', 5) > 5:
        raise ValueError('solver.max_order must be between 1 and 5')
    if solver.get('linear_solver', 'dense') not in {'dense', 'adaptive_preconditioned'}:
        raise ValueError('Unsupported linear solver')
    for settings in (dataset_configs or {}).values():
        if not isinstance(settings, dict):
            raise ValueError('dataset_configs entries must be mappings')
        if {'backend', 'chemkin', 'chemkin_cli'} & settings.keys():
            raise ValueError('backend, chemkin and chemkin_cli are global solver options, not dataset options')
        validate_backend_config({**solver, **settings}, base=base)
    solver['backend'] = name
    solver['verify'] = False
    options = solver.get('chemkin', {})
    if not isinstance(options, dict):
        raise ValueError('solver.chemkin must be a mapping')
    allowed = {'version', 'ansys_dir', 'max_workers', 'timeout_seconds'}
    if set(options) - allowed:
        raise ValueError('Unknown solver.chemkin options: ' + ', '.join(sorted(set(options)-allowed)))
    if options.get('version') is not None:
        version = options['version']
        if not isinstance(version, str) or not version.isdecimal():
            raise ValueError('solver.chemkin.version must be a numeric string')
    if options.get('ansys_dir'):
        if not options.get('version'):
            raise ValueError('solver.chemkin.ansys_dir requires version')
        path = Path(options['ansys_dir']).expanduser()
        options['ansys_dir'] = str((Path(base or Path.cwd()) / path).resolve())
    workers = options.get('max_workers', 1)
    if isinstance(workers, bool) or not isinstance(workers, int) or workers < 1:
        raise ValueError('solver.chemkin.max_workers must be a positive integer')
    timeout = options.get('timeout_seconds', 1800)
    if isinstance(timeout, bool) or not isinstance(timeout, (float, int)) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError('solver.chemkin.timeout_seconds must be finite and positive')
    if name == 'chemkin':
        if solver.get('linear_solver', 'dense') != 'dense':
            raise ValueError('Chemkin does not support Cantera adaptive_preconditioned linear solver')
        solver['chemkin'] = dict(options, max_workers=workers, timeout_seconds=timeout)
    elif not options:
        solver.pop('chemkin', None)
    if name == 'chemkin_cli' or 'chemkin_cli' in solver:
        solver['chemkin_cli'] = _validate_chemkin_cli_options(solver.get('chemkin_cli', {}), base)
    return solver

def _chemkin_cli_location(value, base):
    if value is None:
        return None
    if isinstance(value, (str, os.PathLike)):
        value = os.fspath(value)
    if value == 'auto':
        return None
    if (not isinstance(value, str) or not value or value != value.strip()
            or value.startswith(('\\\\', '//'))
            or re.search(r'[\x00-\x1f\x7f"<>|&;]', value)
            or re.search(r'\.exe(?:\s|[\\/])', value, re.IGNORECASE)):
        raise ValueError('solver.chemkin_cli.location must be a local path or auto')
    try:
        path = Path(value).expanduser()
        if path.drive and not path.is_absolute() or ':' in str(path)[len(path.drive):]:
            raise ValueError('not a fully qualified local path')
        return os.path.abspath(Path(base or Path.cwd()) / path)
    except (OSError, RuntimeError, ValueError):
        raise ValueError('solver.chemkin_cli.location must be a local path or auto') from None


def _validate_chemkin_cli_options(options, base=None):
    if not isinstance(options, dict):
        raise ValueError('solver.chemkin_cli must be a mapping')
    allowed = {'location', 'version', 'max_workers', 'timeout_seconds', 'retain_raw'}
    if options.keys() - allowed:
        raise ValueError('solver.chemkin_cli contains unsupported options')
    normalized = dict(options)
    if 'location' in options:
        normalized['location'] = _chemkin_cli_location(options['location'], base)
    version = options.get('version')
    if version is not None and (not isinstance(version, str) or not re.fullmatch(r'[0-9]+', version)):
        raise ValueError('solver.chemkin_cli.version must be a numeric string')
    workers = options.get('max_workers', 1)
    if type(workers) is not int or workers < 1:
        raise ValueError('solver.chemkin_cli.max_workers must be a positive integer')
    timeout = options.get('timeout_seconds', 1800)
    try:
        valid_timeout = type(timeout) in (int, float) and math.isfinite(timeout) and timeout > 0
    except OverflowError:
        valid_timeout = False
    if not valid_timeout:
        raise ValueError('solver.chemkin_cli.timeout_seconds must be finite and positive')
    retain = options.get('retain_raw', 'failed')
    if not isinstance(retain, str) or retain not in ('none', 'failed', 'all'):
        raise ValueError('solver.chemkin_cli.retain_raw must be none, failed or all')
    return dict(normalized, max_workers=workers, timeout_seconds=timeout, retain_raw=retain)

